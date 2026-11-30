# -*- coding: utf-8 -*-
"""周期性账号保活调度器。

调度器只负责发现账号并入队，实际登录、刷新 AT 和状态落库仍复用
``live_check_service``，因此手动查活、巡检和保活共享同一套并发/去重规则。
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from config import keepalive as keepalive_cfg
from core import db, live_check_service

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_STOP = threading.Event()
_THREAD: threading.Thread | None = None
_STATE = {
    "running": False,
    "cycle_running": False,
    "last_started_at": None,
    "last_finished_at": None,
    "last_result": None,
    "next_run_at": None,
}


def _now() -> datetime:
    return datetime.now()


def _set_state(**values) -> None:
    with _LOCK:
        _STATE.update(values)


def run_cycle(*, include_archived: bool | None = None) -> dict:
    """立即执行一轮全量入队；不会等待查活任务完成。"""
    with _LOCK:
        if _STATE["cycle_running"]:
            return {"ok": False, "busy": True, "error": "保活巡检正在运行"}
        _STATE["cycle_running"] = True
        _STATE["last_started_at"] = _now().isoformat(timespec="seconds")

    started = skipped = busy = failed = 0
    try:
        archived = keepalive_cfg.KEEPALIVE_INCLUDE_ARCHIVED if include_archived is None else bool(include_archived)
        # 分页读取，避免账号数量超过 500 后被静默截断。
        offset = 0
        page_size = 500
        while True:
            page = db.list_accounts_page(
                limit=page_size, offset=offset,
                archived="all" if archived else False,
            )
            accounts = page.get("items") or []
            for account in accounts:
                account_id = account.get("id")
                email = str(account.get("email") or "").strip()
                if not account_id or not email:
                    skipped += 1
                    continue
                queued = live_check_service.enqueue_account_live_check(
                    account_id=int(account_id), email=email, trigger="keepalive",
                )
                if queued.get("accepted"):
                    started += 1
                elif queued.get("busy"):
                    busy += 1
                else:
                    failed += 1
            offset += len(accounts)
            # 以 COUNT 返回的 total 为准；即使数据库/过滤器返回不足一页，
            # 只要仍有未读偏移就继续，避免大账号池被提前截断。
            if not accounts or offset >= int(page.get("total") or 0):
                break

        result = {
            "ok": True, "started": started, "busy": busy,
            "skipped": skipped, "failed": failed,
            "finished_at": _now().isoformat(timespec="seconds"),
        }
        _set_state(last_result=result, last_finished_at=result["finished_at"])
        logger.info("[保活] 已入队：started=%s busy=%s skipped=%s failed=%s", started, busy, skipped, failed)
        return result
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                  "finished_at": _now().isoformat(timespec="seconds")}
        _set_state(last_result=result, last_finished_at=result["finished_at"])
        logger.exception("[保活] 执行失败")
        return result
    finally:
        _set_state(cycle_running=False)


def _loop() -> None:
    initial = int(getattr(keepalive_cfg, "KEEPALIVE_INITIAL_DELAY_SECONDS", 30) or 0)
    interval = max(300, int(getattr(keepalive_cfg, "KEEPALIVE_INTERVAL_SECONDS", 86400) or 86400))
    if _STOP.wait(initial):
        return
    while not _STOP.is_set():
        run_cycle()
        next_at = _now() + timedelta(seconds=interval)
        _set_state(next_run_at=next_at.isoformat(timespec="seconds"))
        if _STOP.wait(interval):
            return


def start() -> bool:
    """启动单例调度线程；返回是否由本次调用新启动。"""
    global _THREAD, _STOP
    with _LOCK:
        if _THREAD is not None and _THREAD.is_alive():
            return False
        _STOP = threading.Event()
        _STATE.update({"running": True, "next_run_at": None})
        _THREAD = threading.Thread(target=_loop, name="account-keepalive", daemon=True)
        _THREAD.start()
        return True


def stop() -> bool:
    global _THREAD
    with _LOCK:
        thread = _THREAD
        if thread is None or not thread.is_alive():
            _STATE.update({"running": False, "next_run_at": None})
            return False
        _STOP.set()
        _STATE.update({"running": False, "next_run_at": None})
    return True


def status() -> dict:
    with _LOCK:
        state = dict(_STATE)
    state.update({
        "enabled": bool(getattr(keepalive_cfg, "KEEPALIVE_ENABLED", False)),
        "interval_seconds": int(getattr(keepalive_cfg, "KEEPALIVE_INTERVAL_SECONDS", 86400) or 86400),
        "initial_delay_seconds": int(getattr(keepalive_cfg, "KEEPALIVE_INITIAL_DELAY_SECONDS", 30) or 0),
        "include_archived": bool(getattr(keepalive_cfg, "KEEPALIVE_INCLUDE_ARCHIVED", False)),
    })
    return state


def start_if_enabled() -> bool:
    if not bool(getattr(keepalive_cfg, "KEEPALIVE_ENABLED", False)):
        return False
    return start()
