"""Real Talk index with simulated omissions and out-of-order deliveries."""
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest

from test_source_talk import paymod
from spark_web import evidence_increment as inc
from spark_web.storage import checksum


def at(i):
    return f"2026-12-30T03:{i:02}:00+00:00"


class Increment(unittest.TestCase):
    def setUp(self):
        path = os.getenv("SPARK_PAYMOD_TOPIC")
        start = json.loads(Path(path).read_text()) if path else paymod()
        stream = start["post_stream"]
        self.index = stream["stream"]
        self.bodies = {p["id"]: checksum(p["cooked"]) for p in stream["posts"]}
        self.blank = inc.Progress("talk", "11421")
        self.first = inc.talk("11421", 1, None, at(1), self.index, self.bodies)

    def test_actual_floor_gap_ok_missing_indexed_post_blocks_only_this_stream(self):
        self.assertEqual(self.blank.status()["business"], "unknown")
        ok = self.blank.observe(self.first)
        partial = inc.talk("11421", 2, ok.cursor, at(2), self.index,
                           {i: d for i, d in self.bodies.items() if i != 28389})
        failed = ok.observe(partial)
        self.assertEqual(failed.status()["collected_at"], at(2))
        self.assertEqual(failed.complete_at, at(1))
        self.assertEqual(failed.failure.resume, "28389")
        self.assertIs(failed.observe(partial), failed)
        with self.assertRaises(ValueError):
            failed.result(partial, "verify", at(3))
        fixed = inc.talk("11421", 3, ok.cursor, at(4), self.index, {**self.bodies, 28389: "restricted"})
        self.assertNotEqual(fixed.version, self.first.version)
        self.assertEqual(failed.observe(fixed).complete_at, at(4))
        self.assertIsNone(self.blank.cursor)
        with self.assertRaises(ValueError):
            inc.Progress("talk", "11308").observe(partial)

    def test_distinct_times_retry_and_late_confirmation(self):
        first = self.first
        ok = self.blank.observe(first)
        self.assertIsNone(ok.verified_at)
        with self.assertRaises(ValueError):
            ok.result(first, "apply", at(2))
        ok = ok.result(first, "verify", at(2))
        self.assertIsNone(ok.updated_at)
        ok = ok.result(first, "apply", at(3))
        self.assertIs(ok.result(first, "apply", at(4)), ok)
        self.assertIs(ok.observe(first), ok)
        self.assertEqual(ok.status()["business"], "current")
        self.assertEqual((ok.complete_at, ok.verified_at, ok.updated_at), (at(1), at(2), at(3)))
        second = inc.talk("11421", 2, ok.cursor, at(5), self.index, {**self.bodies, 28389: checksum("edit")})
        new = ok.observe(second)
        self.assertEqual(new.status()["verification"], "stale")
        with self.assertRaises(ValueError):
            new.result(first, "verify", at(6))
        bad = new.result(second, "verify", at(6), failure=inc.Failure("verify", ("timeline",), "28389"))
        with self.assertRaises(ValueError):
            bad.result(second, "apply", at(7))
        fixed = bad.result(second, "verify", at(7))
        self.assertEqual(fixed.status()["business"], "stale")
        self.assertEqual(fixed.result(second, "apply", at(8)).updated_at, at(8))

    def test_duplicate_wrong_start_and_timezones(self):
        ok = self.blank.observe(self.first)
        for invalid in [dict(sequence=True), dict(previous="other"), dict(sequence=1),
                        dict(at=at(3)[:19]), dict(at=at(0)), dict(version="")]:
            with self.assertRaises(ValueError):
                ok.observe(replace(replace(self.first, sequence=2, at=at(3), previous=ok.cursor), **invalid))
        with self.assertRaises(ValueError):
            inc.talk("11421", 2, ok.cursor, at(3), self.index * 2, self.bodies)

    def test_late_failed_receipt_never_reopens_completed_business_update(self):
        batch = self.first
        done = self.blank.observe(batch).result(batch, "verify", at(2)).result(batch, "apply", at(3))
        for step in ("verify", "apply"):
            failure = inc.Failure(step, ("evidence",), "28389")
            self.assertIs(done.result(batch, step, at(4), failure=failure), done)
        again = replace(batch, previous=done.cursor, sequence=2, at=at(5))
        unchanged = done.observe(again).result(again, "apply", at(6))
        self.assertEqual(unchanged.updated_at, at(3))
        self.assertEqual(unchanged.status()["business"], "current")

    def test_chain_recovery_requires_correct_wallet_and_upper(self):
        raw = inc.Observation("chain", "ckb/main", 1, None, "21386564", at(1), self.first.version)
        state = inc.Progress("chain", "ckb/main").observe(raw)
        for upper in ("21386563", "0x123"):
            with self.assertRaises(ValueError):
                state.observe(replace(raw, previous=raw.upper, sequence=2, upper=upper, at=at(2)))
        next_batch = replace(raw, previous=raw.upper, sequence=2, upper="21391244", at=at(2))
        self.assertEqual(state.observe(next_batch).cursor, "21391244")
        with self.assertRaises(ValueError):
            state.observe(replace(next_batch, target="ckb/project"))
