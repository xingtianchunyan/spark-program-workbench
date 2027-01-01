"""PR2's common HTTP contract on either isolated build, using actual public Talk windows."""
import os
import unittest

import test_review_thread as thread
import test_matters_replay as replay

BASE = "/api/meeting-items/"
REFS = {"reference_capabilities", "reference_context", "reference_reviews", "reference_history"}


class ComparisonContract(unittest.TestCase):
    def setUp(self):
        run = thread.ReadThread()
        self.addCleanup(run.doCleanups)
        run.setUp()
        self.m, self.f, self.snapshot = run.m, run.f, run.snapshot
        self.m.load_tranfr()
        self.target = os.getenv("SPARK_TEST_REVIEW_TARGET", "main")
        self.assertIn(self.target, ("main", "pilot"))

    def test_members_read_two_distinct_subjects_without_adopting_or_crossing_cursors(self):
        before = self.snapshot()
        cursors = set()
        for who in self.f.sessions:
            for key in ("primary", "30/payment"):
                query = "?topic_id=10644&week=" + replay.cell.WEEK
                if key != "primary":
                    query += "&subject=" + key
                focus = self.f.call(who, BASE + "focus" + query)
                self.assertEqual(focus["can_vote"], who != replay.HOST)
                self.assertEqual(focus["floor"], 30)
                url = BASE + "thread" + query
                first = self.f.call(who, url + "&limit=20")
                self.assertEqual(first["text_format"], "redacted_plain_text")
                self.assertEqual(first["next_after"], 20)
                self.assertEqual(REFS.intersection(first), REFS if self.target == "main" else set())
                if self.target == "main":
                    self.assertEqual(first["reference_capabilities"]["schema"], "spark.review.references.v1")
                self.assertEqual(first["personal"]["primary"], key == "primary")
                self.assertEqual(first["adopted"]["version"], focus["material_version"])
                self.assertNotIn(first["snapshot"], cursors)
                cursors.add(first["snapshot"])
                more = url + "&after=20&snapshot=" + first["snapshot"]
                last = self.f.call(who, more)
                self.assertIsNone(last["next_after"])
                self.assertEqual([p["floor"] for p in first["posts"] + last["posts"]], list(range(1, 31)))
                if os.getenv("SPARK_TRANFR_TOPIC"):
                    prior = [p["floor"] for p in first["evidence"]["items"] if p["kind"] == "prior_requirement"]
                    self.assertEqual(prior, [14] if key == "primary" else [])
                self.f.call(replay.B if who != replay.B else replay.HOST, more, code=409)
        self.assertEqual(len(cursors), 8)
        self.assertEqual(before, self.snapshot())

    def test_unsupported_or_incomplete_citation_never_writes_a_vote(self):
        for who in self.f.sessions:
            item = replay.subject(self.m.view(who), "payment", 30)
            previous = self.snapshot()
            self.m.act(who, "vote", item, 409 if self.target == "pilot" else 400,
                       id=item["id"], note="模拟缺少引用上下文", references=[])
            self.assertEqual(previous, self.snapshot())
