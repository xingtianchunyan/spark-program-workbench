"""Exercise the production file names with synthetic decisions, no live accounts."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from spark_web import backups, data_export, decision_store as ledger, legacy
from spark_web import mcp_weekly, project_tracking, server, storage

ACTOR = dict(role="operator", username="local", forum_username="local")
WEEK = "2026-12-23"


class DecisionStoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "spark_task_data.json"
        self.enterContext(patch.multiple(legacy, DATA_PATH=self.path, DATA_DIR=self.root,
                                         CACHE_PATH=self.root / "board.json"))
        self.enterContext(patch.object(storage, "DATA_PATH", self.path))
        self.enterContext(patch.object(project_tracking, "PROJECT_TRACKING_PATH", self.root / "tracking.json"))
        self.store = storage.Store(self.root / "spark_workbench.db")
        self.enterContext(patch.multiple(server, STORE=self.store, TEAM_MODE=False, _meeting_week=lambda m: WEEK))
        self.initial = [dict(id="m", date=WEEK, title="原始", resolutions=[
            dict(project="Alpha", main_post_url="https://talk.nervos.org/t/123",
                 decision="通过", budget="500", round="1")]), dict(title="无编号旧稿", resolutions=[])]
        self.rev = storage.checksum(self.initial[0])
        legacy._atomic_json(self.path, dict(meetings=self.initial, ai_api_key="synthetic-secret"))
        self.raw = self.path.read_bytes()

    def edit(self):
        return server._write_meeting(ACTOR, dict(title="修正", revision=self.rev), "m")

    def test_baseline_is_idempotent_and_private_settings_do_not_enter_documents(self):
        for _ in range(2):
            ledger.initialize(self.store)
            self.assertEqual(self.path.read_bytes(), self.raw)
            values = self.store.query("SELECT value FROM meta WHERE key GLOB 'decision_*:v1*'")
            self.assertEqual(len(values), 4)
            self.assertNotIn("synthetic-secret", str(values))
            self.assertEqual(legacy.load_data()["meetings"], self.initial)
            self.assertEqual(self.store.audit_events(), [])

    def test_old_snapshot_does_not_mix_web_or_mcp_with_new_approval(self):
        ledger.initialize(self.store)
        with self.store.read_snapshot() as old:
            self.assertEqual(ledger.read(old), self.initial)
            rows = server._weekly_rows(dict(week=WEEK))[1].values()
            row = next(r for r in rows if r["topic_id"] == "123")
            server._edit_week_row(ACTOR, dict(week=WEEK, key=row["key"], revision=row["revision"], budget="400"))
            self.assertEqual(mcp_weekly.snapshot(old)["meetings"], self.initial)
            self.assertEqual(server._records(connection=old)["meetings"], self.initial)
        with self.store.read_snapshot() as current:
            new = ledger.read(current)
            self.assertEqual(new[0]["resolutions"][0]["budget"], "400")
            self.assertEqual(mcp_weekly.snapshot(current)["meetings"], new)
            self.assertEqual(server._records(connection=current)["meetings"], new)
            self.assertEqual(new, legacy.load_data()["meetings"])
            self.assertEqual(current.execute("SELECT count(*) FROM meta WHERE key GLOB 'decision_doc:v1:*'").fetchone()[0], 3)
            row = current.execute("SELECT id,details_json FROM audit_events").fetchone()
            self.assertEqual(json.loads(row[1])["decision_digest"], storage.checksum(new))
            self.assertEqual(json.loads(self.store.get_meta(ledger.REV + "1"))["audit_id"], row[0])
        with self.assertRaises(storage.ReviewConflict):
            self.edit()
        self.assertEqual(self.store.get_meta(ledger.HEAD), "1")

    def test_failed_revision_or_absent_audit_never_exposes_partial_changes(self):
        ledger.initialize(self.store)
        with self.store.transaction() as db:
            db.execute("""CREATE TRIGGER fail_revision BEFORE INSERT ON meta
                        WHEN NEW.key='decision_revision:v1:1'
                        BEGIN SELECT RAISE(ABORT,'version failure'); END;""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "version failure"):
            self.edit()
        with self.assertRaises(legacy.DataFileError), legacy.meeting_transaction(self.store):
            legacy.save_data(dict(meetings=[]))
        self.assertEqual(self.store.get_meta(ledger.HEAD), "0")
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(legacy.meeting_journal_path(self.path).exists())
        self.assertEqual(self.store.audit_events(), [])

    def test_delete_preserves_history_across_archive_and_restore(self):
        ledger.initialize(self.store)
        server._write_meeting(ACTOR, dict(revision=self.rev), "m", delete=True)
        restored = self.root / "restored"
        with backups.snapshot(self.store, self.root, self.root / "knowledge") as file:
            backups.inspect_archive(file, restored)
        self.assertIn("SPARK_NOTION_MODE=off", (restored / ".env").read_text(encoding="utf-8").splitlines())
        data_export.check_state(restored)
        with sqlite3.connect(restored / "spark_workbench.db") as db:
            self.assertEqual(ledger.read(db), self.initial[1:])
            self.assertEqual(ledger._read(db, 0), self.initial)
        self.assertNotIn("synthetic-secret", (restored / self.path.name).read_text(encoding="utf-8"))

    def test_modified_mirror_is_never_imported_or_silently_repaired(self):
        ledger.initialize(self.store)
        with self.assertRaises(legacy.DataFileError):
            legacy.save_data(dict(meetings=[]))
        legacy._atomic_json(self.path, dict(meetings=[]))
        raw = self.path.read_bytes()
        for action in (legacy.load_data, self.edit, lambda: ledger.initialize(self.store),
                       lambda: data_export.check_state(self.root)):
            with self.assertRaises(legacy.DataFileError):
                action()
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(self.store.get_meta(ledger.HEAD), "0")

    def test_duplicate_identity_or_secret_in_nested_source_blocks_migration(self):
        for bad in (dict(id=" m "), dict(resolutions=[dict(api_key="example")])):
            legacy._atomic_json(self.path, dict(meetings=[*self.initial, bad]))
            with self.assertRaises(legacy.DataFileError):
                ledger.initialize(self.store)
            self.assertIsNone(self.store.get_meta(ledger.HEAD))

    def test_invalid_history_prevents_restoration(self):
        ledger.initialize(self.store)
        self.edit()
        with self.store.transaction() as db:
            db.execute("UPDATE audit_events SET details_json='[]'")
        with self.assertRaises(legacy.DataFileError):
            ledger.initialize(self.store)
        with self.assertRaises(legacy.DataFileError):
            data_export.check_state(self.root)

    def test_recovery_only_mode_keeps_health_and_static_but_stops_writes_and_background_jobs(self):
        with patch.object(server, "_RECOVERY_REQUIRED", False), patch.object(server, "ThreadingHTTPServer"), \
                patch.object(server.threading, "Thread") as thread, patch("sys.argv", ["server", "--no-browser"]), \
                patch.object(ledger, "initialize", side_effect=legacy.DataFileError("test")):
            server.main()
            thread.assert_not_called()
            h = object.__new__(server.Handler)
            h.json = Mock()
            h._send = Mock()
            for method in (h.do_POST, h.do_GET, h.do_DELETE):
                h.path = "/api/workbench"
                method()
                self.assertEqual(h.json.call_args.args[0], 503)
            h.path = "/api/health"
            h.do_GET()
            self.assertTrue(h.json.call_args.args[1]["recovery_required"])
            h.path = "/"
            h.do_GET()
            self.assertEqual(h._send.call_args.args[0], 200)
