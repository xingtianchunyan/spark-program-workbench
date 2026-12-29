"""Wallet attribution on synthetic, fully reconciled explorer observations."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from spark_web import fund_registry, history_reconciliation
import test_history_reconciliation as sample

A, B, MAIN = sample.A, sample.B, sample.MAIN
USER, SHORT, OTHER = sample.USER, sample.SHORT, sample.OTHER
CKB, NEXT, TX = sample.CKB, sample.NEXT, sample.TX
LAST, EXTRA = ("0x" + c*64 for c in "ef")
SOURCE = dict(source="private evidence", source_digest="e"*64, reviewer="operator identity")


def recipient(start=15, end=None, address=SHORT, topic="1"):
    return dict(SOURCE, topic_id=topic, address=address, from_block=start, to_block=end)


def codes(report):
    return [issue["code"] for issue in report["issues"]]


class FundRegistry(unittest.TestCase):
    def setUp(self):
        fixture = sample.CaptureCheck()
        fixture.setUp()
        self.capture = fixture.sample
        self.registration = dict(SOURCE, topic_id="1", wallet=A)
        self.registry = dict(projects=[self.registration])

    def check(self):
        audit = history_reconciliation.audit_capture(self.capture)
        return fund_registry.project(self.capture, self.registry, audit)

    def followup(self, dest=USER, block=16):
        change = 800*CKB-3500
        self.capture["transactions"].append(dict(
            network="ckb", tx_hash=LAST, block=block, fee_shannons=10000,
            inputs=[sample.cell(A, change, 1, NEXT)],
            outputs=[sample.cell(dest, 200*CKB), sample.cell(A, change-200*CKB-10000, 1)]))
        obs = self.capture["observations"]
        obs[A]["hashes"].append(LAST)
        obs[A]["capacity"] -= 200*CKB+10000
        if dest == MAIN:
            obs[MAIN]["hashes"].append(LAST)
            obs[MAIN]["capacity"] += 200*CKB

    def advance(self):
        extra = sample.transfer(OTHER, USER, LAST, EXTRA, block=16)
        self.capture["transactions"].append(extra)
        self.capture["previous_outputs"].append(dict(extra["inputs"][0], network="ckb", block=9))
        self.registry["recipients"] = [recipient()]
        self.registry["advances"] = [dict(SOURCE, topic_id="1", address=OTHER, tx_hash=LAST, index=0)]

    def test_private_fields_are_omitted_no_mutation_or_io(self):
        self.capture["claims"][0].update(grant_shannons=900*CKB, expected_shannons=200*CKB-1)
        audit = history_reconciliation.audit_capture(self.capture)
        inputs = self.capture, self.registry, audit
        before = deepcopy(inputs)
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                patch("sqlite3.connect", side_effect=AssertionError("database")):
            report = fund_registry.project(*inputs)
        self.assertEqual(inputs, before)
        self.assertEqual(report["issues"], [])
        row = report["projects"]["1"]
        self.assertEqual(row["wallet"], A)
        self.assertEqual(row["grant_ckb"], "900")
        self.assertEqual(row["reserve_ckb"], "100")
        self.assertEqual(row["paid"]["ckb"], "200")
        self.assertEqual(row["funding"]["ckb"], "1000")
        self.assertEqual(row["fees_ckb"], "0.000035")
        for hidden in (USER, SHORT, OTHER, *SOURCE.values()):
            self.assertNotIn(hidden, json.dumps(report))
        self.capture["transactions"].reverse()
        with self.assertRaisesRegex(ValueError, "capture_changed"):
            fund_registry.project(*inputs)
        self.assertEqual(report, self.check())

    def test_partial_registry_leaves_an_issue_with_a_stable_outpoint(self):
        self.registry["projects"] = []
        result = self.check()
        self.assertEqual(result["projects"], {})
        self.assertEqual(result["issues"], [
            dict(code="unregistered_wallet", topic_id="", tx_hash=TX, index=0,
                 detail=dict(block=14, asset="CKB", amount="1000"))])

    def test_wrong_roles_duplicate_wallet_and_invalid_evidence_are_rejected(self):
        audit = history_reconciliation.audit_capture(self.capture)
        for edit in (dict(topic_id="01"), dict(topic_id=1), dict(source_digest="abc"),
                     dict(source=None), dict(reviewer=" "), dict(wallet=MAIN), dict(wallet=USER),
                     dict(wallet=B), dict(topic_id="2")):
            entry = dict(self.registration, **edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                fund_registry.project(self.capture, dict(projects=[entry]), audit)
        for bad in (None, {}, dict(projects=[self.registration]*2),
                    dict(projects=[self.registration], recipients=None),
                    dict(projects=[self.registration], recipients=[recipient(address=MAIN)]),
                    dict(projects=[self.registration], recipients=[recipient(address=A)]),
                    dict(projects=[self.registration], recipients=[recipient(topic="2")])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                fund_registry.project(self.capture, bad, audit)

    def test_alias_registration_uses_the_existing_funding_round(self):
        self.capture["claims"][0]["topic_id"] = "9863"
        self.registration["topic_id"] = "9731"
        self.registry["recipients"] = [recipient(topic="9733")]
        self.followup()
        record = self.check()["projects"]["9731"]
        self.assertEqual(record["round_id"], "9863")
        self.assertEqual(record["paid"]["ckb"], "400")

    def test_wrong_or_overlapping_windows_and_contradictory_claim_fail_closed(self):
        audit = history_reconciliation.audit_capture(self.capture)
        for periods in ([recipient(14, 15), recipient(15, 16)], [recipient(16, 15)],
                        [recipient(15, 15, OTHER)], [recipient(True)], [recipient(0, 4.0)],
                        [dict(recipient(), source_digest=None)]):
            with self.subTest(periods=periods), self.assertRaises(ValueError):
                fund_registry.project(self.capture, dict(self.registry, recipients=periods), audit)

    def test_payer_role_and_recipient_period_both_required(self):
        self.followup()
        self.registry["recipients"] = [recipient(15, 15), recipient(16, None, OTHER)]
        output = self.check()
        self.assertEqual(codes(output), ["unassigned_outflow"])
        row = output["projects"]["1"]
        self.assertEqual(row["paid"]["count"], 1)
        self.assertEqual(row["unassigned"]["ckb"], "200")
        self.assertEqual(row["change"]["count"], 2)
        self.registry["recipients"] = [recipient(16, 16)]
        output = self.check()
        self.assertEqual(output["issues"], [])
        self.assertEqual(output["projects"]["1"]["paid"]["count"], 2)

    def test_missing_claim_does_not_infer_budget_or_owner_from_recipient_list(self):
        self.capture["claims"] = []
        row = self.check()["projects"]["1"]
        self.assertIsNone(row["grant_ckb"])
        self.assertIsNone(row["reserve_ckb"])
        self.assertEqual(row["paid"]["count"], 0)
        self.assertEqual(row["unassigned"]["count"], 1)
        self.registry["recipients"] = [recipient()]
        self.assertEqual(self.check()["projects"]["1"]["paid"]["ckb"], "200")

    def test_manual_cap_requires_positive_integer_and_must_agree_with_claim(self):
        audit = history_reconciliation.audit_capture(self.capture)
        for value in (None, True, 0, -1, "100", 1.5, 2**64, 999*CKB):
            with self.subTest(value=value), self.assertRaises(ValueError):
                fund_registry.project(
                    self.capture, dict(projects=[dict(self.registration, grant_shannons=value)]), audit)
        self.registration["grant_shannons"] = 1000*CKB
        self.assertEqual(self.check()["projects"]["1"]["reserve_ckb"], "0")

    def test_manual_grant_without_claim_caps_payments_and_combines_funding_only(self):
        self.capture["claims"] = []
        self.registration["grant_shannons"] = 350*CKB
        self.registry["recipients"] = [recipient()]
        self.followup()
        self.capture["transactions"].append(dict(
            network="ckb", tx_hash=EXTRA, block=16, fee_shannons=3500,
            inputs=[sample.cell(MAIN, 800*CKB-3500, 1, TX)],
            outputs=[sample.cell(A, 100*CKB), sample.cell(MAIN, 700*CKB-7000, 1)]))
        obs = self.capture["observations"]
        for owner in (MAIN, A):
            obs[owner]["hashes"].append(EXTRA)
        obs[MAIN]["capacity"] -= 100*CKB+3500
        obs[A]["capacity"] += 100*CKB
        obs[A]["live_cells"] += 1
        result = self.check()
        row = result["projects"]["1"]
        self.assertEqual(row["grant_ckb"], "350")
        self.assertEqual(row["funding"]["ckb"], "1100")
        self.assertEqual(row["reserve_ckb"], "750")
        self.assertEqual(row["paid"]["ckb"], "400")
        self.assertEqual(codes(result), ["exceeds_grant"])

    def test_token_capacity_is_never_a_reserve_or_counted_against_ckb_cap(self):
        self.capture["claims"] = []
        self.registration["grant_shannons"] = 100*CKB
        self.registry["recipients"] = [recipient()]
        outputs = [self.capture["previous_outputs"][0]]
        for tx in self.capture["transactions"]:
            tx["inputs"][0].update(asset="USDI", amount="40")
            outputs.append(tx["outputs"][0])
        for out in outputs:
            out.update(asset="USDI", amount="40", type=history_reconciliation._USDI_TYPE,
                       data="0x" + (40000000).to_bytes(16, "little").hex())
        result = self.check()
        row = result["projects"]["1"]
        self.assertEqual(row["funding"]["usdi"], "40")
        self.assertEqual(row["paid"]["ckb"], "0")
        self.assertEqual(row["paid"]["usdi"], "40")
        self.assertEqual(row["paid"]["token_capacity_ckb"], "200")
        self.assertIsNone(row["reserve_ckb"])
        self.assertEqual(result["issues"], [])

    def test_duplicate_review_requires_more_than_equal_amount_and_never_deducts(self):
        self.followup()
        self.registry["recipients"] = [recipient()]
        self.assertEqual(self.check()["issues"], [])
        self.capture["transactions"][-1]["block"] = 15
        result = self.check()
        self.assertEqual(codes(result), ["possible_duplicate"])
        self.assertEqual(result["projects"]["1"]["paid"]["ckb"], "400")
        self.assertEqual(result["issues"][0]["tx_hash"], LAST)

    def test_grant_alert_is_cumulative_and_retains_the_high_fee_alerts(self):
        self.followup()
        self.registry["recipients"] = [recipient()]
        self.capture["fee_warning_shannons"] = 3500
        self.capture["claims"][0]["grant_shannons"] = 399*CKB
        report = self.check()
        self.assertEqual(codes(report).count("high_fee"), 3)
        self.assertEqual(codes(report).count("exceeds_grant"), 1)
        self.assertEqual(report["projects"]["1"]["paid"]["ckb"], "400")
        self.assertNotIn("unassigned_outflow", codes(report))
        self.assertEqual([x["detail"] for x in report["issues"] if x["code"] == "high_fee"
                          and x["tx_hash"] == LAST], [dict(block=16, asset="CKB", amount="0.0001")])

    def test_missing_historical_receipt_uses_full_outpoint_and_block_not_amount(self):
        self.advance()
        receipt = dict(id="raw", network="ckb", kind="receipt", index=0, block=15, asset="CKB",
                       amount="201", tx_hash=NEXT)
        self.capture["references"] = [receipt, dict(receipt, id="other")]
        result = self.check()
        self.assertEqual(result["issues"], [
            dict(code="missing_history_reference", topic_id="1", tx_hash=LAST, index=0,
                 detail=dict(block=16, amount="200", asset="CKB"))])
        self.assertEqual(result["projects"]["1"]["paid"]["ckb"], "200")
        for change in (dict(block=16), dict(index=1), dict(kind="usage")):
            self.capture["references"] = [dict(receipt, **change)]
            self.assertEqual(codes(self.check()), ["missing_history_reference"] * 2)
        self.capture["references"] = []
        self.assertEqual(self.check()["issues"], [])

    def test_additional_deposit_is_not_a_return_advance_or_reserve(self):
        extra = sample.transfer(OTHER, A, LAST, EXTRA, block=16)
        self.capture["transactions"].append(extra)
        self.capture["previous_outputs"].append(dict(extra["inputs"][0], network="ckb", block=9))
        obs = self.capture["observations"][A]
        obs["hashes"].append(LAST)
        obs["capacity"] += 200*CKB
        obs["live_cells"] += 1
        result = self.check()
        self.assertEqual(result["issues"], [
            dict(code="external_deposit", topic_id="1", tx_hash=LAST, index=0,
                 detail=dict(block=16, amount="200", asset="CKB"))])
        row = result["projects"]["1"]
        self.assertEqual(row["external_deposits"]["ckb"], "200")
        self.assertEqual(row["reserve_ckb"], "0")
        self.assertEqual(row["refund"]["ckb"], "0")
        self.assertEqual(row["advances"]["ckb"], "0")

    def test_refund_never_enters_payment_or_advance(self):
        self.followup(MAIN)
        row = self.check()["projects"]["1"]
        self.assertEqual(row["refund"]["ckb"], "200")
        self.assertEqual(row["paid"]["ckb"], "200")
        self.assertEqual(row["advances"]["ckb"], "0")

    def test_advance_is_outpoint_specific_and_not_a_treasury_transfer(self):
        self.advance()
        self.capture["claims"][0]["grant_shannons"] = 300*CKB
        row = self.check()["projects"]["1"]
        self.assertEqual(row["advances"]["ckb"], "200")
        self.assertEqual(row["paid"]["ckb"], "200")
        self.assertEqual(row["external_deposits"]["count"], 0)
        self.assertEqual(codes(self.check()), ["exceeds_grant"])
        self.registry["advances"] = []
        self.assertEqual(self.check()["projects"]["1"]["advances"]["count"], 0)

    def test_advance_requires_evidence_from_both_sides(self):
        self.advance()
        audit = history_reconciliation.audit_capture(self.capture)
        valid = self.registry["advances"][0]
        for edit in (dict(tx_hash=TX, address=MAIN), dict(tx_hash=NEXT, address=A),
                     dict(index=1), dict(index=False), dict(address=USER),
                     dict(topic_id="2"), dict(source_digest="")):
            registry = dict(self.registry, advances=[dict(valid, **edit)])
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                fund_registry.project(self.capture, registry, audit)
        for registry in (dict(self.registry, advances=[valid, valid]),
                         dict(self.registry, recipients=[recipient(15, 15)])):
            with self.assertRaises(ValueError):
                fund_registry.project(self.capture, registry, audit)
