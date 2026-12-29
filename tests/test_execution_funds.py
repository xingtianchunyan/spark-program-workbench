"""Fixed grant totals, posted evidence and cross-week reservations."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import execution_funds as funds
from spark_web.storage import Store

WEEK = "2026-12-09"
NEXT = "2026-12-16"
TOPIC = "9989"


def record(**choices):
    data = dict(review_scene="milestone", decision="通过评审", funding_action="approve",
                grant_usd="1000", grant_ckb="200000", paid_ckb="40000", reserved_ckb="0",
                milestone_id="M2", budget="40%", round="2", request_floor="7",
                main_post_url=TOPIC, grant_source="立项通知第 3 楼")
    data.update(choices)
    return data


class FixedGrantTests(unittest.TestCase):
    def test_only_the_two_original_totals_are_used(self):
        with patch("spark_web.grant_quote.fetch_quote", side_effect=AssertionError):
            for budget in ("40%", "40.00％", "400", "400 USD", "USD 400", "$400.0"):
                with self.subTest(budget=budget):
                    self.assertEqual(funds.calculate(record(
                        budget=budget, reserved_ckb="15000", payout_ckb="1")), "80000")
            self.assertEqual(funds.calculate(record(grant_ckb="306753", budget="20%")), "61350.6")
            self.assertEqual(funds.calculate(record(grant_ckb="123456.00000001", paid_ckb="0",
                                                    budget="10%")), "12345.6")
            self.assertEqual(funds.calculate(record(grant_ckb="1", paid_ckb="0", grant_usd="3",
                                                    budget="1 USD")), "0.33333333")
            self.assertEqual(funds.calculate(record(grant_ckb="1", paid_ckb="0.66666666", grant_usd="3",
                                                    funding_action="all", budget="")), "0.33333334")

    def test_final_uses_unapproved_balance_and_handles_already_paid(self):
        row = record(review_scene="final", decision="通过并结项", funding_action="all", budget="",
                     paid_ckb="120000", reserved_ckb="20000")
        self.assertEqual(funds.calculate(row), "60000")
        self.assertEqual(funds.calculate(dict(row, paid_ckb="180000")), "0")
        self.assertEqual(funds.calculate(record(funding_action="none")), "")
        for decision in ("部分通过并结项", "关停并部分拨款"):
            with self.assertRaises(ValueError):
                funds.calculate(dict(row, decision=decision))
            with self.assertRaises(ValueError):
                funds.calculate(dict(row, decision=decision, funding_action="approve", budget="30%"))
            self.assertEqual(funds.calculate(dict(row, decision=decision, funding_action="approve",
                                                  budget="29.99%")), "59980")

    def test_malformed_overbooked_and_unsupported_bases_are_rejected(self):
        for changes in [dict(budget=value) for value in (
                "80.01%", "剩余40%", "本期40%", "400 CKB", "0%", "0.005%", "$40%", True, 1.2, "-4",
                "NaN", "1e1", "1,00 USD", "", "４０%")] + [
                    dict(grant_usd="0"), dict(grant_ckb="0"), dict(grant_source=""),
                    dict(paid_ckb=""), dict(reserved_ckb=""), dict(paid_ckb="0.000000001"),
                    dict(grant_usd="1000.005"), dict(reserved_ckb="-20"),
                    dict(paid_ckb="130000", reserved_ckb="90000"), dict(funding_action="all")]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                funds.calculate(record(**changes))


class FundingLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / "test.db")
        self.conn = self.enterContext(store.transaction())

    def draft(self, floor, body="published", **basis):
        count = self.conn.execute("SELECT COUNT(*) FROM review_drafts").fetchone()[0]
        self.conn.execute("""INSERT INTO review_drafts
            (topic_id,reply_week,reply_number,created_at,draft_content,published_floor,basis_json)
            VALUES(?,?,?,?,?,?,?)""", (TOPIC, WEEK, count + 1, WEEK, body, floor, json.dumps(basis)))

    def grant(self, floor=3, amount="1000"):
        self.draft(floor, draft_context=dict(approval=dict(
            confirmed=True, amount=amount, ckb_total="200000", rate="0.123")))

    def payment(self, floor=5, amount="40,000", hash_digit="a"):
        self.draft(floor, draft_context=dict(materials=dict(payment=dict(
            amount=amount, currency="CKB", tx_hash="0x" + hash_digit * 64))))

    def host(self, row, week=WEEK):
        self.conn.execute("""INSERT INTO async_minutes
            (topic_id,week,title,at,fingerprint,outcome,summary,opinions) VALUES (?,?,?,?,?,?,?,?)""",
            (TOPIC, week, "Demo", week, "fingerprint", row["decision"], "",
             json.dumps(dict(resolution=row, confirmed_by="host"))))

    def view(self, **options):
        return funds.snapshot(self.conn, TOPIC, **dict({"meetings": []}, **options))

    def validate(self, row, week=NEXT, meetings=()):
        funds.validate_snapshot(self.conn, TOPIC, row, week=week, meetings=meetings)

    def test_publications_only_and_total_pinning(self):
        self.grant(None, "900")
        self.payment(None)
        self.assertFalse(self.view()["grant_usd"])
        self.assertEqual(self.view()["paid_ckb"], "")
        self.grant()
        self.assertEqual(self.view()["reserved_ckb"], "")
        self.assertIn("无则填 0", self.view()["warning"])
        with self.assertRaises(ValueError):
            self.validate(dict(record(), **self.view()))
        self.validate(record(paid_ckb="0", reserved_ckb="0"))
        self.payment()
        self.payment(6)
        view = self.view()
        self.assertEqual((view["grant_usd"], view["grant_ckb"], view["paid_ckb"]), ("1000", "200000", "40000"))
        self.assertTrue(view["grant_source"].endswith("/9989/3"))
        self.validate(record())
        for changes in (dict(grant_usd="900"), dict(grant_ckb="220000"), dict(paid_ckb="0"),
                        dict(payout_ckb="0.00001")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.validate(record(**changes))
        self.grant(8, "1100")
        self.assertIn("不一致", self.view()["warning"])
        with self.assertRaises(ValueError):
            self.validate(record())

    def test_revisions_reserve_once_and_reconcile_paid_transaction(self):
        self.grant()
        self.payment()
        self.host(record(budget="10%"))
        self.host(record())
        self.draft(9, resolution=record(payout_ckb="80000"))
        self.draft(10, resolution=record(payout_ckb="80000", notice_format="report"))
        self.assertEqual(self.view()["reserved_ckb"], "80000")
        self.assertEqual(self.view(week=WEEK, round_number="R2")["reserved_ckb"], "0")
        self.validate(record(payout_ckb="80000"), week=WEEK)
        with self.assertRaises(ValueError):
            self.validate(record(budget="20%", payout_ckb="40000"), week=WEEK)
        next_row = record(round="3", request_floor="12", milestone_id="M3", budget="20%")
        with self.assertRaises(ValueError):
            self.validate(next_row)
        with self.assertRaises(ValueError):
            self.validate(dict(next_row, paid_ckb="120000"))
        self.validate(dict(next_row, reserved_ckb="80000"))
        self.payment(11, "80,000", "b")
        self.assertEqual(self.view()["paid_ckb"], "120000")
        self.assertEqual(self.view()["reserved_ckb"], "0")
        self.validate(dict(next_row, paid_ckb="120000"))

    def test_reject_same_request_or_milestone_and_deduplicate_manual_override(self):
        self.host(record())
        self.validate(record(budget="10%"), week=WEEK)
        manual = [dict(date=WEEK, resolutions=[record(budget="20%")])]
        self.assertEqual(self.view(meetings=manual)["reserved_ckb"], "40000")
        self.assertEqual(self.view(meetings=manual)["paid_ckb"], "40000")
        for changes in (dict(request_floor="20"), dict(milestone_id="M3")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "重复"):
                self.validate(record(round="3", reserved_ckb="40000", **changes), meetings=manual)
        with self.assertRaisesRegex(ValueError, "立项通知"):
            self.validate(record(grant_ckb="300000"), week=WEEK)

    def test_conflicting_receipts_and_terminal_decisions_block_new_funding(self):
        self.host(record(decision="关停且不再拨款", funding_action="stop", budget=""))
        with self.assertRaisesRegex(ValueError, "关停"):
            self.validate(record())
        self.payment()
        self.payment(6, "39,999")
        with self.assertRaisesRegex(ValueError, "同一笔交易"):
            self.validate(record())

    def test_edit_old_note_does_not_approve_again_after_final_settlement(self):
        first = record(payout_ckb="80000")
        self.host(first)
        self.host(record(round="3", request_floor="13", decision="通过并结项", review_scene="final",
                         milestone_id="", budget="", paid_ckb="120000", funding_action="all"), NEXT)
        self.validate(dict(first, note="核对后的新说明"), week=WEEK)
        with self.assertRaisesRegex(ValueError, "关停"):
            self.validate(dict(first, budget="10%", payout_ckb="20000"), week=WEEK)

    def test_check_record_and_real_approval_payload(self):
        from spark_web.execution_decisions import check_record
        self.grant()
        self.payment()
        item = check_record(dict(record(), **self.view(), weekly_phase="in_progress"))
        self.assertEqual(item["payout_ckb"], "80000")
        self.validate(item, week=WEEK)
        with self.assertRaises(ValueError):
            check_record(dict(item, payout_ckb="90000"))

    def test_public_notice_must_agree_with_approval_even_after_edits(self):
        text = ("Approved for 1,000 USD (100% paid in CKB at 0.005 USD/CKB, approximately 200,000 CKB). "
                "本次资助共 1000 美元，按起草时单价 0.005 美元/CKB 折算，约为 200,000 CKB。")
        self.draft(3, body=text, draft_context=dict(approval=dict(
            confirmed=True, amount="1000", ckb_total="200000")))
        self.validate(record())
        self.conn.execute("UPDATE review_drafts SET draft_content=replace(draft_content,'1,000 USD','950 USD')")
        with self.assertRaisesRegex(ValueError, "立项通知正文"):
            self.validate(record())

    def test_withdrawn_host_approval_only_survives_if_published(self):
        self.host(record())
        self.conn.execute("""INSERT INTO async_minutes
            (topic_id,week,title,at,fingerprint,outcome,summary,opinions)
            VALUES(?,?,?,?,?,'','','{"items":[]}')""", (TOPIC, WEEK, "Demo", WEEK, "reopened"))
        self.assertEqual(self.view()["reserved_ckb"], "")
        self.draft(11, resolution=record(payout_ckb="80000"))
        self.assertEqual(self.view()["reserved_ckb"], "80000")

    def test_terminal_notice_prevents_a_second_approval_in_the_same_week(self):
        self.draft(11, resolution=record(
            decision="关停且不再拨款", funding_action="stop", budget=""))
        with self.assertRaisesRegex(ValueError, "关停"):
            self.validate(record(round="3"), week=WEEK)
        with self.assertRaisesRegex(ValueError, "已发布"):
            self.validate(record(), week=WEEK)

    def test_public_commitment_cannot_be_cancelled_by_switching_decision(self):
        self.host(record())
        withdrawal = dict(round="2", funding_action="none")
        self.validate(withdrawal, week=WEEK)
        self.draft(9, resolution=record(payout_ckb="80000"))
        with self.assertRaisesRegex(ValueError, "不能取消"):
            self.validate(withdrawal, week=WEEK)

    def test_raw_import_must_apply_cumulative_approvals_across_week_boundaries(self):
        meeting = dict(date=WEEK, resolutions=[record()])
        newer = record(round="3", request_floor="12", milestone_id="M3", budget="10%")
        next_meeting = dict(date=NEXT, resolutions=[newer])
        for invalid in ([meeting, meeting], [meeting, next_meeting],
                        [dict(date=WEEK, resolutions=[record(main_post_url="")])]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                funds.validate_meetings(self.conn, [], invalid)
        newer.update(reserved_ckb="80000")
        funds.validate_meetings(self.conn, [], [next_meeting, meeting])
        newer.update(grant_ckb="1200000")
        with self.assertRaisesRegex(ValueError, "立项通知"):
            funds.validate_meetings(self.conn, [], [meeting, next_meeting])

    def test_raw_edit_and_delete_preserve_published_funds(self):
        closed = record(decision="部分通过并结项", review_scene="final", funding_action="approve",
                        budget="20%", milestone_id="", payout_ckb="40000")
        self.draft(22, resolution=closed)
        entry = dict(date=WEEK, resolutions=[closed])
        for invalid in ([], [dict(date=NEXT, resolutions=[closed])],
                        [dict(date=WEEK, resolutions=[dict(closed, decision="关停并部分拨款")])]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                funds.validate_meetings(self.conn, [entry], invalid)
        revised = dict(date=WEEK, resolutions=[dict(closed, note="更正措辞")])
        funds.validate_meetings(self.conn, [entry], [revised])


class FundingImportHTTP(unittest.TestCase):
    def test_raw_editor_and_json_import_recheck_history_before_save(self):
        import test_unified_minutes_api as http
        from spark_web import legacy

        app = http.UnifiedMinutesApi()
        self.addCleanup(app.doCleanups)
        app.setUp()
        self.enterContext(patch.object(legacy, "save_data", side_effect=app.app.data.update))

        source = dict(date=WEEK, resolutions=[record(project="Demo")])
        status, saved = app.submit_offline("/api/meetings", source)
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["resolutions"][0]["payout_ckb"], "80000")
        self.assertEqual(app.call("/api/meetings", source)[0], 400)
        endpoint = "/api/meetings/" + saved["id"] + "/update"
        versions = app.call("/api/business-records")[1]
        update = dict(resolutions=[record(grant_ckb="900000")], revision=versions["meeting_revisions"][saved["id"]])
        self.assertEqual(app.call(endpoint, update)[0], 400)

        newer = record(round="3", request_floor="11", milestone_id="M3", budget="20%")
        imported = dict(section="meetings", value=[saved, dict(date=NEXT, resolutions=[newer])],
                        revision=versions["meetings_revision"])
        self.assertEqual(app.call("/api/legacy/section", imported)[0], 400)
        self.assertEqual(app.app.data["meetings"][-1], saved)
        newer["reserved_ckb"] = "80000"
        status, result = app.submit_offline("/api/legacy/section", imported)
        self.assertEqual(status, 200, result)
        self.assertEqual(app.app.data["meetings"][-1]["resolutions"][0]["payout_ckb"], "40000")
