# -*- coding: utf-8 -*-
import datetime as dt
import unittest
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from core.outlook_password_client import _extract_code, _imap_latest_code


class OutlookPasswordClientTests(unittest.TestCase):
    def test_extracts_microsoft_and_openai_six_digit_codes(self):
        self.assertEqual(_extract_code("Your Microsoft security code is 123456"), "123456")
        self.assertEqual(_extract_code("Your ChatGPT verification code is 654321"), "654321")

    @patch("core.outlook_password_client.imaplib.IMAP4_SSL")
    def test_imap_filters_old_mail_and_reads_latest_microsoft_code(self, constructor):
        old = EmailMessage()
        old["Date"] = "Sun, 30 Nov 2026 10:00:00 +0000"
        old["From"] = "Microsoft <account-security-noreply@accountprotection.microsoft.com>"
        old["Subject"] = "Microsoft security code"
        old.set_content("Security code: 111111")
        new = EmailMessage()
        new["Date"] = "Sun, 30 Nov 2026 10:05:00 +0000"
        new["From"] = "Microsoft <account-security-noreply@accountprotection.microsoft.com>"
        new["Subject"] = "Microsoft security code"
        new.set_content("Security code: 222222")

        client = MagicMock()
        client.select.return_value = ("OK", [])
        client.uid.side_effect = [
            ("OK", [b"1 2"]),
            ("OK", [(b"2", new.as_bytes())]),
        ]
        constructor.return_value = client

        code = _imap_latest_code(
            "mail.astrogate.sbs", 993, "helper@astrogate.sbs", "password",
            not_before=dt.datetime(2026, 11, 30, 10, 4, tzinfo=dt.timezone.utc),
            sender_kind="microsoft",
        )
        self.assertEqual(code, "222222")
        client.select.assert_called_once_with("INBOX", readonly=True)


if __name__ == "__main__":
    unittest.main()
