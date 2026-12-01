# -*- coding: utf-8 -*-
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from core import twofa_service


class TwofaServiceSettingsTests(unittest.TestCase):
    def test_normalize_proxy_uses_remote_dns_for_loopback_socks(self):
        self.assertEqual(
            twofa_service._normalize_proxy("socks5://127.0.0.1:7897"),
            "socks5h://127.0.0.1:7897",
        )
        self.assertEqual(
            twofa_service._normalize_proxy("socks5h://user:pass@localhost:7897"),
            "socks5h://user:pass@localhost:7897",
        )

    def test_normalize_proxy_keeps_remote_socks_proxy(self):
        proxy = "socks5h://user:pass@proxy.example:443"
        self.assertEqual(twofa_service._normalize_proxy(proxy), proxy)

    def test_pool_mode_normalizes_target_before_opening_transport(self):
        with patch.object(twofa_service._twofa_cfg, "TWOFA_PROXY_MODE", "pool"), \
             patch("config.proxy.pick_proxy", return_value="socks5://127.0.0.1:7897") as pick, \
             patch("core.proxy_chain.open_proxy_pool_proxy", side_effect=lambda target: (target, None)) as open_proxy:
            transport, relay, source = twofa_service._resolve_twofa_proxy("http://saved.example:8080")
        pick.assert_called_once_with()
        open_proxy.assert_called_once_with("socks5h://127.0.0.1:7897")
        self.assertEqual(transport, "socks5h://127.0.0.1:7897")
        self.assertIsNone(relay)
        self.assertEqual(source, "pool")

    def test_missing_saved_proxy_resolves_normalized_pool_once(self):
        for saved in (None, "", "roxy:jp"):
            with self.subTest(saved=saved), \
                 patch.object(twofa_service._twofa_cfg, "TWOFA_PROXY_MODE", "saved"), \
                 patch("config.proxy.pick_proxy", return_value="socks5://127.0.0.1:7897") as pick, \
                 patch("core.proxy_chain.open_proxy_pool_proxy", side_effect=lambda target: (target, None)) as open_proxy:
                result = twofa_service._resolve_twofa_proxy(saved)
                self.assertEqual(result, ("socks5h://127.0.0.1:7897", None, "pool"))
                pick.assert_called_once_with()
                open_proxy.assert_called_once_with("socks5h://127.0.0.1:7897")

    def test_empty_pool_is_explicit_direct_not_another_pool_selection(self):
        with patch.object(twofa_service._twofa_cfg, "TWOFA_PROXY_MODE", "saved"), \
             patch("config.proxy.pick_proxy", return_value=""), \
             patch("core.proxy_chain.open_proxy_pool_proxy", return_value=("", None)) as open_proxy:
            self.assertEqual(twofa_service._resolve_twofa_proxy(None), ("", None, "pool"))
        open_proxy.assert_called_once_with("")

    def test_saved_proxy_preserves_relay_and_does_not_pick_pool(self):
        relay = object()
        with patch.object(twofa_service._twofa_cfg, "TWOFA_PROXY_MODE", "saved"), \
             patch("config.proxy.pick_proxy") as pick, \
             patch("core.proxy_chain.open_proxy_pool_proxy", return_value=("http://127.0.0.1:45678", relay)) as open_proxy:
            result = twofa_service._resolve_twofa_proxy("socks5://127.0.0.1:7897")
        self.assertEqual(result, ("http://127.0.0.1:45678", relay, "saved"))
        open_proxy.assert_called_once_with("socks5h://127.0.0.1:7897")
        pick.assert_not_called()

    def test_normalize_does_not_assume_every_loopback_proxy_speaks_http(self):
        for proxy in ("socks4://127.0.0.1:1080", "http://127.0.0.1:7897", "socks5h://[::1]:1080"):
            self.assertEqual(twofa_service._normalize_proxy(proxy), proxy)

    def test_executor_supports_runtime_configured_worker_count(self):
        settings = twofa_service.queue_settings()

        self.assertGreaterEqual(settings["workers"], 1)
        self.assertLessEqual(settings["workers"], 16)
        self.assertGreaterEqual(settings["queue_limit"], settings["workers"])
        self.assertGreaterEqual(twofa_service._EXECUTOR._max_workers, settings["workers"])

    def test_actual_workers_obey_limit_and_runtime_increase(self):
        # 在网络入口前截停真实 worker，验证逻辑门控而不是线程池容量。
        entered = []
        changed = threading.Condition()
        release = threading.Event()
        def mark(account_id):
            with changed:
                entered.append(account_id)
                changed.notify_all()
            if not release.wait(5):
                raise TimeoutError("test worker did not release")
            return False
        with patch.object(twofa_service, "_RUNNING", set()), \
             patch.object(twofa_service, "_OUTSTANDING", 3), \
             patch.object(twofa_service, "_WORKERS", 1), \
             patch.object(twofa_service._twofa_cfg, "TWOFA_WORKERS", 2), \
             patch.object(twofa_service.db, "mark_account_totp_setup_running", side_effect=mark), \
             ThreadPoolExecutor(max_workers=3) as pool:
            try:
                futures = [pool.submit(twofa_service._run_twofa, account_id=i,
                    email=f"{i}@example.test", access_token="token", proxy=None, trigger="test")
                    for i in range(3)]
                with changed:
                    self.assertTrue(changed.wait_for(lambda: len(entered) == 1, timeout=3))
                    self.assertFalse(changed.wait_for(lambda: len(entered) > 1, timeout=0.1))
                twofa_service.apply_settings()
                with changed:
                    self.assertTrue(changed.wait_for(lambda: len(entered) == 2, timeout=3))
                    self.assertFalse(changed.wait_for(lambda: len(entered) > 2, timeout=0.1))
                # 降低并发不强杀已运行 worker；剩余任务等它们退出后再领取。
                with patch.object(twofa_service._twofa_cfg, "TWOFA_WORKERS", 1):
                    twofa_service.apply_settings()
                with changed:
                    self.assertFalse(changed.wait_for(lambda: len(entered) > 2, timeout=0.1))
            finally:
                release.set()
                for future in futures:
                    future.result(timeout=5)
            self.assertEqual(len(entered), 3)
            self.assertEqual(twofa_service._RUNNING, set())
            self.assertEqual(twofa_service._OUTSTANDING, 0)

    def test_integer_settings_are_bounded(self):
        original = getattr(twofa_service._twofa_cfg, "TWOFA_WORKERS", None)
        try:
            twofa_service._twofa_cfg.TWOFA_WORKERS = 999
            self.assertEqual(twofa_service._int_setting("TWOFA_WORKERS", 4, 1, 16), 16)
            twofa_service._twofa_cfg.TWOFA_WORKERS = -5
            self.assertEqual(twofa_service._int_setting("TWOFA_WORKERS", 4, 1, 16), 1)
        finally:
            twofa_service._twofa_cfg.TWOFA_WORKERS = original


if __name__ == "__main__":
    unittest.main()
