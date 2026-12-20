"""Reconcile the nine active grants from offline evidence without editing old drafts."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from spark_web import (agenda_rounds, chain, execution_funds as funds, first_payment, legacy, mcp_tools,
                       mcp_weekly, project_tracking, storage, tracking_funding)
from spark_web.timeline_funding_history import HISTORY


# USD grant, fixed CKB total, actual CKB received, number of distinct transfers.
EXPECTED = {
    "11446": ("400", "307692", "61538.4", 1),
    "11421": ("500", "384615", "76923", 1),
    "11396": ("400", "307692", "61538.4", 1),
    "11308": ("580", "645160", "129032", 1),
    "11218": ("500", "384615", "76923", 1),
    "11041": ("680", "580700", "348420", 2),
    "10997": ("1000", "679348", "169838", 2),
    "10807": ("520", "445205", "170377", 3),
    "10653": ("1280", "1264822.13", "252965", 1),
}
FIBER, SHARECUT = "11396", "11218"
WEEK = "2026-12-16"


def first_receipt(topic, floor, amount):
    return dict(first=True, currency="CKB", amount=amount, percent="20",
                tx_hash=HISTORY[topic][floor]["payment"]["tx_hash"],
                wallet=chain.encode_address(chain.SHORT_CODE_HASHES[1][0], "type", "0x" + topic.zfill(40)))


def settlement(topic, paid):
    usd, ckb, _, _ = EXPECTED[topic]
    return dict(review_scene="final", decision="通过并结项", funding_action="all", round="5",
                grant_usd=usd, grant_ckb=ckb, grant_source="委员会立项通知", paid_ckb=paid,
                reserved_ckb="0", budget="", settlement_status="approved")


class ExecutionReconciliation(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(storage, "DATA_PATH", root / "data.json"))
        self.enterContext(patch.object(legacy, "DATA_PATH", root / "data.json"))
        self.enterContext(patch.object(legacy, "CACHE_PATH", root / "cache.json"))
        self.enterContext(patch.object(project_tracking, "PROJECT_TRACKING_PATH", root / "tracking.json"))
        self.enterContext(patch.object(mcp_tools, "current", return_value=WEEK))
        self.enterContext(patch.object(chain.ChainRPC, "rpc", side_effect=AssertionError("unexpected RPC")))
        self.rows = {t: dict(topic_id=t, current_status="In-Progress") for t in EXPECTED}
        project_tracking.save(dict(projects=list(self.rows.values())))
        self.db = self.enterContext(storage.Store(root / "local.db").transaction())

    def timeline(self, topic):
        return tracking_funding.presentation(self.rows[topic], "In-Progress", conn=self.db, meetings=[])

    def validate(self, topic, row):
        funds.validate_snapshot(self.db, topic, row, week=WEEK, meetings=[])

    def test_execution_matches_all_nine_grants_and_thirteen_receipts(self):
        self.db.execute("PRAGMA query_only=ON")
        for topic, (usd, ckb, paid, count) in EXPECTED.items():
            with self.subTest(topic=topic):
                view = funds.snapshot(self.db, topic, meetings=[])
                self.assertEqual((view["grant_usd"], view["grant_ckb"], view["paid_ckb"]), (usd, ckb, paid))
                timeline = self.timeline(topic)
                self.assertEqual((timeline["paid"]["value"], timeline["verified_count"]), (paid, count))
                self.assertEqual(timeline["approved"]["value"], usd)
                self.validate(topic, settlement(topic, paid))

    def test_partial_legacy_observation_does_not_double_count_or_drop_meter_net_second_payment(self):
        topic = "11041"
        notices = HISTORY[topic]
        self.db.execute("INSERT INTO meta(key,value) VALUES (?,?)", ("execution_history:" + topic,
                        json.dumps(dict(events=[
                            dict(floor=6, funding_notice=dict(payment=notices["6"]["payment"])),
                            dict(floor=16, funding_notice=dict(warning="付款通知缺少唯一明确的本期实付 CKB 数量")),
                        ]))))
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(funds.snapshot(self.db, topic, meetings=[])["paid_ckb"], "348420")
        self.validate(topic, settlement(topic, "348420"))
        with self.assertRaises(ValueError):
            self.validate(topic, settlement(topic, "116140"))

    def test_repeated_first_payment_in_a_legacy_post_blocks_settlement(self):
        self.assert_conflicting_first_payment(structured=False)

    def test_repeated_first_payment_in_a_linked_draft_blocks_settlement(self):
        self.assert_conflicting_first_payment(structured=True)

    def assert_conflicting_first_payment(self, *, structured):
        topic = "11308"
        # The archived CellCat first payment is on #16. A second "first" with
        # a different hash on #17 cannot silently double the verified amount.
        receipt = first_receipt(topic, "16", "129,032")
        receipt["tx_hash"] = "0x" + "a" * 64
        basis = dict(draft_context=dict(materials=dict(payment=receipt))) if structured else {}
        self.db.execute("""INSERT INTO review_drafts
            (topic_id,reply_week,reply_number,created_at,draft_content,published_floor,basis_json)
            VALUES(?,?,?,?,?,?,?)""", (
            topic, WEEK, 1, WEEK, first_payment.BODY.format(**receipt), 17, json.dumps(basis)))
        self.db.execute("PRAGMA query_only=ON")
        view = funds.snapshot(self.db, topic, meetings=[])
        self.assertEqual(view["paid_ckb"], "129032")
        self.assertTrue(view["warning"])
        for paid in ("129032", "258064"):
            with self.subTest(paid=paid), self.assertRaises(ValueError):
                self.validate(topic, settlement(topic, paid))

    def old_draft(self):
        # The old editor replaced the body only. Keep the prior evidence intact.
        original = first_receipt(SHARECUT, "13", "76,923")
        corrected = first_receipt(FIBER, "9", "61,538.4")
        basis = dict(draft_context=dict(materials=dict(payment=original)))
        self.db.execute("""INSERT INTO review_drafts
            (topic_id,reply_week,reply_number,created_at,draft_content,round_base,published_floor,
             published_post_id,basis_json) VALUES(?,?,?,?,?,?,?,?,?)""", (
            FIBER, WEEK, 2, WEEK, first_payment.BODY.format(**corrected), first_payment.BODY.format(**original),
            9, 9001, json.dumps(basis)))
        self.db.execute("PRAGMA query_only=ON")
        return original, corrected

    def test_old_cross_project_receipt_corrects_the_balance_without_rewriting_the_draft(self):
        self.old_draft()
        path = project_tracking.PROJECT_TRACKING_PATH
        before = path.read_bytes()
        for _ in range(2):
            view = funds.snapshot(self.db, FIBER, meetings=[])
            self.assertEqual(view["paid_ckb"], "61538.4")
            timeline = self.timeline(FIBER)
            self.assertEqual([r["tx_hash"] for r in timeline["receipts"]],
                             [HISTORY[FIBER]["9"]["payment"]["tx_hash"]])
            self.assertEqual(timeline["paid"]["value"], view["paid_ckb"])
            self.assertEqual(funds.snapshot(self.db, SHARECUT, meetings=[])["paid_ckb"], "76923")
        self.assertEqual(path.read_bytes(), before)
        row = settlement(FIBER, view["paid_ckb"])
        self.assertEqual(funds.calculate(row), "246153.6")
        self.validate(FIBER, dict(row, payout_ckb="246153.6"))
        with self.assertRaises(ValueError):
            self.validate(FIBER, settlement(FIBER, "76923"))

    def test_old_preapproval_cannot_be_converted_to_a_stale_final_payment(self):
        topic = "11041"
        old = dict(settlement(topic, "116140"), main_post_url=topic)
        meetings = [dict(date=WEEK, resolutions=[old])]
        new = dict(old, settlement_status="paid", settlement_tx="0x" + "f1" * 32, settlement_ckb="464560")
        with self.assertRaisesRegex(ValueError, "实付"):
            funds.validate_snapshot(self.db, topic, new, week=WEEK, meetings=meetings)
        corrected = dict(new, paid_ckb="348420", settlement_ckb="232280")
        funds.validate_snapshot(self.db, topic, corrected, week=WEEK, meetings=meetings)

    def test_old_balance_never_inflates_verified_receipts_or_overwrites_manual_display(self):
        self.rows[FIBER]["funding_overrides"] = {"paid": dict(value="0", unit="CKB")}
        project_tracking.save(dict(projects=list(self.rows.values())))
        old = dict(settlement(FIBER, "76923"), main_post_url=FIBER)
        meetings = [dict(date=WEEK, resolutions=[old])]
        view = funds.snapshot(self.db, FIBER, meetings=meetings)
        self.assertEqual(view["paid_ckb"], "61538.4")
        self.assertIn("旧纪要", view["warning"])
        self.assertIn("手填", view["warning"])
        displayed = self.timeline(FIBER)["paid"]
        self.assertEqual(displayed["value"], "0")
        self.assertTrue(displayed["manual"] and displayed["conflict"])
        with self.assertRaisesRegex(ValueError, "旧纪要"):
            funds.validate_snapshot(self.db, FIBER, settlement(FIBER, "61538.4"),
                                    week="2026-12-23", meetings=meetings)

    def test_read_only_weekly_details_show_reconciled_amounts_and_keep_the_review_open(self):
        cards = {t: dict(title="Project " + t, bucket="in_progress", latest_op_floor=2) for t in EXPECTED}
        agenda_rounds.sync(self.db, WEEK, cards, [], WEEK + "T12:00:00Z")
        receipts = self.old_draft()
        items = mcp_weekly.rows(self.db, WEEK)["items"]
        self.assertCountEqual([item["topic_id"] for item in items], EXPECTED.keys())
        for item in items:
            topic = item["topic_id"]
            with self.subTest(topic=topic):
                detail = mcp_weekly.detail(self.db, item["row_id"], WEEK)
                view = detail["execution"]
                self.assertEqual((view["grant_usd"], view["grant_ckb"], view["paid_ckb"]), EXPECTED[topic][:3])
                self.assertEqual(view["reserved_ckb"], "0")
                if topic == FIBER:
                    self.assertFalse(detail["decision"] or detail.get("published_floors"))
                    self.assertNotEqual(detail["status"], "已发布")
                    notice, = detail["first_notices"]
                    self.assertEqual(notice["floor"], 9)
                    for public in (notice, detail["drafts"][0]["first_notice"]):
                        self.assertEqual(public["amount"], "61538.4")
                        self.assertFalse(public.get("conflict"))
                    self.assertIn("61538.4", view["evidence"])
                    for receipt in receipts:
                        self.assertNotIn(receipt["wallet"], str(detail))
                        self.assertNotIn(receipt["tx_hash"], str(detail))

    def test_lost_proof_does_not_restore_the_wrong_payment_or_authorize_a_balance(self):
        self.old_draft()
        self.assertEqual(funds.snapshot(self.db, FIBER, meetings=[])["paid_ckb"], "61538.4")
        notices = deepcopy(HISTORY[FIBER])
        notices["9"].pop("chain")
        notices["9"]["recheck"] = True
        self.rows[FIBER]["funding_notices"] = notices
        project_tracking.save(dict(projects=list(self.rows.values())))
        view = funds.snapshot(self.db, FIBER, meetings=[])
        self.assertEqual(view["paid_ckb"], "")
        self.assertTrue(view["warning"])
        self.assertEqual(self.timeline(FIBER)["verified_count"], 0)
        item, = mcp_weekly.decisions(self.db, FIBER, WEEK)
        notice, = item["first_notices"]
        self.assertTrue(notice["conflict"])
        self.assertNotIn("amount", notice)
        with self.assertRaises(ValueError):
            self.validate(FIBER, settlement(FIBER, "61538.4"))

    def test_empty_refresh_or_malformed_output_never_revives_an_archived_receipt(self):
        from spark_web import notice_scope
        current = first_receipt(FIBER, "9", "61,538.4")
        basis = dict(draft_context=dict(materials=dict(payment=current)))
        body = first_payment.BODY.format(**current)
        for change in (None, dict(amount="NaN"), dict(outputs=[1, 1]), dict(block=0)):
            with self.subTest(change=change):
                notices = deepcopy(HISTORY[FIBER]) if change else {}
                if change:
                    notices["9"]["chain"].update(change)
                self.rows[FIBER]["funding_notices"] = notices
                project_tracking.save(dict(projects=list(self.rows.values())))
                view = funds.snapshot(self.db, FIBER, meetings=[])
                self.assertEqual(view["paid_ckb"], "")
                self.assertTrue(view["warning"])
                self.assertEqual(self.timeline(FIBER)["verified_count"], 0)
                self.assertEqual(notice_scope.first_notice(basis, body, topic=FIBER, floor=9), {"conflict": True})
                with self.assertRaises(ValueError):
                    self.validate(FIBER, settlement(FIBER, "61538.4"))
