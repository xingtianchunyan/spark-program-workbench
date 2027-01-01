"""Exercise independent review and payment evidence with captured public cases."""
from contextlib import closing
from copy import deepcopy
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_increment_timeline as fixture
from spark_web import evidence_store, forum_intake, increment_outcomes as inc, legacy
from spark_web.increment_journal import Journal
from spark_web.storage import checksum
from tools import check_increment, evidence_business, source_archive, source_chain, treasury_attribution


class OutcomeReplay(unittest.TestCase):
    def setUp(self):
        self.f = fixture.IncrementTimeline()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.j = Journal(self.enterContext(closing(sqlite3.connect(":memory:"))))

    def pair(self, n):
        with self.f.store.read_snapshot() as db:
            args = db, self.f.tracking, self.f.board, {fixture.TOPIC: self.f.source}
            old = inc.outcomes(*args)
            self.review = {}
            new = inc.outcomes(*args, journal=self.j, sequence=n, at=f"2026-12-30T03:0{n}:00Z", review=self.review)
            self.assertEqual(old, new)
            return new

    def test_request_is_not_a_decision_and_decision_does_not_prove_payment(self):
        initial = self.pair(1)
        self.assertTrue(initial["requests"])
        self.assertFalse(initial["conclusions"])
        meeting = dict(id="M", date="2026-12-29", resolutions=[dict(
            main_post_url="https://talk.nervos.org/t/11308", round="R04",
            decision="通过并结项", request_floor="23", review_scene="final")])
        with patch.object(legacy, "decision_meetings", return_value=[meeting]):
            updated = self.pair(2)
            self.assertEqual(initial["requests"], updated["requests"])
            self.assertEqual(len(updated["decisions"]), 1)
            self.assertEqual(len(updated["conclusions"]), 1)
            self.assertFalse(updated["linked_replies"] or updated["receipts"])
            self.assertEqual(self.review, {"missing_linked_replies": [fixture.TOPIC]})
            changes = self.j.conn.total_changes
            self.assertEqual(updated, self.pair(2))
            self.assertEqual(changes, self.j.conn.total_changes)
        self.assertEqual(initial, self.pair(3))

    def test_sail_review_question_is_a_candidate_only(self):
        raw = fixture.sail_capture()
        posts = raw["post_stream"]["posts"]
        if posts[29].get("hidden"):
            # Public #30 in the abbreviated CI window. Full replay uses the archived post.
            posts[29].update(hidden=False, username="TinyuengKwan", created_at="2026-11-02T18:54:47.635Z",
                             cooked="目前的交付物（week6-0.2.0 发布 + 非技术文档）是否已满足结项要求？")
        forum_intake.capture(self.f.store, {"id": fixture.SAIL}, raw, "2026-12-30T00:00:00Z")
        with self.f.store.read_snapshot() as db:
            requests = inc._requests(db, fixture.SAIL, raw)
            source = evidence_store.source_key("talk", fixture.SAIL, "27108")
            self.assertIn(checksum([source, "final"]), requests)
            for diff in (dict(topic_id=11308), dict(id=27545), dict(cooked="改帖")):
                changed = deepcopy(raw)
                changed["post_stream"]["posts"][29].update(diff)
                with self.assertRaises(ValueError):
                    inc._requests(db, fixture.SAIL, changed)

    def test_payment_coverage_checks_both_paths_against_original_outputs(self):
        tx = "0x5faee41ff7ae7c50b9044fc295887b94f1d927020841f467e8c2065fb5ac6ec1"
        ledger = dict(transactions={tx: dict(source="project", outputs=[
            dict(index=0, asset="CKB", kind="external"), dict(index=1, asset="CKB", kind="change")])})
        key = evidence_store.source_key("chain", "ckb", tx, "0", "CKB")
        check = check_increment._payment_coverage
        labels = {"project"}
        check(ledger, labels, labels, dict(paid={}, unresolved={key: 1}))
        for proofs, paid, pending in ((set(), {key}, set()), (labels, set(), set()), (labels, {key}, {key})):
            with self.assertRaises(ValueError):
                check(ledger, labels, proofs, dict(paid=paid, unresolved=pending))

    def test_paymod_receipt_needs_disclosure_and_cannot_move_between_rounds(self):
        tx = "0x5faee41ff7ae7c50b9044fc295887b94f1d927020841f467e8c2065fb5ac6ec1"
        key = evidence_store.source_key("chain", "ckb", tx, "0", "CKB")
        address = "ckb1qrgqep8saj8agswr30pls73hra28ry8jlnlc3ejzh3dl2ju7xxpjxqgqq8t8zs60c6ttqejqynutzrhj5rfdth4tkycauskg"
        cell = dict(amount="76923", asset="CKB", address=address)
        outputs = {key: checksum(cell)}
        if os.getenv("SPARK_CHAIN_ARCHIVE"):
            chain = Path(os.environ["SPARK_CHAIN_ARCHIVE"])
            ledger = source_chain.collect(source_archive.Archive(chain, offline=True).fetch)
            wallet = ledger["transactions"][tx]["source"]
            fetch = source_archive.Archive(chain.parent / "talk", offline=True).fetch
            proof = treasury_attribution.verify(ledger, {wallet: dict(topic_id="11421")}, fetch)[wallet]
        else:
            item = dict(cell, tx_hash=tx, network="ckb", output=0, status="已核实",
                        notices=[tx], recipient=dict(value=address))
            proof = dict(round_id="11421", status="已核实", payments=[item])
        before = inc.payments({"a": proof}, outputs)
        self.assertEqual(set(before["paid"]), {key})
        after = inc.payments({"a": proof}, outputs, journal=self.j, sequence=1, at="2026-12-30T00:00:00Z")
        self.assertEqual(before, after)
        other = dict(proof, round_id="11218")
        with self.assertRaises(ValueError):
            inc.payments({"a": proof, "b": other}, outputs)
        proof["payments"][0]["notices"] = []
        changed = inc.payments({"a": proof}, outputs, journal=self.j, sequence=2, at="2026-12-30T01:00:00Z")
        self.assertFalse(changed["paid"])
        self.assertEqual(set(changed["unresolved"]), {key})

    def test_backup_preserves_workbench_inputs_but_excludes_credentials(self):
        keys = ["execution_settings:11308", "review_question_marks:11308", "record_done:11308", "panel_agenda"]
        with self.f.store.transaction() as db, closing(sqlite3.connect(":memory:")) as clone:
            db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [(k, "{}") for k in keys + ["secret:123"]])
            evidence_business._copy(db, clone)
            seen = {row[0] for row in clone.execute("SELECT key FROM meta")}
            self.assertTrue(set(keys) <= seen)
            self.assertNotIn("secret:123", seen)
