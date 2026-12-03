"""Fetch and verify a fresh HTTP proxy before assigning it to one account."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit, urlunsplit
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import requests


CHECK_URL = "https://api.ipify.org?format=json"


@dataclass(frozen=True)
class VerifiedProxy:
    server: str
    username: str = ""
    password: str = ""
    exit_ip: str = ""

    def playwright(self) -> dict[str, str]:
        value = {"server": self.server}
        if self.username:
            value["username"] = self.username
            value["password"] = self.password
        return value


class ProxyUnavailable(RuntimeError):
    pass


class ProxyCheckStopped(RuntimeError):
    pass


def _error_label(exc: Exception) -> str:
    """Keep API tokens and proxy credentials out of logs/results."""
    if isinstance(exc, HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, (URLError, OSError, TimeoutError)):
        return type(exc).__name__
    if isinstance(exc, ValueError):
        return str(exc)
    return type(exc).__name__


def _parse_candidate(value: str) -> VerifiedProxy:
    value = value.strip().strip('"\'')
    if not value:
        raise ValueError("代理接口没有返回地址。")
    if not re.match(r"^[a-z][a-z0-9+.-]*://", value, re.I):
        # Some dynamic-proxy APIs return host:port:user:password.
        pieces = value.split(":")
        if len(pieces) == 4 and pieces[1].isdigit():
            value = f"http://{quote(pieces[2])}:{quote(pieces[3])}@{pieces[0]}:{pieces[1]}"
        else:
            value = "http://" + value
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https", "socks5"} or not parsed.hostname or not parsed.port:
        raise ValueError("代理地址格式无效，应为 host:port 或带协议的 URL。")
    server = urlunsplit((parsed.scheme, f"{parsed.hostname}:{parsed.port}", "", "", ""))
    return VerifiedProxy(server=server, username=unquote(parsed.username or ""), password=unquote(parsed.password or ""))


def _unwrap_payload(payload) -> str:
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            raise ValueError("代理接口返回空内容。")
        return text.splitlines()[0].strip()
    if isinstance(payload, list):
        if not payload:
            raise ValueError("代理接口返回空列表。")
        return _unwrap_payload(payload[0])
    if isinstance(payload, dict):
        if payload.get("success") is False or str(payload.get("code", "")) not in {"", "0", "200"}:
            raise ValueError("代理接口返回失败状态。")
        for key in ("proxy", "url", "server", "addr", "address", "data", "result", "list"):
            if key in payload and payload[key]:
                if key in {"data", "result", "list"}:
                    return _unwrap_payload(payload[key])
                return _unwrap_payload(payload[key])
        host = payload.get("ip") or payload.get("host")
        port = payload.get("port")
        if host and port:
            username = payload.get("username") or payload.get("user") or ""
            password = payload.get("password") or payload.get("pass") or ""
            auth = f"{quote(str(username))}:{quote(str(password))}@" if username else ""
            return f"http://{auth}{host}:{port}"
    raise ValueError("无法识别代理接口的响应格式。")


def fetch_proxy(api_url: str, timeout: int = 15) -> VerifiedProxy:
    request = Request(api_url, headers={"Accept": "application/json,text/plain,*/*", "User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=timeout) as response:
        content = response.read(64_000).decode("utf-8-sig", errors="replace")
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        payload = content
    return _parse_candidate(_unwrap_payload(payload))


def verify_proxy(proxy: VerifiedProxy, timeout: int = 12) -> VerifiedProxy:
    """Require actual HTTPS egress through this proxy; direct fallback is disabled."""
    parsed = urlsplit(proxy.server)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("当前探测仅支持 HTTP/HTTPS 代理。")
    host = parsed.hostname
    port = parsed.port
    with socket.create_connection((host, port), timeout=timeout):
        pass
    auth = f"{quote(proxy.username)}:{quote(proxy.password)}@" if proxy.username else ""
    proxy_url = f"{parsed.scheme}://{auth}{host}:{port}"
    # trust_env=False prevents NO_PROXY or a machine-wide proxy from silently
    # bypassing/replacing the candidate we are testing.
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(CHECK_URL, proxies={"http": proxy_url, "https": proxy_url}, timeout=timeout)
        response.raise_for_status()
        body = response.json()
    ip = body.get("ip", "")
    ipaddress.ip_address(ip)
    return VerifiedProxy(proxy.server, proxy.username, proxy.password, ip)


def acquire_verified_proxy(api_url: str, attempts: int = 3, *, log=None,
                           exclude_ips: set[str] | None = None,
                           retry_interval_seconds: float = 2,
                           stop_requested=None) -> VerifiedProxy:
    """attempts=0 polls until a verified, fresh IP is found or stopped."""
    if attempts < 0 or retry_interval_seconds < 0:
        raise ValueError("代理检测次数与间隔不能为负数。")
    last_error = ""
    attempt = 0
    while attempts == 0 or attempt < attempts:
        if stop_requested and stop_requested():
            raise ProxyCheckStopped("代理检测已停止。")
        attempt += 1
        attempt_started = time.monotonic()
        phase = "调用代理接口"
        try:
            candidate = fetch_proxy(api_url)
            phase = "验证代理出口"
            verified = verify_proxy(candidate)
            if verified.exit_ip in (exclude_ips or set()):
                raise ValueError("代理出口 IP 与上一行相同。")
            if log:
                log(f"代理第 {attempt} 次检测通过，出口 IP：{verified.exit_ip}")
            return verified
        except Exception as exc:
            last_error = f"{phase}时收到 {_error_label(exc)}"
            if log:
                log(f"代理第 {attempt} 次检测失败：{last_error}")
            if attempts == 0 or attempt < attempts:
                if log:
                    log(f"{retry_interval_seconds:g} 秒后再次检测代理；未打开账号页面。")
                deadline = attempt_started + retry_interval_seconds
                while time.monotonic() < deadline:
                    if stop_requested and stop_requested():
                        raise ProxyCheckStopped("代理检测已停止。")
                    time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    raise ProxyUnavailable(f"代理获取或连通性检测失败，未切换本行 IP：{last_error}")
