"""No RPC or live state. Prove exact ownership, revision validation and receipt boundaries."""
import json
import unittest

import test_fund_ledger as ledger
import test_history_query_http as fixture
from spark_web import forum_intake, fund_ledger, project_lifecycle as lifecycle


class ProjectHistory(unittest.TestCase):
    def setUp(self):
        self.f = fixture.HistoryQueryHTTP()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.stage()
        self.path = "/api/projects/lifecycle?topic_id=900"

    def test_history_metadata_not_source_content_or_guessed_contacts(self):
        old = self.f.snapshot()
        status, doc = self.f.call(self.path)
        self.assertEqual(status, 200, doc)
        self.assertEqual(doc["history"]["state"], "ready")
        self.assertGreater(doc["history"]["project_pages"], 0)
        self.assertEqual(doc["contact"]["state"], "unverified")
        self.assertEqual(doc["counts"]["history"], 1)
        self.assertEqual(self.f.call(self.path + "&revision=" + doc["revision"]), (200, doc))
        for text in ("team@example.invalid", "private-document", "private-note", "@quoted", "YQ=="):
            self.assertNotIn(text, json.dumps(doc))
        self.assertEqual(self.f.snapshot(), old)

    def test_changed_forum_payload_does_not_pass_as_original(self):
        forum_intake.capture(self.f.http.store, {"id": 900}, dict(id=900, post_stream=dict(
            posts=[dict(id=11, post_number=1, hidden=True)])), "2026-02-01T01:00:00Z")
        with self.f.http.store.transaction() as db:
            key = "forum_intake:900"
            raw = forum_intake.read(db, "900")
            raw["posts"]["1"]["post_id"] = 12
            db.execute("UPDATE meta SET value=? WHERE key=?", (json.dumps(raw), key))
        self.assertEqual(self.f.call(self.path)[0], 503)

    def test_corrupt_historical_topic_fails_closed(self):
        with self.f.http.store.transaction() as db:
            db.execute("UPDATE history_sources_v1 SET topic='901' WHERE topic='900' AND kind='tracking'")
        self.assertEqual(self.f.call(self.path)[0], 503)


class FundingTrace(ledger.RegisterFixture):
    def read(self):
        with self.store.read_snapshot() as db:
            return lifecycle.build(db, ledger.TOPIC)

    def test_receipt_withdrawal_preserves_proof_and_exact_decision(self):
        current = self.submit()
        doc = self.read()
        proof, = [e for e in doc["events"] if e["kind"] == "proof"]
        approval, = [e for e in doc["events"] if e["kind"] == "approval"]
        decision, = [e for e in doc["events"] if e["kind"] == "decision"]
        self.assertEqual(proof["related"], [approval["id"]])
        self.assertIn(decision["id"], approval["related"])
        self.assertEqual((proof["category"], proof["output"], proof["warning"]), ("payout", 0, ""))
        self.assertNotIn(ledger.BENEFICIARY, json.dumps(doc))
        fund_ledger.void(self.store, actor="recorder", revision=current, target=current, reason="duplicate")
        later = self.read()
        self.assertNotEqual(later["revision"], doc["revision"])
        self.assertEqual(later["counts"]["void"], 1)
        self.assertEqual(next(e for e in later["events"] if e["kind"] == "proof")["warning"], "已撤销")

    def test_hidden_floor_cannot_expose_old_revision_or_address(self):
        forum_intake.capture(self.store, {"id": 900}, dict(id=900, post_stream=dict(
            posts=[dict(id=11, post_number=1, hidden=True)])), "2026-02-01T01:00:00Z")
        doc = self.read()
        self.assertFalse(doc["forum"]["complete"])
        self.assertNotIn("post_revision", doc["counts"])
        self.assertNotIn(ledger.BENEFICIARY, json.dumps(doc))
