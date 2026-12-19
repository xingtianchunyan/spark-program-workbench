"""Exercise both the new tool and clients with a cached MCP tool list."""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from deploy.railway import start
from spark_web import legacy, mcp_tools, project_tracking as tracking, tracking_review


class ReadOnlyTimeline(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.tmp / "project_tracking.json"
        self.enterContext(patch.object(tracking, "PROJECT_TRACKING_PATH", self.path))
        self.conn = self.enterContext(contextlib.closing(sqlite3.connect(":memory:")))
        self.conn.executescript("""
        CREATE TABLE users (username, enabled, role);
        INSERT INTO users VALUES ('one',1,'operator'),('two',0,'operator'),('three',1,'viewer');
        PRAGMA query_only=ON;
        """)
        self.grant = dict(member="xingtianchunyan", owner="one", prepare=False)
        self.board = {"board_whitelist": {}, "classified": {"in_progress": [{"id": 1}]}}
        self.enterContext(patch.object(legacy, "load_cache", return_value=self.board))
        self.tools = {}
        mcp_tools.register_tools(lambda f: self.tools.setdefault(f.__name__, f))
        self.rows = [dict(topic_id=i, current_status="In-Progress") for i in range(1, 142)]
        self.rows[0].update(name="private", applicant="private", note="private",
                            stages=[dict(post_number=6, date="2026-12-17", status="Completion", summary="private")],
                            start_date="2026-12-01", planned_completion="2027-01-05",
                            actual_completion="2026-12-17", manual_update_weekdays={"0": "周三"},
                            update_schedule=[{"weekday": "周三", "text": "private"}])
        tracking.save({"projects": self.rows})

    def query(self, **args):
        return self.tools["list_timeline"](self.conn, self.grant, **args)

    def compat(self, **args):
        return self.tools["list_projects"](self.conn, self.grant, bucket="timeline", **args)

    def test_141_rows_consistent_read_only_no_refresh(self):
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        with patch.object(tracking, "save", side_effect=AssertionError), \
             patch.object(tracking, "refresh_from_forum", side_effect=AssertionError):
            offset, version, ids = 0, "", []
            while offset is not None:
                page = self.query(offset=offset, version=version)
                self.assertEqual(page, self.compat(offset=offset))
                self.assertEqual(page["total"], 141)
                offset, version = page["next_offset"], page["version"]
                ids.extend(r["topic_id"] for r in page["items"])
            self.assertEqual(ids, list(map(str, range(1, 142))))
            record, = self.query(topic_id="1")["items"]
            self.assertEqual(record["actual_completion"], "2026-12-17")
            self.assertEqual(record["stages"][0]["floor"], 6)
            self.assertEqual(record["weekdays"], ["周三"])
            self.assertTrue(record["manual_weekdays"])
            self.assertEqual(record["board_status"], "In-Progress")
            self.assertNotIn("private", json.dumps(record))
            self.assertEqual(self.query(topic_id="999")["items"], [])
        self.assertEqual(before, (self.path.read_bytes(), self.path.stat().st_mtime_ns))

    def test_reject_stale_board_and_stale_timeline(self):
        key = self.query()["version"]
        self.board["classified"].clear()
        with self.assertRaises(ValueError):
            self.query(version=key, offset=15)
        key = self.query()["version"]
        self.rows[-1]["start_date"] = "2026-11-20"
        tracking.save({"projects": self.rows})
        with self.assertRaises(ValueError):
            self.query(version=key, offset=15)

    def test_read_access_checked_before_file_access(self):
        self.path.unlink()
        for user, member in (("one","hanssen"), ("two","xingtianchunyan"), ("three","xingtianchunyan")):
            self.grant.update(owner=user, member=member)
            for read in [self.query, self.compat]:
                with self.assertRaises(PermissionError):
                    read()

    def test_invalid_inputs_and_broken_files_fail_closed(self):
        for args in [dict(topic_id="../state"), dict(offset=-1), dict(topic_id="0")]:
            with self.assertRaises(ValueError):
                self.query(**args)
        with self.assertRaises(ValueError):
            self.compat(agenda_only=True)
        self.path.unlink()
        with self.assertRaises(ValueError):
            self.query()
        for raw in ["{", '{"projects":[{"topic_id":1},{"topic_id":"1"}]}', '{"projects":[{"topic_id":"private"}]}']:
            self.path.write_text(raw)
            with self.assertRaises(ValueError):
                self.query()
            self.assertEqual(self.path.read_text(), raw)

    def test_audit_excludes_private_reason_and_identifiers(self):
        state = tracking.load()
        tracking_review.apply_decision(state, dict(topic_id="1", action="manual", field="actual_completion",
             value="", reason="private", version=tracking_review._key([state["projects"][0], "In-Progress"])),
             "private", self.board)
        tracking.save(state)
        row = self.query()["items"][0]
        self.assertNotIn("private", json.dumps(row))
        self.assertEqual(row["date_sources"], {"actual_completion":"manual"})
        self.assertEqual(row["decisions"], {"actual_completion":"manual"})
        self.assertEqual(row["history"][0]["before"], "2026-12-17")
        self.assertTrue(row["history"][0]["reversible"])
        self.assertEqual(row["actual_completion"], "")

    def test_bad_fields_never_emit_free_text(self):
        self.rows[0].update(current_status="private", start_date="private", date_sources={"start_date":{"kind":"private"}})
        tracking.save({"projects": self.rows})
        row = self.query()["items"][0]
        self.assertEqual(row["start_date"], "invalid")
        self.assertNotIn("private", json.dumps(row))

    def test_startup_job_requires_explicit_version_and_private_backup(self):
        flag = "SPARK_TIMELINE_FIX_2371"
        backup = self.tmp / "pre-2.37.0-project_tracking.json"
        backup.write_bytes(b"private")
        backup.chmod(0o644)
        with patch.object(start.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()), \
             contextlib.redirect_stdout(io.StringIO()):
            for value in ["", "1", "b"*64]:
                start.run_timeline_job(self.tmp/"state", {flag:value}, {})
            run.assert_not_called()
            backup.chmod(0o600)
            env = {flag:"a"*64}
            start.run_timeline_job(self.tmp/"state", env, {"user":33})
            self.assertNotIn(flag, env)
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["input"], b"private")
            self.assertEqual(run.call_args.kwargs["user"], 33)
