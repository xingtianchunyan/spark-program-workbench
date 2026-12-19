"""One-shot production maintenance rehearsed against synthetic local files."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from spark_web import legacy, mcp_timeline as timeline, project_tracking as tracking
from spark_web import timeline_maintenance as fix, tracking_review as review


@unittest.skipUnless(os.name == "posix", "Railway maintenance requires POSIX")
class TimelineMaintenance(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "project_tracking.json"
        self.enterContext(patch.object(tracking, "PROJECT_TRACKING_PATH", self.path))
        self.board = {"classified": {"in_progress": [{"id": int(k)} for k in fix.REPLIES]},
                      "board_whitelist": {}}
        self.enterContext(patch.object(legacy, "load_cache", return_value=self.board))
        rows = []
        for topic, events in fix.REPLIES.items():
            stages = [dict(post_number=n, date=d, status="Completion") for n, d in events]
            stages.append(dict(post_number=None, status="In-Progress", date=events[-1][1]))
            rows.append(dict(topic_id=topic, stages=stages, current_status="In-Progress",
                             actual_completion=events[0][1], start_date="2026-01-01",
                             planned_completion="2027-01-01", date_sources={"start_date": {"kind": "manual"}},
                             manual_update_weekdays=["周三"], amount="999"))
        self.state = dict(projects=rows + [{"topic_id": n} for n in range(1, 134)], other={"data": 1})
        self.original, self.version = self.seed(self.state)

    def seed(self, state):
        raw = json.dumps(state).encode()
        self.path.write_bytes(raw)
        return raw, timeline.snapshot_version(state, timeline.board_statuses())

    def test_audited_atomically_reversible_and_cannot_repeat(self):
        with patch.object(tracking, "save", side_effect=AssertionError), patch.object(
                os, "replace", wraps=os.replace) as replace:
            fix.correct(self.original, self.version)
            self.assertEqual(replace.call_count, 1)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        repaired = self.path.read_bytes()
        state = json.loads(repaired)
        self.assertEqual(state["projects"][8:], self.state["projects"][8:])
        self.assertEqual(state["other"], {"data": 1})
        for old, row in zip(self.state["projects"], state["projects"][:8]):
            self.assertEqual(row["actual_completion"], "")
            event, = row["date_review_log"]
            self.assertEqual(event["before"], old["actual_completion"])
            self.assertEqual(event["user"], "system:timeline-2371")
            self.assertIn(f"/{old['topic_id']}/{old['stages'][0]['post_number']}", event["reason"])
            for key, value in old.items():
                if key not in ("actual_completion", "date_sources"):
                    self.assertEqual(row[key], value)
            review.apply_decision(state, dict(topic_id=row["topic_id"], field=fix.FIELD, action="undo",
                                  history_id=event["id"], version=review._key([row, "In-Progress"])),
                                  "operator", self.board)
            self.assertEqual(row[fix.FIELD], old[fix.FIELD])
            self.assertEqual(row["date_sources"], old["date_sources"])
        with self.assertRaises(ValueError):
            fix.correct(self.original, self.version)
        self.assertEqual(self.path.read_bytes(), repaired)

    def test_any_protected_or_unexpected_value_vetoes_whole_batch(self):
        for changes in (dict(date_reviews={fix.FIELD: {}}), dict(date_sources={fix.FIELD: {"kind": "manual"}}),
                        dict(date_review_log=[{"field": fix.FIELD}]), dict(import_candidates={fix.FIELD: []}),
                        dict(evidence_complete=False), dict(evidence_revision="new"),
                        dict(actual_completion=""), dict(actual_completion="2026-12-18"),
                        dict(current_status="Completion"), dict(stages=[]), dict(stages=[dict(status="Closure")]),
                        dict(stages=[dict(post_number=2, date="2026-12-17", status="Completion")])):
            with self.subTest(changes=changes):
                state = deepcopy(self.state)
                state["projects"][7].update(changes)
                raw, version = self.seed(state)
                with self.assertRaises(ValueError):
                    fix.correct(raw, version)
                self.assertEqual(self.path.read_bytes(), raw)

    def test_missing_duplicate_stale_and_changed_board(self):
        for raw, version in [(b"{}", self.version), (self.original, "0" * 64), (self.original, ""),
                             (b'{"projects":[],"projects":[]}', self.version)]:
            with self.assertRaises(ValueError):
                fix.correct(raw, version)
            self.assertEqual(self.path.read_bytes(), self.original)
        self.board["classified"]["in_progress"].pop()
        with self.assertRaises(ValueError):
            fix.correct(*self.seed(self.state))
        rows = self.state["projects"]
        for modified in [rows[:-1], rows[:-1] + [rows[0]]]:
            raw, version = self.seed(dict(projects=modified))
            with self.assertRaises(ValueError):
                fix.correct(raw, version)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_race_extra_write_and_storage_failure(self):
        def race():
            self.path.write_bytes(b"newer")
            return tracking._board_posts(self.board)[1]
        with patch.object(timeline, "board_statuses", side_effect=race), self.assertRaises(ValueError):
            fix.correct(self.original, self.version)
        self.assertEqual(self.path.read_bytes(), b"newer")
        self.path.write_bytes(self.original)
        apply = review.apply_decision
        def unexpected(state, *args):
            apply(state, *args)
            state["projects"][-1]["unrelated"] = 1
        with patch.object(review, "apply_decision", side_effect=unexpected), self.assertRaises(ValueError):
            fix.correct(self.original, self.version)
        with patch.object(os, "replace", side_effect=OSError), self.assertRaises(OSError):
            fix.correct(self.original, self.version)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_second_job_and_links_are_refused(self):
        import fcntl
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                fix.correct(self.original, self.version)
        finally:
            os.close(directory)
        self.assertEqual(self.path.read_bytes(), self.original)
        target = self.path.rename(self.path.with_name("backup"))
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            fix.correct(self.original, self.version)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_bytes(), self.original)

    def test_default_inert_and_no_private_errors(self):
        with patch.dict(os.environ, {"SPARK_TIMELINE_FIX_2371": ""}), patch.object(fix, "correct") as call:
            self.assertEqual(fix.main(), 0)
            call.assert_not_called()
        log = io.StringIO()
        with patch.dict(os.environ, {"SPARK_TIMELINE_FIX_2371": self.version}), redirect_stdout(log), \
                patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b"private details"))):
            self.assertEqual(fix.main(), 1)
        self.assertNotIn("private", log.getvalue())
        self.assertEqual(self.path.read_bytes(), self.original)
