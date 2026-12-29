"""Synthetic reviewer workflow, including concurrency, restart and rollback."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import test_history_reconciliation as fixture
from spark_web import decision_store, fund_ledger, fund_review, legacy, storage
from tools import reconcile_history


class Review(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = folder/"spark_workbench.db"
        task = folder/"spark_task_data.json"
        self.enterContext(patch.object(storage, "DATA_PATH", task))
        self.enterContext(patch.multiple(legacy, DATA_DIR=folder, DATA_PATH=task))
        legacy._atomic_json(task, dict(meetings=[]))
        self.store = storage.Store(self.db)
        decision_store.initialize(self.store)
        f = fixture.CaptureCheck()
        f.setUp()
        self.capture = f.sample
        self.capture["claims"][0]["expected_shannons"] -= 40000000
        self.capture["references"] = [
            dict(tx_hash=fixture.NEXT, id="use1", network="ckb", kind="usage", asset="CKB", amount="90")]
        self.registry = dict(projects=[dict(topic_id="1", wallet=fixture.A, reviewer="archive",
                                            source="receipt 1", source_digest="a"*64)])
        self.preview = fund_review.prepare(self.capture, self.registry, {"1": {"current_status":"Closure"}})
        self.rows = list(fund_review.sources(self.preview, self.registry))
        self.issue = self.preview["issues"][0]["issue_id"]

    def stage(self):
        with self.store.transaction() as db:
            return fund_ledger.stage(db, self.rows, "offline")

    def view(self, topic=""):
        with self.store.read_snapshot() as db:
            return fund_review.view(db, topic)

    def record(self, revision, action="confirm", **kw):
        values = dict(actor="fixture", revision=revision, issue_id=self.issue, action=action,
                      reason="reviewed transaction", evidence="fixture 123")
        return fund_review.record(self.store, **dict(values, **kw))

    def test_empty_and_scoped_views_no_raw_sources(self):
        self.assertEqual(self.view()["state"], "not_imported")
        self.stage()
        result = self.view("1")
        self.assertEqual({i["code"] for i in result["issues"]}, {"closed_with_balance","amount_difference","missing_history_reference"})
        self.assertEqual(result["projects"]["1"]["first_payment"]["difference_ckb"], "0.4")
        self.assertTrue(result["projects"]["1"]["first_payment"]["rounded"])
        self.assertEqual(result["policy"]["conversion_path"], ["USDI","USDT","CKB"])
        self.assertFalse(result["policy"]["derive_balance_from_conversion"])
        self.assertNotIn("source_digest", json.dumps(result))
        self.assertNotIn(fixture.USER, json.dumps(result))
        self.assertEqual(self.view("2")["issues"], [])
        self.assertEqual(self.view("2")["projects"], {})
        with self.assertRaises(fund_review.Invalid):
            self.view("0")

    def test_lifecycle_does_not_post_or_change_facts(self):
        initial = self.stage()
        rev = initial
        for action, status in (("dispute","disputed"), ("supplement","disputed"),
                               ("reopen","open"), ("confirm","confirmed")):
            result = self.record(rev, action)
            self.assertEqual(result["status"],status)
            self.assertFalse(result["posting_allowed"])
            rev = result["revision"]
        self.assertEqual(initial, self.stage())
        self.store = storage.Store(self.db)
        self.assertEqual(self.view()["revision"],rev)
        item = self.view()["issues"][0]
        self.assertEqual(len(item["history"]),4)
        self.assertEqual(item["status"], "confirmed")
        with self.store.read_snapshot() as db:
            self.assertEqual(fund_ledger._active(fund_ledger.validate(db)), {})
            self.assertIsNone(fund_ledger.snapshot(db,"1")["matched_payout"])
            self.assertEqual(fund_ledger.facts(db),sorted(self.rows,key=lambda r:r["ref"]))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM audit_events WHERE action='fund_ledger_review'").fetchone()[0],4)

    def test_reject_missing_evidence_unknown_target_and_silent_overwrite(self):
        first = self.stage()
        for args in (dict(evidence=""),dict(reason=" "),dict(issue_id="f"*64),dict(action="pay"),
                     dict(evidence="x"*501),dict(action="supplement",evidence="")):
            with self.subTest(args=args), self.assertRaises(fund_review.Invalid):
                self.record(first,**args)
        rev = self.record(first)["revision"]
        with self.assertRaises(fund_review.Conflict):
            self.record(rev,"dispute")
        with self.assertRaises(fund_review.Conflict):
            self.record(first,"reopen")
        self.assertEqual(self.view()["revision"], rev)

    def test_parallel_review_same_version_only_one_wins(self):
        rev=self.stage()
        def worker(member):
            try:
                return self.record(rev,actor=str(member))["status"]
            except fund_review.Conflict:
                return "stale"
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(worker,range(4)))
        self.assertCountEqual(results,["confirmed","stale","stale","stale"])

    def test_rollback_on_event_failure_then_detect_tamper(self):
        first=self.stage()
        with self.store.transaction() as db:
            db.execute("""CREATE TRIGGER stop_review BEFORE INSERT ON fund_events_v1
                       WHEN NEW.action='review' BEGIN SELECT RAISE(ABORT,'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.record(first)
        self.assertEqual(self.view()["revision"],first)
        with self.store.transaction() as db:
            db.execute("DROP TRIGGER stop_review")
        self.record(first)
        with self.store.transaction() as db:
            db.execute("DELETE FROM fund_events_v1 WHERE action='review'")
        with self.assertRaises(fund_ledger.LedgerError):
            fund_ledger.validate_file(self.db)

    def test_single_source_set_and_incomplete_capture(self):
        self.stage()
        changed=deepcopy(self.rows)
        changed[0]["body"]["transactions"]+=1
        with self.assertRaises(ValueError),self.store.transaction() as db:
            fund_ledger.stage(db,changed,"another")
        with self.assertRaises(ValueError):
            fund_review.prepare(self.capture,self.registry,{})
        with self.assertRaises(ValueError):
            fund_review.prepare(dict(self.capture,previous_outputs=[]),self.registry)

    def test_invalid_inputs_are_rejected(self):
        file=self.db.with_suffix(".json")
        for val in ('{"a":1,"a":2}', '{"a":NaN}', '[]'):
            file.write_text(val)
            with self.assertRaises(ValueError):
                reconcile_history.load_object(file)

    def test_duplicate_approvals_use_round_and_week_not_amount(self):
        decision = dict(kind="decision", topic="1", ref="d1", body=dict(
            eligible=True, week="2026-12-02", round="1", payout_units=150, settlement_tx=""))
        other = dict(decision, ref="d2")
        earlier = dict(decision, ref="d3", body=dict(decision["body"],week="2026-11-25"))
        unrelated = dict(decision, ref="d4", topic="4")
        not_final = dict(decision, ref="d5", body=dict(decision["body"],eligible=False))
        fund_review.add_decision_checks(self.preview, [decision,other,earlier,unrelated,not_final])
        issues=[r for r in self.preview["issues"] if r["code"]=="same_request"]
        self.assertEqual({r["detail"]["decision_ref"] for r in issues}, {"d1","d2"})

    def test_same_transaction_in_two_projects_may_be_a_batch(self):
        rows=[dict(kind="decision",topic=t,ref="d"+t,body=dict(
            eligible=True,week="2026-12-02",round="1",settlement_tx=fixture.NEXT)) for t in ("1","2")]
        fund_review.add_decision_checks(self.preview, rows)
        issues=[r for r in self.preview["issues"] if r["code"]=="shared_transaction"]
        self.assertEqual({r["topic_id"] for r in issues}, {"1","2"})
        self.assertTrue(all(r["index"] is None for r in issues))
