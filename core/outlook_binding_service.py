"""Isolated storage and worker for the Outlook security-email binding workflow.

This deliberately uses its own SQLite database.  Neither the registration
allocator nor the general-purpose email-pool APIs can see or consume these
mailboxes.
"""

from __future__ import annotations

from contextlib import closing
import csv
from datetime import datetime
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

from rebind.models import RebindTask, RunOptions


DB_PATH = Path(__file__).resolve().parent.parent / "outlook_binding.sqlite3"
DEFAULT_IMAP_HOST = "mail.astrogate.sbs"
DEFAULT_IMAP_PORT = 993
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_ACTIVE_RUN_STATES = ("queued", "running", "stopping")


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def parse_table_rows(text: str) -> list[list[str]]:
    """Read pasted, CSV, TSV, or one-cell spreadsheet rows without echoing data."""
    rows = []
    for raw in str(text or "").splitlines():
        line = raw.lstrip("\ufeff").strip()
        if not line or line.startswith("#"):
            continue
        delimiter = "\t" if "\t" in line and "," not in line else "," if "," in line else ";" if ";" in line else None
        try:
            cells = next(csv.reader([line], delimiter=delimiter)) if delimiter else [line]
        except (csv.Error, StopIteration):
            cells = [line]
        cells = [str(cell or "").strip() for cell in cells]
        nonblank = [cell for cell in cells if cell]
        # Supplier exports may put the complete dashed credential line in a
        # single CSV cell (often with a trailing tab); flatten that one cell.
        if len(nonblank) == 1 and ("----" in nonblank[0] or "====" in nonblank[0]):
            sep = "----" if "----" in nonblank[0] else "===="
            rows.append([part.strip() for part in nonblank[0].split(sep)])
        elif nonblank:
            rows.append(nonblank)
    return rows


class OutlookBindingStore:
    """Small repository that never returns credentials from public snapshots."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or DB_PATH)
        self._schema_lock = threading.Lock()
        self._ready = False

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _ensure(self) -> None:
        if self._ready:
            return
        with self._schema_lock:
            if self._ready:
                return
            with closing(self._connect()) as conn, conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS targets (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        password TEXT NOT NULL,
                        old_recovery_email TEXT NOT NULL DEFAULT '',
                        old_recovery_password TEXT NOT NULL DEFAULT '',
                        old_imap_host TEXT NOT NULL DEFAULT '',
                        old_imap_port INTEGER NOT NULL DEFAULT 993,
                        status TEXT NOT NULL DEFAULT 'available',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        message TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS binding_mailboxes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        password TEXT NOT NULL,
                        imap_host TEXT NOT NULL,
                        imap_port INTEGER NOT NULL,
                        status TEXT NOT NULL DEFAULT 'available',
                        assigned_target_id INTEGER,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        message TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS runs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        status TEXT NOT NULL,
                        total INTEGER NOT NULL,
                        remove_old INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        message TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS tasks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        run_id INTEGER NOT NULL,
                        target_id INTEGER NOT NULL,
                        mailbox_id INTEGER NOT NULL,
                        status TEXT NOT NULL DEFAULT 'queued',
                        message TEXT NOT NULL DEFAULT '',
                        started_at TEXT NOT NULL DEFAULT '',
                        finished_at TEXT NOT NULL DEFAULT '',
                        FOREIGN KEY(run_id) REFERENCES runs(id),
                        FOREIGN KEY(target_id) REFERENCES targets(id),
                        FOREIGN KEY(mailbox_id) REFERENCES binding_mailboxes(id)
                    );
                    CREATE TABLE IF NOT EXISTS logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        run_id INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        message TEXT NOT NULL,
                        FOREIGN KEY(run_id) REFERENCES runs(id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_ob_targets_status ON targets(status, id);
                    CREATE INDEX IF NOT EXISTS idx_ob_mailboxes_status ON binding_mailboxes(status, id);
                    CREATE INDEX IF NOT EXISTS idx_ob_tasks_run ON tasks(run_id, id);
                    CREATE INDEX IF NOT EXISTS idx_ob_logs_run ON logs(run_id, id DESC);
                """)
            self._ready = True

    @staticmethod
    def _validate_email(address: str) -> str:
        address = str(address or "").strip().lower()
        if not _EMAIL_RE.fullmatch(address):
            raise ValueError("邮箱格式无效。")
        return address

    @staticmethod
    def _parse_port(value: object, default: int = DEFAULT_IMAP_PORT) -> int:
        try:
            port = int(str(value or default).strip())
        except (TypeError, ValueError):
            raise ValueError("IMAP 端口必须是 1–65535 的整数。")
        if not 1 <= port <= 65535:
            raise ValueError("IMAP 端口必须是 1–65535 的整数。")
        return port

    def import_targets(self, text: str) -> dict:
        """Import target Microsoft accounts: email----password[----old...]."""
        self._ensure()
        inserted = skipped = 0
        now = _now()
        with closing(self._connect()) as conn, conn:
            for parts in parse_table_rows(text):
                if len(parts) < 2 or not parts[1]:
                    skipped += 1
                    continue
                if not _EMAIL_RE.fullmatch(parts[0].strip().strip('"\'')):
                    skipped += 1
                    continue
                email = self._validate_email(parts[0])
                # Outlook supplier rows carry the OAuth tuple before the
                # existing recovery mailbox: email----password----clientId----
                # refreshToken----recoveryEmail----recoveryPassword.
                is_outlook_material = len(parts) >= 6 and "@" not in parts[2] and "@" in parts[4]
                if is_outlook_material:
                    old_email = self._validate_email(parts[4])
                    old_password = parts[5]
                    old_host = ""
                    old_port = DEFAULT_IMAP_PORT
                else:
                    old_email = self._validate_email(parts[2]) if len(parts) > 2 and parts[2] else ""
                    old_password = parts[3] if len(parts) > 3 else ""
                    old_host = (parts[4] if len(parts) > 4 else "").strip()
                    old_port = self._parse_port(parts[5], DEFAULT_IMAP_PORT) if len(parts) > 5 and parts[5] else DEFAULT_IMAP_PORT
                cur = conn.execute(
                    "INSERT OR IGNORE INTO targets(email,password,old_recovery_email,old_recovery_password,old_imap_host,old_imap_port,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                    (email, parts[1], old_email, old_password, old_host, old_port, now, now),
                )
                inserted += int(cur.rowcount == 1)
                skipped += int(cur.rowcount != 1)
        return {"imported": inserted, "skipped": skipped}

    def import_mailboxes(self, text: str, *, imap_host: str = DEFAULT_IMAP_HOST, imap_port: int = DEFAULT_IMAP_PORT) -> dict:
        """Import the dedicated new proof-email pool; never the registration pool."""
        self._ensure()
        default_host = str(imap_host or "").strip()
        if not default_host:
            raise ValueError("绑定邮箱池需要 IMAP 服务器。")
        default_port = self._parse_port(imap_port)
        inserted = skipped = 0
        now = _now()
        with closing(self._connect()) as conn, conn:
            for parts in parse_table_rows(text):
                if len(parts) < 2 or not parts[1]:
                    skipped += 1
                    continue
                if not _EMAIL_RE.fullmatch(parts[0].strip().strip('"\'')):
                    skipped += 1
                    continue
                email = self._validate_email(parts[0])
                host = (parts[2] if len(parts) > 2 and parts[2] else default_host).strip()
                port = self._parse_port(parts[3], default_port) if len(parts) > 3 and parts[3] else default_port
                cur = conn.execute(
                    "INSERT OR IGNORE INTO binding_mailboxes(email,password,imap_host,imap_port,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (email, parts[1], host, port, now, now),
                )
                inserted += int(cur.rowcount == 1)
                skipped += int(cur.rowcount != 1)
        return {"imported": inserted, "skipped": skipped}

    def create_run(self, *, remove_old: bool = False, count: int | None = None) -> tuple[int, list[int]]:
        """Atomically reserve unique target/mailbox pairs and create a queued run."""
        self._ensure()
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            active = conn.execute(
                "SELECT id FROM runs WHERE status IN ('queued','running','stopping') LIMIT 1"
            ).fetchone()
            if active:
                conn.rollback()
                raise ValueError("已有 Outlook 绑定任务正在运行或排队。")
            targets = conn.execute("SELECT id FROM targets WHERE status='available' ORDER BY id").fetchall()
            mailboxes = conn.execute("SELECT id FROM binding_mailboxes WHERE status='available' ORDER BY id").fetchall()
            capacity = min(len(targets), len(mailboxes))
            wanted = capacity if count is None else max(0, min(int(count), capacity))
            if wanted <= 0:
                conn.rollback()
                raise ValueError("没有可配对的目标账号和绑定邮箱；请分别导入两个邮箱池。")
            now = _now()
            run_id = int(conn.execute(
                "INSERT INTO runs(status,total,remove_old,created_at,updated_at) VALUES('queued',?,?,?,?)",
                (wanted, int(bool(remove_old)), now, now),
            ).lastrowid)
            task_ids = []
            for target, mailbox in zip(targets[:wanted], mailboxes[:wanted]):
                target_id, mailbox_id = int(target["id"]), int(mailbox["id"])
                task_id = int(conn.execute(
                    "INSERT INTO tasks(run_id,target_id,mailbox_id,status) VALUES(?,?,?,'queued')",
                    (run_id, target_id, mailbox_id),
                ).lastrowid)
                task_ids.append(task_id)
                conn.execute("UPDATE targets SET status='queued',updated_at=?,message='' WHERE id=?", (now, target_id))
                conn.execute("UPDATE binding_mailboxes SET status='reserved',assigned_target_id=?,updated_at=?,message='' WHERE id=?", (target_id, now, mailbox_id))
            conn.commit()
        return run_id, task_ids

    def run_tasks_with_secrets(self, run_id: int) -> list[dict]:
        self._ensure()
        with closing(self._connect()) as conn:
            rows = conn.execute("""
                SELECT t.id AS task_id,t.run_id,t.target_id,t.mailbox_id,t.status AS task_status,
                       a.email AS account_email,a.password AS current_password,
                       a.old_recovery_email,a.old_recovery_password,a.old_imap_host,a.old_imap_port,
                       m.email AS new_recovery_email,m.password AS new_recovery_password,
                       m.imap_host AS new_imap_host,m.imap_port AS new_imap_port
                FROM tasks t JOIN targets a ON a.id=t.target_id
                JOIN binding_mailboxes m ON m.id=t.mailbox_id
                WHERE t.run_id=? ORDER BY t.id
            """, (int(run_id),)).fetchall()
        return [dict(row) for row in rows]

    def task_started(self, task_id: int) -> None:
        self._ensure()
        now = _now()
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE tasks SET status='running',started_at=? WHERE id=? AND status='queued'", (now, int(task_id)))
            conn.execute("UPDATE targets SET status='running',updated_at=? WHERE id=(SELECT target_id FROM tasks WHERE id=?)", (now, int(task_id)))
            conn.execute("UPDATE runs SET status='running',updated_at=? WHERE id=(SELECT run_id FROM tasks WHERE id=?)", (now, int(task_id)))

    def mark_new_proof_confirmed(self, task_id: int) -> None:
        self._ensure()
        now = _now()
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT target_id,mailbox_id FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if not row:
                return
            conn.execute("UPDATE binding_mailboxes SET status='used',updated_at=?,message='新安全邮箱已确认' WHERE id=?", (now, row["mailbox_id"]))
            conn.execute("UPDATE targets SET status='partial',updated_at=?,message='新安全邮箱已确认，后续步骤仍在执行' WHERE id=?", (now, row["target_id"]))

    def complete_task(self, task_id: int, *, status: str, message: str, started_at: str = "", finished_at: str = "") -> None:
        self._ensure()
        status = status if status in {"success", "partial", "failed", "login_unconfirmed", "proxy_unavailable", "stopped"} else "failed"
        now = finished_at or _now()
        target_status = {"success": "completed", "partial": "partial", "stopped": "stopped"}.get(status, "failed")
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT target_id,mailbox_id FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if not row:
                return
            conn.execute("UPDATE tasks SET status=?,message=?,started_at=COALESCE(NULLIF(started_at,''),?),finished_at=? WHERE id=?",
                         (status, str(message or "")[:1000], started_at, now, int(task_id)))
            conn.execute("UPDATE targets SET status=?,updated_at=?,message=? WHERE id=?",
                         (target_status, now, str(message or "")[:1000], row["target_id"]))
            # A new mailbox is consumed once confirmed; otherwise preserve it
            # as reserved after an attempted sign-in so it cannot be reused.
            mailbox_status = "used" if status in {"success", "partial"} else "reserved"
            conn.execute("UPDATE binding_mailboxes SET status=CASE WHEN status='used' THEN 'used' ELSE ? END,updated_at=?,message=? WHERE id=?",
                         (mailbox_status, now, str(message or "")[:1000], row["mailbox_id"]))

    def interrupt_task(self, task_id: int, message: str) -> None:
        """Keep an uncertain remote operation reserved for manual reconciliation."""
        self._ensure()
        now = _now()
        with closing(self._connect()) as conn, conn:
            row = conn.execute("SELECT target_id,mailbox_id FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if not row:
                return
            conn.execute("UPDATE tasks SET status='interrupted',message=?,finished_at=? WHERE id=?",
                         (str(message or "")[:1000], now, int(task_id)))
            conn.execute("UPDATE targets SET status='interrupted',updated_at=?,message=? WHERE id=?",
                         (now, str(message or "")[:1000], row["target_id"]))
            conn.execute("UPDATE binding_mailboxes SET status='reserved',updated_at=?,message=? WHERE id=? AND status!='used'",
                         (now, str(message or "")[:1000], row["mailbox_id"]))

    def cancel_unstarted_tasks(self, run_id: int) -> int:
        self._ensure()
        now = _now()
        with closing(self._connect()) as conn, conn:
            rows = conn.execute("SELECT id,target_id,mailbox_id FROM tasks WHERE run_id=? AND status='queued'", (int(run_id),)).fetchall()
            for row in rows:
                conn.execute("UPDATE tasks SET status='cancelled',message='任务停止前未开始' WHERE id=?", (row["id"],))
                conn.execute("UPDATE targets SET status='available',updated_at=?,message='' WHERE id=?", (now, row["target_id"]))
                conn.execute("UPDATE binding_mailboxes SET status='available',assigned_target_id=NULL,updated_at=?,message='' WHERE id=?", (now, row["mailbox_id"]))
            return len(rows)

    def set_run_status(self, run_id: int, status: str, message: str = "") -> None:
        self._ensure()
        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE runs SET status=?,updated_at=?,message=? WHERE id=?",
                         (status, _now(), str(message or "")[:1000], int(run_id)))

    def append_log(self, run_id: int, message: str) -> None:
        self._ensure()
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT INTO logs(run_id,created_at,message) VALUES(?,?,?)", (int(run_id), _now(), str(message or "")[:1200]))
            conn.execute("DELETE FROM logs WHERE run_id=? AND id NOT IN (SELECT id FROM logs WHERE run_id=? ORDER BY id DESC LIMIT 1000)", (int(run_id), int(run_id)))

    def stop_run(self, run_id: int) -> None:
        self.set_run_status(run_id, "stopping", "正在停止；当前浏览器步骤结束后停止。")

    def recover_interrupted(self) -> int:
        """On process restart, mark uncertain in-flight operations; never free their mailbox."""
        self._ensure()
        now = _now()
        with closing(self._connect()) as conn, conn:
            rows = conn.execute("SELECT id FROM runs WHERE status IN ('queued','running','stopping')").fetchall()
            for row in rows:
                run_id = int(row["id"])
                conn.execute("UPDATE runs SET status='interrupted',updated_at=?,message='服务重启时任务中断；请人工核对 Microsoft 安全信息后再继续。' WHERE id=?", (now, run_id))
                conn.execute("UPDATE tasks SET status='interrupted',message='服务重启时任务中断；需要人工核对' WHERE run_id=? AND status IN ('queued','running')", (run_id,))
                conn.execute("UPDATE targets SET status='interrupted',updated_at=?,message='服务重启时任务中断；需要人工核对' WHERE id IN (SELECT target_id FROM tasks WHERE run_id=? AND status='interrupted')", (now, run_id))
                # reserved remains reserved deliberately: the remote side may
                # have accepted the email before this process went down.
            return len(rows)

    def snapshot(self, run_id: int | None = None) -> dict:
        self._ensure()
        with closing(self._connect()) as conn:
            active = conn.execute("SELECT * FROM runs WHERE status IN ('queued','running','stopping') ORDER BY id DESC LIMIT 1").fetchone()
            run = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
            chosen = int((active or run)["id"]) if (active or run) else None
            if run_id is not None:
                chosen = int(run_id)
            counts = {}
            for table in ("targets", "binding_mailboxes"):
                counts[table] = {row["status"]: int(row["n"]) for row in conn.execute(f"SELECT status,COUNT(*) AS n FROM {table} GROUP BY status")}
            target_rows = conn.execute("SELECT id,email,status,updated_at,message FROM targets ORDER BY id DESC LIMIT 200").fetchall()
            mailbox_rows = conn.execute("SELECT id,email,status,assigned_target_id,updated_at,message FROM binding_mailboxes ORDER BY id DESC LIMIT 200").fetchall()
            tasks = []
            logs = []
            current_run = None
            if chosen is not None:
                current_run = conn.execute("SELECT id,status,total,remove_old,created_at,updated_at,message FROM runs WHERE id=?", (chosen,)).fetchone()
                tasks = conn.execute("""
                    SELECT t.id,t.status,t.message,t.started_at,t.finished_at,
                           a.email AS account_email,m.email AS new_recovery_email
                    FROM tasks t JOIN targets a ON a.id=t.target_id
                    JOIN binding_mailboxes m ON m.id=t.mailbox_id
                    WHERE t.run_id=? ORDER BY t.id
                """, (chosen,)).fetchall()
                logs = conn.execute("SELECT created_at,message FROM logs WHERE run_id=? ORDER BY id DESC LIMIT 200", (chosen,)).fetchall()
        return {
            "ok": True,
            "counts": {"targets": counts["targets"], "mailboxes": counts["binding_mailboxes"]},
            "targets": [dict(row) for row in target_rows],
            "mailboxes": [dict(row) for row in mailbox_rows],
            "run": dict(current_run) if current_run else None,
            "tasks": [dict(row) for row in tasks],
            "logs": [dict(row) for row in reversed(logs)],
        }


class OutlookBindingManager:
    """One visible-browser worker with stop and manual-code support."""

    def __init__(self, store: OutlookBindingStore | None = None, *, engine_factory: Callable | None = None) -> None:
        self.store = store or OutlookBindingStore()
        self.engine_factory = engine_factory
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._manual_event = threading.Event()
        self._manual_code = ""
        self._manual_prompt = ""
        self._current_run_id: int | None = None
        self._current_task_id: int | None = None
        self._secrets: tuple[str, ...] = ()

    def recover_interrupted(self) -> int:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return 0
        return self.store.recover_interrupted()

    def import_targets(self, text: str) -> dict:
        return self.store.import_targets(text)

    def import_mailboxes(self, text: str, *, imap_host: str = DEFAULT_IMAP_HOST, imap_port: int = DEFAULT_IMAP_PORT) -> dict:
        return self.store.import_mailboxes(text, imap_host=imap_host, imap_port=imap_port)

    def start(self, *, remove_old: bool = False, count: int | None = None) -> dict:
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ValueError("已有 Outlook 绑定任务正在运行。")
            run_id, _task_ids = self.store.create_run(remove_old=remove_old, count=count)
            self._stop.clear()
            self._manual_event.clear()
            self._manual_code = ""
            self._manual_prompt = ""
            self._current_run_id = run_id
            self._thread = threading.Thread(target=self._run, args=(run_id, bool(remove_old)), name=f"outlook-binding-{run_id}", daemon=True)
            self._thread.start()
        return self.state()

    def stop(self) -> dict:
        with self._lock:
            run_id = self._current_run_id
            if not run_id or not self._thread or not self._thread.is_alive():
                return self.state()
            self._stop.set()
            self._manual_event.set()
            self.store.stop_run(run_id)
            self.store.append_log(run_id, "收到停止请求；将于安全检查点停止。")
        return self.state()

    def submit_manual_code(self, code: str) -> None:
        code = re.sub(r"\s+", "", str(code or ""))
        if not re.fullmatch(r"\d{4,10}", code):
            raise ValueError("验证码应为 4–10 位数字。")
        with self._lock:
            if not self._manual_prompt or self._manual_event.is_set():
                raise ValueError("当前没有等待手动验证码的步骤。")
            self._manual_code = code
            self._manual_event.set()

    def _redact(self, message: str) -> str:
        text = str(message or "")
        for secret in sorted((s for s in self._secrets if len(s) >= 4), key=len, reverse=True):
            text = text.replace(secret, "[已隐藏]")
        return text[:1200]

    def _run(self, run_id: int, remove_old: bool) -> None:
        try:
            tasks = self.store.run_tasks_with_secrets(run_id)
        except Exception as exc:
            message = f"无法读取绑定任务：{type(exc).__name__}: {exc}"[:1000]
            self.store.set_run_status(run_id, "failed", message)
            self.store.append_log(run_id, message)
            return
        self._secrets = tuple(
            str(row.get(key) or "")
            for row in tasks for key in ("current_password", "old_recovery_password", "new_recovery_password")
            if str(row.get(key) or "")
        )
        task_models = [RebindTask(
            row_number=int(row["task_id"]),
            account_email=row["account_email"],
            current_password=row["current_password"],
            old_recovery_email=row["old_recovery_email"],
            old_recovery_password=row["old_recovery_password"],
            old_imap_host=row["old_imap_host"],
            old_imap_port=int(row["old_imap_port"] or DEFAULT_IMAP_PORT),
            new_recovery_email=row["new_recovery_email"],
            new_recovery_password=row["new_recovery_password"],
            new_imap_host=row["new_imap_host"],
            new_imap_port=int(row["new_imap_port"] or DEFAULT_IMAP_PORT),
            remove_old=remove_old,
            change_password=False,
        ) for row in tasks]

        def log(message: str) -> None:
            self.store.append_log(run_id, self._redact(message))

        def manual_code(prompt: str) -> str:
            with self._lock:
                self._manual_prompt = self._redact(prompt)
                self._manual_code = ""
                self._manual_event.clear()
            log("等待在 WebUI 中输入手动验证码。")
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                if self._stop.is_set():
                    from rebind.engine import Stopped
                    raise Stopped("任务已停止。")
                if self._manual_event.wait(0.25):
                    with self._lock:
                        code = self._manual_code
                        self._manual_code = ""
                        self._manual_prompt = ""
                        self._manual_event.clear()
                    if code:
                        return code
            with self._lock:
                self._manual_prompt = ""
            raise TimeoutError("手动验证码等待超时。")

        def on_start(task: RebindTask, _index: int, _total: int) -> None:
            self._current_task_id = int(task.row_number)
            self.store.task_started(int(task.row_number))

        def on_confirmed(task: RebindTask) -> None:
            self.store.mark_new_proof_confirmed(int(task.row_number))

        def on_result(result) -> None:
            task_id = int(result.row_number)
            self.store.complete_task(
                task_id,
                status=str(result.status or "failed"),
                message=self._redact(str(result.message or "")),
                started_at=str(result.started_at or ""),
                finished_at=str(result.finished_at or ""),
            )
            if result.screenshot:
                self.store.append_log(run_id, f"任务 {task_id} 截图已保存到本地：{result.screenshot}")
            with self._lock:
                if self._current_task_id == task_id:
                    self._current_task_id = None

        self.store.set_run_status(run_id, "running")
        self.store.append_log(run_id, f"任务已启动，共 {len(task_models)} 个账号；使用可见浏览器。")
        try:
            if self.engine_factory:
                engine = self.engine_factory(
                    log=log, request_manual_code=manual_code, stop_requested=self._stop.is_set,
                    on_new_proof_confirmed=on_confirmed, on_task_start=on_start,
                )
            else:
                from rebind.engine import RebindEngine
                engine = RebindEngine(
                    RunOptions(
                        headless=False,
                        slow_mo_ms=150,
                        use_proxy=False,
                        disable_system_proxy=False,
                        open_webmail_tabs=False,
                        screenshot_dir=Path(DB_PATH).resolve().parent / "run" / "outlook-binding-screenshots",
                    ),
                    log=log,
                    request_manual_code=manual_code,
                    stop_requested=self._stop.is_set,
                    on_new_proof_confirmed=on_confirmed,
                    on_task_start=on_start,
                )
            engine.run_all(task_models, on_result=on_result)
            self.store.cancel_unstarted_tasks(run_id)
            final_state = "stopped" if self._stop.is_set() else "completed"
            self.store.set_run_status(run_id, final_state, "用户停止" if self._stop.is_set() else "队列已完成")
            self.store.append_log(run_id, "绑定队列已停止。" if self._stop.is_set() else "绑定队列已完成。")
        except Exception as exc:
            self.store.cancel_unstarted_tasks(run_id)
            message = self._redact(f"{type(exc).__name__}: {exc}")
            if self._current_task_id is not None:
                self.store.interrupt_task(self._current_task_id, "执行异常，中断状态需人工核对：" + message)
            self.store.set_run_status(run_id, "failed", message)
            self.store.append_log(run_id, f"启动/执行失败：{message}")
        finally:
            with self._lock:
                self._manual_prompt = ""
                self._manual_code = ""
                self._current_task_id = None
                self._secrets = ()

    def state(self) -> dict:
        data = self.store.snapshot()
        with self._lock:
            data["manual_code"] = {
                "waiting": bool(self._manual_prompt),
                "prompt": self._manual_prompt,
                "task_id": self._current_task_id,
            }
            data["worker_alive"] = bool(self._thread and self._thread.is_alive())
        return data


_MANAGER: OutlookBindingManager | None = None
_MANAGER_LOCK = threading.Lock()


def get_manager() -> OutlookBindingManager:
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                _MANAGER = OutlookBindingManager()
    return _MANAGER
