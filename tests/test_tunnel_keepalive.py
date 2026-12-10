from __future__ import annotations

import io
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
    class Response:
        def __init__(self, body, status=200):
            self.body = body
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return self.body

    def test_probe_loads_workbench_and_authentication_api(self):
        calls = []

        def opener(url, timeout):
            calls.append(url)
            if url.endswith("/api/workbench"):
                body = io.BytesIO('{"error":"请先登录"}'.encode("utf-8"))
                raise urllib.error.HTTPError(url, 401, "unauthorized", None, body)
            return self.Response(b"<title>Spark Program Workbench</title>")

        self.assertTrue(keepalive.probe("https://example.trycloudflare.com", opener=opener))
        self.assertEqual(calls, [
            "https://example.trycloudflare.com/",
            "https://example.trycloudflare.com/api/workbench",
        ])

    def test_probe_rejects_wrong_page_or_unexpected_api_status(self):
        with patch.object(keepalive.urllib.request, "urlopen",
                          return_value=self.Response(b"not the workbench")):
            self.assertFalse(keepalive.probe("https://example.trycloudflare.com"))

        def wrong_api(url, timeout):
            if url.endswith("/api/workbench"):
                return self.Response(b'{"error":"not authorized"}', status=401)
            return self.Response(b"<title>Spark Program Workbench</title>")

        self.assertFalse(keepalive.probe("https://example.trycloudflare.com", opener=wrong_api))

        def api_200(url, timeout):
            return self.Response(b"<title>Spark Program Workbench</title>")

        self.assertFalse(keepalive.probe("https://example.trycloudflare.com", opener=api_200))

    def test_probe_rejects_network_failures(self):
        with patch.object(keepalive.urllib.request, "urlopen",
                          side_effect=urllib.error.URLError("down")):
            self.assertFalse(keepalive.probe("https://example.trycloudflare.com"))


class SuperviseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.url_file = root / "tunnel.url"
        self.url_file.write_text("https://alive.trycloudflare.com\n", encoding="utf-8")
        self.patches = [patch.object(keepalive, "ROOT", root),
                        patch.object(keepalive, "URL_FILE", self.url_file),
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

    def test_service_update_prevents_automatic_tunnel_rebuild(self):
        restarts = []
        with keepalive.runtime_control.project_operation(keepalive.ROOT):
            keepalive.supervise(sleep=lambda _s: None, probe_fn=lambda url: False,
                                restart_fn=restarts.append, max_cycles=3)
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

    def test_recovered_tunnel_updates_the_fixed_entry_after_a_successful_probe(self):
        self.url_file.unlink()
        new_url = "https://new-name.trycloudflare.com"

        def recover():
            self.url_file.write_text(new_url, encoding="utf-8")
            return True

        with patch.object(keepalive.netlify_gateway, "publish_tunnel", return_value=True) as publish:
            keepalive.supervise(sleep=lambda _s: None, probe_fn=lambda url: url == new_url,
                                restart_fn=recover, max_cycles=4)
        publish.assert_called_once_with(new_url, root=keepalive.ROOT)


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
