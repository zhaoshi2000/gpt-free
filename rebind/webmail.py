from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .imap_codes import extract_code


CODE_SUBJECT = re.compile(r"Microsoft.*(?:代码|code)|(?:一次性代码|安全代码|security code|one[- ]time code).*Microsoft", re.I | re.S)


def _provider(url: str) -> str:
    return "pyyemail" if "pyyemail.cc" in url.lower() else "roundcube"


def _roundcube_uid(href: str) -> str:
    try:
        return parse_qs(urlparse(href).query).get("_uid", [""])[0]
    except Exception:
        return ""


@dataclass
class WebmailSession:
    page: object
    provider: str
    address: str
    label: str
    baseline_ids: set[str] = field(default_factory=set)
    log: Callable[[str], None] = field(default=lambda _message: None, repr=False)

    def _message_ids(self) -> set[str]:
        if self.provider == "pyyemail":
            rows = self.page.locator(".u-mail-row[data-id]")
            return {rows.nth(i).get_attribute("data-id") or "" for i in range(rows.count())} - {""}
        links = self.page.locator("#messagelist a[href*='_uid=']")
        return {_roundcube_uid(links.nth(i).get_attribute("href") or "") for i in range(links.count())} - {""}

    def snapshot(self) -> None:
        self.baseline_ids = self._message_ids()

    def _refresh(self) -> None:
        self.page.reload(wait_until="domcontentloaded", timeout=60_000)
        self.page.wait_for_timeout(700)

    def _new_code_candidates(self):
        if self.provider == "pyyemail":
            rows = self.page.locator(".u-mail-row[data-id]")
            for index in range(rows.count()):
                row = rows.nth(index)
                message_id = row.get_attribute("data-id") or ""
                text = row.inner_text()
                if message_id not in self.baseline_ids and CODE_SUBJECT.search(text):
                    yield message_id, row
            return
        links = self.page.locator("#messagelist a[href*='_uid=']")
        for index in range(links.count()):
            link = links.nth(index)
            href = link.get_attribute("href") or ""
            message_id = _roundcube_uid(href)
            row_text = link.locator("xpath=ancestor::tr[1]").inner_text()
            if message_id not in self.baseline_ids and CODE_SUBJECT.search(row_text):
                yield message_id, link

    def _read_open_message(self) -> str:
        texts: list[str] = []
        for frame in self.page.frames:
            try:
                texts.append(frame.locator("body").inner_text(timeout=8_000))
            except Exception:
                pass
        joined = "\n".join(texts)
        return extract_code("Microsoft", joined)

    def wait_for_code(self, *, timeout: int, poll: int, stop_requested=None) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop_requested and stop_requested():
                raise RuntimeError("任务已停止。")
            try:
                self._refresh()
                for message_id, locator in self._new_code_candidates():
                    locator.click(timeout=10_000)
                    self.page.wait_for_timeout(800)
                    code = self._read_open_message()
                    if code:
                        self.baseline_ids.add(message_id)
                        self.log(f"已从{self.label}网页读取验证码。")
                        return code
                    self.baseline_ids.add(message_id)
            except Exception as exc:
                self.log(f"{self.label}网页刷新暂时失败：{type(exc).__name__}")
            time.sleep(max(1, poll))
        raise TimeoutError(f"等待{self.label}网页验证码超时。")


def open_webmail(context, *, url: str, address: str, password: str, label: str, log: Callable[[str], None]) -> WebmailSession:
    page = context.new_page()
    provider = _provider(url)
    log(f"打开{label}标签页：{address}")
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(500)
    if provider == "pyyemail":
        username = page.locator("input[name='address']")
        password_input = page.locator("input[name='password']:visible").first
    else:
        username = page.locator("input[name='_user']")
        password_input = page.locator("input[name='_pass']")
    if not username.count() or not password_input.count():
        raise RuntimeError(f"{label}登录框未找到。")
    username.fill(address)
    password_input.fill(password)
    login = page.get_by_role("button", name=re.compile(r"登录|log\s*in|sign\s*in", re.I))
    if not login.count():
        login = page.locator("button[type='submit'],input[type='submit']")
    login.first.click(timeout=10_000)
    deadline = time.monotonic() + 20
    ready = False
    while time.monotonic() < deadline:
        page.wait_for_timeout(400)
        try:
            if provider == "pyyemail" and page.locator(".u-list-body").count():
                ready = True
                break
            if provider == "roundcube" and page.locator("#messagelist").count():
                ready = True
                break
        except Exception:
            continue
    if not ready:
        raise RuntimeError(f"{label}登录后未进入收件箱。")
    session = WebmailSession(page=page, provider=provider, address=address, label=label, log=log)
    # The shell can appear before the mailbox rows (HTMX/Roundcube async load).
    # Capture a non-empty stable baseline when messages already exist so an old
    # code is never mistaken for the code requested by this run.
    baseline_deadline = time.monotonic() + 8
    last_ids: set[str] = set()
    stable = 0
    while time.monotonic() < baseline_deadline:
        page.wait_for_timeout(500)
        try:
            ids = session._message_ids()
        except Exception:
            continue
        if ids and ids == last_ids:
            stable += 1
        else:
            stable = 0
        last_ids = ids
        if ids and stable >= 1:
            break
    session.baseline_ids = last_ids
    log(f"{label}登录完成，已记录现有邮件基线。")
    return session
