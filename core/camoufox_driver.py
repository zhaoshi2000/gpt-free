# -*- coding: utf-8 -*-
"""Camoufox + Playwright 的 Selenium 风格轻量适配层。"""
from __future__ import annotations

import logging
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from config import camoufox as _cfg
from core.cloakbrowser_driver import CloakSeleniumDriver
from core.proxy_utils import parse_proxy_url

logger = logging.getLogger(__name__)


@dataclass
class CamoufoxOpenResult:
    profile_id: str = "camoufox"
    raw: dict | None = None


def _configured_cache_dir() -> Path | None:
    raw = str(getattr(_cfg, "CAMOUFOX_CACHE_DIR", "") or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser().resolve()
    # platformdirs.user_cache_dir("camoufox") 会在 LOCALAPPDATA 后追加 camoufox。
    return path if path.name.lower() == "camoufox" else path / "camoufox"


def _configure_camoufox_cache() -> Path | None:
    """定位自定义 Camoufox binary，并通过官方 executable-path 入口加载。"""
    cache_dir = _configured_cache_dir()
    if cache_dir is None:
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    executable = _find_camoufox_executable(cache_dir)
    if executable is not None:
        os.environ["CAMOUFOX_EXECUTABLE_PATH"] = str(executable)
    return cache_dir


def _find_camoufox_executable(cache_dir: Path | None) -> Path | None:
    if cache_dir is None or not cache_dir.exists():
        return None
    direct = cache_dir / "camoufox.exe"
    if direct.is_file():
        return direct
    # 兼容压缩包最外层再套一层目录的发布格式。
    for candidate in cache_dir.glob("*/camoufox.exe"):
        if candidate.is_file():
            return candidate
    return None


def _parse_os_choices() -> list[str] | None:
    raw = str(getattr(_cfg, "CAMOUFOX_OS_CHOICES", "") or "").strip()
    values = [item.strip().lower() for item in raw.replace("\n", ",").split(",") if item.strip()]
    allowed = {"windows", "macos", "linux"}
    invalid = [item for item in values if item not in allowed]
    if invalid:
        raise ValueError(f"CAMOUFOX_OS_CHOICES 含无效值: {', '.join(invalid)}")
    return values or None


def _playwright_proxy(proxy_url: str | None) -> dict[str, str] | None:
    if not proxy_url:
        return None
    spec = parse_proxy_url(proxy_url)
    scheme = "socks5" if spec.scheme == "socks5h" else spec.scheme
    result = {"server": f"{scheme}://{spec.host}:{spec.port}"}
    if spec.username:
        result["username"] = spec.username
    if spec.password:
        result["password"] = spec.password
    return result


def _is_geoip_download_error(exc: BaseException) -> bool:
    """Camoufox 首次下载 GeoIP 数据库失败时允许无 GeoIP 重试启动。"""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        module = type(current).__module__.lower()
        text = str(current).lower()
        if module.startswith(("requests", "urllib3")):
            return True
        if any(token in text for token in ("geoip", "mmdb", "maxmind")) and any(
            token in text for token in ("download", "timeout", "timed out", "connection")
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


class CamoufoxSeleniumDriver(CloakSeleniumDriver):
    """本项目页面流程所需的 WebDriver 子集，由 Playwright/Firefox 实现。"""

    def __init__(
        self,
        browser: Any,
        context: Any,
        page: Any,
        manager: Any,
        proxy_relay: Any | None = None,
    ):
        super().__init__(browser=browser, context=context, page=page, proxy_relay=proxy_relay)
        self._camoufox_manager = manager
        self._camoufox_closed = False
        self._page_load_timeout_ms = int(getattr(_cfg, "CAMOUFOX_TIMEOUT", 90) or 90) * 1000

    def execute_cdp_cmd(self, cmd: str, params: dict | None = None) -> Any:
        """把共享流程使用的少量 Chromium CDP 命令映射到 Playwright Firefox。"""
        params = params or {}
        try:
            if cmd == "Page.addScriptToEvaluateOnNewDocument":
                source = str(params.get("source") or "")
                if source:
                    self.context.add_init_script(source)
                return {}
            if cmd == "Network.clearBrowserCookies":
                self.context.clear_cookies()
                return {}
            if cmd in {"Network.enable", "Network.clearBrowserCache"}:
                return {}
            if cmd == "Storage.clearDataForOrigin":
                origin = str(params.get("origin") or "").rstrip("/")
                current = urlsplit(self.current_url)
                current_origin = f"{current.scheme}://{current.netloc}" if current.scheme and current.netloc else ""
                if origin and current_origin == origin:
                    self.page.evaluate("""async () => {
                      try { localStorage.clear(); } catch (_) {}
                      try { sessionStorage.clear(); } catch (_) {}
                      try { for (const key of await caches.keys()) await caches.delete(key); } catch (_) {}
                    }""")
                return {}
            if cmd == "Input.dispatchMouseEvent":
                event_type = str(params.get("type") or "")
                x, y = float(params.get("x") or 0), float(params.get("y") or 0)
                button = str(params.get("button") or "left")
                if event_type == "mouseMoved":
                    self.page.mouse.move(x, y, steps=4)
                elif event_type == "mousePressed":
                    self.page.mouse.down(button=button)
                elif event_type == "mouseReleased":
                    self.page.mouse.up(button=button)
                return {}
        except Exception as exc:
            logger.debug("[Camoufox] Playwright 命令映射失败 %s: %s", cmd, exc)
            return None
        logger.debug("[Camoufox] Firefox 不支持 CDP 命令，已忽略: %s", cmd)
        return None

    def quit(self) -> None:
        if self._camoufox_closed:
            return
        self._camoufox_closed = True
        manager, self._camoufox_manager = self._camoufox_manager, None
        try:
            if manager is not None:
                manager.__exit__(None, None, None)
        finally:
            relay, self._proxy_relay = self._proxy_relay, None
            if relay is not None:
                relay.close()


def _resolve_proxy(proxy: str | None) -> tuple[str | None, Any | None, str]:
    """返回浏览器代理、可选本地 relay、原代理池目标。"""
    if not bool(getattr(_cfg, "CAMOUFOX_USE_PROXY", True)):
        return None, None, ""
    relay = None
    pool_target = ""
    if proxy is None:
        try:
            from config.proxy import pick_proxy
            from core.proxy_chain import open_proxy_pool_proxy
            pool_target = str(pick_proxy() or "").strip()
            if pool_target:
                proxy, relay = open_proxy_pool_proxy(pool_target, measure_transport=True)
        except Exception as exc:
            logger.warning("[Camoufox] 代理池取代理失败，改用直连：%s", str(exc)[:180])
            proxy = None
    elif str(proxy).strip():
        from core.proxy_chain import ProxyChainRelay, browser_blocked_proxy_hosts
        pool_target = str(proxy).strip()
        spec = parse_proxy_url(pool_target)
        if spec.scheme in {"http", "socks5", "socks5h"}:
            relay = ProxyChainRelay(pool_target, blocked_hosts=browser_blocked_proxy_hosts()).start()
            proxy = relay.proxy_url
    return (str(proxy).strip() if proxy else None), relay, pool_target


def build_camoufox_driver(proxy: str | None = None) -> tuple[CamoufoxSeleniumDriver, CamoufoxOpenResult]:
    """启动 Camoufox，返回可复用现有注册流程的 Selenium 风格 driver。"""
    cache_dir = _configure_camoufox_cache()
    try:
        from camoufox.sync_api import Camoufox
    except ImportError as exc:
        raise RuntimeError("未安装 Camoufox，请执行：pip install 'camoufox[geoip]'") from exc

    proxy_url, proxy_relay, pool_target = _resolve_proxy(proxy)
    proxy_option = _playwright_proxy(proxy_url)
    user_data_dir = str(getattr(_cfg, "CAMOUFOX_USER_DATA_DIR", "") or "").strip()
    locale = str(getattr(_cfg, "CAMOUFOX_LOCALE", "") or "").strip()
    os_choices = _parse_os_choices()
    selected_os = random.choice(os_choices) if os_choices else None
    options: dict[str, Any] = {
        "headless": bool(getattr(_cfg, "CAMOUFOX_HEADLESS", True)),
        "humanize": bool(getattr(_cfg, "CAMOUFOX_HUMANIZE", True)),
        "geoip": bool(getattr(_cfg, "CAMOUFOX_GEOIP", True)),
        "block_images": bool(getattr(_cfg, "CAMOUFOX_BLOCK_IMAGES", False)),
        "enable_cache": bool(getattr(_cfg, "CAMOUFOX_ENABLE_CACHE", True)),
    }
    executable = _find_camoufox_executable(cache_dir)
    if cache_dir is not None:
        if executable is None:
            raise RuntimeError(
                f"Camoufox 内核未安装到 {cache_dir}；请把官方 Windows 发布包解压到该目录"
            )
        options["executable_path"] = str(executable)
    if locale:
        options["locale"] = locale
    if selected_os:
        # Camoufox 0.5.9/fpgen 的多值 predicate 在部分模型上会错误返回
        # InvalidConstraints；在项目侧先随机选一个，语义相同且启动稳定。
        options["os"] = selected_os
    if proxy_option:
        options["proxy"] = proxy_option
    extra_args = list(getattr(_cfg, "CAMOUFOX_EXTRA_ARGS", []) or [])
    if extra_args:
        options["args"] = extra_args
    if user_data_dir:
        Path(user_data_dir).expanduser().mkdir(parents=True, exist_ok=True)
        options["persistent_context"] = True
        options["user_data_dir"] = str(Path(user_data_dir).expanduser().resolve())

    logger.info(
        "[Camoufox] 启动：headless=%s humanize=%s geoip=%s proxy=%s locale=%s os=%s persistent=%s cache=%s",
        options["headless"], options["humanize"], options["geoip"],
        proxy_url or "无", locale or "自动", selected_os or "自动", bool(user_data_dir),
        str(cache_dir) if cache_dir else "平台默认",
    )
    manager = Camoufox(**options)
    try:
        try:
            runtime = manager.__enter__()
        except BaseException as exc:
            if not options.get("geoip") or not _is_geoip_download_error(exc):
                raise
            # GeoIP 模型是增强项，不应让本地浏览器在数据库下载超时时完全不可用。
            # 使用新 manager 重试，避免复用已失败的 Playwright 生命周期。
            try:
                manager.__exit__(None, None, None)
            except Exception:
                pass
            options = dict(options)
            options["geoip"] = False
            logger.warning(
                "[Camoufox] GeoIP 数据库下载失败，改用 geoip=False 启动：%s: %s",
                type(exc).__name__,
                str(exc)[:180],
            )
            manager = Camoufox(**options)
            runtime = manager.__enter__()
        if bool(user_data_dir):
            context = runtime
            browser = getattr(context, "browser", None) or context
        else:
            browser = runtime
            context_kwargs: dict[str, Any] = {}
            if locale:
                context_kwargs["locale"] = locale
            context = browser.new_context(**context_kwargs)
        pages = list(getattr(context, "pages", []) or [])
        page = pages[0] if pages else context.new_page()
        # Camoufox/Firefox may disappear without a Python exception until the
        # next DOM probe. Record the exact lifecycle edge so task logs explain
        # whether only a handoff tab closed or the whole browser disconnected.
        try:
            page.on("close", lambda *args: logger.warning(
                "[Camoufox] 当前页面已关闭：url=%s", str(getattr(page, "url", "") or "")[:180]
            ))
            context.on("close", lambda *args: logger.warning("[Camoufox] 浏览器上下文已关闭"))
            if hasattr(browser, "on"):
                browser.on("disconnected", lambda *args: logger.warning("[Camoufox] 浏览器进程已断开"))
        except Exception:
            pass
        driver = CamoufoxSeleniumDriver(
            browser=browser,
            context=context,
            page=page,
            manager=manager,
            proxy_relay=proxy_relay,
        )
        driver._registration_log_prefix = "[Camoufox注册]"
        driver.set_page_load_timeout(int(getattr(_cfg, "CAMOUFOX_TIMEOUT", 90) or 90))
        return driver, CamoufoxOpenResult(raw={
            "driver": "camoufox",
            "proxy": proxy_url,
            "proxy_pool_target": pool_target or proxy_url,
            "locale": locale or "auto",
            "os_choices": os_choices,
            "selected_os": selected_os,
            "cache_dir": str(cache_dir) if cache_dir else None,
            "persistent": bool(user_data_dir),
            "options": {k: v for k, v in options.items() if k != "proxy"},
        })
    except BaseException:
        try:
            manager.__exit__(None, None, None)
        except Exception:
            pass
        if proxy_relay is not None:
            proxy_relay.close()
        raise
