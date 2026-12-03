import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import db, outlook_binding_service
from core.outlook_binding_service import OutlookBindingManager, OutlookBindingStore
from webui.app import create_app


class WebUiOutlookBindingTests(unittest.TestCase):
    def _db_patches(self, root: Path) -> dict:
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

    def test_separate_import_routes_and_secret_redaction(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manager = OutlookBindingManager(OutlookBindingStore(root / "outlook_binding.sqlite3"))
            with patch.multiple(db, **self._db_patches(root)), patch.object(outlook_binding_service, "get_manager", return_value=manager):
                client = create_app(auth_code="binding-test").test_client()
                headers = {"X-Auth-Code": "binding-test"}
                target = client.post(
                    "/api/outlook-binding/import-targets",
                    json={"text": "owner@outlook.test----target-secret"}, headers=headers,
                )
                mailbox = client.post(
                    "/api/outlook-binding/import-mailboxes",
                    json={"text": "proof@astrogate.test----mail-secret", "imap_host": "mail.astrogate.test", "imap_port": 993},
                    headers=headers,
                )
                self.assertEqual(target.status_code, 200)
                self.assertEqual(mailbox.status_code, 200)
                state = client.get("/api/outlook-binding/state", headers=headers).get_json()
                self.assertEqual(state["targets"][0]["email"], "owner@outlook.test")
                self.assertEqual(state["mailboxes"][0]["email"], "proof@astrogate.test")
                self.assertNotIn("target-secret", repr(state))
                self.assertNotIn("mail-secret", repr(state))

                # The registration pool remains unaware of the binding-only mailbox.
                registration_pool = db.list_email_pool_page(source="all", limit=50, offset=0)
                self.assertFalse(any(row["email"] == "proof@astrogate.test" for row in registration_pool["items"]))

                # Mutating security methods needs an explicit second confirmation.
                response = client.post("/api/outlook-binding/start", json={"remove_old": True}, headers=headers)
                self.assertEqual(response.status_code, 400)

    def test_routes_remain_auth_protected(self):
        with tempfile.TemporaryDirectory() as td:
            manager = OutlookBindingManager(OutlookBindingStore(Path(td) / "binding.sqlite3"))
            with patch.object(outlook_binding_service, "get_manager", return_value=manager):
                client = create_app(auth_code="binding-test").test_client()
                self.assertEqual(client.get("/api/outlook-binding/state").status_code, 401)
                self.assertEqual(client.post("/api/outlook-binding/import-targets", json={"text": "a@b.test----x"}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
