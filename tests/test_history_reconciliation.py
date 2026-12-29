"""Synthetic explorer records only. No RPC, production state or ledger writes."""
from copy import deepcopy
from decimal import localcontext
import json
import unittest
from unittest.mock import patch

from spark_web import chain, history_reconciliation as history


MAIN = chain.MAIN_WALLET_ADDRESS
MULTI = chain.decode_address(MAIN)["code_hash"]
SINGLE = chain.SHORT_CODE_HASHES[0][0]


def address(prefix, code=SINGLE):
    return chain.encode_address(code, "type", "0x" + prefix * 20)


A, B = address("11", MULTI), address("22", MULTI)
USER, OTHER = address("33"), address("44")
SHORT = chain.bech32_encode("ckb", bytes.fromhex("0100" + "33" * 20), const=1)
TX, NEXT, PARENT, FINAL = ("0x" + c * 64 for c in "abcd")
CKB = 100_000_000


def cell(owner, capacity, index=0, tx=None, usdi=None):
    row = dict(index=index, address=owner, capacity=capacity)
    if tx is not None:
        row["tx_hash"] = tx
    if usdi is not None:
        row.update(asset="USDI", amount=usdi)
    return row


def transfer(source=A, dest=USER, tx=TX, parent=PARENT, block=14):
    return dict(network="ckb", tx_hash=tx, block=block, fee_shannons=3500,
                inputs=[cell(source, 1000*CKB, 0, parent)],
                outputs=[cell(dest, 200*CKB), cell(source, 800*CKB-3500, 1)])


def run(rows):
    return history.reconcile(rows, MAIN, [A, B], [USER])


class Reconciliation(unittest.TestCase):
    def test_roles_include_recovery_without_treating_it_as_a_payout(self):
        for source, dest, kind in (
            (A, MAIN, "refund"), (MAIN, B, "funding"), (A, USER, "payout"),
            (A, B, "inter_project"), (A, OTHER, "external"), (MAIN, USER, "external"),
            (OTHER, A, "external"), (OTHER, MAIN, "external"), (USER, A, "external"),
        ):
            with self.subTest(kind=kind):
                report = run([transfer(source, dest)])
                row = report["transactions"][0]
                self.assertEqual(row["status"], "matched_offline")
                self.assertEqual(row["unverified_inputs"], 1)
                self.assertEqual([c["kind"] for c in row["outputs"]], [kind, "change"])
                self.assertEqual(report["totals"][kind], {"CKB": "200", "USDI": "0"})
                self.assertEqual(report["totals"]["change"]["CKB"], "799.999965")
                self.assertEqual(report["fee_shannons"], 3500)
                if kind != "payout":
                    self.assertEqual(report["totals"]["payout"]["CKB"], "0")

    def test_canonical_locks_and_no_writes_or_network(self):
        row = transfer(dest=SHORT)
        baseline = deepcopy(row)
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                patch("sqlite3.connect", side_effect=AssertionError("database")):
            result = run([row])
        self.assertEqual(row, baseline)
        self.assertEqual(result, json.loads(json.dumps(result)))
        self.assertEqual(result["transactions"][0]["outputs"][0]["address"], USER)
        self.assertEqual(result["totals"]["payout"]["CKB"], "200")
        self.assertEqual(run([transfer(dest=address("33", MULTI))])["totals"]["payout"]["CKB"], "0")
        with self.assertRaisesRegex(ValueError, "overlapping_roles"):
            history.reconcile([row], MAIN, [A], [A])
        with self.assertRaisesRegex(ValueError, "invalid_multisig"):
            history.reconcile([row], MAIN, [USER], [])
        with self.assertRaisesRegex(ValueError, "invalid_address"):
            history.reconcile([row], MAIN, [A], [SHORT[:-2]])

    def test_same_transaction_many_outputs_one_fee_and_reordered_exact_copies(self):
        row = transfer(MAIN, A)
        row["outputs"][1]["capacity"] -= 300*CKB+1
        row["outputs"].append(cell(B, 300*CKB+1, 2))
        other = deepcopy(row)
        other["tx_hash"] = "0x" + "A"*64
        other["outputs"].reverse()
        report = run([row, other])
        self.assertEqual(report["duplicates"], 1)
        self.assertEqual(len(report["transactions"]), 1)
        self.assertEqual(report["fee_shannons"], 3500)
        self.assertEqual(report["totals"]["funding"]["CKB"], "500.00000001")
        self.assertEqual([i["index"] for i in report["transactions"][0]["outputs"]], [0, 1, 2])
        self.assertEqual(report, run([other, row]))

    def test_conflicting_copies_never_choose_a_winner(self):
        a, b = transfer(), transfer(dest=MAIN)
        for batch in ([a,b,b], [b,a,b], [b,b,a]):
            report = run(batch)
            self.assertEqual(report, run([a,b,b]))
            self.assertEqual(report["issues"], ["conflicting_copies"])
            self.assertEqual(report["transactions"][0]["outputs"], [])
            self.assertEqual(report["duplicates"], 1)
            self.assertEqual(report["fee_shannons"], 0)
        bad = dict(a, fee_shannons=8)
        self.assertEqual(run([bad, a]), run([a, bad]))
        self.assertEqual(run([bad, a])["totals"]["payout"]["CKB"], "0")

    def test_incomplete_and_malformed_transactions_never_supply_a_partial_balance(self):
        row = transfer()
        for field, value in (
            ("inputs", []), ("outputs", None), ("block", 0), ("block", "14"),
            ("fee_shannons", 3499), ("fee_shannons", 3500.0), ("fee_shannons", -1),
            ("fee_shannons", False), ("inputs", [cell(A, 1000*CKB, 0, TX)]),
            ("inputs", [cell(A, 1000*CKB)]),
            ("inputs", [cell(A, 500*CKB, 0, PARENT)]*2),
            ("outputs", [cell(USER, 1000*CKB-3500, 1)]),
            ("outputs", [cell(USER, 500*CKB), cell(A, 500*CKB-3500)]),
        ):
            with self.subTest(field=field, value=value):
                report = run([dict(row, **{field:value})])
                self.assertEqual(report["transactions"][0]["status"], "needs_review")
                self.assertTrue(report["issues"])
                self.assertEqual(report["fee_shannons"], 0)
        report = run([None, {}, dict(row, network="eth"), dict(row, tx_hash="0x"+"0"*64)])
        self.assertEqual(report["unidentified"], 4)
        self.assertEqual(report["transactions"], [])

    def test_cell_validation(self):
        testnet = chain.encode_address(SINGLE, "type", "0x"+"33"*20, hrp="ckt")
        for bad in (dict(index=False), dict(index=-1), dict(index=2**32),
                    dict(capacity=200.0), dict(capacity=0), dict(capacity=True),
                    dict(address=testnet), dict(address=SHORT[:-2]), dict(address=None),
                    dict(asset="USDT"), dict(asset="USDI"), dict(amount="200"),
                    dict(asset="USDI", amount="1e3"), dict(asset="USDI", amount=0.54)):
            row = transfer()
            row["outputs"][0].update(bad)
            with self.subTest(bad=bad):
                self.assertEqual(run([row])["transactions"][0]["status"], "needs_review")

    def test_mixed_source_is_not_attributed_to_first_wallet(self):
        row = transfer()
        row["inputs"] = [cell(A, 500*CKB, 1, PARENT), cell(B, 500*CKB, 0, PARENT)]
        report = run([row])
        self.assertEqual(report["issues"], ["mixed_sources"])
        self.assertIsNone(report["transactions"][0]["source"])
        self.assertEqual(report["transactions"][0]["outputs"][0]["kind"], "ambiguous")
        self.assertEqual(report["totals"]["payout"]["CKB"], "0")
        row["inputs"][1]["address"] = A
        self.assertEqual(run([row])["totals"]["payout"]["CKB"], "200")

    def test_reused_input_quarantines_both_even_when_second_record_is_incomplete(self):
        a, b = transfer(), transfer(tx=NEXT)
        for other in (b, dict(b, outputs=[])):
            result = run([a,other])
            self.assertEqual(result, run([other,a]))
            self.assertTrue(all("reused_input" in tx["issues"] for tx in result["transactions"]))
            self.assertEqual(result["fee_shannons"], 0)
        b["inputs"][0]["index"] = 1
        self.assertEqual(run([a,b])["totals"]["payout"]["CKB"], "400")

    def test_parent_and_child_compare_exact_output_when_both_in_scope(self):
        a = transfer(MAIN,A)
        b = transfer(tx=NEXT,parent=TX)
        b["inputs"] = [cell(A, 200*CKB, 0, TX)]
        b["outputs"] = [cell(USER, 200*CKB-3500)]
        c = transfer(USER,A,tx=FINAL,parent=NEXT)
        c["inputs"] = [cell(USER, 200*CKB-3500, 0, NEXT)]
        c["outputs"] = [cell(A, 200*CKB-7000)]
        report = run([c,b,a])
        self.assertEqual(report["fee_shannons"], 10500)
        self.assertEqual([tx["unverified_inputs"] for tx in report["transactions"]], [1,0,0])
        self.assertEqual(report, run([a,b,c]))
        for field, value in (("index", 8), ("address", B)):
            bad = deepcopy(b)
            bad["inputs"][0][field] = value
            report = run([a,bad,c])
            self.assertEqual(report["fee_shannons"], 3500)
            self.assertEqual(report["issues"], ["invalid_parent","parent_mismatch"])
        later = dict(a, block=32)
        self.assertIn("parent_mismatch",run([b,later])["issues"])

    def test_cycle_quarantine(self):
        a = transfer(tx=TX,parent=NEXT)
        b = transfer(tx=NEXT,parent=TX)
        report = run([a,b])
        self.assertTrue(all("cyclic_dependency" in tx["issues"] for tx in report["transactions"]))
        self.assertEqual(report["fee_shannons"], 0)

    def test_usdi_capacity_never_in_ckb_totals_and_does_not_round(self):
        row = transfer(A,MAIN)
        row["inputs"][0].update(asset="USDI", amount="1234.000000000000000001")
        row["outputs"][0].update(asset="USDI", amount="1234.000")
        row["outputs"][1].update(asset="USDI", amount="0.000000000000000001")
        with localcontext() as ctx:
            ctx.prec = 2
            report = run([row])
        self.assertEqual(report["totals"]["refund"], dict(USDI="1234",CKB="0"))
        self.assertEqual(report["totals"]["change"], dict(USDI="0.000000000000000001",CKB="0"))
        self.assertEqual(report["transactions"][0]["outputs"][0]["capacity"], 200*CKB)
        row["outputs"][1]["amount"] = "0"
        self.assertIn("token_mismatch", run([row])["issues"])

    def test_empty_observations_have_no_postings(self):
        report = run([])
        self.assertFalse(report["transactions"])
        self.assertEqual(report["fee_shannons"],0)
        self.assertFalse(report["issues"])


class CaptureCheck(unittest.TestCase):
    def setUp(self):
        initial = transfer(MAIN, A)
        initial["inputs"][0]["capacity"] += 800*CKB
        initial["outputs"][0]["capacity"] = 1000*CKB
        deposit = dict(network="ckb", block=12, fee_shannons=0, tx_hash=PARENT,
                       inputs=[cell(OTHER, 1800*CKB, 0, FINAL)], outputs=[cell(MAIN, 1800*CKB)])
        payment = transfer(A, USER, NEXT, TX, block=15)
        self.sample = dict(schema="spark.ckb-history.v1", treasury=MAIN, wallets=[A],
                           recipients=[SHORT], transactions=[payment, initial, deposit],
                           previous_outputs=[dict(deposit["inputs"][0], network="ckb", block=8)],
                           observations={MAIN: dict(hashes=[TX, PARENT], capacity=800*CKB-3500),
                                         A: dict(hashes=[TX, NEXT], capacity=800*CKB-3500,
                                                 usdi="0", live_cells=1)},
                           claims=[dict(topic_id="1", tx_hash=NEXT, funding_tx=TX, wallet=A,
                                        recipient=SHORT, expected_shannons=200*CKB,
                                        grant_shannons=1000*CKB)])

    def test_end_to_end_never_posts_or_mutates(self):
        before = deepcopy(self.sample)
        answer = history.audit_capture(self.sample)
        self.assertEqual(before, self.sample)
        self.assertFalse(answer["posting_allowed"])
        self.assertEqual((answer["transactions"], answer["inputs"], answer["outputs"]), (3,3,5))
        self.assertEqual(answer["wallets"][A]["capacity_ckb"], "799.999965")
        self.assertEqual(answer["first_payment_discrepancies"], 0)

    def test_integer_rounding_in_both_directions_is_preserved_separately_from_fees(self):
        for difference in (40000000, -60000000):
            self.sample["claims"][0]["expected_shannons"] = 200*CKB - difference
            result = history.audit_capture(self.sample)
            self.assertEqual(result["first_payment_discrepancies"], 0)
            self.assertEqual(result["first_payment_roundings"], 1)
            item = result["first_payments"][0]
            self.assertTrue(item["rounding"])
            self.assertEqual(item["issues"], [])
            self.assertEqual(item["paid_shannons"], 200*CKB)
            self.assertEqual(item["difference_shannons"], difference)
            self.assertEqual(item["fee_shannons"], 3500)
            self.assertEqual(item["recipient"], USER)

    def test_rounding_cannot_hide_excess_or_a_whole_unit_difference(self):
        claim = self.sample["claims"][0]
        claim["expected_shannons"] = 199*CKB
        self.assertEqual(history.audit_capture(self.sample)["first_payment_discrepancies"], 1)
        claim["expected_shannons"] = claim["grant_shannons"] = 200*CKB-1
        result = history.audit_capture(self.sample)
        self.assertEqual(result["first_payment_roundings"], 0)
        self.assertIn("exceeds_grant", result["wallets"][A]["alerts"])
        self.assertEqual(result["first_payments"][0]["paid_shannons"], 200*CKB)
        self.assertFalse(result["posting_allowed"])

    def test_fractional_chain_value_does_not_round_to_disclosure(self):
        row = self.sample["transactions"][0]
        row["outputs"][0]["capacity"] += 1
        row["outputs"][1]["capacity"] -= 1
        self.sample["observations"][A]["capacity"] -= 1
        result = history.audit_capture(self.sample)
        self.assertEqual(result["first_payment_discrepancies"], 1)
        self.assertEqual(result["wallets"][A]["flows"]["payout_out"]["ckb"], "200.00000001")

    def test_reserve_and_return_are_not_disbursements_or_unpaid_budget(self):
        self.sample["claims"][0]["grant_shannons"] = 900*CKB
        refund = "0x" + "e"*64
        change = 800*CKB-3500
        self.sample["transactions"].append(dict(
            tx_hash=refund, network="ckb", block=16, fee_shannons=10000,
            inputs=[cell(A, change, 1, NEXT)], outputs=[cell(MAIN, change-10000)]))
        obs = self.sample["observations"]
        for addr in (MAIN, A):
            obs[addr]["hashes"].append(refund)
        obs[MAIN]["capacity"] += change-10000
        obs[A].update(capacity=0, live_cells=0)
        result = history.audit_capture(self.sample)
        payment = result["first_payments"][0]
        self.assertEqual(payment["grant_shannons"], 900*CKB)
        self.assertEqual(payment["reserve_shannons"], 100*CKB)
        project, treasury = result["wallets"][A], result["wallets"][MAIN]
        self.assertEqual(project["flows"]["funding_in"]["ckb"], "1000")
        self.assertEqual(project["flows"]["payout_out"]["ckb"], "200")
        self.assertEqual(project["flows"]["change"]["ckb"], "799.999965")
        self.assertEqual(project["flows"]["refund_out"], treasury["flows"]["refund_in"])
        self.assertEqual(treasury["flows"]["refund_in"]["ckb"], "799.999865")
        self.assertEqual(treasury["fees_ckb"], "0.000035")
        self.assertEqual(project["fees_ckb"], "0.000135")
        self.assertEqual(treasury["role"], "treasury")
        self.assertEqual(project["role"], "project")
        self.assertEqual(result["alerts"], [])

    def test_known_address_or_repeated_receipt_alone_cannot_assign_a_payout(self):
        self.sample["claims"] = []
        self.sample["references"] = [dict(id=k, network="ckb", kind="receipt", tx_hash=NEXT,
                                         index=0, block=15, asset="CKB", amount="200")
                                     for k in ("first", "second")]
        result = history.audit_capture(self.sample)
        project = result["wallets"][A]
        self.assertEqual(project["flows"]["payout_out"]["count"], 0)
        self.assertEqual(project["flows"]["external_out"]["count"], 1)
        self.assertEqual(project["flows"]["external_out"]["ckb"], "200")
        self.assertEqual(result["alerts"], [dict(code="unassigned_outflow", wallet=A,
                                                tx_hash=NEXT, index=0)])

    def test_fee_warning_is_once_per_sender_and_configurable(self):
        self.assertEqual(history.audit_capture(self.sample)["fee_warning_shannons"], CKB)
        self.sample["fee_warning_shannons"] = 3500
        result = history.audit_capture(self.sample)
        self.assertEqual(result["alerts"], [
            dict(code="high_fee", wallet=MAIN, tx_hash=TX, index=None),
            dict(code="high_fee", wallet=A, tx_hash=NEXT, index=None)])
        self.assertEqual(result["wallets"][MAIN]["flows"]["external_in"]["ckb"], "1800")
        for invalid in (0, False, 1.5, "10000", -1):
            with self.assertRaisesRegex(ValueError, "invalid_fee_warning"):
                history.audit_capture(dict(self.sample, fee_warning_shannons=invalid))

    def test_non_treasury_deposit_and_inter_project_transfer_have_separate_flows(self):
        deposit = self.sample["transactions"][2]
        deposit["outputs"][0]["capacity"] -= 100*CKB
        deposit["outputs"].append(cell(A, 100*CKB, 1))
        self.sample["transactions"][1]["inputs"][0]["capacity"] -= 100*CKB
        self.sample["transactions"][1]["outputs"][1]["capacity"] -= 100*CKB
        self.sample["observations"][MAIN]["capacity"] -= 100*CKB
        movement = "0x" + "e"*64
        self.sample["transactions"].append(dict(
            tx_hash=movement, network="ckb", block=16, fee_shannons=5000,
            inputs=[cell(A, 100*CKB, 1, PARENT)], outputs=[cell(B, 100*CKB-5000)]))
        self.sample["wallets"].append(B)
        self.sample["observations"][A]["hashes"].extend([PARENT, movement])
        self.sample["observations"][B] = dict(hashes=[movement], capacity=100*CKB-5000)
        result = history.audit_capture(self.sample)
        project = result["wallets"][A]["flows"]
        self.assertEqual(project["external_in"]["ckb"], "100")
        self.assertEqual(project["funding_in"]["ckb"], "1000")
        self.assertEqual(project["inter_project_out"]["ckb"], "99.99995")
        self.assertEqual(project["inter_project_out"],
                         result["wallets"][B]["flows"]["inter_project_in"])

    def test_reject_incomplete_or_changed_parents(self):
        for values in ([], [dict(self.sample["previous_outputs"][0], block=99)],
                       [dict(self.sample["previous_outputs"][0], address=USER)],
                       [dict(self.sample["previous_outputs"][0], capacity=10)],
                       [dict(self.sample["previous_outputs"][0], address=A)]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                history.audit_capture(dict(self.sample, previous_outputs=values))

    def test_wrong_index_balance_and_missing_history_fail(self):
        for field, val in (("capacity", 0), ("live_cells", 2), ("hashes", [TX]),
                           ("hashes", [TX, TX]), ("hashes", [TX, FINAL]), ("usdi", "1")):
            data = deepcopy(self.sample)
            data["observations"][A][field] = val
            with self.subTest(field=field), self.assertRaises(ValueError):
                history.audit_capture(data)

    def test_claim_binds_recipient_and_treasury_payment(self):
        for key, val in (("funding_tx", PARENT), ("recipient", OTHER), ("wallet", B),
                         ("tx_hash", PARENT), ("expected_shannons", 0.5)):
            data = deepcopy(self.sample)
            data["recipients"].append(OTHER)
            data["claims"][0][key] = val
            with self.subTest(field=key), self.assertRaises(ValueError):
                history.audit_capture(data)

    def test_duplicate_claims_and_extra_transactions_rejected(self):
        for key in ("claims", "transactions", "previous_outputs", "wallets"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                history.audit_capture(dict(self.sample, **{key: self.sample[key]*2}))

    def test_token_type_and_raw_amount_required_even_for_balanced_labels(self):
        data = "0x" + (40000000).to_bytes(16, "little").hex()
        parent = self.sample["previous_outputs"][0]
        prev = self.sample["transactions"][2]
        init = self.sample["transactions"][1]
        self.sample["observations"][MAIN]["usdi"] = "40"
        for cell_ in (parent, prev["inputs"][0], prev["outputs"][0],
                      init["inputs"][0], init["outputs"][1]):
            cell_.update(asset="USDI", amount="40")
        for cell_ in (parent, prev["outputs"][0], init["outputs"][1]):
            cell_.update(type=history._USDI_TYPE.copy(), data=data)
        treasury = history.audit_capture(self.sample)["wallets"][MAIN]
        self.assertEqual(treasury["usdi"], "40")
        self.assertEqual(treasury["flows"]["external_in"],
                         dict(count=1, ckb="0", token_capacity_ckb="1800", usdi="40"))
        self.assertEqual(treasury["flows"]["change"]["usdi"], "40")
        parent["data"] = "0x" + "00"*16
        with self.assertRaisesRegex(ValueError, "raw_token_amount"):
            history.audit_capture(self.sample)
        parent["data"] = data
        parent["type"]["args"] = TX
        with self.assertRaisesRegex(ValueError, "unexpected_token"):
            history.audit_capture(self.sample)

    def test_receipts_and_source_lines_are_compared_without_increasing_balances(self):
        before = history.audit_capture(self.sample)
        usage = dict(id="line1", network="ckb", kind="usage", amount="200.0", asset="CKB", tx_hash=NEXT)
        self.sample["references"] = [
            usage, dict(usage, id="line2", amount="200.01"),
            dict(usage, id="line3", kind="treasury", direction="deposit"),
            dict(usage, id="line4", kind="receipt", index=0, block=15),
            dict(usage, id="line5", kind="receipt", index=1, block=15),
            dict(usage, id="line6", kind="receipt", index=0, block=14),
            dict(usage, id="line7", tx_hash=FINAL),
            dict(usage, id="line8", amount=None),
            dict(usage, id="line9", asset="USDI")]
        result = history.audit_capture(self.sample)
        rows = result["references"]["rows"]
        self.assertEqual(rows[0]["references_for_transaction"], 4)
        self.assertEqual(result["wallets"], before["wallets"])
        self.assertEqual([v["comparison"] for v in rows], [
            "same_value", "amount_difference", "direction_difference", "same_value",
            "change_output", "block_difference", "missing_transaction",
            "missing_or_invalid_amount", "asset_difference"])
        self.assertEqual(result["reference_differences"], 7)
        with self.assertRaisesRegex(ValueError, "reference_id"):
            history.audit_capture(dict(self.sample, references=[usage, usage]))

    def test_ambiguous_usage_output_never_matches_by_amount(self):
        row = self.sample["transactions"][0]
        row["outputs"][1]["capacity"] -= 200*CKB
        row["outputs"].append(cell(OTHER, 200*CKB, 2))
        self.sample["observations"][A]["capacity"] -= 200*CKB
        self.sample["claims"] = []
        self.sample["references"] = [dict(id="line", network="ckb", kind="usage", amount="200",
                                         asset="CKB", tx_hash=NEXT)]
        result = history.audit_capture(self.sample)
        self.assertEqual(result["references"]["counts"]["usage"], {"ambiguous_output": 1})
