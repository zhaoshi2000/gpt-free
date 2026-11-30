# -*- coding: utf-8 -*-
"""Outlook 密码登录取码：辅助邮箱网页 -> IMAP -> Outlook 网页收件箱。

该路径供没有 clientId/refreshToken、但有 Outlook 密码和辅助邮箱凭据的
导入记录使用。原 OAuth/Graph/IMAP(New) 路径仍由 ``outlook_client`` 处理。
"""
from __future__ import annotations

import datetime as dt
import email as email_lib
from email import policy
from email.header import decode_header, make_header
from html.parser import HTMLParser
import imaplib
import logging
import re
import ssl
import time
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

_CODE_RE = re.compile(
    r"(?:verification code|security code|one[- ]time code|一次性代码|安全代码|验证码)"
    r"(?:为|是|\s+is)?[^A-Z0-9]{0,50}([0-9]{6})",
    re.I,
)
_ANY_CODE_RE = re.compile(r"\b([0-9]{6})\b")
_OPENAI_RE = re.compile(r"openai|chatgpt|verification code|验证码", re.I)
_MICROSOFT_RE = re.compile(r"microsoft|security code|安全代码|一次性代码", re.I)


class OutlookPasswordClientError(RuntimeError):
    pass


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _extract_code(text: str) -> str:
    for pattern in (_CODE_RE, _ANY_CODE_RE):
        match = pattern.search(str(text or ""))
        if match:
            return match.group(1)
    return ""


def _message_body(message) -> str:
    chunks: list[str] = []
    parts = message.walk() if message.is_multipart() else (message,)
    for part in parts:
        if part.get_content_maintype() == "multipart" or part.get_content_disposition() == "attachment":
            continue
        if part.get_content_type() not in {"text/plain", "text/html"}:
            continue
        try:
            value = str(part.get_content())
        except Exception:
            payload = part.get_payload(decode=True) or b""
            value = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if part.get_content_type() == "text/html":
            parser = _TextExtractor()
            parser.feed(value)
            value = " ".join(parser.parts)
        chunks.append(value)
    return "\n".join(chunks)


def _decode_header(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value or "")


def _imap_latest_code(
    host: str,
    port: int,
    username: str,
    password: str,
    *,
    not_before: dt.datetime | None,
    sender_kind: str,
) -> str:
    context = ssl.create_default_context()
    client = imaplib.IMAP4_SSL(host, int(port), ssl_context=context, timeout=20)
    try:
        client.login(username, password)
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            return ""
        status, data = client.uid("search", None, "ALL")
        if status != "OK" or not data or not data[0]:
            return ""
        wanted = _MICROSOFT_RE if sender_kind == "microsoft" else _OPENAI_RE
        for uid in reversed(data[0].split()[-30:]):
            status, chunks = client.uid("fetch", uid, "(BODY.PEEK[])")
            if status != "OK":
                continue
            raw = next(
                (chunk[1] for chunk in chunks if isinstance(chunk, tuple) and isinstance(chunk[1], bytes)),
                b"",
            )
            if not raw:
                continue
            message = email_lib.message_from_bytes(raw, policy=policy.default)
            if not_before and message.get("Date"):
                try:
                    received = email_lib.utils.parsedate_to_datetime(message.get("Date"))
                    if received.tzinfo is None:
                        received = received.replace(tzinfo=dt.timezone.utc)
                    threshold = not_before if not_before.tzinfo else not_before.replace(tzinfo=dt.timezone.utc)
                    if received < threshold - dt.timedelta(minutes=2):
                        continue
                except (TypeError, ValueError, OverflowError):
                    pass
            subject = _decode_header(message.get("Subject", ""))
            sender = _decode_header(message.get("From", ""))
            if not wanted.search(f"{subject} {sender}"):
                continue
            code = _extract_code(f"{subject}\n{_message_body(message)}")
            if code:
                return code
        return ""
    finally:
        try:
            client.logout()
        except Exception:
            pass


def _roundcube_uid(href: str) -> str:
    try:
        return parse_qs(urlparse(href).query).get("_uid", [""])[0]
    except Exception:
        return ""


class _RecoveryWebmail:
    def __init__(self, page, provider: str):
        self.page = page
        self.provider = provider
        self.baseline: set[str] = set()

    def _ids(self) -> set[str]:
        if self.provider == "pyyemail":
            rows = self.page.locator(".u-mail-row[data-id]")
            return {rows.nth(i).get_attribute("data-id") or "" for i in range(rows.count())} - {""}
        links = self.page.locator("#messagelist a[href*='_uid=']")
        return {_roundcube_uid(links.nth(i).get_attribute("href") or "") for i in range(links.count())} - {""}

    def snapshot(self) -> None:
        deadline = time.monotonic() + 8
        last: set[str] = set()
        stable = 0
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(400)
            ids = self._ids()
            stable = stable + 1 if ids and ids == last else 0
            last = ids
            if ids and stable >= 1:
                break
        self.baseline = last

    def wait_code(self, *, deadline: float, poll: int, stop_requested) -> str:
        while time.monotonic() < deadline:
            if stop_requested and stop_requested():
                raise OutlookPasswordClientError("任务已停止")
            self.page.reload(wait_until="domcontentloaded", timeout=60_000)
            self.page.wait_for_timeout(700)
            if self.provider == "pyyemail":
                locators = self.page.locator(".u-mail-row[data-id]")
                items = [
                    (locators.nth(i).get_attribute("data-id") or "", locators.nth(i))
                    for i in range(locators.count())
                ]
            else:
                locators = self.page.locator("#messagelist a[href*='_uid=']")
                items = [
                    (_roundcube_uid(locators.nth(i).get_attribute("href") or ""), locators.nth(i))
                    for i in range(locators.count())
                ]
            for message_id, item in items:
                if not message_id or message_id in self.baseline:
                    continue
                try:
                    row_text = item.inner_text() if self.provider == "pyyemail" else item.locator("xpath=ancestor::tr[1]").inner_text()
                    if not _MICROSOFT_RE.search(row_text):
                        continue
                    item.click(timeout=10_000)
                    self.page.wait_for_timeout(700)
                    body = "\n".join(
                        frame.locator("body").inner_text(timeout=5_000)
                        for frame in self.page.frames
                    )
                    code = _extract_code(body)
                    self.baseline.add(message_id)
                    if code:
                        return code
                except Exception:
                    self.baseline.add(message_id)
            time.sleep(max(1, poll))
        return ""


def _open_recovery_webmail(context, url: str, address: str, password: str) -> _RecoveryWebmail:
    page = context.new_page()
    provider = "pyyemail" if "pyyemail.cc" in url.lower() else "roundcube"
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    if provider == "pyyemail":
        user = page.locator("input[name='address']")
        secret = page.locator("input[name='password']:visible").first
    else:
        user = page.locator("input[name='_user']")
        secret = page.locator("input[name='_pass']")
    if not user.count() or not secret.count():
        raise OutlookPasswordClientError("辅助邮箱登录框未找到")
    user.fill(address)
    secret.fill(password)
    submit = page.locator("button[type='submit'],input[type='submit']")
    submit.first.click(timeout=10_000)
    page.wait_for_timeout(1000)
    session = _RecoveryWebmail(page, provider)
    session.snapshot()
    return session


def _visible(page, selectors: tuple[str, ...]):
    for selector in selectors:
        locator = page.locator(selector)
        for index in range(min(locator.count(), 5)):
            item = locator.nth(index)
            try:
                if item.is_visible(timeout=300):
                    return item
            except Exception:
                pass
    return None


def _click_named(page, names: tuple[str, ...]) -> bool:
    for name in names:
        button = page.get_by_role("button", name=re.compile(name, re.I))
        if button.count():
            try:
                button.first.click(timeout=5_000)
                return True
            except Exception:
                pass
    submit = _visible(page, ("input[type='submit']", "button[type='submit']"))
    if submit is not None:
        submit.click(timeout=5_000)
        return True
    return False


def _recovery_code(account, webmail, requested: dt.datetime, timeout: int, poll: int, stop_requested) -> str:
    deadline = time.monotonic() + timeout
    if webmail is not None:
        try:
            code = webmail.wait_code(deadline=deadline, poll=poll, stop_requested=stop_requested)
            if code:
                logger.info("[Outlook密码登录] 已从辅助邮箱网页读取 Microsoft 验证码")
                return code
        except Exception as exc:
            logger.warning("[Outlook密码登录] 辅助邮箱网页取码失败，回退 IMAP：%s", type(exc).__name__)
    host = str(account.recovery_imap_host or "").strip()
    if account.recovery_email and account.recovery_password and host:
        while time.monotonic() < deadline:
            if stop_requested and stop_requested():
                raise OutlookPasswordClientError("任务已停止")
            try:
                code = _imap_latest_code(
                    host, account.recovery_imap_port, account.recovery_email,
                    account.recovery_password, not_before=requested, sender_kind="microsoft",
                )
                if code:
                    logger.info("[Outlook密码登录] 已通过辅助邮箱 IMAP 读取 Microsoft 验证码")
                    return code
            except (imaplib.IMAP4.error, OSError) as exc:
                logger.warning("[Outlook密码登录] 辅助邮箱 IMAP 暂时失败：%s", type(exc).__name__)
            time.sleep(max(1, poll))
    raise OutlookPasswordClientError("辅助邮箱网页和 IMAP 均未取得 Microsoft 验证码")


def _login_outlook(page, account, webmail, timeout: int, poll: int, stop_requested) -> None:
    page.goto("https://outlook.live.com/mail/0/", wait_until="domcontentloaded", timeout=90_000)
    deadline = time.monotonic() + 90
    challenge_requested: dt.datetime | None = None
    while time.monotonic() < deadline:
        if stop_requested and stop_requested():
            raise OutlookPasswordClientError("任务已停止")
        if "outlook.live.com/mail" in page.url.lower():
            return
        username = _visible(page, ("input[name='loginfmt']", "input[type='email']"))
        if username is not None:
            username.fill(account.email)
            _click_named(page, (r"next", r"下一步"))
            page.wait_for_timeout(700)
            continue
        password = _visible(page, ("input[name='passwd']", "input[type='password']"))
        if password is not None:
            password.fill(account.password)
            _click_named(page, (r"sign in", r"登录", r"下一步"))
            page.wait_for_timeout(700)
            continue
        body = page.locator("body").inner_text(timeout=5_000)
        confirm = _visible(page, ("input[name*='ProofConfirmation' i]", "input[type='email']"))
        if confirm is not None and account.recovery_email and re.search(r"verify|验证|code|代码", body, re.I):
            confirm.fill(account.recovery_email)
            challenge_requested = dt.datetime.now(dt.timezone.utc)
            _click_named(page, (r"send.*code", r"发送.*代码", r"next", r"下一步"))
            page.wait_for_timeout(700)
            continue
        code_input = _visible(page, (
            "input[autocomplete='one-time-code']", "input[name*='otc' i]",
            "input[name*='code' i]", "input[type='tel']",
        ))
        if code_input is not None:
            requested = challenge_requested or dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
            code = _recovery_code(account, webmail, requested, timeout, poll, stop_requested)
            code_input.fill(code)
            _click_named(page, (r"verify", r"验证", r"next", r"下一步", r"sign in", r"登录"))
            page.wait_for_timeout(900)
            continue
        if re.search(r"stay signed in|保持登录", body, re.I):
            back = page.locator("#idBtn_Back")
            if back.count():
                back.click(timeout=5_000)
            else:
                _click_named(page, (r"no", r"否"))
            page.wait_for_timeout(700)
            continue
        _click_named(page, (r"continue", r"继续", r"accept", r"接受"))
        page.wait_for_timeout(600)
    raise OutlookPasswordClientError("Outlook 密码登录超时，未进入收件箱")


def _outlook_inbox_code(page, *, deadline: float, poll: int, stop_requested) -> str:
    while time.monotonic() < deadline:
        if stop_requested and stop_requested():
            raise OutlookPasswordClientError("任务已停止")
        page.goto("https://outlook.live.com/mail/0/", wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(1500)
        candidates = page.locator("div[role='option'],div[role='listbox'] div[role='option'],[data-convid]")
        for index in range(min(candidates.count(), 60)):
            item = candidates.nth(index)
            try:
                text = item.inner_text(timeout=2_000)
                if not _OPENAI_RE.search(text):
                    continue
                code = _extract_code(text)
                if code:
                    return code
                item.click(timeout=8_000)
                page.wait_for_timeout(700)
                body = page.locator("body").inner_text(timeout=8_000)
                code = _extract_code(body)
                if code:
                    return code
            except Exception:
                continue
        time.sleep(max(1, poll))
    raise OutlookPasswordClientError("Outlook 网页收件箱等待 OpenAI 验证码超时")


def fetch_latest_otp_via_password(
    account,
    *,
    after_ts: float | None = None,
    max_wait: int | None = None,
    poll_interval: int | None = None,
    subject_includes=None,
    subject_excludes=None,
    stop_requested=None,
) -> str:
    """通过密码登录 Outlook 网页，必要时用辅助邮箱完成 Microsoft 验证。"""
    del subject_includes, subject_excludes  # Outlook 网页列表已固定筛选 OpenAI/ChatGPT。
    from config import email as email_cfg
    from core.camoufox_driver import build_camoufox_driver

    timeout = int(max_wait or email_cfg.OTP_MAX_WAIT)
    poll = int(poll_interval or email_cfg.OTP_POLL_INTERVAL)
    driver = None
    webmail = None
    try:
        driver, _opened = build_camoufox_driver(proxy="")
        if account.recovery_email and account.recovery_password and account.recovery_webmail_url:
            try:
                webmail = _open_recovery_webmail(
                    driver.context, account.recovery_webmail_url,
                    account.recovery_email, account.recovery_password,
                )
                logger.info("[Outlook密码登录] 辅助邮箱网页已登录并记录邮件基线")
            except Exception as exc:
                logger.warning("[Outlook密码登录] 辅助邮箱网页准备失败，将使用 IMAP：%s", type(exc).__name__)
        _login_outlook(driver.page, account, webmail, timeout, poll, stop_requested)
        deadline = time.monotonic() + timeout
        return _outlook_inbox_code(
            driver.page, deadline=deadline, poll=poll, stop_requested=stop_requested
        )
    finally:
        if driver is not None:
            driver.quit()
