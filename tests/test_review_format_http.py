"""Four workbench accounts on a frozen public thread. All edits are simulated."""
import os
import unittest
from unittest.mock import patch

import test_review_thread as thread
from spark_web import forum_intake, review_format_store


class ReadFormatting(unittest.TestCase):
    def setUp(self):
        window = thread.ReadThread()
        self.addCleanup(window.doCleanups)
        window.setUp()
        self.run_case = window
        self.f = window.f
        self.post = self.f.topic["post_stream"]["posts"][-1]
        if not os.getenv("SPARK_CELLCAT_TOPIC"):
            self.post["cooked"] += '<table><tr><td>demo</td></tr></table>'
        self.url = thread.BASE + "&floor=23"

    def test_exact_replay_can_restore_format_without_a_new_ballot_or_cursor(self):
        with patch.object(review_format_store, "save"):
            self.run_case.capture(8)
        states = {who: self.f.call(who, self.url) for who in self.f.sessions}
        before, _ = self.run_case.snapshot()
        self.run_case.capture(8)
        after, _ = self.run_case.snapshot()
        self.assertEqual([s for s in after if "review_format:" not in s], before)
        self.run_case.capture(8)
        frozen = self.run_case.snapshot()
        self.assertEqual(after, frozen[0])
        for who, plain in states.items():
            self.assertEqual(self.f.call(who, self.url), plain)
            other = self.f.call(who, self.url + "&format=structured&snapshot=" + plain["snapshot"])
            item = other["posts"][0]
            formatted = item.pop("format")
            self.assertEqual(other, plain)
            self.assertIn("table", {r["kind"] for r in formatted["blocks"]})
            self.assertNotIn("<table", formatted["text"])
            self.f.call(who, self.url + "&format=html", code=400)
        self.assertEqual(frozen, self.run_case.snapshot())

    def test_hidden_or_changed_floor_never_serves_stale_format(self):
        self.run_case.capture(8)
        url = self.url + "&format=structured"
        first = self.f.call(thread.A, url)["posts"][0]
        self.assertIn("format", first)
        self.post.update(updated_at="2026-12-29T08:30:00Z", cooked="模拟修改。不包含格式。")
        self.run_case.capture(9)
        self.assertNotIn("format", self.f.call(thread.A, url)["posts"][0])
        previous = self.f.call(thread.B, url + "&revision=" + first["revision"])["posts"][0]
        self.assertEqual(previous["text"], first["text"])
        self.assertNotIn("format", previous)
        self.post["hidden"] = True
        self.run_case.capture(10)
        for who in self.f.sessions:
            row = self.f.call(who, url)["posts"][0]
            self.assertTrue(row["restricted"])
            self.assertNotIn("format", row)
            self.f.call(who, url + "&revision=" + first["revision"], code=404)

    def test_body_mismatch_never_attaches_to_an_existing_revision(self):
        self.run_case.capture(8)
        with self.f.store.transaction() as conn:
            old = forum_intake.read(conn, "11308")["posts"]["23"]
            review_format_store.save(conn, "11308", 23, old, dict(self.post, cooked="<del>other</del>"))
        page = self.f.call(thread.C, self.url + "&format=structured")
        self.assertNotIn("format", page["posts"][0])
        self.assertEqual(page["posts"][0]["revision"], old["revision"])
