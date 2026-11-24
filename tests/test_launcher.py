from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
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

    def wait(self):
        return 0

    def terminate(self):
        self.terminated = True


class TunnelAccessTests(unittest.TestCase):
    def test_tunnel_refuses_to_start_without_persistent_shared_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = _FakeTunnelProcess()
            with patch.object(tunnel, "ROOT", root), \
                 patch.object(tunnel, "LOG", root / "tunnel.log"), \
                 patch.object(tunnel, "URL_FILE", root / "tunnel.url"), \
                 patch.object(tunnel.config, "setting", return_value=""), \
                 patch.object(tunnel.subprocess, "Popen", return_value=process) as popen:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(tunnel.main(), 1)
            popen.assert_not_called()
            self.assertIn("SPARK_SESSION_SECRET", output.getvalue())

    def test_tunnel_updates_origin_and_issues_codes_without_printing_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / "tunnel.log"
            url = "https://review.trycloudflare.com"
            process = _FakeTunnelProcess()
            distribution = root / "current_access.txt"

            def write_url_log(_seconds):
                log.write_text(json.dumps({"message": f"Visit {url}"}), encoding="utf-8")

            with patch.object(tunnel, "ROOT", root), \
                 patch.object(tunnel, "LOG", log), \
                 patch.object(tunnel, "URL_FILE", root / "tunnel.url"), \
                 patch.object(tunnel.subprocess, "Popen", return_value=process), \
                 patch.object(tunnel.time, "sleep", side_effect=write_url_log), \
                 patch.object(tunnel.config, "update_https_origin") as update_origin, \
                 patch.object(tunnel.access_codes, "issue_batch", return_value={
                     "path": distribution, "codes": {"hanssen": "SECRET-DO-NOT-PRINT"},
                 }) as issue:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(tunnel.main(), 0)
            update_origin.assert_called_once_with(url)
            issue.assert_called_once()
            self.assertNotIn("SECRET-DO-NOT-PRINT", output.getvalue())
            self.assertIn(str(distribution), output.getvalue())
            self.assertEqual((root / "tunnel.url").read_text(encoding="utf-8").strip(), url)


if __name__ == "__main__":
    unittest.main()
