import json
import unittest
from unittest.mock import Mock, patch

from config import codex
from config import env_loader
from core import codex_oauth as codex_flow
from core import sms_provider as sms
from core.registration_service import StopRequested
from webui import config_editor
from webui.app import create_app


def response(data, status=200, headers=None):
    return Mock(
        status_code=status,
        text=json.dumps(data),
        headers=headers or {},
        json=Mock(return_value=data),
    )


class ManualSmsProviderTests(unittest.TestCase):
    def setUp(self):
        self.http = Mock()
        self.cfg = patch.multiple(
            codex,
            SMS_PROVIDER="manual",
            MANUAL_SMS_API_BASE="https://cdk.sms688.cc/api/v1/manual-sms",
            MANUAL_SMS_API_KEY="test-secret-key",
            SMS_CODE_WAIT=120,
            SMS_POLL_INTERVAL=1,
            SMS_REQUEST_TIMEOUT=30,
        )
        self.cfg.start()
        self.addCleanup(self.cfg.stop)
        sms._ACQUIRED_AT.clear()
        sms._MANUAL_LAST_PHONE.clear()
        sms._MANUAL_NEXT.value = None

    def test_balance_uses_bearer_and_summary_hides_lease_details(self):
        data = {
            "quota": {"total": 30, "remaining": 12, "available": 10, "reserved": 2},
            "active_leases": [{"phone": "+15551234567", "sms_code": "123456"}],
        }
        self.http.request.return_value = response(data)
        self.assertEqual(sms.get_manual_sms_balance(self.http), data)
        call = self.http.request.call_args
        self.assertEqual(call.args, ("GET", "https://cdk.sms688.cc/api/v1/manual-sms/me"))
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer test-secret-key")
        summary = sms.summarize_manual_sms_balance(data)
        self.assertEqual(summary, {
            "total": 30, "remaining": 12, "available": 10,
            "reserved": 2, "active_leases": 1,
        })
        self.assertNotIn("phone", str(summary))
        self.assertNotIn("123456", str(summary))

    def test_acquire_waits_for_same_async_lease(self):
        self.http.request.side_effect = [
            response({"lease": {"job_id": "job-1", "status": "queued"}}, 202),
            response({"lease": {"job_id": "job-1", "status": "waiting_phone", "phone_ready": False}}),
            response({"lease": {
                "job_id": "job-1", "status": "waiting_code",
                "phone_ready": True, "phone": "+1 555-123-4567",
            }}),
        ]
        with patch("core.task_control.sleep"):
            self.assertEqual(sms.acquire_number(self.http), ("job-1", "15551234567"))
        calls = self.http.request.call_args_list
        self.assertEqual(calls[0].args[:2], (
            "POST", "https://cdk.sms688.cc/api/v1/manual-sms/leases",
        ))
        self.assertTrue(calls[0].kwargs["headers"]["Idempotency-Key"])
        self.assertEqual(calls[1].args[1], calls[2].args[1])
        self.assertTrue(calls[1].args[1].endswith("/leases/job-1"))

    def test_stop_while_waiting_for_phone_releases_created_lease(self):
        self.http.request.side_effect = [
            response({"lease": {"job_id": "job-1", "status": "queued"}}, 202),
            response({"lease": {"job_id": "job-1", "status": "cancelled"}}, 202),
        ]
        with patch(
            "core.task_control.check_stop_requested",
            side_effect=[None, StopRequested("stop")],
        ):
            with self.assertRaises(StopRequested):
                sms.acquire_number(self.http)
        self.assertEqual(self.http.request.call_count, 2)
        self.assertEqual(self.http.request.call_args_list[1].args[:2], (
            "POST", "https://cdk.sms688.cc/api/v1/manual-sms/leases/job-1/release",
        ))

    def test_wait_code_and_status_callbacks_do_not_create_new_lease(self):
        self.http.request.side_effect = [
            response({"lease": {"job_id": "job-1", "status": "waiting_code"}}),
            response({"lease": {"job_id": "job-1", "status": "code_received", "sms_code": "654321"}}),
        ]
        with patch("core.task_control.sleep"):
            self.assertEqual(
                sms.wait_for_sms_code("job-1", self.http, max_wait=10, poll_interval=1),
                "654321",
            )
        self.assertTrue(all(call.args[0] == "GET" for call in self.http.request.call_args_list))
        self.http.reset_mock()
        self.assertEqual(sms.set_status("job-1", 1, self.http), "OK")
        sms.complete("job-1", self.http)
        self.http.request.assert_not_called()

    def test_cancel_releases_same_lease(self):
        self.http.request.return_value = response({"lease": {"job_id": "job-1", "status": "cancelled"}}, 202)
        sms.cancel("job-1", self.http)
        call = self.http.request.call_args
        self.assertEqual(call.args[:2], (
            "POST", "https://cdk.sms688.cc/api/v1/manual-sms/leases/job-1/release",
        ))
        self.assertTrue(call.kwargs["headers"]["Idempotency-Key"])

    def test_rotate_uses_change_and_next_acquire_reuses_job(self):
        sms._MANUAL_LAST_PHONE["job-1"] = "15551111111"
        self.http.request.side_effect = [
            response({"lease": {"job_id": "job-1", "status": "waiting_phone", "phone_ready": False}}, 202),
            response({"lease": {
                "job_id": "job-1", "status": "waiting_code",
                "phone_ready": True, "phone": "+15552222222",
            }}),
        ]
        with patch("core.task_control.sleep"):
            sms.rotate("job-1", self.http)
        calls_before = self.http.request.call_count
        self.assertEqual(sms.acquire_number(self.http), ("job-1", "15552222222"))
        self.assertEqual(self.http.request.call_count, calls_before)
        self.assertEqual(
            self.http.request.call_args_list[0].args[1],
            "https://cdk.sms688.cc/api/v1/manual-sms/leases/job-1/change",
        )

    def test_stop_during_change_releases_and_is_not_swallowed(self):
        with patch.object(sms, "_change_manual_number", side_effect=StopRequested("stop")), \
             patch.object(sms, "_release_manual_number") as release:
            with self.assertRaises(StopRequested):
                sms.rotate("job-1", self.http)
        release.assert_called_once_with("job-1", http=self.http)

    def test_invalid_key_and_quota_errors_are_classified(self):
        self.http.request.return_value = response({"error": "invalid key"}, 401)
        with self.assertRaisesRegex(sms.SmsProviderError, "密钥无效"):
            sms.get_manual_sms_balance(self.http)
        self.http.request.return_value = response({"error": "quota insufficient"}, 409)
        with self.assertRaises(sms.SmsNoBalanceError):
            sms.acquire_number(self.http)

    def test_config_is_secret_and_provider_choice_exists(self):
        self.assertIn("MANUAL_SMS_API_KEY", env_loader.SECRET_ENV_KEYS)
        fields = {field["key"]: field for field in config_editor.EDITABLE_FIELDS}
        self.assertTrue(fields["MANUAL_SMS_API_KEY"]["secret"])
        choices = {item["value"] for item in fields["SMS_PROVIDER"]["choices"]}
        self.assertIn("manual", choices)

    def test_final_codex_phone_attempt_releases_instead_of_rotating(self):
        http = Mock()
        send_response = Mock(status_code=400, text="invalid phone")
        with patch.object(codex, "SMS_MAX_RETRIES", 1), \
             patch.object(codex_flow, "_check_stop_requested"), \
             patch.object(codex_flow.sms_provider, "_http", return_value=http), \
             patch.object(codex_flow.sms_provider, "acquire_number", return_value=("job-1", "15551234567")), \
             patch.object(codex_flow, "_post_json", return_value=send_response), \
             patch.object(codex_flow, "_phone_failure_reason", return_value="invalid_phone"), \
             patch.object(codex_flow.sms_provider, "rotate") as rotate, \
             patch.object(codex_flow.sms_provider, "cancel") as cancel:
            with self.assertRaises(RuntimeError):
                codex_flow._do_phone_verification(Mock())
        rotate.assert_not_called()
        cancel.assert_called_once_with("job-1", http)
        http.close.assert_called_once()


class ManualSmsWebTests(unittest.TestCase):
    def setUp(self):
        # Creating a test app must not run startup recovery against the live
        # project database while a separately launched WebUI is processing jobs.
        with patch("webui.app.account_inspection_service.startup_recovery_guard") as guard, \
             patch("webui.app.keepalive_service.start_if_enabled"):
            guard.return_value.__enter__.return_value = False
            self.client = create_app(auth_code="test-auth").test_client()
        self.client.environ_base["HTTP_X_AUTH_CODE"] = "test-auth"

    def test_setup_validates_then_saves_and_returns_balance(self):
        raw = {"quota": {"remaining": 8, "available": 7}}
        with patch.object(sms, "get_manual_sms_balance", return_value=raw) as balance, \
             patch.object(config_editor, "update_config") as update, \
             patch("config.reload_all") as reload_all:
            result = self.client.post("/api/sms/manual/setup", json={"api_key": "secret"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["summary"]["remaining"], 8)
        balance.assert_called_once_with(api_key="secret")
        update.assert_called_once_with({"MANUAL_SMS_API_KEY": "secret", "SMS_PROVIDER": "manual"})
        reload_all.assert_called_once()
        self.assertNotIn("secret", str(result.json))

    def test_invalid_key_is_not_saved(self):
        with patch.object(sms, "get_manual_sms_balance", side_effect=sms.SmsProviderError("bad key")), \
             patch.object(config_editor, "update_config") as update:
            result = self.client.post("/api/sms/manual/setup", json={"api_key": "bad"})
        self.assertEqual(result.status_code, 400)
        update.assert_not_called()

    def test_balance_route_and_both_pages(self):
        with patch.object(sms, "get_manual_sms_balance", return_value={"quota": {"remaining": 5}}):
            result = self.client.get("/api/sms/manual/balance")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["summary"]["remaining"], 5)
        for path in ("/?ui=modern", "/?ui=legacy"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"btnSetupManualSms", page.data)
            self.assertIn(b"btnRefreshManualSmsBalance", page.data)


if __name__ == "__main__":
    unittest.main()
