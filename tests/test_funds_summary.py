"""Read the same public evidence through four independent committee logins."""
from copy import deepcopy
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_lifecycle_replay as replay
from spark_web import forum_intake, funds_summary, legacy, project_tracking, tracking_review
from spark_web.grant_history import GRANTS

PATH = "/api/project-tracking/preview"


def row(topic, state="Completion", **extra):
    return dict(topic_id=topic, current_status=state, stages=[], **extra)


def summary(*rows):
    view = tracking_review.preview(dict(projects=rows), include_funds=True)
    return [p["funds_summary"] for p in view["projects"]]


class Summary(unittest.TestCase):
    def test_four_members_evidence_and_no_grants_for_guests(self):
        env = replay.LifecycleReplay()
        self.addCleanup(env.doCleanups)
        env.setUp()
        tracking = dict(projects=[row("10644"), row("10562"), row("11453", "Pending"),
                                  row("11421", "In-Progress"), row("11041", "In-Progress"), row("10789", "Closure")])
        before = deepcopy(tracking)
        root = os.getenv("SPARK_PUBLIC_DIR")
        board = dict(board_whitelist={}, classified=dict(
            in_progress=[dict(id=11453, title="CKB Quantum Exposure Index", tags=["In-Progress"])]))
        if root:
            for topic in tracking["projects"]:
                t = topic["topic_id"]
                data = json.loads((Path(root) / (t + ".json")).read_text(encoding="utf-8"))
                forum_intake.capture(env.f.store, {"id": t}, data, "2026-12-29T15:30:00Z")
        with patch.object(project_tracking, "load", return_value=tracking), patch.object(legacy, "load_cache", return_value=board):
            def dump():
                with env.f.store.read_snapshot() as conn:
                    return list(conn.iterdump())
            database = dump()
            users = list(env.f.sessions)
            self.assertEqual(len(users), 4)
            first = None
            for name in users:
                data = env.f.call(name, PATH)
                result = [p["funds_summary"] for p in data["projects"]]
                self.assertEqual(result, first or result)
                first = result
                tranfr, sail, quantum, paymod, meter, closed = result
                for item, usd, fixed in ((tranfr, "700", "697,634"), (sail, "1000", "1,204,820"),
                                         (quantum, "400", "310,078"), (paymod, "500", "384,615")):
                    self.assertEqual(item["approved"]["value"], usd)
                    self.assertEqual(item["approved"]["extra"], fixed + " CKB")
                    self.assertTrue(item["references"])
                    self.assertFalse(item["approved_unpaid"]["display"])
                    self.assertEqual(item["ledger"], "not_imported")
                    self.assertFalse(item["deposit"]["display"])
                self.assertEqual(tranfr["unused"]["value"], "0")
                self.assertEqual(quantum["paid"]["value"], "62016")
                self.assertEqual(quantum["announced"]["value"], "62015.6")
                self.assertFalse(quantum["unused"]["value"])
                self.assertEqual(paymod["requested"]["value"], "800")
                self.assertEqual(meter["approved"]["value"], "680")
                self.assertEqual(meter["settlement"]["value"], "600")
                self.assertEqual(closed["state"], "not_applicable")
                self.assertFalse(closed["approved"]["display"])
                self.assertNotIn("funding", data["projects"][2])
            self.assertEqual(database, dump())
            self.assertEqual(env.f.app.call(PATH, authenticated=False)[0], 401)
        self.assertEqual(tracking, before)
        self.assertNotIn("funds_summary", tracking_review.preview(before)["projects"][0])

    def test_hidden_changed_and_replaced_grant_sources(self):
        ref = GRANTS["10644"]["refs"][0]
        for post in (None, dict(restricted=True), dict(post_id=0, restricted=False),
                     dict(post_id=int(ref["post_id"]), restricted=False, digest="edited")):
            index = funds_summary.Index(None, (), [])
            index.tables.add("meta")
            index.cache[ref["topic_id"]] = dict(posts={str(ref["floor"]): post})
            result = index.project(row("10644"), dict(effective="Completion", related=False, needs_review=False), None)
            self.assertEqual(result["state"], "conflict")
            self.assertFalse(result["approved"]["display"])
            self.assertFalse(result["paid"]["display"])
            self.assertFalse(result["unused"]["display"])

    def test_conflict_zero_duplicate_round_sender_only_and_missing(self):
        manual, one, two, mixed, unknown = summary(
            row("10644", funding_overrides={"approved":dict(value="0", unit="USD")}),
            row("8873"), row("8775"), row("9726"), row("999001"))
        self.assertTrue(manual["approved"]["manual"])
        self.assertEqual(manual["approved"]["display"], "0 USD")
        self.assertEqual(manual["state"], "conflict")
        self.assertFalse(manual["unused"]["display"])
        self.assertEqual(one["round_id"], two["round_id"])
        self.assertEqual(one["approved"], two["approved"])
        self.assertIn("USDI", mixed["approved"]["extra"])
        self.assertFalse(mixed["paid"]["display"])
        self.assertTrue(mixed["paid"]["conflict"])
        self.assertEqual(unknown["state"], "unknown")
        self.assertFalse(unknown["approved"]["display"])

    def test_no_joins_after_restart_or_independent_address_change(self):
        r = row("11453", "In-Progress", funding_notices={})
        self.assertFalse(summary(r)[0]["paid"]["display"])
        r["stages"] = [dict(post_number=k, status="In-Progress") for k in (4, 999)]
        item = summary(r)[0]
        self.assertEqual(item["state"], "conflict")
        self.assertFalse(item["approved"]["display"])


    def test_historical_progress_and_final_report_tags_are_not_restarts(self):
        sail = row("10562")
        sail["stages"] = [dict(post_number=k, status=s) for k, s in (
            (2, "In-Progress"), (24, "In-Progress"), (27, "Completion"),
            (34, "Pending"), (34, "Completion"))]
        self.assertEqual(summary(sail)[0]["approved"]["value"], "1000")
        sail["stages"].append(dict(post_number=999, status="Pending"))
        self.assertFalse(summary(sail)[0]["approved"]["value"])

    def test_stale_reservation_and_duplicate_receipt_cannot_inflate_totals(self):
        meter = summary(row("11041", "In-Progress"))[0]
        self.assertEqual(meter["paid"]["value"], "512382")
        old = dict(reserved_ckb="163962.35294117", paid_ckb="348420")
        records = {("2026-12-23", 1): dict(review_scene="final", funding_action="approve")}
        funds = funds_summary.execution_funds
        with patch.object(funds, "confirmed_records", return_value=records), patch.object(
                funds, "_ledger", return_value=(old, [])):
            self.assertFalse(funds_summary._unpaid(None, "11041", [], row("11041", "In-Progress"), meter))
            self.assertFalse(meter["approved_unpaid"]["display"])
            self.assertTrue(meter["review_payment"])
        claim = dict(tx_hash=funds_summary.RECEIPTS["11453"]["tx_hash"], status="未核验")
        raw = dict(receipts=[claim], paid=dict(manual=False))
        self.assertEqual(funds_summary._supplement("11453", {}, raw, {})["value"], "62016")
        claim["tx_hash"] = "0x" + "f" * 64
        self.assertIsNone(funds_summary._supplement("11453", {}, raw, {}))

    def test_conflicting_fixed_total_with_same_face_value(self):
        item = row("11421", "In-Progress", funding_notices={"3":dict(grant=["500", "384616"])})
        self.assertEqual(summary(item)[0]["state"], "conflict")
