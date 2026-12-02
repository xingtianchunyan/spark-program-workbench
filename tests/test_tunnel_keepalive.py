from __future__ import annotations

import tempfile
import unittest
import urllib.error
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch

loader = SourceFileLoader("tunnel_keepalive", str(
    Path(__file__).resolve().parents[1] / "tools" / "tunnel_keepalive.py"))
keepalive = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(keepalive)


class ProbeTests(unittest.TestCase):
    def test_probe_accepts_http_error_pages_but_not_network_failures(self):
        request = urllib.request.Request("https://example.trycloudflare.com")
        http_error = urllib.error.HTTPError(
            request.full_url, 401, "unauthorized", hdrs=None, fp=None)
        with patch.object(keepalive.urllib.request, "urlopen", side_effect=http_error):
            self.assertTrue(keepalive.probe("https://example.trycloudflare.com"))
        with patch.object(keepalive.urllib.request, "urlopen",
                          side_effect=urllib.error.URLError("down")):
            self.assertFalse(keepalive.probe("https://example.trycloudflare.com"))


class SuperviseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.url_file = root / "tunnel.url"
        self.url_file.write_text("https://alive.trycloudflare.com\n", encoding="utf-8")
        self.patches = [patch.object(keepalive, "URL_FILE", self.url_file),
                        patch.object(keepalive, "LOG_FILE", root / "keepalive.log"),
                        patch.object(keepalive, "STATUS_FILE", root / "status.json")]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    def test_healthy_tunnel_never_restarts(self):
        restarts = []
        keepalive.supervise(sleep=lambda _s: None, probe_fn=lambda url: True,
                            restart_fn=restarts.append, max_cycles=3)
        self.assertEqual(restarts, [])

    def test_three_consecutive_failures_trigger_exactly_one_restart(self):
        restarts = []
        outcomes = iter([False, False, False, True, True])
        sleeps = []
        keepalive.supervise(sleep=sleeps.append, probe_fn=lambda url: next(outcomes),
                            restart_fn=lambda: restarts.append("restart") or True,
                            max_cycles=5)
        self.assertEqual(restarts, ["restart"])
        self.assertIn(keepalive.PING_INTERVAL, sleeps)

    def test_two_failures_do_not_restart(self):
        restarts = []
        keepalive.supervise(sleep=lambda _s: None, probe_fn=lambda url: False,
                            restart_fn=lambda: restarts.append("restart") or True,
                            max_cycles=2)
        self.assertEqual(restarts, [])

    def test_failed_restart_cools_down_before_next_cycle(self):
        sleeps = []
        outcomes = iter([False] * 3 + [True])
        keepalive.supervise(sleep=sleeps.append, probe_fn=lambda url: next(outcomes),
                            restart_fn=lambda: False, max_cycles=4)
        self.assertIn(keepalive.RESTART_COOLDOWN, sleeps)

    def test_missing_url_waits_without_probing(self):
        self.url_file.unlink()
        probed = []
        sleeps = []
        keepalive.supervise(sleep=sleeps.append, probe_fn=probed.append,
                            restart_fn=lambda: False, max_cycles=2)
        self.assertEqual(probed, [])
        self.assertEqual(sleeps, [30, 30])


class SingletonTests(unittest.TestCase):
    def test_already_running_detects_live_recorded_pid(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".runtime").mkdir()
            (root / ".runtime" / "keepalive.pid").write_text("123", encoding="ascii")
            with patch.object(keepalive, "ROOT", root), \
                 patch.object(keepalive.runtime_control, "list_processes",
                              return_value=[SimpleNamespace(pid=123)]):
                self.assertTrue(keepalive.already_running())
            with patch.object(keepalive, "ROOT", root), \
                 patch.object(keepalive.runtime_control, "list_processes", return_value=[]):
                self.assertFalse(keepalive.already_running())

    def test_already_running_ignores_missing_file_and_self(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(keepalive, "ROOT", root):
                self.assertFalse(keepalive.already_running())
            (root / ".runtime").mkdir()
            (root / ".runtime" / "keepalive.pid").write_text(str(os.getpid()), encoding="ascii")
            with patch.object(keepalive, "ROOT", root):
                self.assertFalse(keepalive.already_running())


if __name__ == "__main__":
    unittest.main()
