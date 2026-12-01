"""Reusable browser profiles must never reuse another account's auth state."""
import unittest
from unittest.mock import Mock, patch

from core import roxy_registration as roxy


class RoxyAuthIsolationTests(unittest.TestCase):
    def test_reset_scopes_storage_to_chatgpt_auth_origins(self):
        driver = Mock()
        driver.execute_cdp_cmd.return_value = {'cookies': []}
        roxy._reset_chatgpt_auth_state(driver)
        driver.get.assert_called_once_with('about:blank')
        calls = [c for c in driver.execute_cdp_cmd.call_args_list if c.args[0] == 'Storage.clearDataForOrigin']
        self.assertEqual(len(calls), 3)
        self.assertEqual({c.args[1]['origin'] for c in calls}, {
            'https://chatgpt.com', 'https://auth.openai.com', 'https://auth0.openai.com',
        })
        for call in calls:
            self.assertEqual(call.args[0], 'Storage.clearDataForOrigin')
            self.assertEqual(call.args[1]['storageTypes'], 'local_storage')
        driver.delete_all_cookies.assert_not_called()

    def test_reset_deletes_domain_and_partitioned_auth_cookies_only(self):
        driver = Mock()
        partition = {'topLevelSite': 'https://chatgpt.com', 'hasCrossSiteAncestor': False}
        cookies = [
            {'name': 'session', 'domain': '.chatgpt.com', 'path': '/', 'partitionKey': partition},
            {'name': 'auth', 'domain': '.openai.com', 'path': '/login'},
            {'name': 'unrelated', 'domain': 'example.test', 'path': '/'},
            {'name': 'not_auth', 'domain': 'fakechatgpt.com', 'path': '/'},
        ]
        driver.execute_cdp_cmd.return_value = {'cookies': cookies}
        roxy._reset_chatgpt_auth_state(driver)
        deletions = [c.args[1] for c in driver.execute_cdp_cmd.call_args_list if c.args[0] == 'Network.deleteCookies']
        self.assertEqual(deletions, cookies[:2])

    def test_reset_failure_stops_instead_of_reusing_old_account(self):
        driver = Mock()
        driver.execute_cdp_cmd.side_effect = RuntimeError('CDP unavailable')
        with self.assertRaisesRegex(RuntimeError, '账号串用'):
            roxy._reset_chatgpt_auth_state(driver)

    def test_old_logged_in_or_otp_page_cannot_skip_email_allocation(self):
        for state in ('logged_in', 'otp', 'password', 'login_password'):
            with self.subTest(state=state), \
                 patch.object(roxy, '_current_email_submit_next_state', return_value=state):
                supplier = Mock()
                with self.assertRaisesRegex(RuntimeError, '尚未分配邮箱'):
                    roxy._submit_email_and_wait_next(Mock(), None, email_supplier=supplier)
                supplier.assert_not_called()

    def test_advanced_page_during_input_wait_rejects_empty_email(self):
        with patch.object(roxy, '_current_email_submit_next_state', return_value=None), \
             patch.object(roxy, '_wait_for_email_input', side_effect=roxy._EmailFlowAdvanced('logged_in')):
            with self.assertRaisesRegex(RuntimeError, '尚未分配邮箱'):
                roxy._submit_email_and_wait_next(Mock(), None, email_supplier=Mock())

    def test_valid_assigned_email_keeps_advanced_otp_path(self):
        with patch.object(roxy, '_current_email_submit_next_state', return_value='otp'):
            self.assertEqual(roxy._submit_email_and_wait_next(Mock(), 'mail@example.test'), 'otp')


if __name__ == '__main__':
    unittest.main()
