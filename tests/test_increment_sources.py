"""Replay PayMOD's published index with missing items and isolated faults."""
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from spark_web import evidence_store, increment_sources as src
from spark_web.increment_journal import Journal
from spark_web.storage import checksum
from test_increment_journal import at
from test_source_talk import paymod


def window():
    path = os.environ.get("SPARK_PAYMOD_TOPIC")
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    data = paymod()
    times = ("04T00:24:38.854", "17T13:39:11.719", "17T15:57:55.350",
             "18T16:49:41.533", "18T17:05:07.077", "24T14:04:39.306")
    for row, when in zip(data["post_stream"]["posts"], times, strict=True):
        row.update(created_at="2026-12-" + when + "Z", version=1)
    return data


class Replay(unittest.TestCase):
    def setUp(self):
        self.raw = window()
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.open()

    def open(self):
        self.db = self.enterContext(closing(sqlite3.connect(self.root / "material.db")))
        evidence_store.init(self.db)
        self.journal = Journal(self.enterContext(closing(sqlite3.connect(self.root / "progress.db"))))

    def capture(self, number, raw=None):
        return src.talk(self.journal, self.db, "11421", self.raw if raw is None else raw, number, at(number))

    def test_index_gap_partial_failure_restart_no_double_write(self):
        first = self.capture(1)
        self.assertEqual(first.status()["business"], "current")
        malformed = deepcopy(self.raw)
        dropped = malformed["post_stream"]["posts"].pop(1)
        bad = self.capture(2, malformed)
        self.assertEqual(bad.failure.resume, str(dropped["id"]))
        self.assertEqual(bad.complete_at, first.complete_at)
        self.assertEqual(bad.cursor, first.cursor)
        self.assertEqual(bad.status()["business"], "stale")
        self.assertEqual(len(self.journal.rows("talk", "11421")), 6)
        self.assertEqual(self.capture(2, malformed), bad)
        self.db.close()
        self.journal.conn.close()
        self.open()
        recovered = self.capture(3)
        self.assertIsNone(recovered.failure)
        self.assertEqual(recovered.updated_at, first.updated_at)
        self.assertEqual(self.journal.status("talk", "11421")["retries"], 1)
        before = self.journal.conn.total_changes, self.db.total_changes
        self.assertEqual(self.capture(3), recovered)
        self.assertEqual((self.journal.conn.total_changes, self.db.total_changes), before)
        with self.assertRaises(ValueError):
            self.capture(1)

    def test_same_index_edit_then_restrict(self):
        first = self.capture(1)
        last = self.raw["post_stream"]["posts"][-1]
        last.update(version=last["version"]+1, updated_at=at(2), cooked="模拟编辑")
        changed = self.capture(2)
        self.assertEqual(changed.cursor, first.cursor)
        self.assertNotEqual(changed.updated_version, first.updated_version)
        self.assertEqual(len(evidence_store.records(self.db, history=True)), 7)
        last.update(hidden=True)
        self.assertIsNone(self.capture(3).failure)
        self.assertEqual(len(evidence_store.records(self.db, history=True)), 6)
        self.assertNotIn("模拟编辑", str(list(self.db.iterdump())))
        self.assertNotIn("模拟编辑", str(list(self.journal.conn.iterdump())))
        last.update(hidden=False)
        self.assertEqual(self.capture(4).failure.step, "collect")

    def test_missing_index_and_misbound_post_do_not_consume_checkpoint(self):
        first = self.capture(1)
        for number in range(2, 5):
            bad = deepcopy(self.raw)
            if number == 2:
                del bad["post_stream"]["stream"]
            elif number == 3:
                bad["post_stream"]["posts"][1]["topic_id"] = 11308
            else:
                bad["post_stream"]["posts"].pop(1)
                bad["post_stream"]["stream"].pop(1)
                bad["posts_count"] -= 1
            failure = self.capture(number, bad)
            self.assertEqual(failure.failure.step, "collect")
            self.assertEqual(failure.cursor, first.cursor)
            self.assertEqual(failure, self.capture(number, bad))
        self.assertIsNone(self.capture(5).failure)

    def test_crash_after_source_commit_does_not_duplicate_material(self):
        with patch.object(self.journal, "observe", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.capture(1)
        self.assertIsNone(self.journal.read("talk", "11421").cursor)
        self.assertEqual(self.capture(1).status()["business"], "current")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM talk_observation").fetchone()[0], 1)

    def test_independent_business_retry_no_implicit_success_or_time_travel(self):
        inputs = ("stage", "11421", 1, at(1), checksum("In-Progress"))
        expected = {checksum("11421"): inputs[-1]}
        def broken():
            raise ValueError
        bad = src.project(self.journal, *inputs, broken, clock=lambda: at(2))
        self.assertEqual(bad.failure.step, "verify")
        self.assertIsNone(bad.updated_at)
        self.assertIsNone(self.capture(1).failure)
        retry = src.project(self.journal, *inputs, lambda: expected)
        self.assertEqual(retry.status()["business"], "current")
        self.assertEqual(self.journal.rows("stage", "11421"), expected)
        with self.assertRaises(ValueError):
            src.project(self.journal, "stage", "11421", 2, "2026-12-30T11:01:00+08:00", "other", dict)
        other = src.project(self.journal, "stage", "11421", 2, at(3), "invalid", lambda: {"k": "v"})
        self.assertEqual(other.failure.step, "apply")
        self.assertEqual(self.journal.rows("stage", "11421"), expected)
        self.assertEqual(other.status()["business"], "stale")
        self.assertIsNone(src.project(self.journal, "stage", "11421", 2, at(3), "invalid",
                                      lambda: expected).failure)
