import tempfile
import time
import unittest
from pathlib import Path

from core.outlook_binding_service import OutlookBindingManager, OutlookBindingStore
from rebind.models import TaskResult


class OutlookBindingStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = OutlookBindingStore(Path(self.temp.name) / "binding.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_imports_are_deduplicated_and_public_snapshot_hides_passwords(self):
        self.assertEqual(
            self.store.import_targets("owner@outlook.test----target-secret\nowner@outlook.test----other-secret"),
            {"imported": 1, "skipped": 1},
        )
        self.assertEqual(
            self.store.import_mailboxes(
                "proof@astrogate.test----mail-secret", imap_host="mail.astrogate.test", imap_port=993
            ),
            {"imported": 1, "skipped": 0},
        )
        public = self.store.snapshot()
        rendered = repr(public)
        self.assertNotIn("target-secret", rendered)
        self.assertNotIn("mail-secret", rendered)
        self.assertIn("proof@astrogate.test", rendered)

    def test_supplier_csv_six_fields_maps_recovery_mailbox_not_oauth_extras(self):
        data = (
            "卡号\n"
            "owner@outlook.test----target-secret----client-guid----refresh-secret----"
            "helper@pyyemail.test----helper-secret\t\n"
        )
        result = self.store.import_targets(data)
        self.assertEqual(result, {"imported": 1, "skipped": 1})
        self.store.import_mailboxes("new@astrogate.test----new-secret")
        run_id, _ = self.store.create_run()
        target = self.store.run_tasks_with_secrets(run_id)[0]
        self.assertEqual(target["old_recovery_email"], "helper@pyyemail.test")
        self.assertEqual(target["old_recovery_password"], "helper-secret")
        self.assertEqual(target["new_recovery_email"], "new@astrogate.test")

    def test_import_targets_accepts_normal_csv_columns(self):
        data = (
            "email,password,clientId,refreshToken,recoveryEmail,recoveryPassword\n"
            "owner@outlook.test,target-secret,client-guid,refresh-secret,helper@pyyemail.test,helper-secret\n"
        )
        result = self.store.import_targets(data)
        self.assertEqual(result, {"imported": 1, "skipped": 1})

    def test_reservation_pairs_unique_mailboxes_without_touching_registration_store(self):
        self.store.import_targets("one@outlook.test----one-secret\ntwo@outlook.test----two-secret")
        self.store.import_mailboxes("a@astrogate.test----a-secret\nb@astrogate.test----b-secret")
        run_id, task_ids = self.store.create_run(remove_old=False)
        rows = self.store.run_tasks_with_secrets(run_id)
        self.assertEqual(len(task_ids), 2)
        self.assertEqual(len({row["new_recovery_email"] for row in rows}), 2)
        self.assertTrue(all(row["task_status"] == "queued" for row in rows))
        snapshot = self.store.snapshot()
        self.assertEqual(sum(1 for row in snapshot["mailboxes"] if row["status"] == "reserved"), 2)
        with self.assertRaises(ValueError):
            self.store.create_run()

    def test_restart_marks_attempted_assignments_interrupted_and_keeps_them_reserved(self):
        self.store.import_targets("owner@outlook.test----target-secret")
        self.store.import_mailboxes("proof@astrogate.test----mail-secret")
        run_id, task_ids = self.store.create_run()
        self.store.task_started(task_ids[0])
        self.assertEqual(self.store.recover_interrupted(), 1)
        state = self.store.snapshot(run_id)
        self.assertEqual(state["run"]["status"], "interrupted")
        self.assertEqual(state["tasks"][0]["status"], "interrupted")
        self.assertEqual(state["mailboxes"][0]["status"], "reserved")

    def test_worker_records_result_and_never_logs_mailbox_password(self):
        self.store.import_targets("owner@outlook.test----target-secret")
        self.store.import_mailboxes("proof@astrogate.test----mail-secret")
        callbacks = {}

        class FakeEngine:
            def run_all(self, tasks, on_result=None):
                for index, task in enumerate(tasks, 1):
                    callbacks["on_task_start"](task, index, len(tasks))
                    callbacks["received_code"] = callbacks["request_manual_code"]("请输入 Microsoft 验证码")
                    callbacks["on_confirmed"](task)
                    result = TaskResult(
                        row_number=task.row_number,
                        account_email=task.account_email,
                        new_recovery_email=task.new_recovery_email,
                        status="success",
                        message="安全邮箱已确认",
                        started_at="started",
                        finished_at="finished",
                    )
                    on_result(result)

        def factory(**kwargs):
            callbacks["on_task_start"] = kwargs["on_task_start"]
            callbacks["on_confirmed"] = kwargs["on_new_proof_confirmed"]
            callbacks["request_manual_code"] = kwargs["request_manual_code"]
            return FakeEngine()

        manager = OutlookBindingManager(self.store, engine_factory=factory)
        manager.start()
        deadline = time.time() + 3
        while time.time() < deadline and not manager.state()["manual_code"]["waiting"]:
            time.sleep(0.01)
        self.assertTrue(manager.state()["manual_code"]["waiting"])
        manager.submit_manual_code("246810")
        manager._thread.join(timeout=3)
        state = manager.state()
        self.assertFalse(state["worker_alive"])
        self.assertEqual(state["run"]["status"], "completed")
        self.assertEqual(state["tasks"][0]["status"], "success")
        self.assertEqual(state["mailboxes"][0]["status"], "used")
        self.assertEqual(callbacks["received_code"], "246810")
        rendered = repr(state)
        self.assertNotIn("target-secret", rendered)
        self.assertNotIn("mail-secret", rendered)
        self.assertNotIn("246810", rendered)


if __name__ == "__main__":
    unittest.main()
