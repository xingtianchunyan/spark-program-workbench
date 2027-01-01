"""Four local sessions on the existing CellCat and Tranfr public replay windows."""
import json
import unittest

import test_cellcat_replay as cell
import test_matters_replay as matters
from spark_web import evidence_reviews as evidence


class EvidenceReviews(unittest.TestCase):
    def setUp(self):
        self.scenario = matters.MatterReplay()
        self.addCleanup(self.scenario.doCleanups)
        self.scenario.setUp()
        self.store = self.scenario.f.store
        self.assertEqual(len(self.scenario.f.sessions), 4)

    def rows(self, topic=cell.TOPIC):
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            old = evidence.legacy(conn, [topic])
            new = evidence.project(conn, [topic, topic])
            self.assertEqual(new, evidence.project(conn, [topic]))
            self.assertEqual(conn.total_changes, 0)
        self.assertEqual(old, {k: evidence.common(r) for k, r in new.items()})
        for row in new.values():
            self.assertTrue(set(row["related"]) <= new.keys())
            self.assertNotIn("round", row)
            self.assertNotIn("grant_round", row)
            self.assertEqual(len(row["source_digest"]), 64)
        raw = json.dumps(new, ensure_ascii=False)
        for value in (matters.A, matters.B, matters.C, cell.HOST, "模拟", "private", "username", "note"):
            self.assertNotIn(value, raw)
        return new

    def test_older_material_is_not_replaced_by_latest(self):
        self.scenario.test_morning_reminders_and_evening_final_are_not_two_against_one()
        items = [r for r in self.rows().values() if r["kind"] == "opinion"]
        self.assertCountEqual([(r["review_round"], r["floor"]) for r in items],
                              [("4", 20), ("4", 20), ("5", 23)])
        self.assertTrue(all(r["version_kind"] == "agenda" for r in items))
        self.assertEqual(len({r["material_version"] for r in items}), 2)

    def test_physical_note_correction_is_detected_without_disclosure_or_retargeting(self):
        self.scenario.test_morning_reminders_and_evening_final_are_not_two_against_one()
        before = self.rows()
        with self.store.transaction() as conn:
            conn.execute("UPDATE meeting_opinions SET note=? WHERE topic_id=? AND username=?",
                         ("private", cell.TOPIC, matters.C))
        after = self.rows()
        self.assertEqual(before.keys(), after.keys())
        changed, = [k for k in before if before[k] != after[k]]
        self.assertNotEqual(before[changed]["source_digest"], after[changed]["source_digest"])
        self.assertEqual(before[changed]["related"], after[changed]["related"])

    def test_same_floor_requests_and_reconfirmation(self):
        self.scenario.test_amount_only_edit_reopens_payment_without_invalidating_delivery()
        rows = self.rows(matters.TRANFR)
        items = [r for r in rows.values() if r["kind"] == "opinion" and r["floor"] == 30]
        self.assertCountEqual([(r["matter_kind"], r["historical"]) for r in items],
                              [("payment", True), ("payment", False), ("final", False)])
        self.assertEqual(len({r["related"][0] for r in items}), 2)
        self.assertTrue(all(r["version_kind"] == "matter" for r in items))

    def test_cross_period_handoff_keeps_two_ballots_and_only_new_one_pending(self):
        self.scenario.test_supplement_deadline_carries_unfinished_subject_not_its_vote()
        rows = self.rows()
        subjects = {r["week"]: k for k, r in rows.items()
                    if r["kind"] == "matter" and r["matter_kind"] == "milestone"}
        self.assertEqual(rows[subjects[matters.NEXT]]["related"], [subjects[cell.WEEK]])
        items = [r for r in rows.values() if r["kind"] == "opinion"]
        self.assertCountEqual([(r["week"], r["status"]) for r in items],
                              [(cell.WEEK, "已核实"), (matters.NEXT, "待核实")])

    def test_no_inference_from_new_thread_or_orphan_row(self):
        self.scenario.load_tranfr()
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO meeting_opinions VALUES(?,?,?,?,?,?)",
                         (matters.TRANFR, "2025-01-01", cell.HOST, "", "private", "2025-01-01T01:02:03Z"))
        rows = self.rows(matters.TRANFR)
        orphan, = [r for r in rows.values() if r["kind"] == "opinion"]
        self.assertEqual((orphan["status"], orphan["related"]), ("资料缺失", []))
        for key in ("review_round", "floor", "material_version", "available_manifest"):
            self.assertNotIn(key, orphan)
        detected = [r for r in rows.values() if r["kind"] == "matter"]
        self.assertTrue(detected)
        self.assertTrue(all(r["status"] == "待核实" and r["detected"] for r in detected))
