"""Real CellCat observations; stage conflicts, edits and storage faults are isolated."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
from test_lifecycle_replay import SAIL, sail_capture
from spark_web import increment_views
from spark_web.increment_journal import Journal
from spark_web import forum_intake, increment_timeline as timeline, legacy, project_lifecycle, storage


TOPIC = cell.TOPIC


class IncrementTimeline(unittest.TestCase):
    def setUp(self):
        self.store = storage.Store(Path(self.enterContext(TemporaryDirectory())) / "state.db")
        self.board = dict(board_whitelist={}, classified=dict(in_progress=[dict(id=int(TOPIC))]))
        self.row = dict(topic_id=TOPIC, current_status="In-Progress", stages=[])
        self.tracking = dict(projects=[self.row])
        self.enterContext(patch.object(legacy, "load_cache", return_value=self.board))
        self.enterContext(patch.object(legacy, "decision_meetings", return_value=[]))
        posts = cell.source_posts()
        self.source = dict(id=int(TOPIC), post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        self.capture(6)

    def capture(self, hour):
        forum_intake.capture(self.store, dict(id=TOPIC), self.source, f"2026-12-29T{hour:02}:00:00Z")

    def current(self):
        with self.store.read_snapshot() as db:
            return project_lifecycle.Catalog(db, tracking=self.tracking).build(TOPIC)

    def test_current_clock_only_does_not_invalidate_business_result(self):
        initial = self.current()
        before = timeline.project(initial)
        self.assertEqual(len(before["timeline"]), 1 + len(initial["events"]))
        self.assertEqual(len(before["stage"]), 1)
        for items in before.values():
            for key, value in items.items():
                self.assertRegex(key, "^[a-f0-9]{64}$")
                self.assertRegex(value, "^[a-f0-9]{64}$")
        self.capture(7)
        refreshed = self.current()
        self.assertNotEqual(initial["revision"], refreshed["revision"])
        self.assertEqual(before, timeline.project(refreshed))

    def test_edit_tracks_prior_version_then_hidden_source_removes_both(self):
        before = timeline.project(self.current())
        last = self.source["post_stream"]["posts"][-1]
        last.update(cooked="隔离环境模拟编辑", updated_at="2026-12-29T07:10:00Z")
        self.capture(8)
        data = self.current()
        old, = (row for row in data["events"] if row["kind"] == "post_revision")
        edited = timeline.project(data)
        self.assertEqual(len(edited["timeline"]), len(before["timeline"]) + 1)
        self.assertEqual(edited["stage"], before["stage"])
        old["post_id"] += 1
        self.reject(data)
        last["hidden"] = True
        self.capture(9)
        hidden = timeline.project(self.current())
        self.assertEqual(len(hidden["timeline"]), len(before["timeline"]) - 1)
        self.assertNotIn(storage.checksum(["event", TOPIC, old["id"]]), hidden["timeline"])

    def reject(self, data):
        data.pop("revision")
        data["revision"] = storage.checksum(data)
        with self.assertRaises(ValueError):
            timeline.project(data)

    def test_cross_topic_link_or_duplicate_event_blocks_even_when_resigned(self):
        data = self.current()
        initial = deepcopy(data)
        timeline.project(data)
        self.assertEqual(data, initial)
        for change in (dict(url="https://talk.nervos.org/t/10644/23"),
                       dict(related=["reviews/10644/opinion/" + "a"*24]),
                       dict(floor=7), dict(post_id=initial["events"][-1]["post_id"])):
            broken = deepcopy(data)
            broken["events"][0].update(change)
            self.reject(broken)
        broken = deepcopy(data)
        broken["events"].append(broken["events"][0])
        broken["counts"]["post"] += 1
        self.reject(broken)
        data["events"][0]["version"] = "a"*64
        with self.assertRaises(ValueError):
            timeline.project(data)

    def test_tracking_correction_and_stage_conflict_invalidate_only_owner(self):
        with self.store.read_snapshot() as db:
            before = timeline.dependencies(db, self.tracking, self.board, [])
            self.assertEqual(before(TOPIC), timeline.inputs(db, TOPIC, self.tracking, self.board, []))
            prior = timeline.project(self.current())
            self.row["manual_update_weekdays"] = {"0": "二"}
            changed = timeline.dependencies(db, self.tracking, self.board, [])
            self.assertNotEqual(before(TOPIC), changed(TOPIC))
            self.assertEqual(before("10644"), changed("10644"))
            self.assertEqual(len(timeline.corrections(self.tracking)[TOPIC]), 1)
            self.row["current_status"] = "Pending"
            after = self.current()
            self.assertTrue(after["stage_check"]["needs_review"])
            self.assertNotEqual(prior["stage"], timeline.project(after)["stage"])
            self.assertEqual(self.row["current_status"], "Pending")
            self.assertEqual(db.total_changes, 0)
            self.tracking["projects"].append(self.row)
            with self.assertRaises(ValueError):
                timeline.dependencies(db, self.tracking, self.board, [])

    def test_same_grant_rechecks_peers_without_sharing_their_keys(self):
        with self.store.read_snapshot() as db:
            before = timeline.dependencies(db, self.tracking, self.board, [])
            self.tracking["projects"].append(dict(topic_id="9731", current_status="In-Progress"))
            after = timeline.dependencies(db, self.tracking, self.board, [])
            self.assertNotEqual(after("9731"), after("9863"))
            self.assertNotEqual(before("9863"), after("9863"))
            self.assertEqual(before(TOPIC), after(TOPIC))

    def test_dependency_changes_with_archived_source_and_ownership(self):
        with self.store.read_snapshot() as db:
            before = timeline.dependencies(db, self.tracking, self.board, [])
        self.source["post_stream"]["posts"][-1]["hidden"] = True
        self.capture(7)
        with self.store.read_snapshot() as db:
            after = timeline.dependencies(db, self.tracking, self.board, [])
            self.assertNotEqual(before(TOPIC), after(TOPIC))
            self.assertEqual(before("10644"), after("10644"))
            self.assertNotEqual(before(TOPIC), before("10644"))
            self.assertNotEqual(after(TOPIC), timeline.inputs(db, TOPIC, self.tracking, self.board, [{}]))

    def replay(self, journal, sequence, *, blocked=()):
        stamp = f"2026-12-29T10:{sequence:02}:00Z"
        with self.store.read_snapshot() as db:
            result = increment_views.timeline(db, self.tracking, self.board, journal, sequence, stamp, blocked=blocked)
            self.assertEqual(db.total_changes, 0)
            return result

    def test_blocked_topic_omits_even_cached_rows_and_does_not_stall_another(self):
        forum_intake.capture(self.store, dict(id=SAIL), sail_capture(), "2026-12-29T06:00:00Z")
        sail = dict(topic_id=SAIL, current_status="In-Progress")
        self.tracking["projects"].append(sail)
        journal = Journal(self.enterContext(closing(sqlite3.connect(":memory:"))))
        first, failed, touched = self.replay(journal, 1)
        self.assertEqual((failed, set(touched)), ([], {TOPIC, SAIL}))
        saved = journal.status("timeline", TOPIC)
        sail["current_status"] = "Completion"
        self.row["current_status"] = "Pending"
        partial, failed, touched = self.replay(journal, 2, blocked={TOPIC})
        self.assertEqual((failed, touched), ([(TOPIC, "source")], [SAIL]))
        self.assertEqual(journal.status("timeline", TOPIC), saved)
        for name, rows in partial.items():
            self.assertEqual(rows, journal.rows(name, SAIL))
        restored, failed, touched = self.replay(journal, 3)
        self.assertEqual((failed, touched), ([], [TOPIC]))
        self.assertNotEqual(restored["stage"], first["stage"])
        self.assertEqual(len(restored["stage"]), 2)
        self.assertEqual(restored["timeline"], first["timeline"])

    def test_manual_weekday_change_after_restart_invalidates_only_same_grant(self):
        # Curated AirFi subjects share one grant but keep distinct timelines.
        owner = dict(topic_id="9731", current_status="In-Progress")
        self.tracking["projects"].extend([owner, dict(topic_id="9863")])
        path = self.store.path.parent / "progress.db"
        with closing(sqlite3.connect(path)) as conn:
            journal = Journal(conn)
            first, failed, touched = self.replay(journal, 1)
            self.assertEqual((failed, set(touched)), ([], {TOPIC, "9731", "9863"}))
            original = journal.status("stage", "9731")["updated_at"]
        with closing(sqlite3.connect(path)) as conn:
            journal = Journal(conn)
            self.assertEqual(self.replay(journal, 1), (first, [], []))
            self.assertEqual(conn.total_changes, 0)
            owner["manual_update_weekdays"] = {"0": "二"}
            revised, failed, touched = self.replay(journal, 2)
            self.assertEqual((failed, set(touched)), ([], {"9731", "9863"}))
            for name in ("timeline", "stage"):
                self.assertEqual(first[name], revised[name])
            self.assertEqual(original, journal.status("stage", "9731")["updated_at"])
            self.assertEqual(revised["corrections"], timeline.corrections(self.tracking)["9731"])
            self.assertNotEqual(revised["corrections"], first["corrections"])
            self.assertEqual(self.replay(journal, 3), (revised, [], []))
