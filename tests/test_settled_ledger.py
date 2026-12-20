"""Settlement receipts, distinct from the approval and from the pair of notices."""
import json
from pathlib import Path
import tempfile
import unittest

from spark_web import execution_funds as funds
from spark_web import execution_replies
from spark_web.settlement import receipt
from spark_web.storage import Store

WEEK = "2026-12-16"
NEXT = "2026-12-23"
TOPIC = "10644"
TX = "0x" + "8f" * 32
OTHER = "0x" + "12" * 32


def settlement(**changes):
    # Synthetic locked totals. The final CKB balance includes the rounding residue.
    row = dict(review_scene="final", decision="通过并结项", funding_action="all",
               grant_usd="1000", grant_ckb="697634", paid_ckb="139527", reserved_ckb="0",
               grant_source="测试立项通知", budget="", main_post_url=TOPIC, round="2",
               settlement_status="paid", settlement_tx=TX, settlement_ckb="558107")
    return dict(row, **changes)


class SettledLedgerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = Store(Path(directory.name) / "test.db")
        self.conn = self.enterContext(store.transaction())

    def save(self, row, proof=None, *, floor=25, form="short", week=WEEK, topic=TOPIC,
             payment=None, body=None):
        context = {}
        if proof:
            options = dict(row, notice_format=form, payout_ckb=funds.calculate(row))
            context["fixed_decision"] = execution_replies.fixed_decision(row, options, "en", proof)
            if form == "report":
                context["fixed_funding"] = execution_replies.settlement_balance(options, proof)
            context["settlement_receipt"] = proof
            if body is None:
                body = "\n\n".join([context["fixed_decision"], context.get("fixed_funding", "")])
        if payment:
            context["materials"] = {"payment": payment}
        basis = dict(resolution=row, draft_context=context, notice_format=form)
        count = self.conn.execute("SELECT COUNT(*) FROM review_drafts").fetchone()[0]
        self.conn.execute("""INSERT INTO review_drafts
            (topic_id,reply_week,reply_number,created_at,draft_content,published_floor,basis_json)
            VALUES(?,?,?,?,?,?,?)""", (topic, week, count + 1, week, body or "notice", floor,
                                      json.dumps(basis)))

    def balances(self, *, meetings=(), week="", number=""):
        snapshot = funds.snapshot(self.conn, TOPIC, week=week, round_number=number, meetings=meetings)
        return snapshot["paid_ckb"], snapshot["reserved_ckb"]

    def validate(self, row, *, week=WEEK, meetings=()):
        funds.validate_snapshot(self.conn, TOPIC, row, week=week, meetings=meetings)

    def test_paired_publications_count_one_receipt_and_preserve_prior_manual_payment(self):
        row = settlement()
        proof = receipt(row)
        self.assertEqual(proof["amount"], "558107")
        meetings = [dict(date=WEEK, resolutions=[row])]
        self.save(row, proof, floor=None)
        self.assertEqual(self.balances(meetings=meetings), ("139527", "558107"))
        self.save(row, proof, form="report")
        self.assertEqual(self.balances(meetings=meetings), ("697634", "0"))
        self.save(row, proof, floor=26)
        self.assertEqual(self.balances(week=NEXT, number="1"), ("697634", "0"))
        self.assertEqual(self.balances(week=WEEK, number="R2"), ("", ""))
        self.validate(dict(row, note="补充验收情况"))
        with self.assertRaisesRegex(ValueError, "结项|重复"):
            self.validate(settlement(round="1", settlement_tx=OTHER), week=NEXT)

    def test_partial_preserves_previous_approved_but_outstanding_amount(self):
        row = settlement(decision="部分通过并结项", funding_action="approve", budget="20%",
                         grant_ckb="200000", paid_ckb="40000", reserved_ckb="10000",
                         settlement_ckb="40000")
        proof = receipt(row)
        self.save({}, payment=dict(currency="CKB", amount="40,000", tx_hash=OTHER), floor=5)
        self.save(row, proof)
        self.save(row, proof, floor=26, form="report")
        self.assertEqual(self.balances(), ("80000", "10000"))
        self.assertEqual(self.balances(week=WEEK, number="2"), ("40000", "0"))
        self.validate(row)

    def test_existing_full_hash_in_other_payment_cannot_be_reused(self):
        row = settlement(grant_ckb="200000", paid_ckb="100000", settlement_ckb="100000")
        previously_paid = dict(currency="CKB", amount="100000", tx_hash=TX)
        self.save({}, payment=previously_paid, floor=3, topic="12345")
        with self.assertRaisesRegex(ValueError, "其他项目"):
            self.validate(row)
        self.validate(dict(row, settlement_tx=OTHER))
        self.conn.execute("DELETE FROM review_drafts WHERE topic_id='12345'")
        self.save({}, payment=previously_paid, floor=4)
        with self.assertRaisesRegex(ValueError, "交易"):
            self.validate(row)
        self.validate(dict(row, settlement_tx=OTHER))

    def test_separate_published_notice_for_same_transfer_never_counts_twice(self):
        row = settlement()
        self.save(row, receipt(row))
        self.save({}, payment=dict(currency="CKB", amount="139527", tx_hash=OTHER), floor=5)
        self.save({}, payment=dict(currency="CKB", amount="558,107", tx_hash=TX), floor=26)
        self.assertEqual(self.balances(), ("697634", "0"))
        self.validate(row)
        self.save({}, payment=dict(currency="CKB", amount="1", tx_hash=TX), floor=27)
        with self.assertRaisesRegex(ValueError, "交易"):
            self.validate(row)

    def test_published_proof_frozen_for_all_followup_edits(self):
        row = settlement()
        self.save(row, receipt(row))
        for changes in [dict(settlement_tx=OTHER), dict(settlement_status="approved",
                                                        settlement_tx="", settlement_ckb="")]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "已发布"):
                self.validate(dict(row, **changes))
        changed = dict(row, settlement_tx=OTHER)
        self.save(changed, receipt(changed), floor=26, form="report")
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.validate(row)

    def test_legacy_paid_note_does_not_turn_old_publications_into_receipts(self):
        note = f"成功结项，80%的剩余资助已拨付，金额 558,107 CKB，交易链接 https://explorer.nervos.org/en/transaction/{TX}"
        old = {k: v for k, v in settlement(note=note).items() if not k.startswith("settlement_")}
        self.validate(old)
        self.assertEqual(receipt(old)["tx_hash"], TX)
        contradictory = dict(old, note=note.replace("558,107", "5,000"))
        self.assertEqual(self.balances(meetings=[dict(date=WEEK, resolutions=[contradictory])]),
                         ("139527", "558107"))
        self.save(old)
        self.assertEqual(self.balances(), ("139527", "558107"))
        with self.assertRaisesRegex(ValueError, "已发布"):
            self.validate(settlement())

    def test_malformed_published_evidence_and_tampered_text_are_not_payment(self):
        row = settlement()
        proof = receipt(row)
        self.save(row, dict(proof, amount="1"))
        self.save(row, proof, floor=26, form="report", body="Final payment of 1 CKB.")
        self.assertEqual(self.balances(), ("139527", "558107"))
        with self.assertRaisesRegex(ValueError, "不一致"):
            self.validate(row)
