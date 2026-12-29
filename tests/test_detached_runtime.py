"""Start the real backend without any integration files, network, or credentials."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from spark_web import server

ROOT = Path(__file__).resolve().parents[1]


class DetachedRuntime(unittest.TestCase):
    def test_disabled_and_missing_config(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            shutil.copytree(ROOT / "spark_web", root / "spark_web",
                            ignore=shutil.ignore_patterns("static", "__pycache__", "*.cjs"))
            for mode in ("legacy", "off"):
                if mode == "off":
                    (root / "notion_workspace.json").write_text("invalid config must not be loaded")
                env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
                env.update(SPARK_DATA_DIR=name, NOTION_TOKEN="disabled", SPARK_NOTION_MODE=mode)
                subprocess.run([sys.executable, "-B", "-c", """
import sys
def deny(event, args):
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
        raise RuntimeError("unexpected I/O")
sys.addaudithook(deny)
from spark_web import server, mcp_tools
assert not server.NOTION_ENABLED and not server.NOTION_TOKEN and not server.WORKSPACE
store = server.STORE
with store.transaction() as conn:
    for step in ("dashboard","project_list","fund_pool","contacts"):
        conn.execute("INSERT OR IGNORE INTO tasks(topic_id,title,automation_step,created_at) VALUES('77',?,?,'now')",(step,step))
state = store.list_state()
assert len(state["tasks"]) == 1 and state['tasks'][0]['automation_step'] == "contacts"
assert len(store.query('SELECT * FROM tasks')) == 4, store.query("select id,automation_step from tasks")
tools = {}
mcp_tools.register_tools(lambda fn: tools.setdefault(fn.__name__, fn))
with store.read_snapshot() as conn:
    rows = str(tools['list_tasks'](conn, {}))
    assert ('contacts' in rows) == (not state['tasks'][0]['done']) and 'dashboard' not in rows
from spark_web import legacy
legacy._atomic_json(legacy.DATA_PATH, {"notion_tasks_created":["99","88"]})
assert store.update_task(state['tasks'][0]['id'], {'done': True})['done']
assert not store.query('SELECT * FROM sync_jobs')
store.export_legacy_status()
history = legacy.read_task_data(legacy.DATA_PATH)
assert history['notion_tasks_created'] == ["99","88"] and "notion_sync_jobs" not in history
"""], cwd=root, env=env, check=True, timeout=30)

    def test_old_tabs_and_public_proxy_cannot_bypass_switch(self):
        with patch.object(server, "NOTION_ENABLED", False):
            for path in ("/api/jobs/dismiss", "/api/notion/test", "/api/notion/preview-table",
                         "/api/chain/scan-main", "/api/chain/apply-multisig",
                         "/api/project-tracking/sync-funding", "/api/project-tracking/import-notion",
                         "/notion-view", "/_notion/asset", "/api/v3/test", "/"+"a"*32):
                for method in (server.Handler._get, server.Handler.do_POST):
                    h = Mock(path=path)
                    method(h)
                    self.assertEqual(h.json.call_args.args[0], 409)
                    h._proxy_notion.assert_not_called()
                    h._proxy_notion_prefix.assert_not_called()
            self.assertFalse(server._disabled_integration('/api/committee-tasks'))
            h = Mock(path="/api/example-" + "a"*32)
            server.Handler._get(h)
            h._proxy_notion.assert_not_called()
