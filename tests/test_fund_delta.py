"""No external sources, funded wallets, network calls or database needed."""
from copy import deepcopy
from decimal import localcontext
import json
import unittest
from unittest.mock import patch

import test_history_reconciliation as f
from spark_web import history_reconciliation as history
from spark_web.fund_delta import compare_captures

SPEND, DEPOSIT, OUTSIDE = ("0x" + c * 64 for c in "ef1")


def refund(doc, block=16):
    live = 800*f.CKB - 3500
    doc["transactions"].append(dict(
        tx_hash=SPEND, block=block, network="ckb", fee_shannons=25,
        inputs=[f.cell(f.A, live, 1, f.NEXT)], outputs=[f.cell(f.MAIN, live - 25)]))
    project = doc["observations"][f.A]
    project.update(capacity=0, live_cells=0)
    project["hashes"].append(SPEND)
    treasury = doc["observations"][f.MAIN]
    treasury["hashes"].append(SPEND)
    treasury["capacity"] += live - 25


def deposit(doc, target=f.A, block=14):
    parent = f.cell(f.OTHER, 500*f.CKB, tx=OUTSIDE)
    doc["previous_outputs"].append(dict(parent, network="ckb", block=3))
    doc["transactions"].append(dict(
        tx_hash=DEPOSIT, block=block, network="ckb", fee_shannons=0,
        inputs=[parent], outputs=[f.cell(target, 500*f.CKB)]))
    if target not in doc["observations"]:
        doc["wallets"].append(target)
        doc["observations"][target] = dict(capacity=0, live_cells=0, hashes=[])
    wallet = doc["observations"][target]
    wallet["hashes"].append(DEPOSIT)
    wallet["capacity"] += 500*f.CKB
    wallet["live_cells"] += 1


class CaptureDelta(unittest.TestCase):
    def setUp(self):
        sample = f.CaptureCheck()
        sample.setUp()
        self.old = sample.sample
        self.ref = dict(id="line", tx_hash=f.NEXT, network="ckb", kind="receipt", amount="200",
                        block=15, index=0, asset="CKB")
        self.old["references"] = [self.ref]
        self.new = deepcopy(self.old)

    def test_reordering_and_equivalent_locks_do_not_create_changes(self):
        self.new["transactions"].reverse()
        for tx in self.new["transactions"]:
            tx["outputs"].reverse()
        self.new["observations"][f.MAIN]["hashes"].reverse()
        self.new["recipients"][0] = f.USER
        self.new["claims"][0]["recipient"] = f.USER
        self.new["references"][0]["tx_hash"] = "0x" + "B"*64
        original = deepcopy([self.old, self.new])
        with patch("urllib.request.urlopen", side_effect=AssertionError), \
             patch("sqlite3.connect", side_effect=AssertionError):
            result = compare_captures(self.old, self.new)
        self.assertEqual(original, [self.old, self.new])
        self.assertNotEqual(result["previous_digest"], result["current_digest"])
        self.assertEqual(result["state"], "unchanged")
        self.assertFalse(result["wallet_changes"])
        self.assertFalse(result["posting_allowed"])
        self.assertEqual(json.loads(json.dumps(result)), result)

    def test_live_project_cell_spent_and_fee_only_once(self):
        refund(self.new)
        with localcontext() as ctx:
            ctx.prec = 2
            delta = compare_captures(self.old, self.new)
        self.assertEqual(delta["state"], "advanced")
        self.assertEqual((delta["previous_max_block"], delta["current_max_block"]), (15, 16))
        self.assertEqual(delta["new_transactions"], [SPEND])
        self.assertFalse(delta["backfilled_transactions"])
        changes = delta["wallet_changes"]
        self.assertEqual(changes[f.A]["capacity_delta_ckb"], "-799.999965")
        self.assertEqual(changes[f.A]["fees_delta_ckb"], "0.00000025")
        self.assertEqual(changes[f.MAIN]["capacity_delta_ckb"], "799.99996475")
        self.assertEqual(changes[f.MAIN]["fees_delta_ckb"], "0")
        self.assertEqual(changes[f.MAIN]["usdi_delta"], "0")
        self.assertEqual(compare_captures(self.new, self.new)["state"], "unchanged")
        with self.assertRaisesRegex(ValueError, "missing_transaction"):
            compare_captures(self.new, self.old)

    def test_added_wallet_does_not_imply_start_balance_zero(self):
        deposit(self.new, f.B, 15)
        result = compare_captures(self.old, self.new)
        self.assertEqual(result["state"], "backfill")
        self.assertEqual(result["backfilled_transactions"], [DEPOSIT])
        self.assertEqual(result["added_wallets"], [f.B])
        self.assertIsNone(result["wallet_changes"][f.B]["capacity_delta_ckb"])
        self.assertEqual(result["wallet_changes"][f.B]["capacity_ckb"], "500")
        with self.assertRaisesRegex(ValueError, "missing_wallet"):
            compare_captures(self.new, self.old)

    def test_earlier_deposit_and_later_spend(self):
        refund(self.new)
        deposit(self.new)
        result = compare_captures(self.old, self.new)
        self.assertEqual(result["state"], "mixed")
        self.assertEqual(result["new_transactions"], [SPEND])
        self.assertEqual(result["backfilled_transactions"], [DEPOSIT])
        self.assertEqual(result["wallet_changes"][f.A]["capacity_delta_ckb"], "-299.999965")

    def test_evidence_only_keeps_separate_references_without_double_counting(self):
        self.old.update(claims=[], references=[], recipients=[])
        self.new["references"].append(dict(self.ref, id="second"))
        delta = compare_captures(self.old, self.new)
        self.assertEqual(delta["state"], "evidence_only")
        self.assertEqual(delta["added_recipients"], [f.USER])
        self.assertEqual(delta["added_references"], ["line", "second"])
        self.assertEqual(delta["added_claims"], ["1"])
        self.assertFalse(delta["wallet_changes"])
        with self.assertRaisesRegex(ValueError, "missing_recipient"):
            compare_captures(self.new, self.old)

    def test_old_tx_cannot_be_replaced_even_if_net_balances_match(self):
        for mutate in (dict(block=14), dict(fee_shannons=3500)):
            with self.subTest(mutate=mutate):
                current = deepcopy(self.new)
                payment = current["transactions"][0]
                payment.update(mutate)
                if "block" not in mutate:
                    current["claims"] = []
                    payment["outputs"][0]["address"] = f.OTHER
                history.audit_capture(current)
                with self.assertRaisesRegex(ValueError, "changed_transaction"):
                    compare_captures(self.old, current)

    def test_old_input_cannot_be_replaced_even_with_an_identical_amount(self):
        self.new["transactions"][2]["inputs"][0]["tx_hash"] = OUTSIDE
        self.new["previous_outputs"][0]["tx_hash"] = OUTSIDE
        history.audit_capture(self.new)
        with self.assertRaisesRegex(ValueError, "changed_transaction"):
            compare_captures(self.old, self.new)

    def test_parent_promotion_keeps_block_and_outpoint(self):
        raw = self.new["previous_outputs"].pop()
        parent = f.cell(f.USER, raw["capacity"], tx=OUTSIDE)
        self.new["transactions"].append(dict(network="ckb", fee_shannons=0, block=8, tx_hash=f.FINAL,
                                             inputs=[parent], outputs=[f.cell(f.OTHER, raw["capacity"])]))
        self.new["previous_outputs"].append(dict(parent, block=5, network="ckb"))
        delta = compare_captures(self.old, self.new)
        self.assertEqual(delta["backfilled_transactions"], [f.FINAL])
        self.assertFalse(delta["wallet_changes"])
        self.new["transactions"][-1]["block"] = 9
        with self.assertRaisesRegex(ValueError, "changed_parent_block"):
            compare_captures(self.old, self.new)

    def test_changed_boundaries_threshold_or_missing_balance_check_rejected(self):
        self.new["previous_outputs"][0]["block"] -= 1
        with self.assertRaisesRegex(ValueError, "changed_parent_block"):
            compare_captures(self.old, self.new)
        with self.assertRaisesRegex(ValueError, "changed_fee_threshold"):
            compare_captures(self.old, dict(self.old, fee_warning_shannons=20))
        lost = deepcopy(self.old)
        del lost["observations"][f.A]["usdi"]
        with self.assertRaisesRegex(ValueError, "missing_observation"):
            compare_captures(self.old, lost)

    def test_reference_and_first_claim_changes_rejected_independently(self):
        for key, field, value in (("references", "amount", "2"), ("references", "index", 1),
                                  ("claims", "topic_id", "2"), ("claims", "grant_shannons", f.CKB)):
            with self.subTest(key=key, field=field), self.assertRaises(ValueError):
                current = deepcopy(self.new)
                current[key][0][field] = value
                compare_captures(self.old, current)
        for key in ("references", "claims"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "missing_"):
                compare_captures(self.old, dict(self.new, **{key: []}))

    def test_invalid_snapshot_on_either_side_is_not_a_partial_delta(self):
        for key in ("recipients", "transactions", "previous_outputs", "references", "claims"):
            broken = dict(self.old, **{key: self.old[key] * 2})
            for pair in ((self.old, broken), (broken, self.old)):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    compare_captures(*pair)

    def test_usdi_and_capacity_never_mixed_or_rounded(self):
        deposit(self.new)
        tx = self.new["transactions"][-1]
        payload = "0x" + (40000001).to_bytes(16, "little").hex()
        for cell in [self.new["previous_outputs"][-1], tx["inputs"][0], tx["outputs"][0]]:
            cell.update(asset="USDI", amount="40.000001", type=history._USDI_TYPE.copy(), data=payload)
        self.new["observations"][f.A]["usdi"] = "40.000001"
        diff = compare_captures(self.old, self.new)["wallet_changes"][f.A]
        self.assertEqual(diff["usdi_delta"], "40.000001")
        self.assertEqual(diff["capacity_delta_ckb"], "500")
        tx["inputs"][0]["data"] = "0x"
        with self.assertRaisesRegex(ValueError, "unexpected_token"):
            compare_captures(self.old, self.new)
