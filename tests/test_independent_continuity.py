"""Offline continuity through one committee round, and the deployment startup gate."""
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import os
import subprocess
import sys
import time
from urllib.parse import urlsplit
import unittest
from unittest.mock import Mock, patch

import test_notion_off_scan as scans
from deploy.railway import start
from spark_web import backups, decision_store, legacy, meeting_agenda, server, storage
from spark_web import review_publication as publication


class StandaloneRound(unittest.TestCase):
    def test_old_job_to_new_request_ballots_review_receipt_and_restored_followup(self):
        self.enterContext(patch.object(storage, "NOTION_ENABLED", False))
        fixture = scans.IndependentScan()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        store, week, topic = fixture.store, fixture.week, "11218"
        state = store.path.parent
        path = state / "spark_task_data.json"
        self.enterContext(patch.multiple(legacy, DATA_PATH=path, CACHE_PATH=state / "spark_project_cache.json"))
        self.enterContext(patch.object(storage, "DATA_PATH", path))
        legacy._atomic_json(path, dict(meetings=[]))
        decision_store.initialize(store)
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("offline")))
        fixture.add(topic, 2, cursor=2)
        with store.transaction() as conn:
            conn.execute("""INSERT INTO sync_jobs
                    (idempotency_key,topic_id,workflow,status,payload_json,created_at,updated_at)
                    VALUES ('old',?,'weekly','ready','{}','2026-01-01','2026-01-01')""", (topic,))
            conn.execute("INSERT INTO sync_steps(idempotency_key,step,status) VALUES ('old','weekly_update','pending')")
        original = fixture.legacy_records()
        self.assertFalse(fixture.scan()["errors"])
        fixture.append(topic, 3, "请验收本阶段，并按原约定拨付 30,000 CKB")
        scan = fixture.scan()
        self.assertFalse(scan["errors"])
        self.assertEqual(scan["intake"][0]["added"], [3])
        self.assertEqual(scan["agenda_updates"], [dict(topic_id=topic, before=2, after=3)])

        def view(member):
            session = dict(forum_username=member, username=member,
                           role="viewer" if member in meeting_agenda.VOTING_MEMBERS else "operator")
            return server._review_panel(session, structured=True)

        host = "xingtianchunyan"
        voters = sorted(meeting_agenda.VOTING_MEMBERS)
        self.assertEqual(len(voters), 3)
        initial = view(host)
        self.assertFalse(initial["can_vote"])
        followup, = initial["tasks"]["followup"]
        self.assertIn("30,000 CKB", followup["focus"]["excerpt"])
        for member in voters:
            panel = view(member)
            self.assertTrue(panel["can_vote"])
            vote, = panel["tasks"]["vote"]
            self.assertEqual((vote["topic_id"], vote["round_number"]), (topic, 2))
            store.save_meeting_opinion(topic, week, member, "通过评审", "验收通过",
                                       review_scene="milestone", round_number=2, audit_vote=True)
        self.assertEqual(len(store.query("SELECT * FROM audit_events WHERE action='meeting_opinion_saved'")), 3)
        body = "The committee confirms this milestone. The payment request is still under review."
        resolution = dict(request_floor="3", decision="通过评审", review_scene="milestone", funding_action="")
        draft = store.save_review_draft(topic, "Example " + topic, "", "reply", body,
                                        basis={"resolution": resolution}, reply_week=week)
        self.assertEqual(view(voters[0])["tasks"]["review"][0]["topic_id"], topic)
        store.mark_review_draft(draft, voters[0])
        reply = dict(id=11218004, topic_id=int(topic), post_number=4, username=host, cooked=body,
                     created_at=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat())

        def scan_publication(**changes):
            thread = dict(id=int(topic), post_stream={"posts": [dict(reply, **changes)]})
            return publication.scan_publications(store, lambda _: thread, {host})

        for flag in (dict(hidden=True), dict(deleted_at="2026-01-01"), dict(user_deleted=True),
                     dict(post_type=2), dict(topic_id=11219)):
            with self.subTest(flag=flag):
                self.assertEqual(scan_publication(**flag)["matched"], 0)
                self.assertFalse(store.review_document(draft)["published_post_id"])
                thread = dict(id=int(topic), post_stream={"posts": [dict(reply, **flag)]})
                with patch.object(publication, "_request_json", return_value=thread), self.assertRaises(ValueError):
                    publication.resolve_reply(publication.reply_url(topic, 4), topic)
        self.assertEqual(scan_publication()["matched"], 1)
        self.assertEqual(scan_publication()["matched"], 0)
        self.assertEqual(store.review_document(draft)["published_floor"], 4)
        payment, = view(host)["tasks"]["followup"]
        self.assertEqual(payment["followup_kind"], "payment")
        self.assertEqual(payment["focus"]["floor"], 3)
        self.assertFalse(any(view(member)["tasks"]["vote"] for member in voters))
        self.assertFalse(fixture.scan()["intake"][0]["added"])
        self.assertEqual(fixture.legacy_records(), original)
        self.assertFalse(store.list_state()["jobs"])

        restored = state / "restored"
        with backups.snapshot(store, state, state / "knowledge") as archive:
            backups.inspect_archive(archive, restored)
        restored_path = restored / path.name
        with patch.multiple(legacy, DATA_PATH=restored_path, CACHE_PATH=restored / "spark_project_cache.json",
                            _MEETING_ITEMS={}, _APPLICANT_SNAPSHOT={}, _TOPIC_SNAPSHOT=(None, {}),
                            _EXECUTION_SNAPSHOT=(None, {})), patch.object(storage, "DATA_PATH", restored_path):
            recovered = storage.Store(restored / "spark_workbench.db")
            decision_store.initialize(recovered)
            self.assertEqual(recovered.review_document(draft)["published_floor"], 4)
            for table in ("sync_jobs", "sync_steps", "external_records", "meeting_opinions",
                          "review_draft_reviews", "agenda_rounds", "audit_events"):
                sql = f"SELECT * FROM {table} ORDER BY rowid"
                self.assertEqual(recovered.query(sql), store.query(sql), table)
            with patch.object(server, "STORE", recovered):
                after, = view(host)["tasks"]["followup"]
                self.assertEqual(after["target"], payment["target"])
                self.assertEqual(after["followup_kind"], "payment")
                self.assertEqual(after["focus"]["floor"], 3)
                self.assertIn("30,000 CKB", after["focus"]["excerpt"])


class RailStartup(unittest.TestCase):
    def test_loopback_readiness_requires_correct_launch_and_keeps_diagnostics(self):
        root = Path(__file__).resolve().parents[1]
        code = """
import sys
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "os.system", "subprocess.Popen"):
        raise RuntimeError("offline")
sys.addaudithook(offline)
sys.path.insert(0, sys.argv.pop(1))
from spark_web import server
server.main()
"""
        for damaged in (True, False):
            with self.subTest(damaged=damaged), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "spark_task_data.json"
                raw = b'{"meetings":[' if damaged else b'{"meetings":[]}'
                path.write_bytes(raw)
                runtime = Path(tmp) / "runtime"
                env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT") if k in os.environ}
                env.update(SPARK_DATA_DIR=tmp, SPARK_NOTION_MODE="off", SPARK_LAUNCH_NONCE="trial",
                           SPARK_MCP_ENABLED="0", HOME=tmp)
                cmd = [sys.executable, "-I", "-B", "-c", code, str(root), "--port", "0",
                       "--host", "127.0.0.1", "--no-browser", "--runtime-file", str(runtime)]
                with subprocess.Popen(cmd, cwd=tmp, env=env, stdout=subprocess.DEVNULL) as process:
                    try:
                        deadline = time.monotonic() + 30
                        while not runtime.exists():
                            self.assertIsNone(process.poll())
                            self.assertLess(time.monotonic(), deadline)
                            time.sleep(0.05)
                        info = dict(line.split("=", 1) for line in runtime.read_text().splitlines())
                        port = urlsplit(info["url"]).port
                        with patch.object(start, "APP_PORT", port):
                            self.assertEqual(start.web_ready("trial"), not damaged)
                            with self.assertRaises(RuntimeError):
                                start.web_ready("previous-process")
                        for route in ("/", "/api/health", "/api/workbench"):
                            with closing(start.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                                conn.request("GET", route)
                                res = conn.getresponse()
                                expected = 503 if damaged and route == "/api/workbench" else 200
                                self.assertEqual(res.status, expected)
                                body = res.read()
                                if route == "/api/health":
                                    self.assertEqual(json.loads(body)["recovery_required"], damaged)
                        self.assertEqual(path.read_bytes(), raw)
                    finally:
                        process.terminate()

    def test_mcp_starts_after_successful_check_and_only_when_requested(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(start, "deployment_settings", return_value=(Path(tmp), "test.invalid")), \
                patch.object(start, "prepare_state"), patch.object(start.os, "umask"), \
                patch.object(start.os, "geteuid", return_value=1), patch.object(start.signal, "signal"), \
                patch.object(start, "preserve_tracking"), patch.object(start, "preserve_tasks"), \
                patch.object(start, "run_timeline_job") as timeline, redirect_stdout(io.StringIO()):
            for ready, mcp in ((True, "1"), (False, "1"), (True, "0")):
                with self.subTest(ready=ready, mcp=mcp):
                    steps = []
                    nonce = None

                    def check_environment(env):
                        self.assertEqual(env["SPARK_NOTION_MODE"], "off")
                        self.assertEqual(env["SPARK_NOTION_AUTO_EXECUTE"], "0")
                        self.assertEqual(env["NOTION_TOKEN"], "")

                    def spawn(command, *, env, **permissions):
                        nonlocal nonce
                        check_environment(env)
                        if command[0] == "caddy":
                            steps.append("caddy")
                        elif command[2] == "spark_web.server":
                            nonce = env["SPARK_LAUNCH_NONCE"]
                            steps.append("web")
                        else:
                            self.assertEqual(command[2], "spark_web.mcp_service")
                            steps.append("mcp")
                        return Mock(**{"poll.return_value": None})

                    def probe(value):
                        self.assertTrue(nonce)
                        self.assertEqual(value, nonce)
                        steps.append("check")
                        return ready

                    old_env = {"SPARK_MCP_ENABLED": mcp, "SPARK_NOTION_MODE": "legacy",
                               "SPARK_NOTION_AUTO_EXECUTE": "1", "NOTION_TOKEN": "old-token"}
                    with patch.dict(start.os.environ, old_env), \
                            patch.object(start, "web_ready", side_effect=probe), \
                            patch.object(start.subprocess, "Popen", side_effect=spawn), \
                            patch.object(start, "Event") as event:
                        event.return_value.is_set.return_value = False
                        event.return_value.wait.return_value = True
                        self.assertEqual(start.main(), 0)
                    check_environment(timeline.call_args.args[1])
                    expected = ["web", "check"]
                    if ready and mcp == "1":
                        expected.append("mcp")
                    self.assertEqual(steps, expected + ["caddy"])
