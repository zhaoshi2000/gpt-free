# -*- coding: utf-8 -*-
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import db
from webui.app import create_app


class WebUiOutlookImportTests(unittest.TestCase):
    @staticmethod
    def _storage_patches(root: Path) -> dict:
        return {
            "_ACCOUNTS_JSON": root / "accounts.json",
            "_OUTLOOK_JSON": root / "outlook.json",
            "_GENERIC_API_EMAIL_JSON": root / "generic.json",
            "_DOMAIN_EMAIL_JSON": root / "domain.json",
            "_JOBS_JSON": root / "jobs.json",
            "_LEGACY_ACCOUNTS_JSON": root / "legacy-accounts.json",
            "_LEGACY_OUTLOOK_JSON": root / "legacy-outlook.json",
            "_LEGACY_JOBS_JSON": root / "legacy-jobs.json",
            "_LEGACY_SQLITE": root / "legacy.db",
            "_CODEX_DIR": root / "codex",
            "_CODEX_AGENT_DIR": root / "codex-agent",
            "_LEGACY_CODEX_EXPORT_STATE": root / "state.json",
            "_SQLITE_READY": False,
            "_SQLITE_READY_PATH": None,
        }

    def test_webui_imports_outlook_material(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(
            db, **self._storage_patches(Path(td))
        ):
            client = create_app(auth_code="test-auth").test_client()
            response = client.post(
                "/api/outlook/import",
                json={
                    "source": "outlook",
                    "text": "user@outlook.test----mail-password----client-id----refresh-token",
                },
                headers={"X-Auth-Code": "test-auth"},
            )

            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.get_json(),
                {
                    "ok": True,
                    "inserted": 1,
                    "skipped": 0,
                    "parsed": 1,
                    "as_registered": False,
                },
            )
            row = db.get_outlook_by_email("user@outlook.test")
            self.assertEqual(row["password"], "mail-password")
            self.assertEqual(row["client_id"], "client-id")
            self.assertEqual(row["refresh_token"], "refresh-token")
            self.assertEqual(row["status"], "available")

    def test_webui_imports_supplier_six_field_file_format_as_recovery_email(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(
            db, **self._storage_patches(Path(td))
        ):
            client = create_app(auth_code="test-auth").test_client()
            response = client.post(
                "/api/outlook/import",
                json={
                    "source": "outlook",
                    "text": (
                        "卡号\n"
                        "owner@outlook.test----mail-password----client-guid----refresh-placeholder----"
                        "helper@pyyemail.test----helper-password\t\n"
                    ),
                },
                headers={"X-Auth-Code": "test-auth"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["parsed"], 1)
            row = db.get_outlook_by_email("owner@outlook.test")
            self.assertEqual(row["recovery_email"], "helper@pyyemail.test")
            self.assertEqual(row["recovery_password"], "helper-password")
            self.assertNotIn("access_token", row)
            self.assertNotIn("totp_secret", row)

    def test_webui_imports_conventional_six_column_csv(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(
            db, **self._storage_patches(Path(td))
        ):
            client = create_app(auth_code="test-auth").test_client()
            response = client.post(
                "/api/outlook/import",
                json={
                    "source": "outlook",
                    "text": (
                        "email,password,clientId,refreshToken,recoveryEmail,recoveryPassword\n"
                        "owner@outlook.test,mail-password,client-guid,refresh-placeholder,"
                        "helper@pyyemail.test,helper-password\n"
                    ),
                },
                headers={"X-Auth-Code": "test-auth"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["parsed"], 1)
            row = db.get_outlook_by_email("owner@outlook.test")
            self.assertEqual(row["recovery_email"], "helper@pyyemail.test")
            self.assertEqual(row["recovery_password"], "helper-password")

    def test_webui_import_strips_clipboard_quote_from_email(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(
            db, **self._storage_patches(Path(td))
        ):
            client = create_app(auth_code="test-auth").test_client()
            response = client.post(
                "/api/outlook/import",
                json={
                    "source": "outlook",
                    "text": '\"quoted@outlook.test----mail-password----client-id----refresh-token',
                },
                headers={"X-Auth-Code": "test-auth"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertIsNotNone(db.get_outlook_by_email("quoted@outlook.test"))
            self.assertIsNone(db.get_outlook_by_email('\"quoted@outlook.test'))

    @patch("webui.app.db.list_email_pool_page")
    @patch("core.email_provider.wait_for_otp", return_value="654321")
    def test_webui_quick_otp_reads_latest_code(self, wait_for_otp, list_page):
        list_page.return_value = {
            "items": [{"email": "user@outlook.test", "source": "outlook"}],
            "total": 1,
        }
        with tempfile.TemporaryDirectory() as td, patch.multiple(
            db, **self._storage_patches(Path(td))
        ):
            client = create_app(auth_code="test-auth").test_client()
            response = client.get(
                "/api/outlook/otp?email=user%40outlook.test&source=all",
                headers={"X-Auth-Code": "test-auth"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["code"], "654321")
            kwargs = wait_for_otp.call_args.kwargs
            self.assertEqual(kwargs["email_source"], "outlook")
            self.assertTrue(kwargs["force_service"])
            self.assertEqual(wait_for_otp.call_args.args[0], "user@outlook.test")

    def test_webui_imports_password_recovery_outlook_and_keeps_oauth_mode(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(
            db, **self._storage_patches(Path(td))
        ):
            client = create_app(auth_code="test-auth").test_client()
            password_response = client.post(
                "/api/outlook/import",
                json={
                    "source": "outlook_password",
                    "text": "mail@outlook.test----mail-pass----helper@astrogate.sbs----helper-pass",
                },
                headers={"X-Auth-Code": "test-auth"},
            )
            oauth_response = client.post(
                "/api/outlook/import",
                json={
                    "source": "outlook",
                    "text": "oauth@outlook.test----mail-pass----client-id----refresh-token",
                },
                headers={"X-Auth-Code": "test-auth"},
            )

            self.assertEqual(password_response.status_code, 200)
            self.assertEqual(oauth_response.status_code, 200)
            password_row = db.get_outlook_by_email("mail@outlook.test")
            self.assertEqual(password_row["fetch_mode"], "password_recovery")
            self.assertEqual(password_row["recovery_email"], "helper@astrogate.sbs")
            self.assertEqual(password_row["recovery_webmail_url"], "https://mail.astrogate.sbs/")
            self.assertEqual(password_row["recovery_imap_host"], "mail.astrogate.sbs")
            oauth_row = db.get_outlook_by_email("oauth@outlook.test")
            self.assertEqual(oauth_row["fetch_mode"], "oauth")
            self.assertEqual(oauth_row["client_id"], "client-id")


if __name__ == "__main__":
    unittest.main()
