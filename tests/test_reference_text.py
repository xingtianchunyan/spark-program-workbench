"""Replay the CellCat post stream. Additional edits and restrictions are local simulations."""
import sqlite3
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
from spark_web import forum_intake, mcp_history, reference_text as refs, review_calendar, review_thread
from spark_web.storage import ReviewConflict

TOPIC = cell.TOPIC
HIDDEN = [dict(status="unavailable", reason="来源当前不可见")]


class ReferenceText(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        self.posts = cell.source_posts()
        self.capture(1)
        self.original = self.select(23, "结项验收")

    def capture(self, hour, text=None):
        stamp = f"2026-12-30T{hour:02}:00:00Z"
        if text:
            self.posts[-1].update(cooked=text, updated_at=stamp)
        stream = dict(posts=self.posts, stream=[p["id"] for p in self.posts])
        forum_intake.capture(None, dict(id=TOPIC), dict(id=int(TOPIC), post_stream=stream),
                             stamp, connection=self.db)
        self.rows = review_thread._read(self.db, TOPIC)[1]

    def select(self, floor, text):
        row = self.rows[floor]
        start = row["text"].rindex(text)
        return dict(topic_id=TOPIC, floor=floor, post_id=row["post_id"], revision=row["revision"],
                    start=start, end=start + len(text))

    def test_exact_redacted_code_points_multiple_floors_and_shared_read_snapshot(self):
        self.capture(2, "重😀复 test@example.org 重😀复 e\u0301")
        selected = self.select(23, "重😀复 e\u0301")
        english = self.select(22, "updates")
        masked = self.select(23, "[已隐藏]")
        before = self.db.total_changes
        locators = [selected, english, masked]
        self.assertEqual(refs.validate(self.db, TOPIC, locators), locators)
        with patch.object(review_thread, "_read", wraps=review_thread._read) as read:
            cache = {}
            item, other, private = refs.render(self.db, TOPIC, locators, cache=cache)
            self.assertEqual([item], refs.render(self.db, TOPIC, [selected], cache=cache))
            self.assertEqual(read.call_count, 1)
        self.assertEqual((item["text"], item["start"], item["status"]), ("重😀复 e\u0301", 10, "current"))
        self.assertEqual((other["username"], other["text"]), (cell.HOST, "updates"))
        self.assertTrue(other["link"].endswith("/11308/22"))
        self.assertEqual(private["text"], "[已隐藏]")
        self.assertEqual(before, self.db.total_changes)

    def test_bad_shape_offsets_confirmation_and_injected_fields(self):
        ref = self.original
        self.assertEqual(refs.validate(self.db, TOPIC, []), [])
        for raw in (None, {}, [None], [{}], [ref, ref], [ref] * 13):
            with self.assertRaises(ValueError):
                refs.validate(self.db, TOPIC, raw)
        for extra in (dict(topic_id=11308), dict(floor=True), dict(post_id=False), dict(start=False), dict(end=2.0),
                      dict(end=ref["start"]), dict(start=-1), dict(start=0, end=1001),
                      dict(end=len(self.rows[23]["text"]) + 1), dict(revision="a" * 63),
                      dict(username="committee"), dict(link="x"), dict(text="通过")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                refs.validate(self.db, TOPIC, [dict(ref, **extra)])
        for bad in ([], [False], ["bad"], {}, [None, None]):
            with self.assertRaises(ValueError):
                refs.validate(self.db, TOPIC, [ref], confirmed=bad)
        self.capture(2, "a  b")
        with self.assertRaises(ValueError):
            refs.validate(self.db, TOPIC, [self.select(23, "  ")])

    def test_recheck_original_after_each_new_revision(self):
        original = [self.original]
        self.capture(2, "本地模拟第一次修订")
        current = self.rows[23]["revision"]
        shown, = refs.render(self.db, TOPIC, original)
        self.assertEqual((shown["text"], shown["status"], shown["current_revision"]),
                         ("结项验收", "changed", current))
        with self.assertRaises(ReviewConflict):
            refs.validate(self.db, TOPIC, original)
        combined = original + [self.select(23, "修订")]
        self.assertEqual(refs.validate(self.db, TOPIC, combined, confirmed=[current, None]), combined)
        self.capture(3, "本地模拟再次修订")
        with self.assertRaises(ReviewConflict):
            refs.validate(self.db, TOPIC, original, confirmed=[current])
        self.posts[-1]["hidden"] = True
        self.capture(4)
        self.denied(original)
        self.denied(combined[1:])

    def denied(self, locators):
        with self.assertRaises(ReviewConflict):
            refs.validate(self.db, TOPIC, locators)
        self.assertEqual(refs.render(self.db, TOPIC, locators), HIDDEN)

    def test_wrong_binding_missing_version_and_corrupt_prior(self):
        for extra in (dict(topic_id="10644"), dict(floor=22), dict(post_id=123), dict(revision="b" * 64)):
            self.denied([dict(self.original, **extra)])
        self.capture(2, "本地模拟修订")
        self.db.execute("UPDATE meta SET value='{}' WHERE key GLOB 'forum_prior:*'")
        self.denied([self.original])

    def test_stale_and_newer_legacy_cache_never_restore_quoted_text(self):
        stamp = "2026-12-30T02:00:00Z"
        cache = {}
        refs.render(self.db, TOPIC, [self.original], cache=cache)
        review_calendar.put(self.db, forum_intake.REVIEW_FAILURE + TOPIC, dict(at=stamp))
        self.assertEqual(refs.render(self.db, TOPIC, [self.original], cache=cache), HIDDEN)
        self.denied([self.original])
        self.capture(3)
        mcp_history.persist_topic(self.db, TOPIC, "2026-12-30T04:00:00Z",
                                  [dict(floor=23, at=stamp, role="applicant", text="部分正文")])
        self.denied([self.original])
