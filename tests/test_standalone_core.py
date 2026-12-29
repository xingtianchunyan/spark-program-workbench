"""Minimal runtime checks with optional integration modules physically absent."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = ("notion.py", "notion_preview.py", "notion_confirmation.py", "workflows.py")
PROBE = """
import io, sys
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0, str(Path.cwd()))
attempts = []
def guard(event, args):
    if event.startswith("socket.") or event in ("subprocess.Popen", "os.system"):
        attempts.append(event)
        raise RuntimeError("unexpected external I/O")
sys.addaudithook(guard)
from spark_web import server, config, mcp_tools, decision_store, project_tracking
from spark_web import archive_fields, fund_ledger, workflow_input
assert not config.NOTION_ENABLED and not server.WORKSPACE and not server.NOTION_TOKEN
assert not config.AUTO_NOTION
try:
    server.fetch_notion("archived")
except PermissionError:
    pass
else:
    raise AssertionError("retired proxy unexpectedly enabled")
assert not any(name in sys.modules for name in ('spark_web.'+s for s in sys.argv[1:]))
store = server.STORE
decision_store.initialize(store)
with store.read_snapshot() as conn:
    assert fund_ledger.validate(conn) == []
    tools = {}
    mcp_tools.register_tools(lambda fn: tools.setdefault(fn.__name__,fn))
    tools["list_tasks"](conn,{})
handler = object.__new__(server.Handler)
handler.client_address = ("127.0.0.1", 8000)
handler.headers = {"Host": "127.0.0.1"}
def request(path, expected, method="GET"):
    handler.path = path
    handler.json = Mock()
    handler.command = method
    handler.rfile = io.BytesIO(b"{}")
    handler.do_GET() if method == "GET" else handler.do_POST()
    handler.json.assert_called_once()
    status, data = handler.json.call_args.args
    assert status == expected, (path,status)
    return data
assert request("/api/workbench",200)["config"]["notion_enabled"] is False
health = request("/api/health", 200)
assert health["ok"] and not health["notion_enabled"] and not health["notion_configured"]
request("/api/committee-tasks?contract=v1",403)
server.legacy.set_forum_binding("hanssen")
assert "tasks" in request("/api/committee-tasks?contract=v1",200)
for path in ("overview","alerts"):
    assert request("/api/funds/"+path,200)["state"] == "not_imported"
for path in ("/api/notion/preview","/api/notion/test","/api/notion/plan","/api/jobs/dismiss",
             "/api/chain/scan-main","/api/project-tracking/sync-funding","/notion-view/abc",
             "/api/project-tracking/import-zip", "/api/project-tracking/import-notion",
             "/api/v3/loadCachedPageChunkV2", "/_notion/static.js"):
    for method in ("GET","POST"):
        assert request(path,409,method)["integration_disabled"]
assert project_tracking.property_value({"properties":{"a":{"type":"number","number":0}}},"a")==0
assert archive_fields.values_match("1,200 CKB","1200.00 CKB")
assert not archive_fields.values_match("1,200 CKB","1200 USD")
assert workflow_input.payload_from_json(b'{"id":7}') == {"id":7}
try:
    workflow_input.payload_from_json(b'[]')
except workflow_input.WorkflowInputError:
    pass
else:
    raise AssertionError("array accepted")
result = dict(errors=[],new_projects=[],transitions=[])
server._sync_board("test",{"classified":{"in_progress":[],"pending":[],"spark_program":{}}},result)
assert result["intake"] == [] and not store.query("SELECT * FROM sync_jobs")
assert not attempts
assert not any(name in sys.modules for name in ('spark_web.'+s for s in sys.argv[1:]))
"""


class StandaloneCore(unittest.TestCase):
    def test_remove_connectors_and_files(self):
        for setting in (None, "legacy", "off", "unknown"):
            with self.subTest(setting=setting), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                shutil.copytree(ROOT / "spark_web", root / "spark_web",
                                ignore=shutil.ignore_patterns(*ADAPTERS, "static", "__pycache__", "*.cjs"))
                for name in ("spark_task_tracker.py", "build_knowledge_index.py", "build_precedents.py"):
                    shutil.copyfile(ROOT / name, root / name)
                if setting != "off":
                    (root / ".env").write_text("SPARK_NOTION_MODE=legacy\nNOTION_TOKEN=old\n", encoding="utf-8")
                    (root / "notion_workspace.json").write_bytes(b"corrupt file should not be read")
                    (root / "notion_preview.json").write_bytes(b"invalid")
                env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG") if k in os.environ}
                env.update(SPARK_DATA_DIR=tmp, NOTION_TOKEN="ignored", SPARK_NOTION_AUTO_EXECUTE="1")
                if setting is not None:
                    env["SPARK_NOTION_MODE"] = setting
                subprocess.run([sys.executable, "-IB", "-c", PROBE, *(Path(f).stem for f in ADAPTERS)],
                               cwd=root, env=env, check=True, timeout=30)

    def test_railway_build_excludes_the_retired_connectors(self):
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        for name in ("notion_workspace.json", "notion_preview.json", *("spark_web/" + f for f in ADAPTERS)):
            self.assertIn(name, ignored)
            self.assertNotIn("COPY " + name, docker)
        self.assertNotIn("mount=type=bind,source=.,target=/src", docker)

    def test_legacy_public_imports_share_validation_and_write_guard(self):
        from spark_web import archive_fields, integration_policy, notion, workflow_input, workflows
        self.assertIs(notion.property_value, archive_fields.property_value)
        self.assertIs(notion.values_match, archive_fields.values_match)
        self.assertIs(workflows.WorkflowInputError, workflow_input.WorkflowInputError)
        self.assertIs(workflows.payload_from_json, workflow_input.payload_from_json)
        self.assertIs(notion.NotionConflict, integration_policy.NotionConflict)
        with integration_policy.refresh_policy(lambda: False):
            notion._check_access("GET", "/pages/test")
            with self.assertRaises(notion.NotionError):
                notion._check_access("PATCH", "/pages/test")
