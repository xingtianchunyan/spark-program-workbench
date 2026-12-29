"""Synthetic execution receipts. No external requests, signatures or postings."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from spark_web import execution_receipts, history_reconciliation
import test_fund_registry as reg
import test_history_reconciliation as sample


class ExecutionReceipts(unittest.TestCase):
    def setUp(self):
        self.base = reg.FundRegistry()
        self.base.setUp()
        self.capture, self.registry = self.base.capture, self.base.registry
        self.registry["recipients"] = [reg.recipient(start=15, end=15)]
        self.row = dict(reg.SOURCE, source_digest="7"*64, topic_id="1", receipt_id="exec-1", recipient=sample.SHORT,
                        amount_ckb="200.00000000", tx_hash=sample.NEXT, index=0)

    def external(self):
        self.base.advance()
        self.registry["advances"] = []
        self.row.update(tx_hash=reg.LAST, payer=sample.OTHER, payer_source="payer verification",
                        payer_source_digest="f"*64)

    def verify(self, *rows):
        return execution_receipts.verify(self.capture, self.registry, list(rows or [self.row]))

    def reject(self, **changes):
        with self.subTest(fields=changes), self.assertRaises(ValueError):
            self.verify(dict(self.row, **changes))

    def test_inconsistent_raw_input_rejected_even_without_increment(self):
        self.capture["transactions"][0]["inputs"][0]["data"] = "0xff"
        with self.assertRaisesRegex(ValueError, "unexpected_asset"):
            self.verify()

    def test_output_only_no_private_data_or_posting(self):
        before = deepcopy((self.capture, self.registry, self.row))
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                patch("sqlite3.connect", side_effect=AssertionError("database")):
            result = self.verify()
        self.assertEqual(result, [dict(receipt_id="exec-1", topic_id="1", tx_hash=reg.NEXT,
                                      index=0, block=15, amount_ckb="200", payer_kind="project",
                                      state="output_verified", posting_allowed=False, payment_authorized=False)])
        self.assertEqual(before, (self.capture, self.registry, self.row))

    def test_external_output_needs_separate_payer_evidence(self):
        self.external()
        before = self.base.check()
        result = self.verify()
        self.assertEqual(result[0]["payer_kind"], "external")
        self.assertEqual(self.base.check(), before)
        self.assertEqual(before["projects"]["1"]["advances"]["count"], 0)
        self.assertEqual(before["projects"]["1"]["paid"]["count"], 1)
        for field in ("payer_source", "payer_source_digest", "payer"):
            self.reject(**{field: ""})
        self.reject(payer_source_digest=self.row["source_digest"])
        self.reject(payer=reg.MAIN)
        for hidden in (reg.OTHER, reg.USER, reg.SHORT, self.row["source_digest"], reg.SOURCE["reviewer"], reg.SOURCE["source"]):
            self.assertNotIn(hidden, json.dumps(result))

    def test_cannot_relabel_old_advance(self):
        self.external()
        self.registry["advances"] = [dict(reg.SOURCE, topic_id="1", address=reg.OTHER,
                                           tx_hash=reg.LAST, index=0)]
        self.reject()

    def test_claim_is_not_replacement_for_valid_recipient_period(self):
        for periods in ([], [reg.recipient(start=16)], [reg.recipient(start=1, end=14)]):
            self.registry["recipients"] = periods
            self.reject()

    def test_receipt_and_output_reuse_even_with_different_case(self):
        self.base.followup()
        self.registry["recipients"] = [reg.recipient()]
        second = dict(self.row, receipt_id="exec-2", tx_hash=reg.LAST)
        self.assertEqual(len(self.verify(self.row, second)), 2)
        with self.assertRaisesRegex(ValueError, "duplicate_receipt_id"):
            self.verify(self.row, dict(second, receipt_id="EXEC-1"))
        with self.assertRaisesRegex(ValueError, "reused_execution_output"):
            self.verify(self.row, dict(second, tx_hash="0x"+"B"*64))

    def test_bad_amount_identifier_index_or_source(self):
        for amount in ("200.00000001", "199.6", "200.000000000", 200, "2e2", "-200", ""):
            self.reject(amount_ckb=amount)
        for index in (True, -1, "0", [], 2):
            self.reject(index=index)
        for key in ("", "x y", "a"*65, 1):
            self.reject(receipt_id=key)
        self.reject(topic_id="2")
        self.reject(recipient=reg.OTHER)
        self.reject(source_digest="123")
        self.reject(reviewer="")
        self.reject(action="pay")

    def test_change_funding_and_refund_are_never_receipts(self):
        self.reject(index=1, recipient=reg.A, amount_ckb="799.999965")
        self.reject(tx_hash=reg.TX, recipient=reg.A, amount_ckb="1000")
        self.base.followup(dest=reg.MAIN)
        self.reject(tx_hash=reg.LAST, recipient=reg.MAIN)

    def test_network_and_parent_are_revalidated(self):
        tx = self.capture["transactions"][0]
        tx["network"] = "testnet"
        self.reject()
        tx["network"] = "ckb"
        self.capture["previous_outputs"][0]["capacity"] += 1
        self.reject()

    def test_token_cell_capacity_is_never_a_ckb_receipt(self):
        self.external()
        tx = self.capture["transactions"][-1]
        for cell in (tx["inputs"][0], tx["outputs"][0], self.capture["previous_outputs"][-1]):
            cell.update(asset="USDI", amount="1", type=history_reconciliation._USDI_TYPE,
                        data="0x"+(10**6).to_bytes(16, "little").hex())
        with self.assertRaisesRegex(ValueError, "execution_amount_mismatch"):
            self.verify()

    def test_treasury_is_not_an_external_executor(self):
        self.external()
        tx = self.capture["transactions"][-1]
        tx["inputs"][0] = sample.cell(reg.MAIN, 800*reg.CKB-3500, 1, reg.TX)
        tx["outputs"][1] = sample.cell(reg.MAIN, 600*reg.CKB-7000, 1)
        self.capture["previous_outputs"].pop()
        self.capture["observations"][reg.MAIN] = dict(hashes=[reg.TX, reg.LAST, sample.PARENT],
                                                      capacity=600*reg.CKB-7000)
        self.row["payer"] = reg.MAIN
        with self.assertRaisesRegex(ValueError, "invalid_execution_payer"):
            self.verify()

    def test_other_wallet_cannot_execute_and_shared_payee_is_ambiguous(self):
        self.external()
        tx = self.capture["transactions"][1]
        tx["outputs"][1]["capacity"] -= 100*reg.CKB
        tx["outputs"].append(sample.cell(reg.B, 100*reg.CKB, 2))
        self.capture["wallets"].append(reg.B)
        self.capture["observations"][reg.MAIN]["capacity"] -= 100*reg.CKB
        self.capture["observations"][reg.B] = dict(hashes=[reg.TX], capacity=100*reg.CKB)
        self.registry["projects"].append(dict(reg.SOURCE, topic_id="2", wallet=reg.B))
        self.registry["recipients"].append(reg.recipient(topic="2"))
        with self.assertRaisesRegex(ValueError, "ambiguous_execution_recipient"):
            self.verify()
        self.row.update(topic_id="2", payer=reg.A, tx_hash=reg.NEXT)
        with self.assertRaisesRegex(ValueError, "invalid_execution_payer"):
            self.verify()
