"""Check the Windows launcher without a GUI, credentials or live services."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
loader = SourceFileLoader("standalone_launcher", str(ROOT / "spark_launcher.pyw"))
launcher = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(launcher)


class StandaloneLauncher(unittest.TestCase):
    def make_app(self, enabled):
        self.enterContext(patch.object(launcher.config, "NOTION_ENABLED", enabled))
        self.enterContext(patch.dict(os.environ, PYTHONUTF8="1"))
        self.enterContext(patch.object(launcher, "tk"))
        widgets = self.enterContext(patch.object(launcher, "ttk"))
        self.enterContext(patch.object(launcher, "restore_access_lines", return_value=[]))
        self.enterContext(patch.object(launcher.LauncherApp, "_poll_restart"))
        app = launcher.LauncherApp()
        labels = [call.kwargs["text"] for call in widgets.Checkbutton.call_args_list]
        self.assertEqual(any("Notion" in label for label in labels), enabled)
        return app

    def test_disabled_ignores_stale_checkbox_and_starts_normally(self):
        app = self.make_app(False)
        app.notion_first.get.return_value = True
        with patch.object(launcher.simpledialog, "askstring") as prompt, \
                patch.object(launcher.threading, "Thread") as thread:
            self.assertFalse(launcher.run_notion_setup())
            app.launch()
            prompt.assert_not_called()
            thread.return_value.start.assert_called_once_with()

    def test_legacy_setup_still_respects_cancel(self):
        app = self.make_app(True)
        app.notion_first.get.return_value = True
        with patch.object(launcher.simpledialog, "askstring", return_value=None) as prompt, \
                patch.object(launcher.threading, "Thread") as thread:
            app.launch()
            prompt.assert_called_once()
            thread.assert_not_called()

    def test_setup_without_connector_never_prompts_or_touches_data(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            package = root / "spark_web"
            package.mkdir()
            for filename in ("__init__.py", "config.py", "setup.py"):
                shutil.copyfile(ROOT / "spark_web" / filename, package / filename)
            original = b"NOTION_TOKEN=unused-fixture\n"
            (root / ".env").write_bytes(original)
            env = {key: os.environ[key] for key in ("PATH", "LANG", "SYSTEMROOT") if key in os.environ}
            for mode in ("legacy", "off"):
                if mode == "off":
                    (root / "notion_workspace.json").write_text("invalid config", encoding="utf-8")
                result = subprocess.run(
                    [sys.executable, "-B", "-m", "spark_web.setup"], cwd=root,
                    env=dict(env, SPARK_DATA_DIR=name, SPARK_NOTION_MODE=mode, PYTHONUTF8="1"),
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stderr.decode().strip(), "已停用 Notion 集成")
                self.assertFalse(result.stdout)
                self.assertEqual((root / ".env").read_bytes(), original)
                self.assertFalse((root / "setup-notion.log").exists())
