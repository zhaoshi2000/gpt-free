# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch

from config import email as email_config
from core import email_provider
from webui.app import create_app


class RegistrationEmailSourceSelectionTests(unittest.TestCase):
    def test_thread_override_wins_over_global_setting(self):
        with patch.object(email_config, "EMAIL_SOURCE", "imap"):
            self.assertEqual(email_provider.parse_email_sources(), ["imap"])
            with email_provider.email_source_override("outlook"):
                self.assertEqual(email_provider.parse_email_sources(), ["outlook"])
            self.assertEqual(email_provider.parse_email_sources(), ["imap"])

    def test_jobs_api_honors_requested_outlook_source(self):
        client = create_app(auth_code="test-auth").test_client()
        client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"
        outlook_summary = {"total": 42, "available": 42, "used": 0, "failed": 0}
        with patch.object(email_config, "USE_EMAIL_SERVICE", True), \
             patch.object(email_config, "EMAIL_SOURCE", "imap"), \
             patch("webui.app.db.outlook_pool_summary", return_value=outlook_summary) as outlook_pool, \
             patch("webui.app.db.imap_email_pool_summary") as imap_pool, \
             patch("webui.app.svc.submit_registration", return_value=[{"id": 1}]) as submit:
            response = client.post(
                "/api/jobs",
                json={"count": 1, "workers": 3, "email_source": "outlook"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["warning"], "")
        outlook_pool.assert_called_once_with()
        imap_pool.assert_not_called()
        submit.assert_called_once_with(count=1, workers=3, email_source="outlook")

    def test_modern_ui_submits_source_selector(self):
        client = create_app(auth_code="test-auth").test_client()
        client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"
        response = client.get("/")
        html = response.get_data(as_text=True)
        self.assertIn('id="regEmailSourceV2"', html)
        self.assertIn('email_source: emailSource', html)


if __name__ == "__main__":
    unittest.main()
