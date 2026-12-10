from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import runtime_control
from spark_web.runtime_control import ProcessInfo


class RuntimeControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.service = ProcessInfo(
            12, 1, "python.exe", "",
            f'python -m spark_web.server --runtime-file "{runtime_control.team_runtime_path(self.root)}"',
        )
        self.tunnel = ProcessInfo(
            10, 1, "python.exe", "",
            f'python "{self.root / "tools" / "cloudflared_tunnel.py"}"',
        )
        self.cloudflared = ProcessInfo(
            11, 10, "cloudflared.exe", str(self.root / "tools" / "cloudflared.exe"),
            "tunnel --url http://127.0.0.1:8765",
        )
        self.unrelated_python = ProcessInfo(
            20, 1, "python.exe", "", "python -m unrelated_server",
        )
        self.unrelated_tunnel = ProcessInfo(
            21, 1, "cloudflared.exe", "C:/other/cloudflared.exe", "tunnel",
        )
        self.processes = [
            self.tunnel, self.cloudflared, self.service,
            self.unrelated_python, self.unrelated_tunnel,
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def find(self, roles=None):
        with patch.object(runtime_control, "list_processes", return_value=self.processes), \
             patch.object(runtime_control, "listening_pids", return_value={12}):
            return runtime_control.find_project_processes(self.root, roles=roles)

    def test_matches_only_project_processes_and_current_service_port(self):
        self.assertEqual({p.pid for p in self.find()}, {10, 11, 12})

    def test_stale_pid_file_does_not_authorize_unrelated_process(self):
        runtime_control.write_pid("service", 20, self.root)
        self.assertNotIn(20, {p.pid for p in self.find()})

    def test_listener_without_project_identity_is_not_stopped(self):
        self.processes = [ProcessInfo(12, 1, "python.exe", "", "python -m spark_web.server --no-browser")]
        self.assertEqual(self.find(), [])
        runtime_control.write_pid("service", 12, self.root)
        self.assertEqual(self.find(), self.processes)

    def test_another_checkout_runtime_file_overrides_a_stale_pid_record(self):
        path = runtime_control.team_runtime_path(self.root / "another-checkout")
        self.processes = [ProcessInfo(12, 1, "python.exe", "",
                                      f'python -m spark_web.server --runtime-file "{path}"')]
        runtime_control.write_pid("service", 12, self.root)
        self.assertEqual(self.find(), [])

    def test_role_filter_excludes_service(self):
        found = self.find(roles={"tunnel", "cloudflared"})
        self.assertEqual({p.pid for p in found}, {10, 11})

    def test_pid_clear_only_removes_same_process_record(self):
        runtime_control.write_pid("service", 123, self.root)
        path = self.root / ".runtime" / "service.pid"
        self.assertEqual(path.read_text(encoding="ascii"), "123\n")
        runtime_control.clear_pid("service", 999, self.root)
        self.assertTrue(path.exists())
        runtime_control.clear_pid("service", 123, self.root)
        self.assertFalse(path.exists())

    def test_empty_listener_result_is_not_a_restart_failure(self):
        import subprocess
        empty = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="")
        with patch.object(runtime_control.os, "name", "nt"), \
             patch.object(runtime_control.subprocess, "run", return_value=empty):
            self.assertEqual(runtime_control.listening_pids(), set())

    def test_listener_query_error_with_details_still_fails(self):
        import subprocess
        failed = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="access denied")
        with patch.object(runtime_control.os, "name", "nt"), \
             patch.object(runtime_control.subprocess, "run", return_value=failed):
            with self.assertRaises(RuntimeError):
                runtime_control.listening_pids()

    def test_stop_only_kills_root_of_matching_process_tree(self):
        with patch.object(runtime_control, "find_project_processes",
                          side_effect=[[self.tunnel, self.cloudflared], []]), \
             patch.object(runtime_control, "kill_process_tree") as kill:
            stopped = runtime_control.stop_existing(self.root)
        kill.assert_called_once_with(self.tunnel.pid)
        self.assertEqual(stopped, [self.tunnel.pid])

    def test_stop_raises_when_project_process_remains(self):
        with patch.object(runtime_control, "find_project_processes",
                          side_effect=[[self.tunnel], [self.tunnel]]), \
             patch.object(runtime_control, "kill_process_tree"), \
             patch.object(runtime_control.time, "monotonic", side_effect=[0, 11]):
            with self.assertRaises(RuntimeError):
                runtime_control.stop_existing(self.root)


class PublicWorkbenchTests(unittest.TestCase):
    URL = "https://review.trycloudflare.com"

    def response(self, body, url=None):
        response = io.BytesIO(body)
        response.geturl = lambda: url or self.URL + "/api/health"
        return response

    def test_retries_old_service_until_the_expected_team_nonce_is_served(self):
        with patch.object(runtime_control.time, "monotonic", return_value=10), \
             patch.object(runtime_control.time, "sleep"), \
             patch.object(runtime_control, "urlopen", side_effect=[
                 self.response(b'{"ok":true,"team_mode":true,"launch_nonce":"old"}'),
                 self.response(b'{"ok":true,"team_mode":true,"launch_nonce":"new"}'),
             ]) as opener:
            self.assertTrue(runtime_control.public_workbench_ready(self.URL, "new", 12))
        self.assertEqual(opener.call_count, 2)
        opener.assert_called_with(self.URL + "/api/health", timeout=2)

    def test_rejects_a_different_origin_or_local_mode_even_with_the_expected_nonce(self):
        responses = [
            self.response(b'{"ok":true,"team_mode":true,"launch_nonce":"new"}',
                          "https://different.trycloudflare.com/api/health"),
            self.response(b'{"ok":true,"team_mode":false,"launch_nonce":"new"}'),
        ]
        for response in responses:
            with self.subTest(url=response.geturl()), \
                 patch.object(runtime_control.time, "monotonic", side_effect=[10, 10, 12]), \
                 patch.object(runtime_control.time, "sleep"), \
                 patch.object(runtime_control, "urlopen", return_value=response):
                self.assertFalse(runtime_control.public_workbench_ready(self.URL, "new", 12))


if __name__ == "__main__":
    unittest.main()
