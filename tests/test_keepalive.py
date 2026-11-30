# -*- coding: utf-8 -*-
import unittest
from unittest.mock import patch

from core import keepalive_service as service


class KeepaliveServiceTests(unittest.TestCase):
    def setUp(self):
        service.stop()
        with service._LOCK:
            service._STATE.update({
                "cycle_running": False,
                "last_started_at": None,
                "last_finished_at": None,
                "last_result": None,
                "next_run_at": None,
            })

    def tearDown(self):
        service.stop()

    def test_run_cycle_enqueues_all_pages_and_marks_trigger(self):
        pages = [
            {"items": [{"id": 2, "email": "two@example.test"}], "total": 2},
            {"items": [{"id": 1, "email": "one@example.test"}], "total": 2},
        ]
        calls = []
        with patch.object(service.db, "list_accounts_page", side_effect=pages), \
             patch.object(service.live_check_service, "enqueue_account_live_check",
                          side_effect=lambda **kw: calls.append(kw) or {"accepted": True}):
            result = service.run_cycle()
        self.assertTrue(result["ok"])
        self.assertEqual(result["started"], 2)
        self.assertEqual([call["trigger"] for call in calls], ["keepalive", "keepalive"])

    def test_run_cycle_does_not_duplicate_when_already_running(self):
        with service._LOCK:
            service._STATE["cycle_running"] = True
        result = service.run_cycle()
        self.assertTrue(result["busy"])


if __name__ == "__main__":
    unittest.main()
