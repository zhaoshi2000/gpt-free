from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from core.camoufox_driver import (
    CamoufoxSeleniumDriver,
    _configured_cache_dir,
    _is_geoip_download_error,
    _parse_os_choices,
    _playwright_proxy,
)
from webui.config_editor import EDITABLE_FIELDS


class _Manager:
    def __init__(self):
        self.closed = 0

    def __exit__(self, *_args):
        self.closed += 1


class _Relay:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class _Page:
    url = "about:blank"


class CamoufoxDriverTests(unittest.TestCase):
    def test_playwright_proxy_parses_auth_and_socks5h(self):
        self.assertEqual(
            _playwright_proxy("socks5h://user:p%40ss@127.0.0.1:1080"),
            {
                "server": "socks5://127.0.0.1:1080",
                "username": "user",
                "password": "p@ss",
            },
        )

    def test_cache_dir_accepts_root_or_final_camoufox_dir(self):
        with patch("core.camoufox_driver._cfg.CAMOUFOX_CACHE_DIR", "D:/runtime"):
            self.assertEqual(_configured_cache_dir(), Path("D:/runtime/camoufox").resolve())
        with patch("core.camoufox_driver._cfg.CAMOUFOX_CACHE_DIR", "D:/runtime/camoufox"):
            self.assertEqual(_configured_cache_dir(), Path("D:/runtime/camoufox").resolve())

    def test_invalid_os_choice_is_rejected(self):
        with patch("core.camoufox_driver._cfg.CAMOUFOX_OS_CHOICES", "windows,android"):
            with self.assertRaisesRegex(ValueError, "android"):
                _parse_os_choices()

    def test_geoip_download_timeout_is_retryable(self):
        from requests.exceptions import ReadTimeout

        self.assertTrue(_is_geoip_download_error(ReadTimeout("download timed out")))
        self.assertFalse(_is_geoip_download_error(RuntimeError("browser process exited")))

    def test_quit_closes_manager_and_proxy_once(self):
        manager, relay = _Manager(), _Relay()
        driver = CamoufoxSeleniumDriver(
            browser=object(), context=object(), page=_Page(), manager=manager, proxy_relay=relay
        )
        driver.quit()
        driver.quit()
        self.assertEqual(manager.closed, 1)
        self.assertEqual(relay.closed, 1)

    def test_main_dispatches_camoufox(self):
        fake = types.ModuleType("core.camoufox_registration")
        captured = {}

        def run_camoufox_registration(**kwargs):
            captured.update(kwargs)
            return {"success": True, "driver": "camoufox"}

        fake.run_camoufox_registration = run_camoufox_registration
        with patch.object(main._roxy_cfg, "REGISTRATION_DRIVER", "camoufox"), patch.dict(
            sys.modules, {"core.camoufox_registration": fake}
        ):
            result = main.run_registration("a@example.com", "Alice", "1990-01-02", proxy="")
        self.assertEqual(result["driver"], "camoufox")
        self.assertEqual(captured["email"], "a@example.com")
        self.assertEqual(captured["birthday"], "1990-01-02")

    def test_webui_exposes_camoufox_and_roxy_driver_choices(self):
        fields = {item["key"]: item for item in EDITABLE_FIELDS}
        registration_choices = {
            item["value"] for item in fields["REGISTRATION_DRIVER"]["choices"]
        }
        codex_choices = {
            item["value"] for item in fields["CODEX_OAUTH_DRIVER"]["choices"]
        }
        self.assertTrue({"camoufox", "roxy"}.issubset(registration_choices))
        self.assertTrue({"same_as_registration", "camoufox", "roxy"}.issubset(codex_choices))


if __name__ == "__main__":
    unittest.main()
