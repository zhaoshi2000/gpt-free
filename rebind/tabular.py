from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable

from .models import Mailbox, RebindTask


ALIASES: dict[str, tuple[str, ...]] = {
    "account_email": ("AccountEmail", "MicrosoftEmail", "OutlookEmail", "账号", "微软账号", "Outlook账号", "Email", "字段1"),
    "current_password": ("CurrentPassword", "AccountPassword", "MicrosoftPassword", "当前密码", "账号密码", "Password", "字段2"),
    "old_recovery_email": ("OldRecoveryEmail", "OldEmail", "旧验证邮箱", "原绑定邮箱", "旧邮箱", "字段5"),
    "old_recovery_password": ("OldRecoveryPassword", "OldEmailPassword", "旧邮箱密码", "原邮箱密码", "字段6"),
    "old_imap_host": ("OldImapHost", "旧邮箱IMAP", "原邮箱IMAP"),
    "old_imap_port": ("OldImapPort", "旧邮箱IMAP端口"),
    "new_recovery_email": ("NewRecoveryEmail", "NewEmail", "新验证邮箱", "新绑定邮箱", "新邮箱"),
    "new_recovery_password": ("NewRecoveryPassword", "NewEmailPassword", "新邮箱密码"),
    "new_imap_host": ("NewImapHost", "新邮箱IMAP"),
    "new_imap_port": ("NewImapPort", "新邮箱IMAP端口"),
    "new_account_password": ("NewAccountPassword", "NewPassword", "新账号密码", "修改后密码"),
    "remove_old": ("RemoveOld", "删除旧绑定", "移除旧邮箱"),
    "change_password": ("ChangePassword", "修改密码", "是否修改密码"),
    "proxy": ("Proxy", "代理"),
}

MAILBOX_ALIASES = {
    "email": ("Email", "email", "邮箱", "账号"),
    "password": ("TemporaryPassword", "Password", "password", "临时密码", "密码"),
    "imap_host": ("ImapHost", "IMAPHost", "imap_host", "IMAP", "IMAP主机"),
    "imap_port": ("ImapPort", "IMAPPort", "imap_port", "IMAP端口"),
}


def _norm(value: object) -> str:
    return str(value or "").strip()


def _bool(value: object, default: bool) -> bool:
    text = _norm(value).lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "y", "是", "启用", "开启"}


def _int(value: object, default: int) -> int:
    try:
        return int(_norm(value))
    except (TypeError, ValueError):
        return default


def _pick(row: dict[str, object], aliases: Iterable[str], default: str = "") -> str:
    lower = {str(k).strip().lower(): v for k, v in row.items()}
    for name in aliases:
        if name.lower() in lower and _norm(lower[name.lower()]):
            return _norm(lower[name.lower()])
    return default


def read_rows(path: str | Path) -> list[dict[str, object]]:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        last_error: Exception | None = None
        for encoding in ("utf-8-sig", "gb18030"):
            try:
                with path.open("r", encoding=encoding, newline="") as fh:
                    return [dict(row) for row in csv.DictReader(fh)]
            except UnicodeError as exc:
                last_error = exc
        raise ValueError(f"无法识别 CSV 编码：{last_error}")
    if suffix in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("读取 Excel 需要 openpyxl，请先运行“安装依赖.bat”。") from exc
        wb = load_workbook(path, read_only=True, data_only=True)
        ws = wb.active
        values = ws.iter_rows(values_only=True)
        try:
            headers = [_norm(v) for v in next(values)]
        except StopIteration:
            return []
        return [dict(zip(headers, row)) for row in values if any(_norm(v) for v in row)]
    raise ValueError("仅支持 .csv、.xlsx、.xlsm 文件。")


def load_mailboxes(path: str | Path, default_host: str = "mail.astrogate.sbs", default_port: int = 993) -> list[Mailbox]:
    result: list[Mailbox] = []
    for row in read_rows(path):
        email = _pick(row, MAILBOX_ALIASES["email"]).lower()
        password = _pick(row, MAILBOX_ALIASES["password"])
        if not email or not password:
            continue
        result.append(Mailbox(
            email=email,
            password=password,
            imap_host=_pick(row, MAILBOX_ALIASES["imap_host"], default_host),
            imap_port=_int(_pick(row, MAILBOX_ALIASES["imap_port"]), default_port),
        ))
    return result


def load_tasks(path: str | Path) -> list[RebindTask]:
    tasks: list[RebindTask] = []
    for index, row in enumerate(read_rows(path), start=2):
        account_email = _pick(row, ALIASES["account_email"]).lower()
        current_password = _pick(row, ALIASES["current_password"])
        if not account_email or not current_password:
            continue
        tasks.append(RebindTask(
            row_number=index,
            account_email=account_email,
            current_password=current_password,
            old_recovery_email=_pick(row, ALIASES["old_recovery_email"]).lower(),
            old_recovery_password=_pick(row, ALIASES["old_recovery_password"]),
            old_imap_host=_pick(row, ALIASES["old_imap_host"]),
            old_imap_port=_int(_pick(row, ALIASES["old_imap_port"]), 993),
            new_recovery_email=_pick(row, ALIASES["new_recovery_email"]).lower(),
            new_recovery_password=_pick(row, ALIASES["new_recovery_password"]),
            new_imap_host=_pick(row, ALIASES["new_imap_host"], "mail.astrogate.sbs"),
            new_imap_port=_int(_pick(row, ALIASES["new_imap_port"]), 993),
            new_account_password=_pick(row, ALIASES["new_account_password"]),
            remove_old=_bool(_pick(row, ALIASES["remove_old"]), True),
            change_password=_bool(_pick(row, ALIASES["change_password"]), False),
            proxy=_pick(row, ALIASES["proxy"]),
            raw=row,
        ))
    return tasks


def pair_mailboxes(tasks: list[RebindTask], mailboxes: list[Mailbox],
                   ledger: dict[str, dict[str, str]] | None = None) -> list[RebindTask]:
    ledger = ledger or {}
    by_email = {m.email.lower(): m for m in mailboxes}
    by_account = {entry["account_email"].lower(): email for email, entry in ledger.items()}
    for task in tasks:
        assigned = by_account.get(task.account_email.lower())
        if assigned:
            if task.new_recovery_email and task.new_recovery_email.lower() != assigned:
                raise ValueError(f"第 {task.row_number} 行新邮箱与已记录分配冲突。")
            task.new_recovery_email = assigned
            mailbox = by_email.get(assigned)
            if mailbox:
                task.new_recovery_password = mailbox.password
                task.new_imap_host = mailbox.imap_host
                task.new_imap_port = mailbox.imap_port
        elif task.new_recovery_email in ledger:
            raise ValueError(f"第 {task.row_number} 行 AS 邮箱已分配给其他账号。")
    used = {t.new_recovery_email.lower() for t in tasks if t.new_recovery_email} | set(ledger)
    available = (m for m in mailboxes if m.email.lower() not in used)
    for task in tasks:
        if task.new_recovery_email:
            continue
        try:
            mailbox = next(available)
        except StopIteration as exc:
            raise ValueError("新邮箱数量不足，无法为全部目标账号配对。") from exc
        task.new_recovery_email = mailbox.email
        task.new_recovery_password = mailbox.password
        task.new_imap_host = mailbox.imap_host
        task.new_imap_port = mailbox.imap_port
    return tasks
