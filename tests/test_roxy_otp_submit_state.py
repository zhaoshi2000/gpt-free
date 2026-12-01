import unittest
from unittest.mock import Mock, patch

from core import roxy_registration as roxy


class RoxyOtpSubmitStateTests(unittest.TestCase):
    def test_timeout_without_error_is_stalled_not_accepted(self):
        driver = Mock()
        with patch.object(roxy.time, 'time', side_effect=[0.0, 1.0]), \
             patch.object(roxy, '_is_email_verification_page', return_value=True), \
             patch.object(roxy, '_email_otp_page_state', return_value={
                 'inputs': [{'ariaInvalid': '', 'value': '123456'}], 'errors': [],
             }):
            self.assertEqual(roxy._wait_after_email_otp_submit(driver, timeout=0.1), 'stalled')

    def test_explicit_error_is_invalid(self):
        driver = Mock()
        with patch.object(roxy.time, 'time', side_effect=[0.0, 0.0]), \
             patch.object(roxy.time, 'sleep'), \
             patch.object(roxy, '_is_email_verification_page', return_value=True), \
             patch.object(roxy, '_email_otp_page_state', return_value={
                 'inputs': [{'ariaInvalid': 'true'}], 'errors': ['invalid code'],
             }):
            self.assertEqual(roxy._wait_after_email_otp_submit(driver, timeout=1), 'invalid')

    def test_leaving_verification_page_is_accepted(self):
        driver = Mock()
        with patch.object(roxy.time, 'time', side_effect=[0.0, 0.0]), \
             patch.object(roxy.time, 'sleep'), \
             patch.object(roxy, '_is_email_verification_page', return_value=False):
            self.assertEqual(roxy._wait_after_email_otp_submit(driver, timeout=1), 'accepted')

    def test_stalled_submission_retries_same_code_once(self):
        driver = Mock()
        with patch.object(roxy, '_wait_after_email_otp_submit', side_effect=['stalled', 'accepted']) as wait, \
             patch.object(roxy, '_click_continue') as click:
            result = roxy._wait_after_email_otp_submit_with_retry(driver, timeout=30, retry_timeout=15)
        self.assertEqual(result, 'accepted')
        self.assertEqual(wait.call_count, 2)
        click.assert_called_once_with(driver)

    def test_second_stall_is_not_promoted_to_success(self):
        driver = Mock()
        with patch.object(roxy, '_wait_after_email_otp_submit', side_effect=['stalled', 'stalled']), \
             patch.object(roxy, '_click_continue'):
            result = roxy._wait_after_email_otp_submit_with_retry(driver)
        self.assertEqual(result, 'stalled')


if __name__ == '__main__':
    unittest.main()
