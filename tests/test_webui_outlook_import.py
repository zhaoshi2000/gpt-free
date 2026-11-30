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


if __name__ == "__main__":
    unittest.main()
