# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch

from webui.app import create_app


class WebUiLoginCredentialsCopyTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app(auth_code="test-auth").test_client()
        self.client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"

    @patch("webui.app.db.get_account")
    def test_secret_endpoint_returns_email_registration_password_and_totp(self, get_account):
        get_account.return_value = {
            "id": 41,
            "email": "user@example.test",
            "password": "outlook-mailbox-password-not-for-export",
            "extra_json": '{"registration_password": "account-password"}',
            "totp_secret": "TOTPSECRET",
        }

        response = self.client.get("/api/accounts/41/secret?field=login_credentials")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["value"],
            "user@example.test----account-password----TOTPSECRET",
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    @patch("webui.app.db.get_account")
    def test_secret_endpoint_rejects_incomplete_credentials(self, get_account):
        get_account.return_value = {
            "id": 42,
            "email": "legacy@example.test",
            "totp_secret": "",
        }

        response = self.client.get("/api/accounts/42/secret?field=login_credentials")

        self.assertEqual(response.status_code, 400)
        self.assertIn("2FA", response.get_json()["error"])
        self.assertNotIn("value", response.get_json())

    @patch("webui.app.db.get_account")
    def test_top_level_account_password_is_supported(self, get_account):
        get_account.return_value = {
            "id": 43, "email": "user@example.test", "registration_password": "account-password",
            "extra_json": "[]", "totp_secret": "TOTPSECRET",
        }
        response = self.client.get("/api/accounts/43/secret?field=login_credentials")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["value"].split("----"),
                         ["user@example.test", "account-password", "TOTPSECRET"])

    @patch("webui.app.db.get_account")
    def test_bulk_copies_complete_accounts_in_selected_order_and_skips_missing(self, get_account):
        records = {
            41: {"id": 41, "email": "first@example.test", "registration_password": "pw1", "totp_secret": "SECRET1"},
            42: {"id": 42, "email": "no-2fa@example.test", "registration_password": "pw2"},
            43: {"id": 43, "email": "no-password@example.test", "password": "mailbox-password", "totp_secret": "SECRET3"},
            44: {"id": 44, "email": "last@example.test", "extra_json": {"registration_password": "pw4"}, "totp_secret": "SECRET4"},
        }
        get_account.side_effect = records.get
        response = self.client.post("/api/accounts/secret-bulk", json={
            "account_ids": [44, 42, 41, 43, 44, 999], "field": "login_credentials",
        })
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["count"], 2)
        self.assertEqual([v["value"] for v in data["values"]], [
            "last@example.test----pw4----SECRET4", "first@example.test----pw1----SECRET1",
        ])
        self.assertEqual([v["id"] for v in data["skipped"]], [42, 43, 999])
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_sensitive_copy_endpoints_require_authentication(self):
        self.client.environ_base.pop("HTTP_X_AUTH_CODE")
        self.assertEqual(self.client.get("/api/accounts/41/secret?field=login_credentials").status_code, 401)
        self.assertEqual(self.client.post("/api/accounts/secret-bulk", json={
            "account_ids": [41], "field": "login_credentials",
        }).status_code, 401)


if __name__ == "__main__":
    unittest.main()
