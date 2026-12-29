"""Exact-output historical exceptions with no account or ledger mutation."""
from copy import deepcopy
import json
import unittest

from spark_web import fund_review, fund_ledger, history_reconciliation as history
import test_fund_registry as reg
import test_history_reconciliation as f
import test_fund_review as service


def data(*rows):
    return dict(schema="spark.fund-dispositions.v1", items=list(rows))


def record():
    return dict(reg.SOURCE, kind="chain_payout", topic_id="1", tx_hash=f.NEXT, index=0, block=15,
                asset="CKB", amount="200", recipient=f.SHORT)


def sample():
    obj = reg.FundRegistry()
    obj.setUp()
    obj.capture["references"] = [dict(id="proof", tx_hash=f.NEXT, network="ckb", kind="receipt",
                                      index=0, amount="200", asset="CKB", block=15)]
    obj.registry["recipients"] = [reg.recipient(15, 15)]
    return obj


class Dispositions(unittest.TestCase):
    def setUp(self):
        self.obj = sample()
        self.row = record()

    def check(self):
        return fund_review.prepare(self.obj.capture, self.obj.registry, dispositions=data(self.row))

    def token(self):
        # New token deposit to the project and its subsequent external transfer.
        obj = self.obj
        unit = dict(asset="USDI", amount="40", type=history._USDI_TYPE,
                    data="0x"+(40_000_000).to_bytes(16, "little").hex())
        parent = dict(f.cell(f.USER, 150*f.CKB, tx=reg.EXTRA), **unit)
        obj.capture["previous_outputs"].append(dict(parent, network="ckb", block=8))
        incoming = dict(f.cell(f.A, 150*f.CKB), **unit)
        send = "0x"+"1"*64
        obj.capture["transactions"].extend([
            dict(tx_hash=reg.LAST, network="ckb", fee_shannons=0, block=16, inputs=[parent], outputs=[incoming]),
            dict(tx_hash=send, network="ckb", fee_shannons=0, block=17, inputs=[dict(incoming,tx_hash=reg.LAST)],
                 outputs=[dict(f.cell(f.OTHER,150*f.CKB), **unit)])])
        obj.capture["observations"][f.A]["hashes"].extend([reg.LAST,send])
        self.row.update(kind="committee_handled", asset="USDI", amount="40",
                        tx_hash=send, block=17, recipient=f.OTHER, handler="member_2")

    def excess(self):
        self.obj.capture["claims"][0]["grant_shannons"] = 300*f.CKB
        self.obj.followup()
        self.obj.registry["recipients"] = [reg.recipient()]
        self.row.pop("recipient")
        self.row.update(kind="recorded_excess", tx_hash=reg.LAST, block=16,
                        grant_ckb="300", basis=[dict(tx_hash=h, index=0) for h in (f.NEXT,reg.LAST)])

    def test_chain_evidence_marks_once_and_hides_source(self):
        original = deepcopy(self.obj.capture)
        checked = self.check()
        project = checked["projects"]["1"]
        self.assertEqual(project["paid"]["count"],1)
        self.assertEqual(project["historical_facts"][0]["kind"],"chain_payout")
        self.assertEqual(checked["issues"],[])
        self.assertEqual(original,self.obj.capture)
        for sensitive in (f.USER, f.SHORT, *reg.SOURCE.values()):
            self.assertNotIn(sensitive,json.dumps(checked))

    def test_chain_requires_archive_and_active_address(self):
        self.obj.registry["recipients"] = []
        with self.assertRaises(ValueError):
            self.check()
        self.obj.registry["recipients"] = [reg.recipient()]
        self.obj.capture["references"][0]["amount"]="201"
        with self.assertRaises(ValueError):
            self.check()

    def test_pin_rejects_changed_roles_amount_identity_and_wildcards(self):
        for k,v in dict(topic_id="2",block=12,asset="USDI",amount="201",recipient=f.OTHER,tx_hash=f.TX,
                        index=False,kind="loss",source_digest="invalid",suppress_all=True).items():
            self.row = dict(record(),**{k:v})
            with self.subTest(k=k), self.assertRaises(ValueError):
                self.check()
        with self.assertRaises(ValueError):
            fund_review.prepare(self.obj.capture,self.obj.registry,dispositions=data(record(),record()))

    def test_committee_handled_preserves_paid_balance_and_original_flags(self):
        self.token()
        initial = fund_review.prepare(self.obj.capture,self.obj.registry)
        result = self.check()
        self.assertEqual(reg.codes(result),["external_deposit"])
        before,after = (r["projects"]["1"] for r in (initial,result))
        self.assertEqual(before["unassigned"]["usdi"],"40")
        self.assertEqual(after["unassigned"],dict(ckb="0",usdi="0",token_capacity_ckb="0",count=0))
        for field in ("balance_ckb","grant_ckb","paid","advances","refund","fees_ckb"):
            self.assertEqual(before[field],after[field])
        note = after["historical_facts"][0]
        self.assertEqual(note["attribution"],"committee_statement")
        self.assertFalse(note["conversion_verified"])
        self.assertEqual(result["batch"]["archived_alerts"],1)

    def test_cannot_mark_claimant_or_receipt_or_ckb_as_handled(self):
        self.row.update(kind="committee_handled",handler="handler")
        with self.assertRaises(ValueError):
            self.check()
        self.token()
        self.obj.registry["recipients"].append(reg.recipient(17,17,f.OTHER))
        with self.assertRaises(ValueError):
            self.check()
        self.obj.registry["recipients"].pop()
        self.obj.capture["references"].append(dict(self.obj.capture["references"][0],
                  id="further",tx_hash=self.row["tx_hash"],block=17,asset="USDI",amount="40"))
        with self.assertRaises(ValueError):
            self.check()

    def test_record_exposure_once_not_an_open_ended_override(self):
        self.excess()
        result = self.check()
        self.assertEqual(reg.codes(result),["missing_history_reference"])
        self.assertEqual(result["projects"]["1"]["historical_facts"][0]["excess_ckb"],"100")
        self.row["basis"].append(self.row["basis"][0])
        with self.assertRaises(ValueError):
            self.check()
        self.row["basis"] = self.row["basis"][:1]
        with self.assertRaises(ValueError):
            self.check()

    def test_additional_payment_reopens_risk(self):
        self.excess()
        self.obj.advance()
        # The followup and advance fixture reuse a tx hash; assign the advance its own ID.
        new_hash="0x"+"2"*64
        self.obj.capture["transactions"][-1]["tx_hash"]=new_hash
        self.obj.registry["advances"][0]["tx_hash"]=new_hash
        result=self.check()
        self.assertEqual(result["projects"]["1"]["advances"]["ckb"],"200")
        self.assertFalse(result["projects"]["1"]["historical_facts"][0]["current"])
        self.assertIn("exceeds_grant",reg.codes(result))

    def test_changed_registry_after_validation_is_rejected(self):
        preview = self.check()
        self.obj.registry["projects"][0]["reviewer"] = "switched"
        with self.assertRaises(fund_ledger.LedgerError):
            list(fund_review.sources(preview,self.obj.registry,dispositions=data(self.row)))

    def test_source_provenance_persisted_but_never_posted(self):
        base=service.Review()
        base.setUp()
        self.addCleanup(base.doCleanups)
        with self.assertRaises(ValueError):
            list(fund_review.sources(self.check(),self.obj.registry))
        rows=list(fund_review.sources(self.check(),self.obj.registry,dispositions=data(self.row)))
        with base.store.transaction() as conn:
            fund_ledger.stage(conn,rows,"test")
            self.assertIsNone(fund_ledger.snapshot(conn,"1")["matched_payout"])
        self.assertEqual(base.view()["projects"]["1"]["historical_facts"][0]["amount"],"200")
        self.assertNotIn(self.row["reviewer"],json.dumps(base.view()))
