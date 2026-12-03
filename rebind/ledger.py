"""Password-free, append/update ledger for AS mailbox reservations."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile


FIELDS = ("as_email", "account_email", "status", "updated_at", "note")
TERMINAL = {"completed", "reported_complete"}
STATUS_RANK = {"confirmed": 1, "reported_complete": 2, "completed": 3}


def load_ledger(path: str | Path) -> dict[str, dict[str, str]]:
    path = Path(path)
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = csv.DictReader(fh)
        result = {}
        for row in rows:
            address = (row.get("as_email") or "").strip().lower()
            if address:
                result[address] = {field: (row.get(field) or "").strip() for field in FIELDS}
        return result


def mark_mailbox(path: str | Path, as_email: str, account_email: str, status: str, note: str = "") -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    address = as_email.strip().lower()
    account = account_email.strip().lower()
    if not address or not account:
        raise ValueError("AS 邮箱与 Microsoft 账号不能为空。")
    ledger = load_ledger(path)
    prior = ledger.get(address)
    if prior and prior["account_email"].lower() != account:
        raise ValueError(f"AS 邮箱 {address} 已分配给其他账号，不能重复使用。")
    ledger[address] = {
        "as_email": address,
        "account_email": account,
        "status": status,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": note,
    }
    fd, temporary = tempfile.mkstemp(prefix="used-as-", suffix=".csv", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(ledger[key] for key in sorted(ledger))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def merge_ledger(destination: str | Path, legacy: str | Path) -> None:
    """Import older app-folder state without downgrading completed rows."""
    existing = load_ledger(destination)
    for address, row in load_ledger(legacy).items():
        prior = existing.get(address)
        if prior and prior["account_email"].lower() != row["account_email"].lower():
            raise ValueError(f"已用邮箱 {address} 在两份记录中对应不同账号，请核对后再运行。")
        if prior and STATUS_RANK.get(prior["status"], 0) >= STATUS_RANK.get(row["status"], 0):
            continue
        mark_mailbox(destination, address, row["account_email"], row["status"], row["note"])
        existing = load_ledger(destination)


def account_is_complete(ledger: dict[str, dict[str, str]], account_email: str) -> bool:
    account = account_email.strip().lower()
    return any(entry["account_email"].lower() == account and entry["status"] in TERMINAL
               for entry in ledger.values())
