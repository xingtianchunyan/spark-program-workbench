"""Offline T43 checkpoint tests on the PayMOD thread and its actual nonconsecutive floors."""
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from spark_web import evidence_increment as inc, evidence_store
from spark_web.increment_journal import Journal
from spark_web.storage import checksum
from test_source_talk import paymod


def at(minute):
    return f"2026-12-30T03:{minute:02d}:00+00:00"


class Checkpoints(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "progress.sqlite"
        self.reopen()
        capture = os.environ.get("SPARK_PAYMOD_TOPIC")
        topic = json.loads(Path(capture).read_text(encoding="utf-8")) if capture else paymod()
        self.stream = topic["post_stream"]
        self.revisions = {r["id"]: checksum(r["cooked"]) for r in self.stream["posts"]}
        self.scope = ("talk", "11421")
        self.batch = inc.talk(self.scope[1], 1, None, at(1), self.stream["stream"], self.revisions)
        self.rows = {checksum(["post", post]): digest for post, digest in self.revisions.items()}

    def reopen(self):
        if hasattr(self, "db"):
            self.db.close()
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.j = Journal(self.db)

    def first(self):
        self.j.observe(self.batch)
        self.j.verify(self.batch, at(2))
        return self.j.apply(self.batch, at(3), self.rows)

    def test_index_gap_restart_and_partial_recovery(self):
        self.assertIsNone(self.j.status(*self.scope)["cursor"])
        ok = self.first()
        missing = dict(self.revisions)
        del missing[28389]
        partial = inc.talk(self.scope[1], 2, ok.cursor, at(4), self.stream["stream"], missing)
        self.j.observe(partial)
        self.reopen()
        count = self.db.total_changes
        self.j.observe(partial)
        status = self.j.status(*self.scope)
        self.assertEqual((status["failure"]["resume"], status["retries"]), ("28389", 0))
        self.assertEqual((status["cursor"], status["complete_at"], status["collected_at"]),
                         (ok.cursor, at(1), at(4)))
        self.assertEqual(status["business"], "stale")
        self.assertEqual(self.j.rows(*self.scope), self.rows)
        self.assertEqual(self.db.total_changes, count)
        with self.assertRaises(ValueError):
            self.j.verify(partial, at(5))
        restored = replace(self.batch, previous=ok.cursor, sequence=3, at=at(6))
        self.j.observe(restored)
        self.assertIsNone(self.j.read(*self.scope).failure)
        status = self.j.status(*self.scope)
        self.assertEqual((status["business"], status["retries"], status["updated_at"]),
                         ("current", 1, at(3)))

    def test_repeated_failed_replies_and_unchanged_result_after_edit(self):
        original = self.first()
        edited = dict(self.revisions)
        edited[28389] = checksum([edited[28389], "edit"])
        batch = inc.talk(self.scope[1], 2, original.cursor, at(4), self.stream["stream"], edited)
        self.j.observe(batch)
        fail = inc.Failure("verify", ("timeline", "stage"), "28389")
        self.j.verify(batch, at(5), failure=fail)
        self.reopen()
        self.assertEqual(self.j.verify(batch, at(5), failure=fail).failure, fail)
        self.assertEqual(self.j.status(*self.scope)["retries"], 0)
        with self.assertRaises(ValueError):
            self.j.apply(batch, at(6), self.rows)
        self.j.verify(batch, at(7))
        fail = inc.Failure("apply", ("stage",), "28389")
        self.j.apply(batch, at(8), None, failure=fail)
        self.reopen()
        self.assertEqual(self.j.rows(*self.scope), self.rows)
        self.assertEqual(self.j.status(*self.scope)["business"], "stale")
        self.j.apply(batch, at(8), {}, failure=fail)
        done = self.j.apply(batch, at(9), self.rows)
        self.assertEqual((done.verified_at, done.updated_at), (at(7), at(3)))
        self.assertEqual(self.j.status(*self.scope)["retries"], 2)
        self.assertEqual(self.j.apply(batch, at(10), None, failure=fail), done)
        self.assertEqual(self.j.status(*self.scope)["business"], "current")
        with self.assertRaises(ValueError):
            self.j.apply(batch, at(11), {})
        self.assertEqual(self.j.rows(*self.scope), self.rows)

    def test_rollback_after_apply_preserves_previous_digest_and_times(self):
        first = self.first()
        revised = {**self.revisions, 28389: "restricted"}
        batch = inc.talk(self.scope[1], 2, first.cursor, at(4), self.stream["stream"], revised)
        self.j.observe(batch)
        verified = self.j.verify(batch, at(5))
        remaining = dict(self.rows)
        remaining.pop(checksum(["post", 28389]))
        self.db.execute("BEGIN")
        self.j.apply(batch, at(6), remaining)
        self.reopen()  # Simulate losing an enclosing transaction before commit.
        self.assertEqual(self.j.read(*self.scope), verified)
        self.assertEqual(self.j.rows(*self.scope), self.rows)
        self.assertEqual(self.j.apply(batch, at(7), remaining).updated_at, at(7))
        self.reopen()
        self.assertEqual(self.j.rows(*self.scope), remaining)
        self.assertNotIn("PayMOD", "\n".join(self.db.iterdump()))

    def test_busy_commit_does_not_expose_uncommitted_result_to_retry(self):
        self.j.observe(self.batch)
        verified = self.j.verify(self.batch, at(2))
        self.db.execute("PRAGMA busy_timeout=0")
        self.db.execute("PRAGMA journal_mode=DELETE")
        with closing(sqlite3.connect(self.path)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT body FROM increment_state").fetchall()
            with self.assertRaises(sqlite3.OperationalError):
                self.j.apply(self.batch, at(3), self.rows)
            self.assertFalse(self.db.in_transaction)
            self.assertEqual(self.j.read(*self.scope), verified)
            self.assertEqual(self.j.rows(*self.scope), {})
        self.assertEqual(self.j.apply(self.batch, at(4), self.rows).updated_at, at(4))
        self.reopen()
        self.assertEqual(self.j.rows(*self.scope), self.rows)

    def test_independent_chain_guard_and_stale_work(self):
        first = self.first()
        chain = inc.Observation("chain", "ckb/main", 1, None, "21386564", at(1), self.batch.version)
        self.j.observe(chain)
        self.j.verify(chain, at(2))
        self.j.apply(chain, at(3), {})
        with self.assertRaises(ValueError):
            self.j.observe(replace(chain, sequence=2, previous=chain.upper, upper="21386563", at=at(4)))
        self.assertEqual(self.j.read(*self.scope), first)
        with closing(sqlite3.connect(self.path)) as other:
            peer = Journal(other)
            newer = replace(self.batch, sequence=2, previous=first.cursor, at=at(4))
            peer.observe(newer)
            with self.assertRaises(ValueError):
                self.j.apply(self.batch, at(5), self.rows)
            with self.assertRaises(ValueError):
                self.j.observe(replace(newer, version=checksum("different")))
            self.assertEqual(peer.read(*self.scope), self.j.read(*self.scope))
        self.assertEqual(self.j.rows("chain", "ckb/main"), {})

    def test_untrusted_values_and_wrong_databases_fail_closed(self):
        for init in (evidence_store.init, lambda db: db.execute("CREATE TABLE meta(key,value)")):
            with closing(sqlite3.connect(":memory:")) as db:
                init(db)
                dump = list(db.iterdump())
                with self.assertRaises(ValueError):
                    Journal(db)
                self.assertEqual(list(db.iterdump()), dump)
        self.j.observe(self.batch)
        self.j.verify(self.batch, at(2))
        for unsafe in ({"title": checksum("bad")}, {checksum("id"): "PayMOD"}, None):
            with self.assertRaises(ValueError):
                self.j.apply(self.batch, at(3), unsafe)
        self.assertIsNone(self.j.read(*self.scope).updated_at)
        self.db.execute("UPDATE increment_state SET body='{}'")
        with self.assertRaises(ValueError):
            self.j.rows(*self.scope)
