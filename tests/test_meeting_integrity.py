"""Manual minutes, compatibility JSON and SQLite. Run with isolated, synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from spark_web import legacy, project_tracking, server, storage

WEEK = "2026-12-23"
ACTOR = dict(role="operator", username="local", forum_username="local")


class MeetingIntegrity(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "spark_task_data.json"
        self.journal = legacy.meeting_journal_path(self.path)
        self.enterContext(patch.multiple(legacy, DATA_PATH=self.path, DATA_DIR=self.root,
                                         CACHE_PATH=self.root / "board.json"))
        self.enterContext(patch.object(storage, "DATA_PATH", self.path))
        self.enterContext(patch.object(project_tracking, "PROJECT_TRACKING_PATH", self.root / "tracking.json"))
        self.store = storage.Store(self.root / "isolated.sqlite")
        self.enterContext(patch.multiple(server, STORE=self.store, TEAM_MODE=False, _meeting_week=lambda m: WEEK))
        self.meeting = server._write_meeting(ACTOR, dict(title="测试", date=WEEK, transcript="原始记录",
            resolutions=[dict(project=name, main_post_url="https://talk.nervos.org/t/" + topic,
                              decision="通过", budget="500", round="1", note="初稿")
                         for name, topic in [("Alpha", "123"), ("Beta", "234")]]))
        self.mid = self.meeting["id"]
        self.rev = storage.checksum(self.meeting)

    def edit(self, budget="400"):
        rows = server._weekly_rows(dict(week=WEEK))[1].values()
        row = next(r for r in rows if r["topic_id"] == "123")
        return server._edit_week_row(ACTOR, dict(week=WEEK, key=row["key"], revision=row["revision"], budget=budget))

    def test_stale_documents_deletes_links_and_import_do_not_discard_a_row(self):
        versions = server._records()
        self.assertEqual(versions["meeting_revisions"][self.mid], self.rev)
        self.edit()
        stale = deepcopy(self.meeting)
        stale["resolutions"][1]["note"] = "另一项"
        for revision in (None, self.rev):
            with self.assertRaises(storage.ReviewConflict):
                server._write_meeting(ACTOR, dict(stale, revision=revision), self.mid)
            with self.assertRaises(storage.ReviewConflict):
                server._write_meeting(ACTOR, dict(revision=revision), self.mid, delete=True)
            for link in (True, False):
                with patch.object(legacy, "fetch_topic") as reader, self.assertRaises(storage.ReviewConflict):
                    server._meeting_posts(ACTOR, self.mid, dict(revision=revision), link=link)
                reader.assert_not_called()
        with self.assertRaises(storage.ReviewConflict):
            server._replace_section(ACTOR, dict(section="meetings", revision=versions["meetings_revision"], value=[]))
        current = legacy.load_data()["meetings"][0]
        self.assertEqual(current["resolutions"][0]["budget"], "400")
        self.assertEqual(current["resolutions"][1]["note"], "初稿")
        self.assertEqual([e["action"] for e in self.store.audit_events()],
                         ["weekly_minutes_edited", "meeting_created"])

    def test_talk_fetch_rechecks_after_network_before_associating_a_changed_row(self):
        payload = dict(revision=self.rev, url="https://talk.nervos.org/t/123/2", index=0)
        def changed_while_reading(topic_id):
            self.edit()
            return {"title": "Alpha", "post_stream": {"posts": [{"cooked": "<p>Test</p>"}]}}
        with patch.object(legacy, "fetch_topic", side_effect=changed_while_reading):
            with self.assertRaises(storage.ReviewConflict):
                server._meeting_posts(ACTOR, self.mid, payload, link=True)
        self.assertFalse((self.root / "meetings").exists())
        self.assertEqual(legacy.load_data()["meetings"][0]["resolutions"][0]["budget"], "400")
        payload["revision"] = server._records()["meeting_revisions"][self.mid]
        topic = {"title": "Alpha", "post_stream": {"posts": [{"cooked": "<p>Test</p>"}]}}
        with patch.object(legacy, "fetch_topic", return_value=topic):
            result = server._meeting_posts(ACTOR, self.mid, payload, link=True)
        self.assertIn(payload["url"], Path(result["file"]).read_text("utf-8"))

    def test_fresh_versions_survive_an_unrelated_edit_and_are_not_exported_as_business_data(self):
        legacy.add_whitelist([7], "pending")
        new = server._write_meeting(ACTOR, dict(title="正式", revision=self.rev), self.mid)
        self.assertNotIn("revision", new)
        self.assertEqual(new["transcript"], "原始记录")
        versions = server._records()
        server._write_meeting(ACTOR, dict(revision=versions["meeting_revisions"][self.mid]), self.mid, delete=True)
        before = server._records()
        self.assertEqual(legacy.load_data()["meetings"], [])
        server._replace_section(ACTOR, dict(section="meetings", revision=before["meetings_revision"], value=[new]))
        self.assertEqual(legacy.load_data()["meetings"], [new])
        self.assertEqual(legacy.load_data()["board_whitelist"], {"7": "pending"})
        self.assertEqual([e["action"] for e in self.store.audit_events()],
                         ["meetings_imported", "meeting_deleted", "meeting_updated", "meeting_created"])

    def test_data_file_is_not_replaced_by_empty_defaults_or_mirrored_tasks(self):
        for broken in (b'{"meetings":[', b'[]', b'{"meetings":{}}', b'{"meetings":[{"resolutions":[1]}]}',
                       b'{"tasks":[1]}', b'{"notion_sync_jobs":{"test":{"steps":[]}}}'):
            self.path.write_bytes(broken)
            for action in (lambda: legacy.add_whitelist([1], "pending"), lambda: legacy.save_data({}),
                           lambda: legacy.set_forum_binding("test"), lambda: legacy.set_forum_password("test"),
                           self.store.export_legacy_status, legacy.load_data):
                with self.assertRaises(legacy.DataFileError):
                    action()
                self.assertEqual(self.path.read_bytes(), broken)
            # A bad file must not prevent the server from starting up to report the fault.
            fresh = storage.Store(self.root / "restarted.sqlite")
            self.assertIsNone(fresh.get_meta("legacy_imported_v1"))

    def test_damaged_data_reports_recovery_instructions_but_health_and_static_are_available(self):
        self.path.write_bytes(b'{"meetings":[')
        handler = object.__new__(server.Handler)
        handler._guest_session = lambda: None
        handler._session = lambda: ACTOR
        handler.json = Mock()
        handler._send = Mock()
        handler.path = "/api/workbench"
        handler.do_GET()
        status, body = handler.json.call_args.args
        self.assertEqual(status, 503)
        self.assertTrue(body["recovery_required"])
        self.assertIn("备份", body["error"])
        self.assertIn("恢复到新目录", body["error"])
        handler.path = "/api/health"
        handler.do_GET()
        self.assertEqual(handler.json.call_args.args[0], 200)
        handler.path = "/"
        handler.do_GET()
        self.assertEqual(handler._send.call_args.args[0], 200)

    def test_meeting_delete_uses_the_loaded_version(self):
        handler = object.__new__(server.Handler)
        handler.path = "/api/meetings/" + self.mid
        handler.require_auth = lambda: ACTOR
        handler.require_csrf = lambda session: None
        handler.json = Mock()
        for tag in ("", '"bad"', '"' + "0" * 64 + '"'):
            handler.headers = {"If-Match": tag}
            handler.do_DELETE()
            self.assertEqual(handler.json.call_args.args[0], 409)
        self.assertTrue(legacy.load_data()["meetings"])
        handler.headers = {"If-Match": '"' + self.rev + '"'}
        handler.do_DELETE()
        self.assertEqual(handler.json.call_args.args[0], 200)
        self.assertFalse(legacy.load_data()["meetings"])

    def test_sql_errors_leave_no_visible_edits_or_audit(self):
        for table, condition in (("meta", "NEW.key LIKE 'minutes_saved:%'"),
                                 ("audit_events", "NEW.action='weekly_minutes_edited'")):
            before = self.path.read_bytes()
            with self.store.transaction() as db:
                db.execute(f"""CREATE TRIGGER simulate_failure BEFORE INSERT ON {table} WHEN {condition}
                             BEGIN SELECT RAISE(ABORT,'fixture failure'); END;""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "fixture failure"):
                self.edit()
            with self.store.transaction() as db:
                db.execute("DROP TRIGGER simulate_failure")
            self.assertEqual(self.path.read_bytes(), before)
            self.assertFalse(self.journal.exists())
            self.assertEqual(len(self.store.audit_events()), 1)
            self.assertFalse(self.store.query("SELECT * FROM meta WHERE key LIKE 'minutes_saved:%'"))

    def test_commit_failure_restores_json_and_does_not_duplicate_other_task_fields_in_journal(self):
        legacy.set_forum_binding("fixture-secret")
        original = self.path.read_bytes()
        begin = self.store.transaction

        @contextmanager
        def fail_commit():
            with begin() as conn:
                yield conn
                self.assertEqual(json.loads(self.path.read_bytes())["meetings"][0]["resolutions"][0]["budget"], "400")
                self.assertNotIn("fixture-secret", self.journal.read_text("utf-8"))
                raise sqlite3.OperationalError("simulated failure just before commit")

        with patch.object(self.store, "transaction", fail_commit), self.assertRaises(sqlite3.OperationalError):
            self.edit()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.journal.exists())
        self.assertEqual(len(self.store.audit_events()), 1)

    def test_failed_file_replace_rolls_back_audit_and_metadata(self):
        original = self.path.read_bytes()
        write = legacy._atomic_json

        def artificial_failure(path, value):
            if path == self.path:
                raise OSError("disk full")
            write(path, value)

        with patch.object(legacy, "_atomic_json", artificial_failure), self.assertRaisesRegex(OSError, "disk full"):
            self.edit()
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(len(self.store.audit_events()), 1)
        self.assertFalse(self.store.query("SELECT * FROM meta WHERE key LIKE 'minutes_saved:%'"))

    def test_recovery_handles_either_side_of_commit_and_stops_on_unknown_changes(self):
        prior = [self.meeting]
        newer = [dict(self.meeting, title="changed")]
        journal = dict(id="commit-1", meetings=prior, before=storage.checksum(prior), after=storage.checksum(newer))
        for committed in (False, True):
            legacy._atomic_json(self.journal, journal)
            legacy._atomic_json(self.path, dict(meetings=newer, board_whitelist={"1": "pending"}))
            if committed:
                self.store.set_meta(legacy._COMMIT_KEY, "commit-1")
            with self.assertRaises(legacy.DataFileError):
                legacy.save_tone("blocked")
            legacy.recover_meeting_journal(self.store)
            self.assertFalse(self.journal.exists())
            self.assertEqual(legacy.load_data()["meetings"], newer if committed else prior)
            self.assertEqual(legacy.load_data()["board_whitelist"], {"1": "pending"})
        legacy._atomic_json(self.journal, journal)
        legacy._atomic_json(self.path, dict(meetings=[dict(self.meeting, title="external edit")]))
        original = self.path.read_bytes()
        with self.assertRaises(legacy.DataFileError):
            legacy.recover_meeting_journal(self.store)
        self.assertTrue(self.journal.exists())
        self.assertEqual(self.path.read_bytes(), original)

    def test_reader_and_whitelist_writer_wait_until_transaction_finishes(self):
        staged, resume = Event(), Event()
        original = legacy._atomic_json

        def wait_after_replace(path, value):
            original(path, value)
            if path == self.path and self.journal.exists():
                staged.set()
                self.assertTrue(resume.wait(5))

        with patch.object(legacy, "_atomic_json", wait_after_replace), ThreadPoolExecutor(max_workers=4) as pool:
            edited = pool.submit(self.edit)
            self.assertTrue(staged.wait(5))
            read = pool.submit(legacy.load_data)
            added = pool.submit(legacy.add_whitelist, [456], "pending")
            task = pool.submit(self.store.create_task, dict(title="other task"))
            try:
                self.assertFalse(read.done())
                self.assertFalse(added.done())
            finally:
                resume.set()
            for job in (edited, added, task):
                job.result(timeout=5)
            self.assertEqual(read.result(timeout=5)["meetings"][0]["resolutions"][0]["budget"], "400")
        data = legacy.load_data()
        self.assertEqual(data["meetings"][0]["resolutions"][0]["budget"], "400")
        self.assertEqual(data["board_whitelist"], {"456": "pending"})
        self.assertEqual(data["tasks"][0]["title"], "other task")
