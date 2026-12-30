"""Replay independent Talk intake without a network or external services."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest

from spark_web import forum_intake as intake
from spark_web.storage import Store


def stamp(day):
    return f"2026-12-{day:02d}T05:45:00+00:00"


def post(number, **fields):
    return {**dict(topic_id=777, post_number=number, id=1000 + number, username="owner",
                   cooked="Report " + str(number), created_at=stamp(1)), **fields}


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "test.db")

    def collect(self, *posts, day=2, board=None, **topic):
        return intake.capture(self.store, board or dict(id=777, author="owner"),
                              {**dict(id=777, post_stream=dict(posts=list(posts))), **topic}, stamp(day))

    def current(self):
        with self.store.read_snapshot() as conn:
            return intake.read(conn, "777")

    def dump(self):
        with self.store.read_snapshot() as conn:
            return list(conn.iterdump())

    def test_unordered_repeat_and_addition_with_unrelated_legacy_cursor(self):
        self.store.upsert_project("777", "Example", "", "in_progress", 10)
        self.assertEqual(self.collect(post(2), post(1)), dict(
            first_scan=True, highest=2, topic_id="777", added=[1, 2], edited=[], restricted=[]))
        before = self.dump()
        self.assertEqual(self.collect(post(1), post(2))["added"], [])
        self.assertEqual(before, self.dump())
        self.assertEqual(self.collect(post(1), post(2), post(3), day=3)["added"], [3])
        self.assertEqual(self.current()["highest"], 3)
        self.assertEqual(self.store.query("SELECT last_forum_post_number AS n FROM projects")[0]["n"], 10)
        self.assertEqual(self.store.query("SELECT * FROM sync_jobs"), [])

    def test_missing_floor_wrong_topic_and_incomplete_thread_do_not_advance(self):
        self.collect(post(1), post(2))
        before = self.dump()
        for posts, args in [
            ([], {}), ([post(1)], {}), ([post(1), post(3)], {}),
            ([post(1), post(2)], {"highest_post_number": 3}),
            ([post(1), post(2)], {"board": dict(id=777, posts_count=3)}),
            ([post(1), post(2)], {"_fetch_incomplete": True}),
            ([post(1), post(2)], {"_fetch_error": "interrupted"}),
            ([], {"post_stream": dict(posts=[post(1), post(2)], stream=[1001, 1002, 1003])}),
            ([], {"post_stream": dict(posts=[post(1), post(2)], stream=[1001, 1004])}),
            ([post(1), post(2)], {"id": 888}),
            ([post(1), post(2, topic_id=888)], {}),
            ([post(1), post(2, id=1001)], {}),
            ([post(1), post(1)], {}),
            ([post(1), post(2, id=1234)], {}),
            ([post(1), post(2, cooked="")], {}),
            ([post(1), post(2, created_at=stamp(7))], {}),
            ([post(1), post(2)], {"board": dict(id=777, author="different")}),
        ]:
            with self.subTest(posts=posts, args=args), self.assertRaises(intake.IntakeError):
                self.collect(*posts, day=3, **args)
        self.assertEqual(self.dump(), before)

    def test_edit_archived_once_and_redacted(self):
        self.collect(post(1), post(2, cooked="<p>First draft</p> user@example.com"))
        old = self.current()["posts"]["2"]
        changed = post(2, cooked="New text", updated_at=stamp(3))
        result = self.collect(post(1), changed, day=4)
        self.assertEqual((result["added"], result["edited"]), ([], [2]))
        self.assertNotEqual(old["revision"], self.current()["posts"]["2"]["revision"])
        self.assertEqual(self.collect(post(1), changed, day=5)["edited"], [])
        history = self.store.query("SELECT value FROM meta WHERE key GLOB 'forum_prior:*'")
        self.assertEqual(len(history), 1)
        self.assertIn("First draft", history[0]["value"])
        self.assertNotIn("user@example.com", str(self.dump()))

    def test_version_conflict_on_later_floor_rolls_back_whole_thread(self):
        self.collect(post(1), post(2, updated_at=stamp(2)))
        before = self.dump()
        for day in (1, 2):
            with self.assertRaises(intake.IntakeError):
                self.collect(post(1, cooked="Edited", updated_at=stamp(3)),
                             post(2, cooked="Different", updated_at=stamp(day)), day=4)
        self.assertEqual(self.dump(), before)

    def test_hidden_deleted_and_system_have_no_evidence(self):
        self.collect(post(1), post(2))
        result = self.collect(post(1), post(2, hidden=True, cooked="hidden text"),
                              post(3, user_deleted=True, cooked="deleted text"),
                              post(4, deleted_at=stamp(2), cooked="removed text"),
                              post(5, post_type=3, cooked="system text"),
                              post(6), day=3)
        self.assertEqual(result["restricted"], [2, 3, 4, 5])
        self.assertEqual(result["added"], [6])
        self.assertNotIn("Report 2", str(self.current()))
        for marker in ("hidden text", "removed text", "deleted text", "system text"):
            self.assertNotIn(marker, str(self.dump()))
        with self.assertRaises(intake.IntakeError):
            self.collect(*map(post, range(1, 7)), day=4)

    def test_stale_or_competing_scans_cannot_replace_newer_material(self):
        gate = threading.Barrier(2)

        def collect(day):
            gate.wait(timeout=5)
            try:
                self.collect(post(1), post(2, cooked=str(day), updated_at=stamp(day)), day=day)
            except intake.IntakeError:
                return False
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertTrue(list(pool.map(collect, [2, 3]))[1])
        self.assertEqual(self.current()["posts"]["2"]["text"], "3")
        for day in (2, 3):
            with self.assertRaises(intake.IntakeError):
                self.collect(post(1), post(2), day=day)

    def test_complete_index_can_skip_numbers_without_fabricating_a_tombstone(self):
        def indexed(floors, **overrides):
            rows = [post(i) for i in floors]
            return dict(dict(post_stream=dict(stream=[r['id'] for r in rows], posts=rows),
                             highest_post_number=max(floors), posts_count=len(rows)), **overrides)
        details = indexed([1, 3, 7])
        self.assertEqual(self.collect(**details)["gaps"], [[2, 2], [4, 6]])
        self.assertEqual(self.current()["highest"], 7)
        self.assertEqual(self.collect(**details)["added"], [])
        before = self.dump()
        for sample in (indexed([1, 7]), indexed([3, 7]), indexed([1, 3, 7], posts_count=4),
                       indexed([1, 3, 7], highest_post_number=8), indexed([1, 3, 7], _fetch_incomplete=True)):
            with self.assertRaises(intake.IntakeError):
                self.collect(**sample, day=3)
            self.assertEqual(before, self.dump())
        changed = indexed([1, 3, 7])
        changed["post_stream"]["stream"][1] = changed["post_stream"]["posts"][1]["id"] = 9000
        with self.assertRaises(intake.IntakeError):
            self.collect(**changed, day=3)
        self.assertEqual(before, self.dump())
        corrupt = self.current()
        del corrupt["posts"]["3"]
        with self.assertRaises(intake.IntakeError):
            intake.validate_snapshot(corrupt)

    def test_index_pagination_uses_post_ids_and_detects_missing_result(self):
        from unittest.mock import patch
        from spark_web import forum, liaison_corpus
        for reply in ([post(5)], [], [post(3)]):
            first = dict(id=777, posts_count=2, highest_post_number=5,
                         post_stream=dict(posts=[post(1)], stream=[1001, 1005]))
            second = {"post_stream": {"posts": reply}}
            with patch.object(forum, "_request_json", side_effect=[first, second]) as get, \
                    patch.object(liaison_corpus, "ingest"):
                result = forum.fetch_topic("777")
                self.assertIn("post_ids%5B%5D=1005", get.call_args.args[0])
            self.assertEqual(bool(result.get("_fetch_incomplete")), reply != [post(5)])
