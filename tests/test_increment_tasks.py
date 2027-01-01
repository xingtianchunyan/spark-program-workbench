"""Four independent committee sessions over the real CellCat and Tranfr windows."""
from contextlib import closing
from datetime import datetime, timedelta
import sqlite3
import unittest
from unittest.mock import patch

import test_lifecycle_replay as replay
from spark_web import increment_tasks as tasks, review_matters
from spark_web.increment_journal import Journal
from spark_web.storage import checksum


HOST, A, B, C = replay.HOST, replay.A, replay.B, replay.C
WEEK, NEXT = replay.cell.WEEK, replay.matters.NEXT
TRANFR = replay.matters.TRANFR


class TaskReplay(unittest.TestCase):
    def setUp(self):
        run = replay.LifecycleReplay()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.m, self.f = run.m, run.f
        self.db = self.enterContext(closing(sqlite3.connect(":memory:")))
        self.journal = Journal(self.db)

    def compare(self, sequence, week=WEEK):
        self.f.when = (datetime.fromisoformat(self.f.when) + timedelta(seconds=1)).isoformat()
        with self.f.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            expected = tasks.full(conn, week, self.f.when)
            self.assertEqual(set(expected), {HOST, A, B, C})
            args = conn, week, self.f.when, self.journal, sequence
            self.assertEqual(tasks.incremental(*args), expected)
            writes = self.db.total_changes
            with patch.object(tasks, "_project", side_effect=AssertionError("duplicate recalculation")):
                self.assertEqual(tasks.incremental(*args), expected)
            self.assertEqual(self.db.total_changes, writes)
            self.assertEqual(conn.total_changes, 0)
        return expected

    def check_subject(self, rows, who, week, kind, floor):
        # Verify the actual per-member response and not just two copies of the same calculation.
        view = self.m.view(who, week)
        item = replay.matters.subject(view, kind, floor)
        key = checksum([who, week, self.m.topic, view["number"], item["id"]])
        status = review_matters._request_status(item["id"], view["execution"])
        expected = checksum([item, view["matters"]["can_vote"], view["matters"]["can_comment"], status])
        self.assertEqual(rows[who][key], expected)
        return item

    def test_separate_payment_and_delivery_results_track_four_live_views(self):
        self.m.load_tranfr()
        for who in (A, B, C):
            page = self.m.view(who)
            self.f.call(who, replay.cell.OPINIONS, dict(topic_id=TRANFR, week=WEEK, number=page["number"],
                        material=page["material"], review_scene=page["execution"]["scene"],
                        decision="通过评审", note="模拟验收"))
        original = self.f.store.query("SELECT * FROM async_minutes ORDER BY id")
        self.assertTrue(original)
        before = self.compare(1)
        for who in (A, B, C, HOST):
            item = self.check_subject(before, who, WEEK, "payment", 30)
            self.assertEqual(item["votes"], {})
            self.assertEqual(self.m.view(who)["votes"], {"通过评审": 3})
        self.m.ballot(A, replay.matters.subject(self.m.view(A), "payment", 30), "", "只留言")
        comments = self.compare(2)
        self.assertNotEqual(before, comments)
        self.assertEqual(self.check_subject(comments, A, WEEK, "payment", 30)["votes"], {})
        for who in (A, B, C):
            panel = self.f.call(who, "/api/committee-tasks?contract=v1")
            self.assertIn(TRANFR, [r["topic_id"] for r in panel["tasks"]["vote"]])
        for who in (A, B, C):
            self.m.ballot(who, replay.matters.subject(self.m.view(who), "payment", 30),
                          "同意拨款", "模拟拨款表态")
        after = self.compare(3)
        for who in (A, B, C, HOST):
            item = self.check_subject(after, who, WEEK, "payment", 30)
            self.assertEqual(item["votes"], {"同意拨款": 3})
            key = checksum([who, WEEK, TRANFR, self.m.view(who)["number"], "assignment"])
            self.assertNotEqual(after[who][key], comments[who][key])
        # The delivery ballot may have a tally. Advisory payment votes and
        # projection retries must never replace it or post a new decision.
        self.assertEqual(self.f.store.query("SELECT * FROM async_minutes ORDER BY id"), original)
        self.assertFalse(self.f.store.review_drafts())
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def test_overlapping_period_uses_owner_week_and_never_moves_a_ballot(self):
        self.m.open_overlap()
        self.m.ballot(B, replay.matters.subject(self.m.view(B), "milestone"), "通过评审", "模拟补评")
        owner, next_week = self.compare(1), self.compare(1, NEXT)
        self.assertFalse(self.check_subject(owner, B, WEEK, "milestone", 23)["read_only"])
        self.assertFalse(owner[B].keys() & next_week[B].keys())
        self.f.when = "2027-01-01T00:01:00+08:00"
        self.m.refresh_week()
        old, active = self.compare(2), self.compare(2, NEXT)
        previous = self.check_subject(old, B, WEEK, "milestone", 23)
        self.assertTrue(previous["read_only"])
        self.assertEqual(previous["votes"], {"通过评审": 1})
        handoff = self.check_subject(active, B, NEXT, "milestone", 23)
        self.assertFalse(handoff["items"])
        self.assertEqual(handoff["history"][0]["origin_week"], WEEK)

    def test_failed_projection_blocks_stale_tasks_and_retries_without_erasing_votes(self):
        self.m.load_tranfr()
        first = self.compare(1)
        self.m.ballot(C, replay.matters.subject(self.m.view(C), "payment", 30), "暂缓拨款", "模拟变更")
        self.f.when = (datetime.fromisoformat(self.f.when) + timedelta(seconds=1)).isoformat()
        with self.f.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            args = conn, WEEK, self.f.when, self.journal, 2
            with patch.object(tasks, "_project", side_effect=ValueError("interruption")), self.assertRaises(ValueError):
                tasks.incremental(*args)
            who = sorted(first)[0]
            key = WEEK + "/" + checksum(who)
            self.assertEqual(self.journal.status("tasks", key)["business"], "stale")
            self.assertEqual(self.journal.rows("tasks", key), first[who])
            recovered = tasks.incremental(*args)
            self.assertEqual(recovered, tasks.full(conn, WEEK, self.f.when))
            self.assertEqual(self.journal.status("tasks", key)["retries"], 1)
            self.assertNotEqual(recovered, first)
            with self.assertRaises(ValueError):
                tasks.full(conn, NEXT, self.f.when)
