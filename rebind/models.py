from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Mailbox:
    email: str
    password: str
    imap_host: str = "mail.astrogate.sbs"
    imap_port: int = 993


@dataclass
class RebindTask:
    row_number: int
    account_email: str
    current_password: str
    old_recovery_email: str = ""
    old_recovery_password: str = ""
    old_imap_host: str = ""
    old_imap_port: int = 993
    new_recovery_email: str = ""
    new_recovery_password: str = ""
    new_imap_host: str = "mail.astrogate.sbs"
    new_imap_port: int = 993
    new_account_password: str = ""
    remove_old: bool = True
    change_password: bool = False
    proxy: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass
class RunOptions:
    headless: bool = False
    slow_mo_ms: int = 150
    action_timeout_ms: int = 30_000
    otp_timeout_seconds: int = 180
    otp_poll_seconds: int = 6
    keep_browser_on_failure: bool = False
    open_webmail_tabs: bool = True
    old_webmail_url: str = "https://pyyemail.cc/"
    new_webmail_url: str = "https://mail.astrogate.sbs/"
    old_webmail_proxy_url: str = ""
    use_proxy: bool = True
    proxy_api_url: str = ""
    proxy_attempts: int = 3
    proxy_poll_seconds: int = 30
    previous_proxy_ip: str = ""
    screenshot_dir: Path = Path("run/screenshots")
    # Preserve the previous default, while letting integrations keep the
    # user's normal browser/system proxy instead of forcing a direct route.
    disable_system_proxy: bool = True


@dataclass
class TaskResult:
    row_number: int
    account_email: str
    new_recovery_email: str
    status: str
    message: str
    started_at: str
    finished_at: str
    screenshot: str = ""
