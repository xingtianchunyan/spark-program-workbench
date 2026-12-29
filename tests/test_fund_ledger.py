"""Synthetic funding cases. This suite never contacts an external service."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_ledger_proof as sample
from spark_web import backups, data_export, decision_store, forum_intake, fund_ledger as log
from spark_web import ledger_import, ledger_proof, legacy, server, storage

TOPIC = "900"
URL = "https://talk.nervos.org/t/900/1"
WALLET = sample.address(sample.PROJECT)
BENEFICIARY = sample.address(sample.APPLICANT)


def source():
    return dict(id="weekly", date="2026-12-23", resolutions=[
        dict(main_post_url=URL, decision="通过并结项", grant_ckb="400", grant_usd="100",
             paid_ckb="50", reserved_ckb="0", round="1", grant_source=URL,
             funding_action="all", payout_ckb="350", budget="")])


class RegisterFixture(unittest.TestCase):
    def meeting(self):
        return source()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "spark_task_data.json"
        self.enterContext(patch.object(storage, "DATA_PATH", self.path))
        self.enterContext(patch.multiple(legacy, DATA_PATH=self.path, DATA_DIR=self.root))
        self.store = storage.Store(self.root / "spark_workbench.db")
        self.enterContext(patch.object(server, "STORE", self.store))
        legacy._atomic_json(self.path, dict(meetings=[self.meeting()]))
        decision_store.initialize(self.store)
        post = dict(id=11, username="owner", post_number=1, raw=BENEFICIARY, created_at="2026-01-01T00:00:00Z")
        forum_intake.capture(self.store, {"id":900}, dict(id=900,post_stream={"posts":[post]}), "2026-01-01T01:00:00Z")
        with self.store.transaction() as conn:
            self.rows = list(ledger_import._decisions(conn))
            self.rows.extend(ledger_import._bindings([dict(topic_id=TOPIC, wallet=WALLET, reviewer="fixture",
                                                         source=URL, source_digest="a"*64)], {TOPIC:{}}, []))
            self.first = log.stage(conn,self.rows,"offline")
        self.claim = dict(network="mainnet", tx_hash=sample.TX, output_index=0, asset="CKB",
                          amount="200.00000001", kind="payout", sender=WALLET, recipient=BENEFICIARY)
        self.bundle = sample.evidence()

    def submit(self, **changes):
        values = dict(actor="recorder", revision=self.first, decision_ref="minutes/0/0", wallet_ref="wallet/900",
                      recipient_source=URL, applicant_original=BENEFICIARY, claim=self.claim, reason="offline reconciliation",
                      bundle=self.bundle, pinned_digest=ledger_proof.bundle_digest(self.bundle))
        return log.post(self.store, **dict(values, **changes))

    def replace_parent(self):
        new = "0x" + "6" * 64
        parent = self.bundle["parents"].pop(sample.PREV)
        parent["transaction"]["hash"] = new
        self.bundle["parents"][new] = parent
        for item in self.bundle["transaction"]["transaction"]["inputs"]:
            item["previous_output"]["tx_hash"] = new

    def state(self):
        with self.store.read_snapshot() as c:
            return log.snapshot(c, TOPIC)

    def amounts(self, first, second="100"):
        tx = self.bundle["transaction"]["transaction"]
        units = ledger_proof._units(first, 8)
        other = ledger_proof._units(second, 8)
        tx["outputs"][0]["capacity"] = hex(units)
        tx["outputs"][2]["capacity"] = hex(other)
        tx["outputs"][1]["capacity"] = hex(700*sample.CKB - units - other - 1000)
        self.claim["amount"] = first


class Register(RegisterFixture):
    def test_outputs_have_independent_keys_and_void_is_append_only(self):
        self.assertIsNone(self.state()["matched_payout"])
        one = self.submit()
        with self.assertRaises(log.LedgerError):
            self.submit()
        with self.assertRaisesRegex(log.LedgerError, "已登记"):
            self.submit(revision=one)
        two = self.submit(revision=one,claim=dict(self.claim,output_index=2,amount="100"))
        self.assertEqual(self.state()["matched_payout"],"300.00000001")
        log.void(self.store, revision=two, actor="recorder", target=one, reason="wrong project")
        self.assertEqual(self.state()["matched_payout"],"100")
        self.assertEqual(len(self.store.query("SELECT * FROM fund_events_v1")),4)
        self.assertEqual(len(self.store.audit_events()),4)

    def test_rollback_and_source_binding(self):
        for bad in (dict(pinned_digest="wrong"), dict(applicant_original=None), dict(applicant_original="changed"),dict(recipient_source=URL+"2"),
                    dict(decision_ref="page"),dict(wallet_ref="minutes/0/0")):
            with self.assertRaises(ValueError):
                self.submit(**bad)
        with self.store.transaction() as conn:
            conn.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON fund_events_v1
                            BEGIN SELECT RAISE(ABORT,'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.submit()
        self.assertEqual(len(self.store.audit_events()),1)
        self.assertIsNone(self.state()["matched_payout"])

    def test_no_overcommit_or_replacement_proof(self):
        old = self.submit()
        self.bundle["transaction"]["transaction"]["outputs"][2]["capacity"] = hex(180*sample.CKB)
        self.bundle["transaction"]["transaction"]["outputs"][1]["capacity"] = hex(319*sample.CKB)
        with self.assertRaises(log.LedgerError):
            self.submit(revision=old, claim=dict(self.claim,output_index=2,amount="180"))
        other = "0x"+"1"*64
        self.bundle["transaction"]["transaction"]["hash"] = other
        self.replace_parent()
        with self.assertRaisesRegex(log.LedgerError,"超出"):
            self.submit(revision=old, claim=dict(self.claim,tx_hash=other,output_index=2,amount="180"))

    def test_funding_and_refund_are_not_payouts(self):
        treasury = sample.address(sample.MAIN)
        self.bundle=sample.evidence(sample.MAIN,sample.PROJECT)
        self.claim.update(kind="funding",sender=treasury,recipient=WALLET)
        first=self.submit()
        self.assertIsNone(self.state()["matched_payout"])
        self.bundle=sample.evidence(sample.PROJECT,sample.MAIN)
        self.bundle["transaction"]["transaction"]["hash"] = "0x"+"2"*64
        self.replace_parent()
        self.claim.update(kind="refund",tx_hash="0x"+"2"*64,sender=WALLET,recipient=treasury,
                          output_index=2,amount="100")
        self.submit(revision=first)
        self.assertEqual(self.state()["matched_refund"],"100")
        self.assertEqual(self.state()["matched_funding"],"200.00000001")
        self.assertIsNone(self.state()["matched_payout"])

    def test_changed_decision_stops_new_receipts_and_suspends_projection(self):
        head = self.submit()
        with patch.object(server, "TEAM_MODE", False):
            server._write_meeting(dict(username="local",role="operator"),
                                  {"title":"edited","revision":storage.checksum(source())}, "weekly")
        self.assertIsNone(self.state()["matched_payout"])
        self.assertTrue(self.state()["proofs"][0]["stale"])
        with self.assertRaisesRegex(log.LedgerError, "决议过期"):
            self.submit(revision=head, claim=dict(self.claim,output_index=2,amount="100"))

    def test_restore_and_reject_tampering(self):
        self.submit()
        destination=self.root/"recovered"
        with backups.snapshot(self.store,self.root,self.root/"knowledge") as archive:
            backups.inspect_archive(archive,destination)
        with sqlite3.connect(destination/self.store.path.name) as conn:
            self.assertEqual(log.snapshot(conn,TOPIC), self.state())
        with self.store.transaction() as conn:
            conn.execute("UPDATE fund_sources_v1 SET body='{}'")
        with self.assertRaises(ValueError):
            data_export.check_state(self.root)

    def test_committee_only_get_no_wallet_leak(self):
        self.submit()
        h=object.__new__(server.Handler)
        h.json=Mock()
        h.path="/api/funds/ledger?topic_id=900"
        h._guest_session=lambda: None
        with patch.object(server,"TEAM_MODE",True):
            for role,member,status in [("viewer","hanssen",403),("operator","other",403),
                                       *[("operator",m,200) for m in legacy.COMMITTEE_MEMBERS]]:
                h._session=lambda:dict(role=role,forum_username=member)
                h.do_GET()
                self.assertEqual(h.json.call_args.args[0],status)
                self.assertNotIn(WALLET,json.dumps(h.json.call_args.args[1]))
                self.assertNotIn(BENEFICIARY,json.dumps(h.json.call_args.args[1]))
        self.assertEqual(len(self.store.audit_events()),2)

    def test_notional_page_alone_cannot_authorize_a_wallet(self):
        with patch.object(log, "facts", return_value=[self.rows[0],dict(self.rows[1],kind="project_page")]), \
                patch.object(log,"validate",return_value=[dict(id=self.first)]):
            with self.assertRaisesRegex(log.LedgerError, "钱包"):
                self.submit()

    def test_changed_forum_source_suspends_previously_matched_output(self):
        self.submit()
        topic = dict(id=900,post_stream=dict(posts=[dict(id=11, post_number=1,hidden=True)]))
        forum_intake.capture(self.store,{"id":900},topic,"2026-01-03T00:00:00Z")
        result = self.state()
        self.assertIn("recipient_changed",result["review"])
        self.assertIsNone(result["matched_payout"])

    def test_missing_ledger_tables_do_not_mask_audit_events(self):
        with self.store.transaction() as db:
            db.execute("DROP TABLE fund_sources_v1")
            db.execute("DROP TABLE fund_events_v1")
        with self.assertRaises(log.LedgerError):
            self.state()


    def test_different_transactions_must_not_reuse_an_input(self):
        head = self.submit()
        other = "0x" + "5" * 64
        self.bundle["transaction"]["transaction"]["hash"] = other
        with self.assertRaisesRegex(log.LedgerError, "同一前序输出"):
            self.submit(revision=head, claim=dict(self.claim, tx_hash=other, output_index=2, amount="100"))

    def test_one_transaction_summary_and_unmatched_evidence(self):
        self.assertEqual(self.state()["approvals"][0]["unmatched_ckb"], "350")
        first = self.submit()
        second = self.submit(revision=first,claim=dict(self.claim,output_index=2,amount="100"))
        result = self.state()
        self.assertEqual(result["approvals"][0]["unmatched_ckb"], "49.99999999")
        self.assertEqual(result["project_fees_ckb"], "0.99999999")
        self.assertIsNone(result["funding_above_grant_ckb"])
        self.assertEqual(result["transactions"], [dict(network="mainnet", tx_hash=sample.TX,
            change_ckb="399", fee_ckb="0.99999999", change_indices=[1], matched_indices=[0,2], output_count=4)])
        log.void(self.store, revision=second, actor="operator", target=second, reason="review")
        self.assertEqual(self.state()["transactions"][0]["matched_indices"], [0])
        self.assertEqual(self.state()["approvals"][0]["unmatched_ckb"], "149.99999999")

    def test_later_address_change_suspends_without_rewriting_earlier_payment(self):
        head = self.submit()
        later = sample.address(sample.OTHER)
        def update(raw):
            rows = [dict(id=11, post_number=1, username="owner", raw=BENEFICIARY,
                         created_at="2026-01-01T00:00:00Z"),
                    dict(id=12, post_number=2, username="owner", raw=raw, created_at="2026-01-02T00:00:00Z")]
            forum_intake.capture(self.store,{"id":900},dict(id=900,post_stream=dict(posts=rows)),
                                 "2026-01-03T00:00:00Z")
        update("Please use " + later)
        state = self.state()
        self.assertEqual(state["proofs"][0]["id"], head)
        self.assertIn("recipient_changed",state["review"])
        self.assertIsNone(state["matched_payout"])
        self.assertIsNone(state["approvals"][0]["unmatched_ckb"])
        with self.assertRaisesRegex(log.LedgerError,"生效楼层"):
            self.submit(revision=head,claim=dict(self.claim,output_index=2,amount="100"))
        with self.store.read_snapshot() as db:
            item = forum_intake.read(db, TOPIC)["posts"]["2"]
            self.assertTrue(item["address_mentioned"])
            self.assertNotIn(later, json.dumps(item))

    def test_previously_masked_address_captures_are_not_false_edits(self):
        with self.store.transaction() as db:
            stored = forum_intake.read(db, TOPIC)
            first = stored["posts"]["1"]
            del first["address_mentioned"]
            del first["revision"]
            first["revision"] = storage.checksum(first)
            db.execute("UPDATE meta SET value=? WHERE key='forum_intake:900'",(json.dumps(stored),))
        row = dict(id=11, username="owner", post_number=1, raw=BENEFICIARY, created_at="2026-01-01T00:00:00Z")
        result = forum_intake.capture(self.store, {"id":900}, dict(id=900,post_stream=dict(posts=[row])),
                                      "2026-01-01T02:00:00Z")
        self.assertFalse(result["edited"])
        self.submit()


class FundingBuffer(RegisterFixture):
    def meeting(self):
        doc = source()
        doc["resolutions"][0].update(decision="部分通过并结项", funding_action="approve",
                                     budget="87.5%", paid_ckb="0")
        return doc

    def transfer(self, parent, index, kind, target, amount):
        source_tx = parent["transaction"]
        cell = source_tx["outputs"][index]
        units = ledger_proof._units(amount, 8)
        change = int(cell["capacity"], 16) - units - 1000
        self.assertGreaterEqual(change, 0)
        outputs = [(target, units)] + ([(cell["lock"], change)] if change else [])
        height = int(parent["tx_status"]["block_number"], 16) + 1
        tx = "0x" + str(height) * 64
        detail = sample.rpc_result(tx, height, outputs)
        detail["tx_status"]["block_hash"] = "0x" + str(height + 3) * 64
        detail["transaction"]["inputs"] = [dict(previous_output=dict(tx_hash=source_tx["hash"],
                                                                     index=hex(index)))]
        self.bundle = dict(network="mainnet", transaction=detail, parents={source_tx["hash"]: parent})
        self.claim.update(kind=kind, tx_hash=tx, sender=sample.address(cell["lock"]),
                          recipient=sample.address(target), amount=amount)
        return detail

    def test_funding_buffer_and_fees_do_not_change_project_budget(self):
        # The treasury funds 400 + 100. Its fee does not consume project funds.
        treasury = sample.rpc_result(sample.PREV, 2, [(sample.MAIN, 1000 * sample.CKB)])
        funding = self.transfer(treasury, 0, "funding", sample.PROJECT, "500")
        first = self.submit()
        summary = self.state()
        self.assertEqual(summary["matched_funding"], "500")
        self.assertEqual(summary["funding_above_grant_ckb"], "100")
        self.assertIsNone(summary["project_fees_ckb"])
        self.assertIsNone(summary["matched_payout"])
        self.assertEqual(summary["approvals"][0]["grant"], "400")
        self.assertEqual(summary["approvals"][0]["amount"], "350")
        self.transfer(funding, 0, "payout", sample.APPLICANT, "351")
        with self.assertRaisesRegex(log.LedgerError, "超出"):
            self.submit(revision=first)
        payout = self.transfer(funding, 0, "payout", sample.APPLICANT, "350")
        second = self.submit(revision=first)
        # An independent, unregistered deposit cannot cover extra fees.
        other = sample.rpc_result(sample.TX, 4, [(sample.PROJECT, 300 * sample.CKB)])
        self.transfer(other, 0, "refund", sample.MAIN, "150")
        with self.assertRaisesRegex(log.LedgerError, "退款"):
            self.submit(revision=second)
        # The return spends precisely the payout's change less the return fee.
        self.transfer(payout, 1, "refund", sample.MAIN, "149.99998")
        self.submit(revision=second)
        summary = self.state()
        self.assertEqual(summary["matched_refund"], "149.99998")
        self.assertEqual(summary["matched_payout"], "350")
        self.assertEqual(summary["project_fees_ckb"], "0.00002")
        self.assertEqual(summary["funding_above_grant_ckb"], "100")
        self.assertEqual(summary["approvals"][0]["unmatched_ckb"], "0")


class FractionalInstalment(RegisterFixture):
    def meeting(self):
        doc = source()
        doc["resolutions"][0].update(decision="同意拨款", funding_action="approve", grant_ckb="1753",
                                     budget="20%", payout_ckb="350.6")
        return doc

    def test_adjacent_whole_ckb_only(self):
        unit = sample.CKB
        self.assertTrue(log.is_rounding(350*unit+1, 351*unit))
        self.assertTrue(log.is_rounding(351*unit-1, 350*unit))
        for expected, actual in [(350*unit, 351*unit), (350*unit, 350*unit), (350*unit+1, 350*unit+2),
                                 (350*unit+1, 352*unit), (350*unit+1, 349*unit), (1, 0), (-1, unit),
                                 (True, unit), (1, float(unit)), (None, unit)]:
            with self.subTest(expected=expected, actual=actual):
                self.assertFalse(log.is_rounding(expected, actual))

    def test_rounded_up_uses_chain_amount_and_preserves_approval(self):
        self.amounts("351")
        first = self.submit()
        result = self.state()
        self.assertEqual(result["matched_payout"], "351")
        approval = result["approvals"][0]
        self.assertEqual(approval["amount"], "350.6")
        self.assertEqual(approval["paid_ckb"], "351")
        self.assertEqual(approval["rounding_delta_ckb"], "0.4")
        self.assertEqual(approval["unmatched_ckb"], "0")
        with self.assertRaisesRegex(log.LedgerError, "超出"):
            self.submit(revision=first, claim=dict(self.claim, amount="100", output_index=2))
        log.void(self.store, revision=first, actor="recorder", target=first, reason="check")
        approval = self.state()["approvals"][0]
        self.assertIsNone(approval["paid_ckb"])
        self.assertIsNone(approval["rounding_delta_ckb"])
        self.assertEqual(approval["unmatched_ckb"], "350.6")

    def test_rounded_down_and_source_suspension(self):
        self.amounts("350")
        self.submit()
        approval = self.state()["approvals"][0]
        self.assertEqual(approval["paid_ckb"], "350")
        self.assertEqual(approval["rounding_delta_ckb"], "-0.6")
        self.assertEqual(approval["unmatched_ckb"], "0")
        post = dict(id=11, post_number=1, hidden=True)
        forum_intake.capture(self.store, {"id":900}, dict(id=900, post_stream=dict(posts=[post])),
                             "2026-01-03T00:00:00Z")
        approval = self.state()["approvals"][0]
        for key in ("paid_ckb", "rounding_delta_ckb", "unmatched_ckb"):
            self.assertIsNone(approval[key])

    def test_no_tolerance_for_fractional_overage_or_two_whole_units(self):
        for amount in ("350.60000001", "350.7", "351.00000001", "352"):
            self.amounts(amount)
            with self.subTest(amount=amount), self.assertRaisesRegex(log.LedgerError, "超出"):
                self.submit()
        self.assertIsNone(self.state()["matched_payout"])

    def test_multiple_outputs_share_one_rounding_decision(self):
        self.amounts("200", "151")
        first = self.submit()
        self.assertEqual(self.state()["approvals"][0]["unmatched_ckb"], "150.6")
        self.submit(revision=first, claim=dict(self.claim, output_index=2, amount="151"))
        result = self.state()
        self.assertEqual(result["matched_payout"], "351")
        self.assertEqual(result["project_fees_ckb"], "0.00001")
        self.assertEqual(result["approvals"][0]["rounding_delta_ckb"], "0.4")


class FinalInstalment(RegisterFixture):
    def meeting(self):
        doc = source()
        doc["resolutions"][0].update(paid_ckb="40", reserved_ckb="9.4", payout_ckb="350.6")
        return doc

    def test_rounding_cannot_spend_prior_commitments_even_without_posted_history(self):
        self.amounts("351")
        with self.assertRaisesRegex(log.LedgerError, "资助总额"):
            self.submit()
        self.amounts("350")
        self.submit()
        self.assertEqual(self.state()["approvals"][0]["rounding_delta_ckb"], "-0.6")
