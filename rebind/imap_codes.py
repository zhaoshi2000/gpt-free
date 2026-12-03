from __future__ import annotations

import datetime as dt
import email
from email import policy
from email.header import decode_header, make_header
from html.parser import HTMLParser
import imaplib
import re
import ssl
import time


CODE_PATTERNS = (
    re.compile(r"(?:一次性代码|安全代码|验证码|verification code|security code|one[- ]time code)(?:为|是|\s+is)?[^A-Z0-9]{0,40}([0-9]{6})", re.I),
    re.compile(r"\b([0-9]{6})\b"),
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _decode_header(value: str) -> str:
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _body_text(message: email.message.EmailMessage) -> str:
    chunks: list[str] = []
    parts = message.walk() if message.is_multipart() else (message,)
    for part in parts:
        if part.get_content_maintype() == "multipart" or part.get_content_disposition() == "attachment":
            continue
        ctype = part.get_content_type()
        if ctype not in {"text/plain", "text/html"}:
            continue
        try:
            text = part.get_content()
        except Exception:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if ctype == "text/html":
            parser = _TextExtractor()
            parser.feed(str(text))
            text = " ".join(parser.parts)
        chunks.append(str(text))
    return "\n".join(chunks)


def extract_code(subject: str, body: str) -> str:
    haystack = f"{subject}\n{body}"
    for pattern in CODE_PATTERNS:
        match = pattern.search(haystack)
        if match:
            return match.group(1)
    return ""


def find_latest_code(host: str, port: int, username: str, password: str, not_before: dt.datetime | None = None) -> str:
    context = ssl.create_default_context()
    client = imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=20)
    try:
        client.login(username, password)
        status, _ = client.select("INBOX", readonly=True)
        if status != "OK":
            return ""
        status, data = client.uid("search", None, "ALL")
        if status != "OK" or not data or not data[0]:
            return ""
        for uid in reversed(data[0].split()[-25:]):
            status, chunks = client.uid("fetch", uid, "(BODY.PEEK[])")
            if status != "OK":
                continue
            raw = next((chunk[1] for chunk in chunks if isinstance(chunk, tuple) and isinstance(chunk[1], bytes)), b"")
            if not raw:
                continue
            msg = email.message_from_bytes(raw, policy=policy.default)
            date_value = msg.get("Date")
            if date_value and not_before:
                try:
                    parsed = email.utils.parsedate_to_datetime(date_value)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=dt.timezone.utc)
                    threshold = not_before if not_before.tzinfo else not_before.replace(tzinfo=dt.timezone.utc)
                    if parsed < threshold - dt.timedelta(minutes=2):
                        continue
                except (TypeError, ValueError, OverflowError):
                    pass
            subject = _decode_header(str(msg.get("Subject", "")))
            sender = str(msg.get("From", ""))
            if "microsoft" not in (subject + " " + sender).lower():
                continue
            code = extract_code(subject, _body_text(msg))
            if code:
                return code
        return ""
    finally:
        try:
            client.logout()
        except Exception:
            pass


def wait_for_code(host: str, port: int, username: str, password: str, *, timeout: int = 180, poll: int = 6, not_before: dt.datetime | None = None, stop_requested=None) -> str:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if stop_requested and stop_requested():
            raise RuntimeError("任务已停止。")
        try:
            code = find_latest_code(host, port, username, password, not_before)
            if code:
                return code
        except (imaplib.IMAP4.error, OSError) as exc:
            last_error = exc
        time.sleep(max(1, poll))
    detail = f"：{last_error}" if last_error else ""
    raise TimeoutError(f"等待邮箱验证码超时{detail}")
