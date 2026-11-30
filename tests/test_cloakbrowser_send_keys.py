# -*- coding: utf-8 -*-
import unittest
from unittest.mock import MagicMock, call, patch

from core.cloakbrowser_driver import CloakElement
from core.cloakbrowser_driver import CloakSeleniumDriver
from core import roxy_registration


class CloakBrowserSendKeysTests(unittest.TestCase):
    def setUp(self):
        self.page = MagicMock()
        self.locator = MagicMock()
        self.element = CloakElement(self.page, locator=self.locator)

    def test_plain_text_appends_instead_of_replacing_with_fill(self):
        self.element.send_keys("ab")
        self.element.send_keys("c")
        self.assertEqual(
            self.page.keyboard.insert_text.call_args_list,
            [call("ab"), call("c")],
        )
        self.locator.fill.assert_not_called()

    def test_backspace_uses_keyboard_key(self):
        self.element.send_keys("\ue003")
        self.page.keyboard.press.assert_called_once_with("Backspace")
        self.page.keyboard.insert_text.assert_not_called()

    def test_control_a_selects_all(self):
        self.element.send_keys("\ue009", "a")
        self.page.keyboard.press.assert_called_once_with("Control+A")
        self.page.keyboard.insert_text.assert_not_called()

    def test_command_a_uses_meta(self):
        self.element.send_keys("\ue03d", "a")
        self.page.keyboard.press.assert_called_once_with("Meta+A")

    def test_human_type_corrects_a_typo_after_keyboard_input(self):
        driver = MagicMock()
        element = MagicMock()
        element.get_attribute.return_value = "user@outlook.cmo"
        with patch.object(roxy_registration, "_human_scroll_to"), \
             patch.object(roxy_registration, "_human_click"), \
             patch.object(roxy_registration, "human_delay"):
            roxy_registration._human_type_text(
                driver, element, "user@outlook.com", clear=False
            )
        correction = driver.execute_script.call_args_list[-1]
        self.assertEqual(correction.args[-1], "user@outlook.com")

    def test_driver_adopts_surviving_page_after_auth_handoff(self):
        old_page = MagicMock()
        old_page.is_closed.return_value = True
        old_page.url = "https://chatgpt.com/auth/login"
        new_page = MagicMock()
        new_page.is_closed.return_value = False
        new_page.url = "https://auth.openai.com/sign-up/password"
        context = MagicMock()
        context.pages = [old_page, new_page]
        driver = CloakSeleniumDriver(MagicMock(), context, old_page)

        self.assertEqual(driver.current_url, new_page.url)
        self.assertIs(driver.page, new_page)
        new_page.bring_to_front.assert_called_once_with()

    def test_playwright_email_submit_uses_single_real_click_path(self):
        driver = CloakSeleniumDriver(MagicMock(), MagicMock(), MagicMock())
        with patch.object(roxy_registration, "_current_email_input_value", return_value="user@example.com"), \
             patch.object(roxy_registration, "_stabilize_email_input_before_submit", return_value={"ok": True}), \
             patch.object(roxy_registration, "_submit_email_playwright_once", return_value=True) as real_click, \
             patch.object(roxy_registration, "_submit_email_form_stable") as js_double_submit, \
             patch.object(roxy_registration.time, "sleep"):
            roxy_registration._submit_email_step(driver, "user@example.com")
        real_click.assert_called_once_with(driver)
        js_double_submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
