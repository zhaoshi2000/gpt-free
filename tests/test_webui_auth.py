# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch

from webui.app import create_app


class WebUiAuthTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict("os.environ", {"WEBUI_USERNAME": "test-user", "WEBUI_PASSWORD": "test-password"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.app = create_app(auth_code="test-auth")
        self.client = self.app.test_client()

    def test_api_requires_auth_code(self):
        r = self.client.get("/api/summary")
        self.assertEqual(r.status_code, 401)
        self.assertIn("未授权", r.get_json()["error"])

    def test_api_accepts_auth_header(self):
        r = self.client.get("/api/summary", headers={"X-Auth-Code": "test-auth"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("accounts", r.get_json())


    def test_query_auth_code_is_not_accepted(self):
        r = self.client.get("/api/summary?auth_code=test-auth")
        self.assertEqual(r.status_code, 401)

    def test_json_body_auth_code_is_not_accepted(self):
        r = self.client.post("/api/jobs/cancel-pending", json={"auth_code": "test-auth"})
        self.assertEqual(r.status_code, 401)

    def test_login_remember_sets_persistent_session(self):
        r = self.client.post("/login", data={"username": "test-user", "password": "test-password", "next": "/", "remember": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertIn("Expires=", r.headers.get("Set-Cookie") or "")

    def test_login_sets_session_cookie(self):
        r = self.client.post("/login", data={"username": "test-user", "password": "test-password", "next": "/"})
        self.assertEqual(r.status_code, 302)
        r = self.client.get("/api/summary")
        self.assertEqual(r.status_code, 200)

    def test_wrong_password_and_legacy_code_cannot_log_in(self):
        for data in ({"username": "test-user", "password": "wrong"}, {"auth_code": "test-auth"}):
            r = self.client.post("/login", data=data)
            self.assertEqual(r.status_code, 200)
            self.assertIn("账号或密码错误", r.get_data(as_text=True))
            self.assertEqual(self.client.get("/api/summary").status_code, 401)


if __name__ == "__main__":
    unittest.main()
