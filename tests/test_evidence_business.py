"""Isolation, rollback and mismatch checks for the historical business copy."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from spark_web import storage
from tools import check_upgrade, evidence_business as business


class BusinessReplay(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        for name in check_upgrade.FILES:
            self.write(name, {})
        self.write("spark_task_data.json", dict(tasks=[], meetings=[
            dict(id="m", resolutions=[dict(project="same", budget="42", settlement_tx="audit-only")])]))
        self.projects = [dict(topic_id=t, name="same", current_status="In-Progress",
                              payout_report=dict(payments=[dict(tx_hash="same", outputs=[i])]))
                         for i, t in enumerate(("101", "102"))]
        self.write("project_tracking.json", dict(projects=self.projects))
        store = storage.Store(self.state / check_upgrade.DB)
        store.audit("private-actor", "internal", "101", {"note": "private-comment"})
        store.set_meta("ai_settings", "must-not-copy")
        snapshot = dict(review_items=[dict(floor=13, scene="milestone", matters={"review": "", "payment": ""})])
        store.set_meta("execution_snapshot:103:2026-12-23", json.dumps(snapshot))
        with store.transaction() as db:
            db.execute("INSERT INTO meeting_opinions VALUES (?,?,?,?,?,?)",
                       ("101", "2026-12-23", "private-actor", "", "private-comment", "2026-12-25T00:00:00Z"))

    def write(self, name, value):
        (self.state / name).write_text(json.dumps(value), encoding="utf-8")

    def test_read_only_idempotent_with_unresolved_opinion_and_same_floor(self):
        before = business._files(self.state)
        result = business.verify(self.state, ["101"])
        self.assertTrue(result["preserved"] and result["rollback"] and result["replay"])
        self.assertEqual(result["digest"], result["projected_digest"])
        self.assertEqual(result, business.verify(self.state, ["101", "102"]))
        self.assertEqual(before, business._files(self.state))
        self.assertEqual(result["review_summary"], dict(rounds=0, opinions=1, matters=2,
                         missing_personal_version=1, pending_round=1))
        self.assertEqual([d["category"] for d in result["differences"]], ["两者无法判断"])
        self.assertEqual(result["counts"]["tracking"], 2)
        self.assertEqual(result["counts"]["payouts"], 2)
        self.assertEqual(result["counts"]["settlements"], 1)
        for value in ("private-actor", "private-comment", "must-not-copy", "audit-only"):
            self.assertNotIn(value, json.dumps(result))

    def test_detects_dropped_row_and_changed_opinion_even_with_same_count(self):
        original = business._copy
        copies = []

        def faulty(source, target):
            tables = original(source, target)
            self.assertNotIn("users", tables)
            self.assertNotIn("sessions", tables)
            self.assertFalse(target.execute("SELECT 1 FROM meta WHERE key='ai_settings'").fetchone())
            copies.append(target)
            if len(copies) == 2:
                target.execute("DELETE FROM audit_events")
                target.execute("DELETE FROM meta WHERE key LIKE 'execution_snapshot:%'")
                target.execute("UPDATE meeting_opinions SET note='replaced'")
            return tables

        with patch.object(business, "_copy", faulty):
            result = business.verify(self.state, [])
        self.assertFalse(result["preserved"])
        self.assertNotEqual(result["digest"], result["projected_digest"])
        differences = {(d["scope"], d["category"]) for d in result["differences"]}
        self.assertIn(("audit_events", "新结果丢失旧记录"), differences)
        self.assertIn(("meeting_opinions", "两者无法判断"), differences)
        self.assertIn(("review", "新结果丢失旧记录"), differences)
        changed, = (d for d in result["differences"] if d["scope"] == "meeting_opinions")
        self.assertNotEqual(changed["before"], changed["after"])
        self.assertNotIn("replaced", json.dumps(result))

    def test_refuses_duplicate_keys_and_uncheckpointed_backups(self):
        self.write("project_tracking.json", dict(projects=self.projects * 2))
        with self.assertRaisesRegex(ValueError, "重复"):
            business.verify(self.state, [])
        (self.state / (check_upgrade.DB + "-wal")).write_bytes(b"unfinished")
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            business.verify(self.state, [])
