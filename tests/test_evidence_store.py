"""T37. Exercise the detached projection with no service connection or raw archive writes."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
import unittest

from spark_web import evidence_store as store, forum_intake


def stamp(day):
    return f"2026-12-{day:02d}T00:00:00Z"


def thread(topic=12, floors=(1, 3)):
    rows = [dict(id=100+n, topic_id=topic, post_number=n, version=1, user_id=73,
                 username="writer", created_at=stamp(1), cooked=f"material {n} writer@example.org")
            for n in floors]
    return dict(id=topic, highest_post_number=max(floors), posts_count=len(floors),
                post_stream=dict(posts=rows, stream=[r["id"] for r in rows]))


class Projection(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        store.init(self.db)
        self.topic = thread()
        store.capture(self.db, self.topic, stamp(2))

    def dump(self):
        return "\n".join(self.db.iterdump())

    def test_keys_include_identity_not_revision(self):
        tx = "0x"+"a"*64
        keys = [("talk", "12", "101"), ("talk", "123", "101"),
                ("chain", "ckb", tx, "1", "CKB"), ("chain", "ckb", tx, "2", "CKB"),
                ("chain", "ckb", tx, "1", "USDI"), ("chain", "eth", tx, "1", "USDT"),
                ("attachment", "12", "101"), ("legacy", "archive", "ab", "c"),
                ("legacy", "archive", "a", "bc")]
        values = [store.source_key(*k) for k in keys]
        self.assertEqual(len(set(values)), len(keys))
        for v, k in zip(values, keys):
            self.assertRegex(v, "^[0-9a-f]{64}$")
            self.assertEqual(v, store.source_key(*k))
        for key in [("talk", "0", "1"), ("talk", "12", "001"), ("talk", "12", 1),
                    ("chain", "ckb", tx, "-1", "CKB"), ("chain", "eth", tx, "0", "CKB"),
                    ("chain", "ckb", "a", "0", "CKB"), ("legacy", "test", "foo", ""),
                    ("attachment", "x", "\n"), ("unknown", "x")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                store.source_key(*key)

    def test_closed_to_business_database_and_outer_rollback(self):
        real = sqlite3.connect(":memory:")
        self.addCleanup(real.close)
        real.execute("CREATE TABLE meta (key, value)")
        before = list(real.iterdump())
        for f in (store.init, store.records, lambda c: store.capture(c, self.topic, stamp(2))):
            with self.assertRaises(ValueError):
                f(real)
        self.assertEqual(before, list(real.iterdump()))
        before = self.dump()
        self.db.execute("BEGIN")
        store.capture(self.db, thread(floors=(1, 3, 4)), stamp(3))
        self.db.rollback()
        self.assertEqual(before, self.dump())

    def test_idempotence_redaction_and_unrelated_metadata(self):
        before = self.dump()
        self.assertNotIn("writer@example.org", before)
        store.init(self.db)
        store.capture(self.db, dict(self.topic, title="author@example.org"), stamp(2))
        self.assertEqual(before, self.dump())
        store.capture(self.db, self.topic, stamp(3))
        self.assertEqual(2, self.db.execute("SELECT COUNT(*) FROM talk_observation").fetchone()[0])
        self.assertEqual(len(store.records(self.db, history=True)), 2)
        self.assertEqual({n for _, n, _ in store.records(self.db)}, {1, 3})

    def test_revisions_without_unauthorized_history(self):
        prior = store.records(self.db)
        first, last = self.topic["post_stream"]["posts"]
        last.update(cooked="revision two", version=2, updated_at=stamp(3))
        store.capture(self.db, self.topic, stamp(4))
        self.assertEqual(store.records(self.db, history=True), prior | store.records(self.db))
        last.update(hidden=True, cooked="secret material")
        store.capture(self.db, self.topic, stamp(5))
        self.assertNotIn("revision two", self.dump())
        self.assertNotIn("material 3", self.dump())
        self.assertNotIn("secret material", self.dump())
        current = store.records(self.db)
        self.assertEqual(current, store.records(self.db, history=True))
        self.assertEqual(set(next(v for (_, n, _), v in current.items() if n == 3)),
                         {"post_id", "restricted", "revision"})
        last.update(hidden=False)
        with self.assertRaises(ValueError):
            store.capture(self.db, self.topic, stamp(6))

    def test_failed_second_edit_rolls_back_and_no_rebinding(self):
        before = self.dump()
        for changes in (dict(user_id=99), dict(created_at=stamp(2)), dict(version=1),
                        dict(updated_at=stamp(1)), dict(id=904)):
            topic = deepcopy(self.topic)
            for p in topic["post_stream"]["posts"]:
                p.update(cooked="edit", updated_at=stamp(3), version=2)
            topic["post_stream"]["posts"][1].update(changes)
            topic["post_stream"]["stream"][1] = topic["post_stream"]["posts"][1]["id"]
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                store.capture(self.db, topic, stamp(4))
            self.assertEqual(before, self.dump())
        with self.assertRaises(ValueError):
            store.capture(self.db, thread(topic=23), stamp(4))
        self.assertEqual(before, self.dump())

    def test_incomplete_missing_stale_and_conflicting_observations(self):
        before = self.dump()
        for t, day in ((self.topic, 1), (thread(floors=(1, 3, 4)), 2), (thread(floors=(1,)), 3),
                       (dict(self.topic, issues=[{}]), 3), (dict(self.topic, visible=False), 3),
                       (dict(self.topic, archetype="private_message"), 3), (dict(self.topic, posts_count=4), 3),
                       (dict(self.topic, post_stream=dict(self.topic["post_stream"], stream=[103, 101])), 3)):
            with self.subTest(day=day), self.assertRaises(ValueError):
                store.capture(self.db, t, stamp(day))
            self.assertEqual(before, self.dump())

    def test_public_post_without_a_member_identity(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store.init(db)
        topic = thread()
        topic["post_stream"]["posts"][-1]["user_id"] = -1
        store.capture(db, topic, stamp(2))
        self.assertEqual(len(store.records(db)), 2)
        self.assertIsNone(db.execute("SELECT author_id FROM talk_source WHERE floor=3").fetchone()[0])

    def test_corrupted_body_cannot_be_read(self):
        self.db.execute("UPDATE talk_revision SET payload='{}'")
        with self.assertRaises(ValueError):
            store.records(self.db)


if os.getenv("SPARK_CHAIN_ARCHIVE") and (Path(os.environ["SPARK_CHAIN_ARCHIVE"]).parent / "talk").is_dir():
    class PublicProjection(unittest.TestCase):
        def test_real_windows_match_current_intake(self):
            from tools import source_archive, source_talk
            reader = source_archive.Archive(Path(os.environ["SPARK_CHAIN_ARCHIVE"]).parent / "talk", offline=True)
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            store.init(db)
            # Live archives can contain updates after the original rehearsal date.
            at = max(row["captured_at"] for row in reader.manifest())
            for key in ("11308", "10644", "10562", "11421"):
                topic = source_talk.collect(reader.fetch, key)
                store.capture(db, topic, at)
                observed = store.records(db)
                expected = forum_intake._collect({}, topic, key, forum_intake._time(at))
                self.assertEqual({str(n): v for (t, n, _), v in observed.items() if t == key}, expected)
            self.assertEqual(observed, store.records(db, history=True))
            self.assertNotIn("cooked", json.dumps(list(observed.values())))
