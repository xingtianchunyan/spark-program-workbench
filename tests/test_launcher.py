from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from spark_web import config

# Windows recognizes .pyw as an importable suffix; Linux needs an explicit loader.
loader = SourceFileLoader("spark_launcher", str(Path(__file__).resolve().parents[1] / "spark_launcher.pyw"))
launcher = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(launcher)
tunnel_loader = SourceFileLoader("cloudflared_tunnel", str(Path(__file__).resolve().parents[1] / "tools" / "cloudflared_tunnel.py"))
tunnel = module_from_spec(spec_from_loader(tunnel_loader.name, tunnel_loader))
tunnel_loader.exec_module(tunnel)


class UpdateHttpsOriginTests(unittest.TestCase):
    def test_replaces_existing_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("SPARK_TEAM_MODE=1\n"
                           "SPARK_TEAM_HTTPS_ORIGIN=https://old.trycloudflare.com\n",
                           encoding="utf-8")
            config.update_https_origin("https://new.trycloudflare.com", env_path=env)
            lines = env.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "SPARK_TEAM_MODE=1")
            self.assertEqual(len([l for l in lines if l.startswith("SPARK_TEAM_HTTPS_ORIGIN")]), 1)
            self.assertEqual(lines[1], "SPARK_TEAM_HTTPS_ORIGIN=https://new.trycloudflare.com")

    def test_strips_trailing_slash_and_appends_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("SPARK_TEAM_MODE=1\n", encoding="utf-8")
            launcher.update_https_origin("https://a.trycloudflare.com/", env_path=env)
            self.assertEqual(env.read_text(encoding="utf-8").splitlines()[-1],
                             "SPARK_TEAM_HTTPS_ORIGIN=https://a.trycloudflare.com")

    def test_creates_file_when_absent(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            launcher.update_https_origin("https://b.trycloudflare.com", env_path=env)
            self.assertEqual(env.read_text(encoding="utf-8"),
                             "SPARK_TEAM_HTTPS_ORIGIN=https://b.trycloudflare.com\n")


class _FakeTunnelProcess:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return 1 if self.terminated else None

    def wait(self):
        return 0

    def terminate(self):
        self.terminated = True


class TunnelAccessTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        exe = self.root / "cloudflared.exe"
        exe.touch()
        self.enterContext(patch.object(tunnel, "EXE", exe))
        self.enterContext(patch.object(tunnel, "ROOT", self.root))
        self.enterContext(patch.object(tunnel, "LOG", self.root / "tunnel.log"))
        self.enterContext(patch.object(tunnel, "URL_FILE", self.root / "tunnel.url"))

    def test_tunnel_refuses_to_start_without_persistent_shared_secret(self):
        output = io.StringIO()
        with patch.object(tunnel.config, "setting", return_value=""), \
             patch.object(tunnel.subprocess, "Popen") as popen, \
             contextlib.redirect_stdout(output):
            self.assertEqual(tunnel.main(), 1)
        popen.assert_not_called()
        self.assertIn("SPARK_SESSION_SECRET", output.getvalue())

    def test_tunnel_refuses_to_publish_local_mode(self):
        output = io.StringIO()
        with patch.object(tunnel.config, "setting", return_value="fixture-session-secret"), \
             patch.object(tunnel, "build_opener") as build_opener, \
             patch.object(tunnel.subprocess, "Popen") as popen, \
             contextlib.redirect_stdout(output):
            opener = build_opener.return_value
            opener.open.return_value = io.BytesIO(b'{"ok": true, "team_mode": false}')
            self.assertEqual(tunnel.main(), 1)
        opener.open.assert_called_once_with(f"{tunnel.WORKBENCH_URL}/api/health", timeout=2)
        popen.assert_not_called()
        self.assertIn("工作台未启用团队服务", output.getvalue())

    def test_launcher_tunnel_needs_public_health_before_issuing_access_codes(self):
        process = _FakeTunnelProcess()
        process.pid = 1234
        url = "https://review.trycloudflare.com"
        deadline = tunnel.time.monotonic() + 30
        with patch.object(tunnel.config, "setting", return_value="fixture-session-secret"), \
             patch.object(tunnel, "wait_for_team_server"), \
             patch.object(tunnel, "launch_quick_tunnel", return_value=(process, url)), \
             patch.object(tunnel, "wait_for_public_server", side_effect=RuntimeError("unreachable")) as probe, \
             patch.object(tunnel.access_codes, "issue_batch") as issue, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(tunnel.main(deadline, "new-instance"), 1)
        probe.assert_called_once_with(url, "new-instance", process, deadline - 3)
        issue.assert_not_called()
        self.assertTrue(process.terminated)
        self.assertFalse(tunnel.URL_FILE.exists())

    def test_tunnel_updates_origin_and_issues_codes_without_printing_secrets(self):
        log = self.root / "tunnel.log"
        url = "https://review.trycloudflare.com"
        process = _FakeTunnelProcess()
        process.pid = 1234
        distribution = self.root / "current_access.txt"
        output = io.StringIO()

        def write_url_log(_seconds):
            log.write_text(json.dumps({"message": f"Visit {url}"}), encoding="utf-8")

        with patch.object(tunnel.config, "setting", return_value="fixture-session-secret"), \
             patch.object(tunnel, "build_opener") as build_opener, \
             patch.object(tunnel.subprocess, "Popen", return_value=process) as popen, \
             patch.object(tunnel.time, "sleep", side_effect=write_url_log), \
             patch.object(tunnel.config, "update_https_origin") as update_origin, \
             patch.object(tunnel.runtime_control, "write_pid") as write_pid, \
             patch.object(tunnel.runtime_control, "clear_pid") as clear_pid, \
             patch.object(tunnel.access_codes, "issue_batch", return_value={
                 "path": distribution, "codes": {"hanssen": "SECRET-DO-NOT-PRINT"},
             }) as issue, contextlib.redirect_stdout(output):
            build_opener.return_value.open.return_value = io.BytesIO(b'{"ok": true, "team_mode": true}')
            self.assertEqual(tunnel.main(), 0)
        command = popen.call_args.args[0]
        self.assertIn("--edge-ip-version", command)
        self.assertEqual(command[command.index("--edge-ip-version") + 1], "4")
        self.assertIn("--protocol", command)
        self.assertEqual(command[command.index("--protocol") + 1], "http2")
        update_origin.assert_called_once_with(url)
        issue.assert_called_once()
        write_pid.assert_called_once_with("cloudflared", process.pid, self.root)
        clear_pid.assert_called_once_with("cloudflared", process.pid, self.root)
        self.assertNotIn("SECRET-DO-NOT-PRINT", output.getvalue())
        self.assertIn(str(distribution), output.getvalue())
        self.assertEqual((self.root / "tunnel.url").read_text(encoding="utf-8").strip(), url)


class _FakeProcess:
    def __init__(self, pid):
        self.pid = pid

    def poll(self):
        return None


class LauncherAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.path = self.root / "current_access.txt"
        self.url = "https://new.trycloudflare.com"
        self.codes = {
            "hanssen": "AAAA-AAAA-AAAA-AAAA",
            "xingtianchunyan": "BBBB-BBBB-BBBB-BBBB",
            "yixiu.ckbfans.bit": "CCCC-CCCC-CCCC-CCCC",
            "zz_tovarishch": "DDDD-DDDD-DDDD-DDDD",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def write_bundle(self, *, url=None, expires=None, codes=None):
        import datetime as dt
        expires = expires or (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=30)).isoformat()
        codes = self.codes if codes is None else codes
        self.path.write_text(
            "Spark Program 工作台一次性访问密钥\n"
            f"访问地址：{url or self.url}\n"
            f"过期时间（UTC）：{expires}\n"
            + "".join(f"{name}：{code}\n" for name, code in codes.items()),
            encoding="utf-8",
        )

    def test_restore_access_lines_reads_matching_tunnel_url(self):
        self.write_bundle()
        (self.root / "tunnel.url").write_text(self.url + "\n", encoding="utf-8")
        restore = getattr(launcher, "restore_access_lines", None)
        self.assertIsNotNone(restore, "重新打开启动器时应恢复最近签发的访问信息")
        lines = restore(self.root)
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[0], f"域名：{self.url}")

    def test_reopening_launcher_restores_saved_access_and_copy_button(self):
        lines = [f"域名：{self.url}", *[f"{name}：{code}" for name, code in self.codes.items()]]
        widgets = [(launcher.tk, name) for name in ("Tk", "StringVar", "BooleanVar", "Text")] + [
            (launcher.ttk, name)
            for name in ("Frame", "Label", "Radiobutton", "Checkbutton", "Button")
        ]
        patches = [patch.object(owner, name) for owner, name in widgets]
        patches.append(patch.object(launcher, "restore_access_lines", return_value=lines, create=True))
        for item in patches:
            item.start()
        try:
            app = launcher.LauncherApp()
            text_widget = launcher.tk.Text
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(app.access_lines, lines)
        self.assertEqual(app.copy_btn.config.call_args.kwargs["state"], "normal")
        self.assertEqual(text_widget.call_args.kwargs["wrap"], "word",
                         "固定域名和临时隧道应在启动器可见区域内自动换行")

    def test_read_access_bundle_returns_exact_five_sorted_lines(self):
        self.write_bundle()
        lines = launcher.read_access_bundle(self.path, self.url)
        self.assertEqual(lines[0], f"域名：{self.url}")
        self.assertEqual(len(lines), 5)
        self.assertEqual(lines[1], "hanssen：AAAA-AAAA-AAAA-AAAA")
        self.assertEqual(lines[-1], "zz_tovarishch：DDDD-DDDD-DDDD-DDDD")

    def test_rejects_stale_wrong_url_incomplete_duplicate_and_expired(self):
        import datetime as dt
        self.write_bundle()
        with self.assertRaises(ValueError):
            launcher.read_access_bundle(self.path, "https://wrong.trycloudflare.com")
        with self.assertRaises(ValueError):
            launcher.read_access_bundle(self.path, self.url, since=self.path.stat().st_mtime + 60)
        self.write_bundle(expires=dt.datetime.now(dt.timezone.utc).isoformat())
        with self.assertRaises(ValueError):
            launcher.read_access_bundle(self.path, self.url)
        incomplete = dict(self.codes)
        incomplete.pop("hanssen")
        self.write_bundle(codes=incomplete)
        with self.assertRaises(ValueError):
            launcher.read_access_bundle(self.path, self.url)
        duplicate = dict(self.codes)
        duplicate["hanssen"] = duplicate["zz_tovarishch"]
        self.write_bundle(codes=duplicate)
        with self.assertRaises(ValueError):
            launcher.read_access_bundle(self.path, self.url)

    def test_restart_stops_old_instances_before_starting_new_ones(self):
        events = []
        service = _FakeProcess(321)
        tunnel_process = _FakeProcess(654)
        lines = [f"域名：{self.url}"]
        with patch.object(launcher, "ROOT", self.root), \
             patch.object(launcher.runtime_control, "stop_existing",
                          side_effect=lambda root, **kwargs: events.append("stop") or []), \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_team_server",
                          side_effect=lambda **kwargs: events.append("service") or service), \
             patch.object(launcher, "wait_for_service",
                          side_effect=lambda *args: events.append("health")), \
             patch.object(launcher, "start_tunnel",
                          side_effect=lambda **kwargs: events.append("tunnel") or tunnel_process), \
             patch.object(launcher, "wait_for_tunnel",
                          side_effect=lambda *args: events.append("bundle") or lines), \
             patch.object(launcher, "start_keepalive", return_value=_FakeProcess(999)) as keepalive, \
             patch.object(launcher.runtime_control, "write_pid") as write_pid:
            self.assertEqual(launcher.restart_workflow("team", False, True), lines)
        self.assertEqual(events, ["stop", "service", "health", "tunnel", "bundle"])
        keepalive.assert_called_once_with()
        self.assertFalse(any(call.args and call.args[0] == "keepalive"
                             for call in write_pid.call_args_list),
                         "保活子进程必须自行记录真实 PID，不能记录 Python 外层进程 PID")

    def test_restart_without_tunnel_removes_stale_distribution(self):
        self.path.write_text("old-secret", encoding="utf-8")
        with patch.object(launcher, "ROOT", self.root), \
             patch.object(launcher.runtime_control, "stop_existing", return_value=[]), \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)), \
             patch.object(launcher, "wait_for_service"), \
             patch.object(launcher, "start_tunnel") as start, \
             patch.object(launcher.runtime_control, "write_pid"):
            self.assertEqual(launcher.restart_workflow("team", False, False), [])
        start.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_restart_does_not_start_service_when_unrelated_port_remains(self):
        with patch.object(launcher, "ROOT", self.root), \
             patch.object(launcher.runtime_control, "stop_existing", return_value=[]), \
             patch.object(launcher, "port_in_use", return_value=True), \
             patch.object(launcher, "start_team_server") as start:
            with self.assertRaises(RuntimeError):
                launcher.restart_workflow("team", False, True)
        start.assert_not_called()

    def test_tunnel_failure_stops_only_tunnel_processes(self):
        with patch.object(launcher, "ROOT", self.root), \
             patch.object(launcher.runtime_control, "stop_existing", return_value=[]) as stop, \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)), \
             patch.object(launcher, "wait_for_service"), \
             patch.object(launcher, "start_tunnel", return_value=_FakeProcess(654)), \
             patch.object(launcher, "wait_for_tunnel", side_effect=RuntimeError("no url")), \
             patch.object(launcher.runtime_control, "write_pid"):
            with self.assertRaises(launcher.PublicRestartError):
                launcher.restart_workflow("team", False, True)
        self.assertEqual(stop.call_args_list[1].kwargs["roles"], {"tunnel", "cloudflared"})
        self.assertEqual(launcher.read_restart_state(self.root)["state"], "local_ready")

    def test_restart_budget_covers_rate_limit_retries_and_public_health_check(self):
        local_start_budget = 12 + 12
        tunnel_attempts_budget = 4 * 25 + sum(tunnel.BACKOFF_SECONDS)
        public_health_budget = 30
        self.assertGreaterEqual(
            launcher.RESTART_SECONDS,
            local_start_budget + tunnel_attempts_budget + public_health_budget,
            "公网地址在退避重试后才返回时，仍须保留公网健康检查时间",
        )

    def test_tunnel_console_output_is_saved_for_failure_diagnosis(self):
        process = _FakeProcess(654)
        with patch.object(launcher, "ROOT", self.root), \
             patch.object(launcher.subprocess, "Popen", return_value=process) as popen:
            self.assertIs(launcher.start_tunnel(console=False, deadline=123.0, nonce="new-instance"), process)
        self.assertEqual(Path(popen.call_args.kwargs["stdout"].name), self.root / "tunnel-launch.log")
        self.assertIs(popen.call_args.kwargs["stderr"], launcher.subprocess.STDOUT)

    def test_restart_shares_one_deadline_for_tunnel_and_bundle(self):
        clock = unittest.mock.MagicMock()
        clock.now = 100.0
        ready_deadline = 100.0 + launcher.RESTART_SECONDS - 4

        def pending(_process, deadline):
            self.assertEqual(deadline, ready_deadline)
            clock.now = deadline
            raise RuntimeError("timeout")

        with patch.object(launcher, "ROOT", self.root), \
             patch.object(launcher.time, "monotonic", side_effect=lambda: clock.now), \
             patch.object(launcher.runtime_control, "stop_existing") as stop, \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)), \
             patch.object(launcher, "wait_for_service"), \
             patch.object(launcher, "start_tunnel", return_value=_FakeProcess(654)) as start, \
             patch.object(launcher, "wait_for_tunnel", side_effect=pending):
            with self.assertRaises(launcher.PublicRestartError):
                launcher.restart_workflow("team", False, True)
        self.assertEqual(start.call_args.kwargs["deadline"], ready_deadline)
        self.assertEqual(stop.call_args.kwargs["deadline"], 100.0 + launcher.RESTART_SECONDS)

    def test_shutdown_stops_current_project_before_clearing_runtime_access(self):
        events = []
        paths = [self.root / name for name in ("tunnel.url", "tunnel.log", "current_access.txt")]
        paths += [self.root / ".runtime" / f"{role}.pid" for role in ("service", "tunnel", "cloudflared")]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("runtime-only", encoding="utf-8")

        def stop(root):
            events.append("stop")
            self.assertEqual(root, self.root)
            self.assertTrue(all(path.exists() for path in paths))
            return [12, 13]

        with patch.object(launcher.runtime_control, "stop_existing", side_effect=stop):
            self.assertEqual(launcher.shutdown_workflow(self.root), [12, 13])
        self.assertEqual(events, ["stop"])
        self.assertTrue(all(not path.exists() for path in paths))

    def test_shutdown_failure_preserves_access_and_runtime_records(self):
        paths = [self.root / name for name in ("tunnel.url", "tunnel.log", "current_access.txt")]
        paths += [self.root / ".runtime" / f"{role}.pid" for role in ("service", "tunnel", "cloudflared")]
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("runtime-only", encoding="utf-8")
        with patch.object(launcher.runtime_control, "stop_existing", side_effect=RuntimeError("busy")):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                launcher.shutdown_workflow(self.root)
        self.assertTrue(all(path.exists() for path in paths))

    def test_launcher_has_distinct_complete_shutdown_and_keep_running_actions(self):
        widgets = [(launcher.tk, name) for name in ("Tk", "StringVar", "BooleanVar", "Text")] + [
            (launcher.ttk, name)
            for name in ("Frame", "Label", "Radiobutton", "Checkbutton", "Button")
        ]
        patches = [patch.object(owner, name) for owner, name in widgets]
        patches.append(patch.object(launcher, "restore_access_lines", return_value=[]))
        for item in patches:
            item.start()
        try:
            app = launcher.LauncherApp()
            button_calls = list(launcher.ttk.Button.call_args_list)
            labels = [call.kwargs.get("text") for call in button_calls]
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertTrue(hasattr(app, "shutdown_btn"))
        self.assertTrue(hasattr(app, "keep_running_btn"))
        self.assertIn("拉取最新代码", labels)
        self.assertIn("完全关闭并退出", labels)
        self.assertIn("后台运行", labels)
        parents = {call.kwargs.get("text"): call.args[0]
                   for call in button_calls
                   if call.kwargs.get("text") in ("完全重启", "完全关闭并退出", "后台运行")}
        self.assertEqual(len(parents), 3)
        self.assertEqual(len({id(parent) for parent in parents.values()}), 1)

    def test_restart_success_describes_tunnel_lifetime_instead_of_thirty_minutes(self):
        class FakeLabel:
            def config(self, **kwargs):
                self.kwargs = kwargs

        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.launch_btn = FakeLabel()
        app.update_btn = FakeLabel()
        app.shutdown_btn = FakeLabel()
        app.status = FakeLabel()
        app._show_access_lines = lambda lines: None
        app._restart_succeeded([f"域名：{self.url}"], True)
        self.assertIn("当前隧道周期", app.status.kwargs["text"])
        self.assertIn("最长 5 天", app.status.kwargs["text"])
        self.assertNotIn("30 分钟", app.status.kwargs["text"])

    def test_access_display_prefers_fixed_entry_and_identifies_current_tunnel(self):
        lines = [f"域名：{self.url}", *[f"{n}：{c}" for n, c in sorted(self.codes.items())]]
        displayed = launcher.display_access_lines(lines)
        self.assertEqual(
            displayed[0],
            f"域名：https://spark-program-workbench.netlify.app（当前隧道：{self.url}）",
        )
        self.assertEqual(displayed[1:], lines[1:])

    def test_copy_access_copies_exactly_five_lines_without_exposing_status(self):
        class FakeRoot:
            def clipboard_clear(self):
                self.clipboard = ""

            def clipboard_append(self, value):
                self.clipboard += value

            def update(self):
                pass

        class FakeLabel:
            def config(self, **kwargs):
                self.kwargs = kwargs

        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.access_lines = [f"域名：{self.url}", *[f"{n}：{c}" for n, c in sorted(self.codes.items())]]
        app.root = FakeRoot()
        app.status = FakeLabel()
        app.copy_access()
        expected = [f"域名：https://spark-program-workbench.netlify.app（当前隧道：{self.url}）",
                    *app.access_lines[1:]]
        self.assertEqual(app.root.clipboard, "\n".join(expected))
        self.assertEqual(len(app.root.clipboard.splitlines()), 5)
        self.assertNotIn(app.root.clipboard, str(app.status.kwargs))


class RefreshMemberButtonTests(unittest.TestCase):
    def _app(self):
        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.access_lines = ["域名：https://review.trycloudflare.com",
                            "hanssen：AAAA-AAAA-AAAA-AAAA",
                            "zz_tovarishch：BBBB-BBBB-BBBB-BBBB"]
        app.shown = []
        app._show_access_lines = app.shown.append
        app._log_exception = lambda: None

        class FakeLabel:
            def config(self, **kwargs):
                self.kwargs = kwargs

        app.status = FakeLabel()
        app.root = None
        return app

    def test_refresh_code_replaces_only_that_members_line(self):
        app = self._app()
        with patch.object(launcher.messagebox, "askyesno", return_value=True), \
             patch("spark_web.access_codes.refresh_member",
                   return_value={"code": "CCCC-CCCC-CCCC-CCCC"}) as refresh, \
             patch("spark_web.storage.Store"):
            launcher.LauncherApp.refresh_code(app, "hanssen")
        self.assertEqual(refresh.call_args.args[0], "hanssen")
        self.assertEqual(refresh.call_args.args[1], "https://review.trycloudflare.com")
        self.assertEqual(app.shown[-1], ["域名：https://review.trycloudflare.com",
                                         "hanssen：CCCC-CCCC-CCCC-CCCC",
                                         "zz_tovarishch：BBBB-BBBB-BBBB-BBBB"])
        self.assertIn("其他成员无需更换", app.status.kwargs["text"])

    def test_refresh_code_cancel_keeps_existing_lines(self):
        app = self._app()
        with patch.object(launcher.messagebox, "askyesno", return_value=False), \
             patch("spark_web.access_codes.refresh_member") as refresh:
            launcher.LauncherApp.refresh_code(app, "hanssen")
        refresh.assert_not_called()
        self.assertEqual(app.shown, [])

    def test_refresh_code_failure_keeps_existing_lines(self):
        app = self._app()
        with patch.object(launcher.messagebox, "askyesno", return_value=True), \
             patch.object(launcher.messagebox, "showerror") as error, \
             patch("spark_web.access_codes.refresh_member", side_effect=ValueError("域名不一致")), \
             patch("spark_web.storage.Store"):
            launcher.LauncherApp.refresh_code(app, "hanssen")
        self.assertEqual(app.shown, [])
        error.assert_called_once()


class RestartStateTests(unittest.TestCase):
    def test_launcher_choice_overrides_environment_team_mode(self):
        with patch.object(launcher.subprocess, "Popen") as popen:
            launcher.start_team_server(open_page=False, console=False)
            self.assertEqual(popen.call_args.kwargs["env"]["SPARK_TEAM_MODE"], "1")
            args = popen.call_args.args[0]
            self.assertEqual(args[args.index("--runtime-file") + 1],
                             str(launcher.runtime_control.team_runtime_path(launcher.ROOT)))
            launcher.start_local_server(open_page=False, console=False)
            self.assertEqual(popen.call_args.kwargs["env"]["SPARK_TEAM_MODE"], "0")

    def test_local_tunnel_rejected_before_stopping_existing_service(self):
        with patch.object(launcher.runtime_control, "stop_existing") as stop, \
             patch.object(launcher, "write_restart_state") as write_state:
            with self.assertRaisesRegex(ValueError, "公网隧道需要启用团队服务"):
                launcher.restart_workflow("local", False, True)
        stop.assert_not_called()
        write_state.assert_not_called()

    def test_atomic_state_and_live_owner(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher.write_restart_state("restarting", root=root, owner_pid=123)
            state = launcher.read_restart_state(root)
            self.assertEqual(state["state"], "restarting")
            self.assertEqual(state["owner_pid"], 123)
            self.assertFalse((root / ".runtime" / "launcher-restart.tmp").exists())
            with patch.object(launcher.runtime_control, "list_processes",
                              return_value=[SimpleNamespace(pid=123)]):
                self.assertTrue(launcher.restart_in_progress(root))
            with patch.object(launcher.runtime_control, "list_processes", return_value=[]):
                self.assertFalse(launcher.restart_in_progress(root))

    def test_closed_ui_worker_still_finishes_without_tk_callback(self):
        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.ui_alive = False
        app.root = unittest.mock.MagicMock()
        with patch.object(launcher, "restart_workflow", return_value=[]):
            app._restart_worker("team", False, False)
        app.root.after.assert_not_called()

    def test_launch_uses_non_daemon_thread(self):
        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.notion_first = unittest.mock.MagicMock()
        app.notion_first.get.return_value = False
        app.launch_btn = unittest.mock.MagicMock()
        app.update_btn = unittest.mock.MagicMock()
        app.shutdown_btn = unittest.mock.MagicMock()
        app.copy_btn = unittest.mock.MagicMock()
        app.status = unittest.mock.MagicMock()
        app._show_access_lines = unittest.mock.MagicMock()
        app.mode = unittest.mock.MagicMock()
        app.mode.get.return_value = "team"
        app.open_page = unittest.mock.MagicMock()
        app.open_page.get.return_value = True
        app.tunnel = unittest.mock.MagicMock()
        app.tunnel.get.return_value = True
        with patch.object(launcher.threading, "Thread") as thread_type:
            app.launch()
        app.update_btn.config.assert_called_with(state="disabled")
        self.assertFalse(thread_type.call_args.kwargs["daemon"])
        thread_type.return_value.start.assert_called_once_with()

    def test_workflow_records_ready_and_failed_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launcher, "ROOT", root), \
                 patch.object(launcher.runtime_control, "stop_existing", return_value=[]), \
                 patch.object(launcher, "port_in_use", return_value=False), \
                 patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)), \
                 patch.object(launcher, "wait_for_service"), \
                 patch.object(launcher.runtime_control, "write_pid"), \
                 patch.object(launcher, "write_restart_state") as write_state:
                self.assertEqual(launcher.restart_workflow("team", False, False), [])
            self.assertEqual(write_state.call_args_list[0],
                             unittest.mock.call("restarting", root=root))
            self.assertEqual(write_state.call_args_list[-1],
                             unittest.mock.call("ready", root=root))

            with patch.object(launcher, "ROOT", root), \
                 patch.object(launcher, "port_in_use", return_value=True), \
                 patch.object(launcher, "write_restart_state") as write_state:
                with self.assertRaisesRegex(RuntimeError, "仍被其他程序占用"):
                    launcher.restart_workflow("team", False, False)
            self.assertEqual(write_state.call_args_list[-1].args[:2], ("failed", root))
            self.assertIn("仍被其他程序占用", write_state.call_args_list[-1].kwargs["error"])

    def _polling_app(self):
        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.ui_alive = True
        app.launch_btn = unittest.mock.MagicMock()
        app.update_btn = unittest.mock.MagicMock()
        app.shutdown_btn = unittest.mock.MagicMock()
        app.status = unittest.mock.MagicMock()
        app.root = unittest.mock.MagicMock()
        app._show_access_lines = unittest.mock.MagicMock()
        return app

    def test_new_launcher_waits_then_recovers_same_access_lines(self):
        app = self._polling_app()
        lines = ["域名：https://new.trycloudflare.com"]
        with patch.object(launcher, "restore_access_lines", side_effect=[[], lines]), \
             patch.object(launcher, "read_restart_state",
                          return_value={"state": "restarting", "owner_pid": 123}), \
             patch.object(launcher, "restart_owner_alive", return_value=True):
            app._poll_restart()
            app.root.after.assert_called_once_with(2000, app._poll_restart)
            app.launch_btn.config.assert_called_with(state="disabled")
            app.shutdown_btn.config.assert_called_with(state="disabled")
            app._poll_restart()
        app._show_access_lines.assert_called_once_with(lines)

    def test_polling_failure_or_dead_owner_allows_retry_without_old_secrets(self):
        for state in ({"state": "failed", "owner_pid": 123},
                      {"state": "restarting", "owner_pid": 123}):
            with self.subTest(state=state):
                app = self._polling_app()
                with patch.object(launcher, "restore_access_lines", return_value=[]), \
                     patch.object(launcher, "read_restart_state", return_value=state), \
                     patch.object(launcher, "restart_owner_alive", return_value=False):
                    app._poll_restart()
                app.launch_btn.config.assert_called_with(state="normal")
                app.shutdown_btn.config.assert_called_with(state="normal")
                app._show_access_lines.assert_not_called()
                app.root.after.assert_not_called()


class CodeUpdateTests(unittest.TestCase):
    def setUp(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.upstream = parent / "upstream"
        self.root = parent / "workbench"
        self.upstream.mkdir()
        self.git(self.upstream, "init", "-b", "main")
        (self.upstream / "service.py").write_text("old service\n")
        (self.upstream / "local.txt").write_text("default\n")
        (self.upstream / ".gitignore").write_text(".env\n.runtime/\n"
                                                  "current_access.txt\ntunnel.url\nspark_workbench.db\n")
        self.git(self.upstream, "add", ".")
        self.git(self.upstream, "commit", "-m", "Initial workbench")
        self.git(parent, "clone", str(self.upstream), str(self.root))
        self.previous = self.git(self.root, "rev-parse", "HEAD")
        self.enterContext(patch.object(launcher, "ROOT", self.root))

    @staticmethod
    def git(root, *args):
        return subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def upstream_update(self):
        (self.upstream / "service.py").write_text("new service\n")
        self.git(self.upstream, "commit", "-am", "Update service")
        return self.git(self.upstream, "rev-parse", "HEAD")

    def test_preserves_staged_unstaged_and_access_files_and_restarts_only_service(self):
        latest = self.upstream_update()
        local_file = self.root / "local.txt"
        local_file.write_text("staged change\n")
        self.git(self.root, "add", "local.txt")
        local_file.write_text("unstaged change\n")
        user_file = self.root / "notes.txt"
        user_file.write_text("local notes\n")
        url = "https://review.trycloudflare.com"
        local_data = {name: f"unchanged {name}\n".encode() for name in
                      (".env", "tunnel.url", "current_access.txt", "spark_workbench.db")}
        local_data["tunnel.url"] = (url + "\n").encode()
        for name, value in local_data.items():
            (self.root / name).write_bytes(value)
        for role in ("tunnel", "cloudflared", "keepalive"):
            launcher.runtime_control.write_pid(role, 321, self.root)

        old_service = launcher.WorkbenchInstance("team", frozenset({123}), "old")
        new_service = launcher.WorkbenchInstance("team", frozenset({124}), "new")
        with patch.object(launcher, "running_workbench", side_effect=[old_service, new_service]), \
             patch.object(launcher.runtime_control, "stop_existing") as stop, \
             patch.object(launcher.runtime_control, "find_project_processes",
                          return_value=[SimpleNamespace(pid=321), SimpleNamespace(pid=322)]) as find, \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_workbench", return_value="new") as start, \
             patch.object(launcher, "start_tunnel") as tunnel, \
             patch.object(launcher, "start_keepalive") as keepalive, \
             patch.object(launcher.runtime_control, "public_workbench_ready", return_value=True) as public:
            result = launcher.update_code_workflow()
            self.assertIn(latest[:7], result)
            self.assertIn("公网已连到新服务", result)
        self.assertEqual(find.call_count, 2)
        self.assertEqual(find.call_args.kwargs["roles"], {"tunnel", "cloudflared", "keepalive"})
        self.assertEqual(public.call_args.args[:2], (url, "new"))

        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), latest)
        self.assertEqual((self.root / "service.py").read_text(), "new service\n")
        self.assertEqual(self.git(self.root, "show", ":local.txt"), "staged change")
        self.assertEqual(local_file.read_text(), "unstaged change\n")
        self.assertEqual(user_file.read_text(), "local notes\n")
        self.assertEqual({name: (self.root / name).read_bytes() for name in local_data}, local_data)
        self.assertEqual(stop.call_args.args, (self.root,))
        self.assertEqual(stop.call_args.kwargs["roles"], {"service"})
        self.assertEqual(start.call_args.args[:2], ("team", False))
        for role in ("tunnel", "cloudflared", "keepalive"):
            self.assertEqual((self.root / ".runtime" / f"{role}.pid").read_text(), "321\n")
        tunnel.assert_not_called()
        keepalive.assert_not_called()

    def test_conflicting_local_edit_keeps_service_running_and_does_not_advance_head(self):
        self.upstream_update()
        local_file = self.root / "service.py"
        local_file.write_text("local service\n")
        with patch.object(launcher, "running_workbench",
                          return_value=launcher.WorkbenchInstance("team", frozenset({123}), "old")), \
             patch.object(launcher.runtime_control, "stop_existing") as stop:
            with self.assertRaisesRegex(RuntimeError, "与上游重叠"):
                launcher.update_code_workflow()
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.previous)
        self.assertEqual(local_file.read_text(), "local service\n")
        stop.assert_not_called()

    def test_failed_start_rolls_back_and_restarts_previous_service_in_same_mode(self):
        self.upstream_update()
        (self.root / "local.txt").write_text("staged change\n")
        self.git(self.root, "add", "local.txt")
        observed = []

        def start(mode, open_page, _deadline):
            observed.append((mode, open_page, (self.root / "service.py").read_text()))
            if len(observed) == 1:
                raise RuntimeError("start failed")

        with patch.object(launcher, "running_workbench",
                          side_effect=[launcher.WorkbenchInstance("local", frozenset({123}), "old"), None]), \
             patch.object(launcher.runtime_control, "stop_existing"), \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_workbench", side_effect=start):
            with self.assertRaisesRegex(RuntimeError, "已回退代码并恢复"):
                launcher.update_code_workflow()

        self.assertEqual(observed, [("local", False, "new service\n"), ("local", False, "old service\n")])
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), self.previous)
        self.assertEqual(self.git(self.root, "show", ":local.txt"), "staged change")

    def test_no_new_commits_does_not_check_or_restart_service(self):
        with patch.object(launcher, "running_workbench") as running:
            self.assertIn("无需更新", launcher.update_code_workflow())
        running.assert_not_called()

    def test_diverged_local_main_is_preserved(self):
        self.upstream_update()
        (self.root / "local.txt").write_text("committed local change\n")
        self.git(self.root, "commit", "-am", "Local work")
        local_head = self.git(self.root, "rev-parse", "HEAD")
        with patch.object(launcher, "running_workbench") as running:
            with self.assertRaisesRegex(RuntimeError, "都有独有提交"):
                launcher.update_code_workflow()
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), local_head)
        running.assert_not_called()

    def test_public_timeout_preserves_the_applied_update_and_running_service(self):
        latest = self.upstream_update()
        old = launcher.WorkbenchInstance("team", frozenset({123}), "old")
        new = launcher.WorkbenchInstance("team", frozenset({124}), "new")
        tunnel = launcher.TunnelSnapshot(frozenset({321}), "https://review.trycloudflare.com", b"same digest")

        with patch.object(launcher, "running_workbench", side_effect=[old, new]), \
             patch.object(launcher, "tunnel_snapshot", return_value=tunnel), \
             patch.object(launcher.runtime_control, "stop_existing") as stop, \
             patch.object(launcher, "port_in_use", return_value=False), \
             patch.object(launcher, "start_workbench", return_value="new") as start, \
             patch.object(launcher.runtime_control, "public_workbench_ready", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "后续验证未通过.*原公网地址"):
                launcher.update_code_workflow()
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD"), latest)
        stop.assert_called_once()
        start.assert_called_once()


class UpdateVerificationTests(unittest.TestCase):
    def test_changed_processes_address_or_key_file_are_reported(self):
        old = launcher.WorkbenchInstance("team", frozenset({123}), "old")
        new = launcher.WorkbenchInstance("team", frozenset({124}), "new")
        before = launcher.TunnelSnapshot(frozenset({321}), "https://review.trycloudflare.com", b"old digest")
        after = launcher.TunnelSnapshot(frozenset({322}), "https://next.trycloudflare.com", b"new digest")
        with patch.object(launcher, "running_workbench", return_value=new), \
             patch.object(launcher, "tunnel_snapshot", return_value=after), \
             patch.object(launcher.runtime_control, "public_workbench_ready") as public:
            with self.assertRaisesRegex(RuntimeError, "PID 已变化.*地址已变化.*SHA-256 已变化"):
                launcher.verify_updated_workbench(old, before, "new")
        public.assert_not_called()

    def test_old_service_pid_or_wrong_launch_nonce_fails_verification(self):
        old = launcher.WorkbenchInstance("team", frozenset({123}), "old")
        tunnel = launcher.TunnelSnapshot(frozenset(), "", None)
        for after in (old._replace(nonce="new"), old._replace(pids=frozenset({124}))):
            with self.subTest(after=after), patch.object(launcher, "running_workbench", return_value=after):
                with self.assertRaisesRegex(RuntimeError, "无法确认本机端口"):
                    launcher.verify_updated_workbench(old, tunnel, "new")

    def test_local_workbench_without_tunnel_skips_public_probe(self):
        old = launcher.WorkbenchInstance("local", frozenset({123}), "old")
        new = launcher.WorkbenchInstance("local", frozenset({124}), "new")
        tunnel = launcher.TunnelSnapshot(frozenset(), "", None)
        with patch.object(launcher, "running_workbench", return_value=new), \
             patch.object(launcher, "tunnel_snapshot", return_value=tunnel), \
             patch.object(launcher.runtime_control, "public_workbench_ready") as public:
            self.assertIn("跳过公网检查", launcher.verify_updated_workbench(old, tunnel, "new"))
        public.assert_not_called()


class PublicAutoLoginTests(unittest.TestCase):
    def setUp(self):
        self.url = "https://new.trycloudflare.com"
        self.lines = [
            f"域名：{self.url}",
            "hanssen：AAAA-AAAA-AAAA-AAAA",
            "xingtianchunyan：BBBB-BBBB-BBBB-BBBB",
            "yixiu.ckbfans.bit：CCCC-CCCC-CCCC-CCCC",
            "zz_tovarishch：DDDD-DDDD-DDDD-DDDD",
        ]

    def test_public_login_url_contains_only_selected_members_fragment_code(self):
        import urllib.parse
        link = launcher.public_login_url(self.url, self.lines)
        parsed = urllib.parse.urlparse(link)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "new.trycloudflare.com")
        self.assertEqual(parsed.query, "")
        self.assertEqual(urllib.parse.parse_qs(parsed.fragment)["access_code"],
                         ["BBBB-BBBB-BBBB-BBBB"])
        for code in ("AAAA-AAAA-AAAA-AAAA", "CCCC-CCCC-CCCC-CCCC", "DDDD-DDDD-DDDD-DDDD"):
            self.assertNotIn(code, link)

    def test_tunnel_browser_opens_public_only_after_keepalive(self):
        events = []
        service = _FakeProcess(321)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launcher, "ROOT", root), \
                 patch.object(launcher.runtime_control, "stop_existing", return_value=[]), \
                 patch.object(launcher, "port_in_use", return_value=False), \
                 patch.object(launcher, "start_team_server",
                              side_effect=lambda open_page, **kwargs: events.append(("service", open_page)) or service), \
                 patch.object(launcher, "wait_for_service"), \
                 patch.object(launcher, "start_tunnel", return_value=_FakeProcess(654)), \
                 patch.object(launcher, "wait_for_tunnel", return_value=self.lines), \
                 patch.object(launcher, "start_keepalive",
                              side_effect=lambda: events.append("keepalive") or _FakeProcess(999)), \
                 patch.object(launcher, "open_public_workbench",
                              side_effect=lambda url, lines: events.append("browser") or True) as open_public, \
                 patch.object(launcher.runtime_control, "write_pid"), \
                 patch.object(launcher, "write_restart_state"):
                self.assertEqual(launcher.restart_workflow("team", True, True), self.lines)
        self.assertEqual(events[0], ("service", False))
        self.assertEqual(events[-2:], ["keepalive", "browser"])
        open_public.assert_called_once_with(self.url, self.lines)

    def test_no_browser_or_no_tunnel_preserves_existing_behavior(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            common = [patch.object(launcher, "ROOT", root),
                      patch.object(launcher.runtime_control, "stop_existing", return_value=[]),
                      patch.object(launcher, "port_in_use", return_value=False),
                      patch.object(launcher, "wait_for_service"),
                      patch.object(launcher.runtime_control, "write_pid"),
                      patch.object(launcher, "write_restart_state")]
            for item in common:
                item.start()
            try:
                with patch.object(launcher, "open_public_workbench") as open_public:
                    with patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)) as start:
                        self.assertEqual(launcher.restart_workflow("team", True, False), [])
                    start.assert_called_once_with(open_page=True, nonce=unittest.mock.ANY)
                    open_public.assert_not_called()

                    with patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)), \
                         patch.object(launcher, "start_tunnel", return_value=_FakeProcess(654)), \
                         patch.object(launcher, "wait_for_tunnel", return_value=self.lines), \
                         patch.object(launcher, "start_keepalive", return_value=_FakeProcess(999)):
                        self.assertEqual(launcher.restart_workflow("team", False, True), self.lines)
                    open_public.assert_not_called()
            finally:
                for item in reversed(common):
                    item.stop()

    def test_browser_failure_does_not_fail_restart_or_record_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launcher, "ROOT", root), \
                 patch.object(launcher.runtime_control, "stop_existing", return_value=[]), \
                 patch.object(launcher, "port_in_use", return_value=False), \
                 patch.object(launcher, "start_team_server", return_value=_FakeProcess(321)), \
                 patch.object(launcher, "wait_for_service"), \
                 patch.object(launcher, "start_tunnel", return_value=_FakeProcess(654)), \
                 patch.object(launcher, "wait_for_tunnel", return_value=self.lines), \
                 patch.object(launcher, "start_keepalive", return_value=_FakeProcess(999)), \
                 patch.object(launcher, "open_public_workbench",
                              side_effect=RuntimeError("BBBB-BBBB-BBBB-BBBB")), \
                 patch.object(launcher.runtime_control, "write_pid"), \
                 patch.object(launcher, "write_restart_state") as write_state:
                self.assertEqual(launcher.restart_workflow("team", True, True), self.lines)
            self.assertEqual(write_state.call_args_list[-1],
                             unittest.mock.call("ready", root=root))
            self.assertNotIn("BBBB-BBBB-BBBB-BBBB", (root / "launcher.log").read_text(encoding="utf-8"))


class QuickTunnelRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [patch.object(tunnel, "LOG", root / "tunnel.log"),
                        patch.object(tunnel, "URL_FILE", root / "tunnel.url"),
                        patch.object(tunnel.runtime_control, "write_pid"),
                        patch.object(tunnel.runtime_control, "clear_pid")]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.tmp.cleanup()

    class FakeProcess:
        def __init__(self, behavior):
            self.behavior = behavior
            self.pid = 4321
            self.terminated = False

        def poll(self):
            return 1 if self.behavior == "fail" else None

        def terminate(self):
            self.terminated = True

    def _popen(self, behaviors, calls):
        def factory(_args, cwd=None):
            behavior = behaviors[min(len(calls), len(behaviors) - 1)]
            process = self.FakeProcess(behavior)
            calls.append(process)
            if behavior == "fail":
                tunnel.LOG.write_text("quick tunnel provisioning failed with status 429\n",
                                      encoding="utf-8")
            else:
                tunnel.LOG.write_text("https://abc-def.trycloudflare.com\n", encoding="utf-8")
            return process
        return factory

    def test_429_failure_retries_with_backoff_then_succeeds(self):
        calls, sleeps = [], []
        process, url = tunnel.launch_quick_tunnel(
            popen=self._popen(["fail", "ok"], calls), sleep=sleeps.append)
        self.assertEqual(url, "https://abc-def.trycloudflare.com")
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0].terminated)
        self.assertFalse(calls[1].terminated)
        self.assertEqual(sleeps, [15])

    def test_persistent_429_raises_clear_rate_limit_error(self):
        calls, sleeps = [], []
        with self.assertRaisesRegex(RuntimeError, "429"):
            tunnel.launch_quick_tunnel(
                popen=self._popen(["fail"], calls), sleep=sleeps.append, attempts=2)
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(process.terminated for process in calls))
        self.assertEqual(sleeps, [15])

    def test_restart_deadline_skips_backoff_when_no_retry_can_fit(self):
        calls, sleeps = [], []
        with patch.object(tunnel.time, "monotonic", return_value=100):
            with self.assertRaisesRegex(RuntimeError, "429"):
                tunnel.launch_quick_tunnel(popen=self._popen(["fail"], calls),
                                            sleep=sleeps.append, attempts=4, deadline=110)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].terminated)
        self.assertEqual(sleeps, [])

    def test_slow_success_waits_for_url_without_retry(self):
        calls, sleeps = [], []

        def slow_popen(_args, cwd=None):
            process = self.FakeProcess("ok")
            calls.append(process)
            tunnel.LOG.write_text("", encoding="utf-8")
            return process

        def fake_sleep(seconds):
            sleeps.append(seconds)
            if seconds == 2:
                tunnel.LOG.write_text("https://slow-one.trycloudflare.com\n", encoding="utf-8")

        process, url = tunnel.launch_quick_tunnel(popen=slow_popen, sleep=fake_sleep)
        self.assertEqual(url, "https://slow-one.trycloudflare.com")
        self.assertEqual(len(calls), 1)
        self.assertIn(2, sleeps)


if __name__ == "__main__":
    unittest.main()
