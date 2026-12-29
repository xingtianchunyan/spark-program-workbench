import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tools import check_upgrade as guard


class UpgradeGuard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        guard.start(guard.ROOT, self.state)
        for f in guard.FILES:
            (self.state / f).write_text("{}", encoding="utf8")
        # Set the legacy migration marker on the empty synthetic source before replay.
        guard.start(guard.ROOT, self.state)

    def test_twice_without_source_writes(self):
        before = {p.name: p.read_bytes() for p in self.state.iterdir() if p.is_file()}
        self.assertIn("projects", guard.replay(self.state))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.state.iterdir() if p.is_file()})

    def test_same_count_content_change(self):
        before = guard.snapshot(self.state)
        conn = sqlite3.connect(self.state / guard.DB)
        try:
            with conn:
                conn.execute("UPDATE meta SET value='unexpected'")
        finally:
            conn.close()
        with self.assertRaisesRegex(ValueError, "meta"):
            guard.compare(before, guard.snapshot(self.state), "boot")

    def test_missing_json(self):
        (self.state / guard.FILES[1]).unlink()
        with self.assertRaisesRegex(ValueError, 'Missing'):
            guard.replay(self.state)

    def test_uncheckpointed_wal(self):
        (self.state / (guard.DB + "-wal")).write_bytes(b"pending")
        with self.assertRaisesRegex(ValueError, 'checkpointed'):
            guard.replay(self.state)

    def test_changed_json(self):
        before = guard.snapshot(self.state)
        (self.state / guard.FILES[1]).write_text('{"projects":[]}', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "project_tracking"):
            guard.compare(before, guard.snapshot(self.state), "boot")

    def test_backup_changing_while_copied(self):
        actual_copy = guard.shutil.copyfile

        def modified_input(src, dest):
            actual_copy(src, dest)
            if src.name == guard.DB:
                src.write_bytes(b"modified")

        with patch.object(guard.shutil, "copyfile", modified_input):
            with self.assertRaisesRegex(ValueError, "changed during copy"):
                guard.replay(self.state)

    def test_unknown_baseline_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "Incomplete workbench source"):
            guard.replay(self.state, baseline=self.state)

    @staticmethod
    def _planned_change(state):
        with closing(sqlite3.connect(state / guard.DB)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS sample(id INTEGER PRIMARY KEY, value TEXT)")
            db.execute("INSERT OR IGNORE INTO sample VALUES(1,'expected')")

    def test_exact_plan_is_opt_in_and_cannot_modify_source(self):
        before = guard.snapshot(self.state)
        with patch.object(guard, "start", lambda root, state: self._planned_change(state)):
            with self.assertRaisesRegex(ValueError, "boot 1 changed"):
                guard.replay(self.state)
            result = guard.replay(self.state, expected_change=self._planned_change)
            self.assertEqual(result["sample"], 1)
        self.assertEqual(before, guard.snapshot(self.state))

    def test_missing_wrong_or_extra_migration_data_fails(self):
        for sql in ("DELETE FROM sample", "UPDATE sample SET value='wrong'",
                    "INSERT INTO sample VALUES(2,'expected')",
                    "UPDATE meta SET value='unexpected'", "CREATE INDEX extra ON sample(value)"):
            def corrupt(root, state):
                self._planned_change(state)
                with closing(sqlite3.connect(state / guard.DB)) as db, db:
                    db.execute(sql)
            with self.subTest(sql=sql), patch.object(guard, "start", corrupt):
                with self.assertRaisesRegex(ValueError, "boot 1 changed"):
                    guard.replay(self.state, expected_change=self._planned_change)

    def test_second_boot_is_compared_to_first_without_reapplying_plan(self):
        def boot(root, state):
            self._planned_change(state)
            with closing(sqlite3.connect(state / guard.DB)) as db, db:
                if start.call_count == 2:
                    db.execute("INSERT INTO sample VALUES(2,'duplicate')")

        with patch.object(guard, "start", side_effect=boot) as start:
            with self.assertRaisesRegex(ValueError, "boot 2 changed: sample"):
                guard.replay(self.state, expected_change=self._planned_change)

    def _meetings(self, *meetings):
        data = {"meetings": list(meetings), "tasks": [], "templates": {"a": "unchanged"}}
        (self.state / guard.FILES[0]).write_text(json.dumps(data), encoding="utf8")

    def test_decision_baseline_exact_content_and_order(self):
        a = {"id": "m-1", "resolutions": [{"topic_id": "42", "decision": "通过", "amount": 520}]}
        b = {"date": "2026-12-22", "resolutions": []}
        self._meetings(b, a, b)
        before = guard.snapshot(self.state)
        result = guard.replay(self.state, baseline=guard.ROOT, decision_baseline=True)
        self.assertEqual(result["meta"], before["meta"][0] + 4)
        self.assertEqual(before, guard.snapshot(self.state))

    def test_empty_initial_decision_baseline(self):
        count = guard.snapshot(self.state)["meta"][0]
        result = guard.replay(self.state, decision_baseline=True)
        self.assertEqual(result["meta"], count + 2)

    def test_duplicate_meeting_ids_rejected(self):
        self._meetings({"id": "m-1"}, {"id": "m-1", "note": "other"})
        with self.assertRaisesRegex(ValueError, "Duplicate meeting"):
            guard.replay(self.state, decision_baseline=True)

    def test_partial_decision_migration_rejected(self):
        with closing(sqlite3.connect(self.state / guard.DB)) as db, db:
            db.execute("INSERT INTO meta VALUES('decision_revision:v1:0', '{}')")
        with self.assertRaisesRegex(ValueError, "without a head"):
            guard.replay(self.state, decision_baseline=True)

    def test_existing_version_is_preserved(self):
        self._meetings({"id": "old"})
        guard.start(guard.ROOT, self.state, decision_baseline=True)
        before = guard.snapshot(self.state)
        result = guard.replay(self.state, decision_baseline=True)
        self.assertEqual(result["meta"], before["meta"][0])
        self.assertEqual(guard.snapshot(self.state), before)

    def test_pending_minutes_cannot_be_silently_omitted(self):
        (self.state / ".spark_task_data.json.meeting-pending").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "pending minutes"):
            guard.replay(self.state, decision_baseline=True)

    def test_wrong_decision_amount_fails_even_with_valid_shape(self):
        self._meetings({"id": "m1", "resolutions": [{"amount": 520}]})

        def wrong_amount(root, state, *, decision_baseline):
            self.assertTrue(decision_baseline)
            guard.expect_decision_baseline(state)
            with closing(sqlite3.connect(state / guard.DB)) as db, db:
                db.execute("UPDATE meta SET value=replace(value,'520','530') "
                           "WHERE key GLOB 'decision_doc:v1:*'")

        with patch.object(guard, "start", wrong_amount):
            with self.assertRaisesRegex(ValueError, "boot 1 changed: meta"):
                guard.replay(self.state, decision_baseline=True)
