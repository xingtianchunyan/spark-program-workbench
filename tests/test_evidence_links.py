"""Frozen source relationships and failure modes for the parallel rehearsal."""
from dataclasses import replace
import json
import sqlite3
import unittest

import test_evidence_store as sample
from spark_web import evidence_links as links, evidence_store as store
from tools import check_evidence_parallel as parallel


class Relationships(unittest.TestCase):
    def setUp(self):
        self.sources = sqlite3.connect(":memory:")
        self.addCleanup(self.sources.close)
        store.init(self.sources)
        self.topic = sample.thread()
        store.capture(self.sources, self.topic, sample.stamp(2))
        self.registry = {"12": ("alpha", "7"), "13": ("alpha", "7"), "14": ("alpha", "8")}
        self.target = links.Target("alpha", "7", "2026-12-23", "2", "3/final", "r1", "v1")
        revision = next(v for t, f, v in store.records(self.sources) if f == 3)
        self.ref = links.Reference("12", 3, "103", revision)

    def index(self, *approved):
        return links.Index(store.records(self.sources), store.records(self.sources, history=True),
                           self.registry, approved)

    def test_many_to_many_with_independent_authority(self):
        target, ref = self.target, self.ref
        payment = replace(target, subject="3/payment")
        next_week = replace(target, week="2026-12-30")
        other = replace(target, requirement="r2")
        pairs = [target, payment, next_week, other]
        keys = [links.key(t, ref, "requirement") for t in pairs]
        self.assertEqual(len(set(keys)), 4)
        index = self.index(keys[0])
        self.assertEqual([index.assess(t, ref, "requirement")["status"] for t in pairs],
                         ["已核实", "待核实", "待核实", "待核实"])
        self.assertEqual(index.assess(links.Target("alpha", "7"), replace(ref, floor=1), "source")["status"], "存在冲突")
        self.assertEqual(index.assess(links.Target("alpha", "7"), replace(ref, topic="14"), "source")["status"], "存在冲突")
        self.assertEqual(index.assess(links.Target("alpha", "7"), replace(ref, topic="15"), "source")["status"], "待核实")
        self.assertEqual(index.assess(links.Target("alpha", "7"), replace(ref, topic="13"), "source")["status"], "资料缺失")
        self.assertEqual(index.assess(target, replace(ref, revision="0"*64), "delivery")["status"], "资料缺失")

    def test_two_topics_can_support_one_requirement_without_merging_sources(self):
        extra = sample.thread(topic=13)
        stream = extra["post_stream"]
        for post in stream["posts"]:
            post["id"] += 200
        stream["stream"] = [p["id"] for p in stream["posts"]]
        store.capture(self.sources, extra, sample.stamp(2))
        rev = next(v for t, f, v in store.records(self.sources) if t == "13" and f == 3)
        second = links.Reference("13", 3, "303", rev)
        keys = {links.key(self.target, r, "requirement") for r in (self.ref, second)}
        self.assertEqual(len(keys), 2)
        index = self.index(*keys)
        for r in (self.ref, second):
            self.assertEqual(index.assess(self.target, r, "requirement")["status"], "已核实")

    def test_availability_is_not_a_citation_and_edits_do_not_retarget(self):
        target = replace(self.target, opinion="opinion-abc")
        ref = self.ref
        pin = links.key(target, ref, "available")
        index = self.index(pin)
        self.assertEqual(index.assess(target, ref, "available")["status"], "部分核实")
        self.assertEqual(index.assess(target, ref, "citation")["status"], "待核实")
        edit = self.topic["post_stream"]["posts"][-1]
        edit.update(cooked="Revised", version=2, updated_at=sample.stamp(3))
        store.capture(self.sources, self.topic, sample.stamp(4))
        row = self.index(pin).assess(target, ref, "available")
        self.assertTrue(row["historical"])
        self.assertEqual(row["source"]["revision"], ref.revision)
        edit.update(hidden=True)
        store.capture(self.sources, self.topic, sample.stamp(5))
        self.assertEqual(self.index(pin).assess(target, ref, "available")["status"], "资料缺失")

    def test_save_and_rollback(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        index = self.index()
        first = index.assess(self.target, self.ref, "delivery")
        second = index.assess(replace(self.target, subject="3/payment"), self.ref, "delivery")
        links.save(db, [first, first], sample.stamp(2), index=index)
        with self.assertRaises(ValueError):
            links.save(db, [second, dict(first, status="已核实")], sample.stamp(2), index=index)
        with self.assertRaises(ValueError):
            links.save(db, [dict(second, supersedes=first["id"])], sample.stamp(3), index=index)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM evidence_links").fetchone()[0], 1)
        with self.assertRaises(ValueError):
            links.save(self.sources, [first], sample.stamp(2), index=index)
        self.assertNotIn("example.org", json.dumps(first))

    def test_five_outcomes_and_forged_correction(self):
        left = dict(a=1, b=2, c=3)
        right = dict(a=1, b=0, d=4)
        result = parallel.classify("test", left, right)
        self.assertEqual(result["counts"], {parallel.SAME: 1, parallel.FOUND: 1,
                                           parallel.UNKNOWN: 1, parallel.LOST: 1})
        pin = next(d["comparison"] for d in result["differences"] if d["category"] == parallel.UNKNOWN)
        checked = parallel.classify("test", left, right, corrections=[pin])
        self.assertEqual(checked["counts"][parallel.CORRECTED], 1)
        changed = parallel.classify("test", left, dict(right, b=1), corrections=[pin])
        self.assertEqual(changed["counts"][parallel.UNKNOWN], 1)

    def test_missing_capture_is_not_a_recorded_404(self):
        issue = dict(code="invalid_topic_or_index", topic="10402", reason="HTTP 404")
        failure = dict(url="https://talk.nervos.org/t/10402.json", reason="HTTP 404", recovered=False)
        self.assertEqual(parallel._unexplained(dict(issues=[issue]), []), [issue])
        self.assertFalse(parallel._unexplained(dict(issues=[issue]), [failure]))
        with self.assertRaises(ValueError):
            self.index().assess(self.target, self.ref, "source")

    def test_parallel_topic(self):
        result = parallel.forum({"12": self.topic}, ["12"], sample.stamp(2))
        self.assertEqual(result["storage"]["counts"], {parallel.SAME: 2})
        self.assertEqual(result["relations"]["counts"], {parallel.SAME: 2})
        self.assertEqual(result["locators"]["differences"], [])
