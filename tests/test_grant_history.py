"""Offline coverage of the reviewed Talk baseline, with optional source replay."""
import json
import os
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from spark_web import forum_intake, payment_guard, storage
from spark_web.grant_history import GRANTS
from spark_web.project_tracking import COMMITTEE_USERS


class GrantHistoryTests(unittest.TestCase):
    def test_one_record_per_round_including_translations_and_reports(self):
        self.assertEqual(Counter(g["kind"] for g in GRANTS.values()),
                         {"grant": 30, "not_applicable": 4, "unknown": 2})
        owners = {}
        for key, grant in GRANTS.items():
            self.assertIsInstance(grant["topics"], tuple)
            self.assertIn(key, grant["topics"])
            for topic in grant["topics"]:
                self.assertNotIn(topic, owners)
                self.assertEqual(payment_guard.round_id(topic), key)
                owners[topic] = key
        self.assertEqual(len(owners), 49)
        self.assertEqual(owners["8775"], "8873")
        self.assertEqual(owners["10337"], "10045")
        self.assertEqual(owners["9731"], "9863")
        self.assertEqual(owners["8954"], "9726")
        self.assertNotEqual(owners["10214"], owners["10562"])

    def test_only_explicit_grants_have_approved_values(self):
        assets = {"usd", "ckb", "usdi", "usdt"}
        for key, grant in GRANTS.items():
            with self.subTest(key=key):
                amounts = [grant[a] for a in assets if grant[a] != ""]
                self.assertEqual(bool(amounts), grant["kind"] == "grant")
                self.assertIsInstance(grant["conflict"], bool)
                if grant["conflict"] or grant["kind"] != "grant":
                    self.assertTrue(grant["note"])
                for field in ("requested", "settlement", "announced"):
                    self.assertLessEqual(grant[field].keys(), assets)
                    amounts.extend(grant[field].values())
                for amount in amounts:
                    self.assertRegex(amount, r"^[0-9]+(?:\.[0-9]+)?$")
        self.assertEqual({k for k, v in GRANTS.items() if v["kind"] == "not_applicable"},
                         {"10148", "10214", "10698", "10789"})
        self.assertEqual({k for k, v in GRANTS.items() if v["kind"] == "unknown"},
                         {"10390", "11403"})
        self.assertEqual(GRANTS["11403"]["requested"], {"usd": "1000"})

    def test_requested_approved_and_announced_are_distinct(self):
        for key, requested, usd, ckb, announced, primary in (
            ("11453", "700", "400", "310078", "62015.6", 4),
            ("11421", "800", "500", "384615", "76923", 3),
            ("10644", "1600", "700", "697634", "697634", 9),
        ):
            with self.subTest(key=key):
                grant = GRANTS[key]
                self.assertEqual(grant["requested"], {"usd": requested})
                self.assertEqual((grant["usd"], grant["ckb"]), (usd, ckb))
                self.assertEqual(grant["announced"], {"ckb": announced})
                self.assertEqual(grant["refs"][0]["floor"], primary)
        self.assertEqual({r["floor"] for r in GRANTS["11453"]["refs"]}, {1, 4, 5, 6})
        self.assertEqual({r["floor"] for r in GRANTS["10644"]["refs"]}, {1, 9, 14, 48})

    def test_disagreements_reserves_and_corrections_do_not_replace_the_award(self):
        for key, approved, announced in (
            ("9700", "809717", {"ckb": "809800"}),
            ("10212", "1408451", {"ckb": "1808999"}),
            ("10562", "1204820", {}),
        ):
            self.assertTrue(GRANTS[key]["conflict"])
            self.assertEqual(GRANTS[key]["ckb"], approved)
            self.assertEqual(GRANTS[key]["announced"], announced)
        self.assertEqual(GRANTS["10487"]["ckb"], "609757")
        self.assertTrue({21, 32} <= {r["floor"] for r in GRANTS["10487"]["refs"]})
        for key in ("8873", "9824"):
            self.assertEqual(GRANTS[key]["ckb"], "")
            self.assertIn("ckb", GRANTS[key]["announced"])

    def test_mixed_assets_and_reduced_settlements_keep_original_values(self):
        grant = GRANTS["9726"]
        self.assertEqual((grant["usd"], grant["ckb"], grant["usdi"]), ("1200", "148148", "360"))
        self.assertEqual(grant["settlement"], {"usd": "680", "ckb": "83950", "usdi": "204"})
        self.assertEqual(GRANTS["9995"]["usdi"], "2000")
        self.assertEqual(GRANTS["9995"]["usdt"], "")
        self.assertEqual(GRANTS["9995"]["announced"], {"usdi": "1400", "usdt": "600"})
        for key, original, final in (("10385", "950", "617.5"), ("11041", "680", "600")):
            self.assertEqual(GRANTS[key]["usd"], original)
            self.assertEqual(GRANTS[key]["settlement"]["usd"], final)

    def test_unique_public_evidence_and_optional_source_replay(self):
        # CI validates only the compressed baseline. When configured, require
        # every public capture and check the exact records the importer sees.
        root = os.getenv("SPARK_PUBLIC_DIR")
        floors, ids = set(), set()
        for key, grant in GRANTS.items():
            self.assertTrue(grant["refs"])
            posts = {}
            if root:
                for topic in grant["topics"]:
                    snapshot = json.loads((Path(root) / f"{topic}.json").read_text(encoding="utf-8"))
                    self.assertEqual(str(snapshot["id"]), topic)
                    stream = snapshot["post_stream"]
                    self.assertCountEqual(stream["stream"], [p["id"] for p in stream["posts"]])
                    posts[topic] = {p["post_number"]: p for p in stream["posts"]}
            for index, ref in enumerate(grant["refs"]):
                topic, floor = ref["topic_id"], ref["floor"]
                with self.subTest(key=key, topic=topic, floor=floor):
                    self.assertEqual(set(ref), {"topic_id", "floor", "post_id", "digest", "author_digest", "label"})
                    self.assertIn(topic, grant["topics"])
                    self.assertIsInstance(floor, int)
                    self.assertGreater(floor, 0)
                    self.assertTrue(ref["label"])
                    self.assertRegex(ref["post_id"], r"^[1-9][0-9]*$")
                    for field in ("digest", "author_digest"):
                        self.assertRegex(ref[field], r"^[0-9a-f]{64}$")
                    self.assertNotIn((topic, floor), floors)
                    self.assertNotIn(ref["post_id"], ids)
                    floors.add((topic, floor))
                    ids.add(ref["post_id"])
                    if root:
                        observed = forum_intake._record(posts[topic][floor], datetime.max.replace(tzinfo=timezone.utc))
                        self.assertFalse(observed["restricted"])
                        self.assertEqual(str(observed["post_id"]), ref["post_id"])
                        self.assertEqual(observed["digest"], ref["digest"])
                        self.assertEqual(storage.checksum(observed["username"]), ref["author_digest"])
                        if index == 0:
                            if key == "10698":  # Withdrawal by the applicant.
                                self.assertEqual(ref["author_digest"], storage.checksum(posts[topic][1]["username"]))
                            else:
                                self.assertTrue(observed["username"].lower() in COMMITTEE_USERS)
        self.assertEqual(len(ids), 112)
