"""Committee detail v1. Real loopback requests, isolated ledgers, no Talk calls."""
import unittest
from unittest.mock import patch

import test_committee_tasks as tasks
import test_execution_funds as ledger
import test_review_calendar as calendar
import test_review_requests as requests
from spark_web import committee_contract, execution_funds, execution_signals, server

DETAIL = "/api/committee-tasks/detail?contract=v1&topic_id="


class CommitteeDetail(unittest.TestCase):
    def setUp(self):
        f = self.panel = tasks.TaskPanel()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def detail(self, topic):
        code, row = self.panel.get(DETAIL + topic)
        self.assertEqual(code, 200, row)
        self.assertEqual((row["contract"], row["topic_id"], row["member"]), ("v1", topic, tasks.A))
        return row

    def test_proposal_and_supplement_are_not_execution_or_ledger_records(self):
        server.legacy.applicant_snapshot.return_value = {"600": [dict(floor=1, text="申请预算 400 USD")]}
        before = self.panel.store.query("SELECT * FROM agenda_rounds")
        for topic, scene in (("600", "proposal"), ("500", "supplement")):
            with self.subTest(topic=topic):
                row = self.detail(topic)
                self.assertEqual(row["focus"]["code"], scene)
                self.assertIsNone(row["funds"])
                self.assertIsNone(row["execution"])
                self.assertIsNone(row["round_number"])
                self.assertEqual(row["week"], row["material_week"])
                self.assertEqual(row["focus"]["funds"], [])
                self.assertTrue(row["focus"]["items"])
                if topic == "600":
                    self.assertIn("400 USD", row["focus"]["items"][1]["value"])
                    self.assertEqual(row["focus"]["items"][1]["floor"], 1)
                code, wallet = self.panel.get(DETAIL.replace("committee-tasks", "review-panel") + topic,
                                              token=self.panel.f.token)
                self.assertEqual((code, wallet), (200, row))
        self.assertEqual(before, self.panel.store.query("SELECT * FROM agenda_rounds"))
        legacy = self.panel.get("/api/committee-tasks/detail?topic_id=600")[1]
        self.assertEqual(legacy["number"], 1)
        self.assertNotIn("code", legacy["focus"])
        self.assertNotIn("funds", legacy)

    def test_progress_without_request_or_known_financial_balance(self):
        row = self.detail("900")
        self.assertEqual(row["focus"]["code"], "progress")
        execution = row["execution"]
        self.assertIsNone(execution["request_floor"])
        self.assertIsNone(execution["request_hash"])
        self.assertEqual(execution["primary_summary"], "")
        self.assertEqual(execution["review_items"], [])
        for key in ("paid_ckb", "available_ckb", "approved_ckb"):
            self.assertIsNone(row["funds"][key])
        self.assertEqual(row["funds"]["proofs"], [])

    def test_stale_post_warning_and_ledger_conflict_are_independent(self):
        self.panel.f.cached["items"]["in_progress"][0].update(stale=True)
        with patch.object(execution_funds, "overview", return_value=dict(
                incomplete=True, grant_usd="705", grant_ckb="102", grant_source="", paid_ckb="7",
                reserved_ckb="4", available_ckb="91", approved_ckb="2", proofs=[],
                funding_evidence="", warning="核对账目")):
            row = self.detail("900")
        self.assertTrue(row["focus"]["stale"])
        self.assertIn("跟帖未完整获取", row["focus"]["warning"])
        self.assertTrue(row["funds"]["incomplete"])
        self.assertIsNone(row["funds"]["grant_usd"])
        self.assertIsNone(row["funds"]["approved_ckb"])
        self.assertNotIn("705", str(row["focus"]["funds"]))

    def test_milestone_answer_does_not_close_payment_on_the_same_floor(self):
        body = "请验收 M1 并拨付第二笔资金。"
        signal = requests.replay(requests.observe(requests.post(7, body), requests.post(9, "谢谢！")),
                                 publications=[dict(floor=8, request_floor="7", decision="通过评审")])
        signal.update(request_summary="PRIVATE_MIXED_FLOORS", internal_note="PRIVATE_NOTE")
        signal["review_items"][0].update(internal_note="PRIVATE_DETAIL")
        self.panel.f.cached["items"]["in_progress"][0].update(latest_op_floor=9, latest_op_content="谢谢！")
        with patch.object(execution_signals, "describe", return_value=signal):
            row = self.detail("900")
        self.assertEqual((row["focus"]["code"], row["floor"]), ("acceptance", 9))
        execution = row["execution"]
        self.assertEqual(execution["request_floor"], 7)
        self.assertEqual(execution["request_hash"], signal["request_hash"])
        self.assertIn("M1", execution["primary_summary"])
        self.assertTrue(execution["needs_reply"])
        self.assertTrue(execution["payment_requested"])
        item, = execution["review_items"]
        self.assertEqual((item["floor"], item["review_reply_floor"]), (7, 8))
        self.assertEqual(item["matters"], {"review": "handled", "payment": "open"})
        self.assertIsNone(item["funding_reply_floor"])
        self.assertIsNone(item["payment_floor"])
        self.assertEqual([r["floor"] for r in row["focus"]["funds"] if r["label"] == "本次申请"], [7])
        self.assertNotIn("PRIVATE_", str(row))


class CarriedReview(unittest.TestCase):
    def test_original_ballot_week_is_not_replaced_by_the_material_week(self):
        f = calendar.Calendar()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(server.legacy, "applicant_snapshot", return_value={}))
        f.change("reschedule", planned="2026-12-23T17:00")
        f.app.store.save_meeting_opinion("11041", calendar.A, tasks.C, "通过", "上周意见")
        f.when = calendar.WED
        f.sync()
        row = f.call(DETAIL + "11041")
        self.assertEqual((row["week"], row["material_week"], row["round_number"]), (calendar.A, calendar.B, 1))
        self.assertEqual([(op["username"], op["note"]) for op in row["opinions"]], [(tasks.C, "上周意见")])
        self.assertFalse(f.app.store.meeting_opinions("11041", calendar.B))


class DetailFunds(unittest.TestCase):
    def setUp(self):
        f = self.fixture = ledger.FundingLedgerTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.grant()

    def read(self):
        conn = self.fixture.conn
        before = conn.total_changes
        overview = execution_funds.overview(conn, ledger.TOPIC, week=ledger.WEEK, round_number=2, meetings=[])
        result = committee_contract.funding(overview)
        self.assertEqual(conn.total_changes, before)
        return result

    def test_current_approval_included_once_and_paid_proof_deduplicated(self):
        f = self.fixture
        f.payment()
        f.payment(floor=6)
        f.host(ledger.record(internal_note="PRIVATE_NOTE"))
        row = self.read()
        self.assertFalse(row["incomplete"])
        self.assertEqual((row["grant_usd"], row["grant_ckb"]), ("1000", "200000"))
        self.assertEqual((row["approved_ckb"], row["reserved_ckb"]), ("80000", "80000"))
        self.assertEqual((row["paid_ckb"], row["available_ckb"]), ("40000", "80000"))
        self.assertEqual(row["proofs"], [dict(tx="0x" + "a" * 64, amount_ckb="40000")])
        self.assertNotIn("PRIVATE_", str(row))
        f.payment(floor=8, amount="80000", hash_digit="b")
        settled = self.read()
        self.assertEqual((settled["reserved_ckb"], settled["paid_ckb"]), ("0", "120000"))
        self.assertEqual(settled["available_ckb"], row["available_ckb"])

    def test_exact_decimal_and_conflicting_proof_fail_closed(self):
        self.fixture.payment(amount="0.00000001")
        row = self.read()
        self.assertEqual((row["paid_ckb"], row["available_ckb"]), ("0.00000001", "199999.99999999"))
        self.fixture.payment(floor=6, amount="10")
        conflict = self.read()
        self.assertTrue(conflict["incomplete"])
        self.assertTrue(conflict["warning"])
        self.assertEqual(conflict["proofs"], [])
        for key in ("paid_ckb", "reserved_ckb", "available_ckb", "approved_ckb", "grant_ckb", "grant_usd"):
            self.assertIsNone(conflict[key])
