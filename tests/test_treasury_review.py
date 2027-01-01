"""Cross-check the independent treasury view with a small two-wallet history."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_source_chain as sample
from tools import source_chain, treasury_review as tr


def reference():
    return dict(schema="spark.treasury-reference.v1", source="original", network="ckb",
                treasury=sample.MAIN,
                wallets=[dict(wallet=a, name=n, source="registry", topic_id=str(i))
                         for i, (a, n) in enumerate([(sample.A, "Alpha"), (sample.B, "Beta")], 20001)],
                projects=[dict(wallet=sample.A, amount="500.000 CKB")],
                transactions=[dict(tx_hash=sample.DEPOSIT, day="2022-12-31", direction="in",
                                   amount="1,200 CKB")],
                annotations=[dict(tx_hash=sample.DEPOSIT, kind="exchange",
                                  purpose="兑换入账", source="委员确认")])


class TreasuryReview(unittest.TestCase):
    def setUp(self):
        self.fixture = sample.ChainSource()
        self.fixture.setUp()
        # 2022-12-31 16:00 UTC. Beijing has crossed into the following year.
        for row in self.fixture.rows.values():
            row["block_timestamp"] = "1672502400000"
        self.ref = reference()
        # These tests exercise accounting independently of attribution. Real
        # cross-source evidence and deliberate swaps have a separate replay.
        self.proofs = patch.object(tr.treasury_attribution, "verify", side_effect=lambda ledger, labels, fetch: {
            w: dict(status="已核实", reason="test evidence") for w in labels})
        self.proofs.start()
        self.addCleanup(self.proofs.stop)
        self.ledger = source_chain.collect(self.fixture.fetch)

    def result(self):
        return tr.review(self.ledger, self.ref, expected="original")

    def test_outputs_not_hashes_or_change(self):
        result = self.result()
        self.assertFalse(result["payment_authorized"] or result["posting_allowed"])
        summary = result["summary"]
        self.assertEqual(summary["funding"], {"ckb": "800", "usdi": "0"})
        self.assertEqual(summary["refund"]["ckb"], "199")
        self.assertEqual(summary["net"]["ckb"], "601")
        self.assertEqual(summary["balance_ckb"], "597")
        self.assertEqual(summary["fees_ckb"], "2")
        self.assertEqual(summary["high_fee_count"], 1)
        self.assertEqual(summary["annotated_exchange_ckb"], "1200")
        self.assertEqual(summary["projects"], {"新增": 1, "保留": 1})
        deposit, funding, refund = result["transactions"]
        self.assertEqual(deposit["action"], "改日期")
        self.assertEqual(deposit["day"], "2023-01-01")
        self.assertEqual(funding["action"], "待核")
        self.assertEqual([o["amount"] for o in funding["outputs"]], ["500", "300"])
        self.assertEqual(funding["delta_ckb"], "-802")
        self.assertEqual(refund["amount"], "199 CKB")
        self.assertEqual(refund["action"], "新增")

    def test_incomplete_registration_and_unknown_purposes(self):
        result = tr.review(self.ledger)
        self.assertEqual(result["summary"]["unmapped_wallets"], 2)
        self.assertIsNone(result["summary"]["net"])
        self.assertIsNone(result["summary"]["annotated_exchange_ckb"])
        self.assertTrue(result["transactions"][0]["purpose_pending"])
        self.ref["wallets"].pop()
        self.ref.pop("annotations")
        result = self.result()
        self.assertIsNone(result["summary"]["funding"])
        self.assertIn("用途待核", result["transactions"][0]["purpose"])

    def test_missing_talk_and_conflicting_mappings_block_adoption(self):
        self.proofs.stop()
        report = self.result()
        self.assertIsNone(report["summary"]["net"])
        self.assertTrue(all(p["action"] == "待核" and not p["approved"] for p in report["projects"]))
        with patch.object(tr.treasury_attribution, "verify",
                          return_value={a: dict(status="存在冲突", reason="wrong wallet")
                                        for a in (sample.A, sample.B)}):
            result = self.result()
        self.assertIsNone(result["summary"]["funding"])
        self.assertEqual(result["summary"]["attribution"], {"存在冲突": 2})
        self.assertNotIn("Alpha", str(result["transactions"]))

    def test_remarks_do_not_confirm_external_purpose(self):
        tx = self.result()["transactions"][0]
        self.assertEqual(tx["purpose_status"], "人工说明，未独立核实")
        self.ref["transactions"][0]["purpose"] = "funding"
        self.ref["annotations"] = []
        tx = self.result()["transactions"][0]
        self.assertEqual(tx["purpose_status"], "仅有原表备注")
        self.assertTrue(tx["purpose_pending"])
        self.assertIsNone(self.result()["summary"]["annotated_exchange_ckb"])

    def test_changed_approval_is_not_a_transfer_difference(self):
        from spark_web import storage
        post = dict(post_number=4, id=9, username="A", cooked="approved")
        ref = dict(floor=4, post_id="9", topic_id="42", digest=storage.checksum("approved"),
                   author_digest=storage.checksum("A"))
        entry = dict(kind="grant", refs=[ref], ckb="10", conflict=False)
        proof = dict(status="已核实", round_id="42")
        def verify():
            return tr.evidence.commitment(proof, object(), {"42": {4: post}})
        with patch.dict(tr.evidence.grant_history.GRANTS, {"42": entry}):
            self.assertEqual(verify()["amounts"], {"ckb": "10"})
            post["cooked"] = "corrected"
            self.assertIsNone(verify()["amounts"])
            self.assertEqual(verify()["status"], "存在冲突")

    def test_identity_conflicts(self):
        for field, bad in (("source", "other-page"), ("network", "testnet"),
                           ("treasury", sample.A), ("projects", {})):
            self.ref = dict(reference(), **{field: bad})
            with self.assertRaises(ValueError):
                self.result()
        self.ref = reference()
        self.ref["wallets"][0]["topic_id"] = "8775"
        self.ref["wallets"][1]["topic_id"] = "8873"
        with self.assertRaises(ValueError):
            self.result()
        self.ref = reference()
        self.ref["annotations"][0]["tx_hash"] = sample.ONE
        with self.assertRaises(ValueError):
            self.result()

    def test_unmatched_and_duplicate_rows_are_quarantined(self):
        self.ref["projects"].append(dict(wallet="bad", amount="800 CKB"))
        self.ref["transactions"] *= 2
        self.ref["transactions"].append(dict(tx_hash=sample.TWO))
        result = self.result()
        self.assertEqual(result["transactions"][0]["action"], "待核")
        self.assertTrue(any(sample.TWO in x for x in result["exceptions"]))
        self.assertTrue(any("完整标识" in x for x in result["exceptions"]))
        self.assertEqual(result["summary"]["funding"]["ckb"], "800")

    def test_invalid_timestamp_or_truncated_response(self):
        index = self.fixture.data[sample.listing(sample.MAIN)]["data"][0]["attributes"]
        for row, key, val in ((index, "block_timestamp", "1672502400001"),
                              (index, "display_outputs_count", 8),
                              (self.fixture.rows[sample.ONE], "display_inputs_count", "2"),
                              (self.fixture.rows[sample.ONE], "block_timestamp", "1672502400")):
            with self.subTest(key=key, value=val):
                before = deepcopy(row)
                row[key] = val
                self.ledger = source_chain.collect(self.fixture.fetch)
                self.assertTrue(self.ledger["issues"])
                with self.assertRaises(ValueError):
                    self.result()
                row.clear()
                row.update(before)

    def test_stop_on_missing_time_or_wallet_disagreement(self):
        for field, value in ((("transactions", sample.ONE, "beijing_date"), None),
                             (("wallets", sample.MAIN, "observed", "capacity"), 42),
                             (("wallets", sample.A, "flows", "funding_in", "ckb"), "501")):
            self.ledger = source_chain.collect(self.fixture.fetch)
            row = self.ledger
            for k in field[:-1]:
                row = row[k]
            row[field[-1]] = value
            with self.assertRaises(ValueError):
                self.result()

    def test_distinguish_semantic_and_format_changes(self):
        row = dict(amount="1,000.01 CKB + 300 USDI", day="2026-12-30", direction="out")
        other = dict(row, amount="300.00 USDI + 1000.010 CKB")
        self.assertEqual(tr.compare(row, [other], True)[0], "保留")
        other.update(amount="1,000 CKB + 300 USDI", direction="in")
        self.assertEqual(tr.compare(row, [other], True)[0], "多项差异")

    def test_markdown_identifier_topic_and_purpose(self):
        self.ref.pop("annotations")
        self.ref["transactions"][0].update(tx_hash=f"[凭证](https://example.org/{sample.DEPOSIT})",
                                            purpose="用途待核", day="2023-01-01")
        self.ref["projects"][0].update(topic_id="20002", wallet=f"[多签](https://example.org/{sample.A})")
        result = self.result()
        self.assertEqual(result["transactions"][0]["action"], "保留")
        self.assertTrue(result["transactions"][0]["purpose_pending"])
        self.assertTrue(any(sample.DEPOSIT in x for x in result["exceptions"]))
        project = next(p for p in result["projects"] if p["wallet"] == sample.A)
        self.assertEqual(project["action"], "待核")
        self.assertIn("主题", project["old"])
        self.ref["transactions"][0]["tx_hash"] += " " + sample.ONE
        self.assertTrue(all(t["action"] == "待核" for t in self.result()["transactions"]))

    def test_increment_uses_chain_instead_of_repeating_old_table_edits(self):
        # Earlier observation without the final payout from B.
        earlier = sample.ChainSource()
        earlier.setUp()
        for row in earlier.rows.values():
            row["block_timestamp"] = "1672502400000"
        earlier.rows[sample.FUNDING]["display_outputs"][1].pop("consumed_tx_hash")
        earlier.data[sample.listing(sample.B)]["data"].pop(0)
        earlier.data[sample.listing(sample.B)]["meta"]["total"] = 1
        account = earlier.data[source_chain.BASE + "addresses/" + sample.B]["data"][0]["attributes"]
        account.update(balance=str(300 * sample.CKB), transactions_count="1")
        earlier.data[source_chain.TIP]["data"][0]["attributes"]["number"] = "4"
        prior = source_chain.collect(earlier.fetch)
        before = deepcopy(self.ref)
        result = tr.compare_previous(self.ledger, prior, self.ref, expected="original")
        self.assertEqual(before, self.ref)
        self.assertEqual(result["summary"]["additional_indexed_transactions"], 1)
        self.assertEqual(result["summary"]["projects"], {"保留": 1, "改余额 CKB": 1})
        self.assertEqual(result["transactions"][0]["action"], "保留")
        self.assertEqual(result["summary"]["net"]["ckb"], "601")
        with self.assertRaises(ValueError):
            tr.compare_previous(prior, self.ledger)
        prior["transactions"][sample.DEPOSIT]["block"] += 1
        with self.assertRaises(ValueError):
            tr.compare_previous(self.ledger, prior)
