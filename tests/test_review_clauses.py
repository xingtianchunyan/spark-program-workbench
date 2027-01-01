"""Exercise clause history beside four disposable sessions, never a service write."""
import os
import sqlite3
import unittest

import test_lifecycle_replay as replay
import test_review_thread as thread
from spark_web import agenda_rounds, forum_intake, review_clauses as clauses
from spark_web.storage import ReviewConflict

HOST, A, B, C = replay.HOST, replay.A, replay.B, replay.C
TRANFR = "topic_id=10644&week=" + replay.cell.WEEK
PAYMENT = TRANFR + "&subject=30/payment"
SAIL = "topic_id=10562&week=" + replay.cell.WEEK
CELL = "topic_id=11308&week=" + replay.cell.WEEK
AT = "2026-12-29T11:00:00Z"


class ClauseReplay(unittest.TestCase):
    def setUp(self):
        run = thread.ReadThread()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.f, self.m, self.snapshot = run.f, run.m, run.snapshot
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        clauses.init(self.db)

    def read(self, who=HOST, raw=TRANFR):
        with self.f.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            return clauses.query(self.db, conn, raw, who)

    def write(self, who, action, floor, *, clause="requirement", raw=TRANFR, kind="prior_requirement",
              previous="", version=None, revision=None, reason="模拟离线核对"):
        with self.f.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            if revision is None:
                topic = raw.split("&")[0].split("=")[1]
                revision = forum_intake.read(conn, topic)["posts"][str(floor)]["revision"]
            if version is None:
                version = clauses.query(self.db, conn, raw, who)["clause_version"]
            return clauses.append(self.db, conn, raw, who, action=action, floor=floor, clause=clause,
                                  kind=kind, revision=revision, reason=reason, at=AT,
                                  previous=previous, version=version)

    def test_two_clauses_revisions_and_conflicts_do_not_cross_to_payment(self):
        self.m.load_tranfr()
        before = self.snapshot()
        initial = self.read()
        floor = 14 if os.getenv("SPARK_TRANFR_TOPIC") else 22
        keys = [c["clause_id"] for c in initial.get("clause_candidates", ()) if c["floor"] == floor]
        if os.getenv("SPARK_TRANFR_TOPIC"):
            self.assertEqual(len(set(keys)), 2)
        first, second = keys[:2] if keys else ("frontend", "sdk")
        left = self.write(HOST, "register", floor, clause=first)
        right = self.write(A, "register", floor, clause=second)
        stale = self.read(B)["clause_version"]
        with self.assertRaises(ReviewConflict):
            self.write(HOST, "register", floor, clause=first)
        with self.assertRaises(ReviewConflict):
            self.write(B, "correct", 1, clause=first, previous=left, raw=PAYMENT)
        with self.assertRaises(ReviewConflict):
            self.write(A, "register", floor, clause=keys[0] if keys else "a"*64, raw=PAYMENT)
        checked = self.write(C, "check", floor, clause=second, previous=right)
        with self.assertRaises(ReviewConflict):
            self.write(B, "correct", 1, clause=second, previous=right, version=stale)
        with self.assertRaises(ReviewConflict):
            self.write(B, "correct", 1, clause=second, previous=right)
        changed = self.write(B, "correct", 1, clause=first, previous=left)
        for who in self.f.sessions:
            view = self.read(who)
            original = self.f.call(who, "/api/meeting-items/thread?" + TRANFR)["evidence"]
            self.assertEqual({k: view[k] for k in original}, original)
            self.assertEqual([r["id"] for r in view["candidates"]], [changed, checked])
            self.assertEqual([r["actor"] for r in view["clause_history"]], [HOST, A, C, B])
            self.assertEqual([r["previous"] for r in view["clause_history"]], ["", "", right, left])
            self.assertEqual([r["status"] for r in view["candidates"]], ["待核实"]*2)
            self.assertEqual(self.read(who, PAYMENT)["clause_history"], [])
            if os.getenv("SPARK_TRANFR_TOPIC"):
                self.assertTrue(view["clause_history"][0]["seed"])
                self.assertTrue(view["clause_history"][0]["link"].endswith("/10644/14"))
        moved = self.write(A, "correct", 1, clause=second, previous=checked)
        self.assertEqual([r["id"] for r in self.read()["candidates"]], [changed, moved])
        self.assertEqual(self.db.total_changes, 5)
        self.assertEqual(self.snapshot(), before)

    def test_replacement_requires_a_later_pinned_decision_and_matching_prior_clause(self):
        if not os.getenv("SPARK_SAIL_TOPIC"):
            # CI excerpts omit the extension decision entirely. Fail closed.
            self.m.load_tranfr()
            first = self.write(HOST, "register", 1)
            with self.assertRaises(ReviewConflict):
                self.write(A, "supersede", 22, kind="effective_change", previous=first)
            self.assertEqual(self.db.total_changes, 1)
            return
        posts = replay.sail_capture()["post_stream"]["posts"][:30]
        source = dict(id=10562, post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        forum_intake.capture(self.f.store, source, source, self.f.when)
        with self.f.store.transaction() as conn:
            archive = forum_intake.read(conn, "10562")
            agenda_rounds.write(conn, "10562", replay.cell.WEEK, dict(
                bucket="in_progress", number=1, floor=30, execution_scene="final",
                execution_materials=archive["review"]["materials"]))
        before = self.snapshot()
        first = self.write(HOST, "register", 2, kind="original_grant", raw=SAIL)
        with self.assertRaises(ReviewConflict):
            self.write(A, "supersede", 27, kind="effective_change", previous=first, raw=SAIL)
        later = self.write(A, "supersede", 24, kind="effective_change", previous=first, raw=SAIL)
        other = self.write(B, "register", 27, clause="documents", raw=SAIL)
        with self.assertRaises(ReviewConflict):
            self.write(C, "supersede", 24, clause="documents", kind="effective_change",
                       previous=other, raw=SAIL)
        for who in self.f.sessions:
            view = self.read(who, SAIL)
            self.assertEqual([r["id"] for r in view["clause_history"]], [first, later, other])
            self.assertEqual(view["clause_history"][1]["previous"], first)
            self.assertEqual([r["floor"] for r in view["items"] if r["kind"] == "current_submission"], [30, 29])
            self.assertIn("没有确定新截止日", next(r["relation"] for r in view["items"] if r["floor"] == 24))
            self.assertFalse(any("deadline" in r for r in view["candidates"]))
        self.assertEqual(self.snapshot(), before)

    def test_visibility_edit_and_unknown_members_never_promote_or_rebind(self):
        self.f.call(HOST, replay.cell.REFRESH, replay.cell.SUBJECT)
        with self.f.store.read_snapshot() as conn, self.assertRaises(ValueError):
            clauses.init(conn)
        with self.assertRaises(PermissionError):
            self.read("visitor", CELL)
        with self.assertRaises(PermissionError):
            self.write("visitor", "register", 22, raw=CELL)
        with self.assertRaises(ReviewConflict):
            self.write(A, "register", 22, raw=CELL, revision="f"*64)
        with self.assertRaises(ValueError):
            self.write(A, "register", 22, raw=CELL, reason=" ")
        first = self.write(A, "register", 22, raw=CELL, reason="模拟需隐藏理由")
        active = self.read(C, CELL)["candidates"][0]
        self.assertFalse(active["seed"])  # encouragement is not a requirement
        post = self.f.topic["post_stream"]["posts"][21]
        for update, state in ((dict(cooked="模拟公开修订", updated_at="2026-12-29T08:00:00Z"), "存在冲突"),
                              (dict(hidden=True), "资料缺失")):
            post.update(update)
            forum_intake.capture(self.f.store, {"id": 11308}, self.f.topic,
                                 "2026-12-29T09:00:00Z" if not post.get("hidden") else AT)
            view = self.read(B, CELL)
            old, = view["candidates"]
            self.assertEqual((old["status"], old["source"], old["id"]), (state, active["source"], first))
            self.assertNotIn("模拟需隐藏理由", str(view))
            self.assertNotIn("模拟公开修订", str(view))
            with self.assertRaises(ReviewConflict):
                self.write(C, "check", 22, raw=CELL, previous=first, revision=active["source"]["revision"])
        self.assertEqual(self.db.total_changes, 1)
