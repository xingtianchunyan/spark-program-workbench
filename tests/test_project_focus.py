"""Committee cards use only public excerpts and exact, read-only ledger values."""
from copy import deepcopy
import unittest

from spark_web import execution_context, execution_funds, pending_timeout, project_focus, server
import test_execution_funds as ledger
import test_pending_timeout as pending
import test_proposal_detail as panel


class FocusViews(unittest.TestCase):
    def setUp(self):
        fixture = self.panel = panel.ProposalDetails()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()

    def fetch(self, topic):
        code, detail = self.panel.detail(topic)
        self.assertEqual(code, 200)
        return detail["focus"]

    def test_budget_excerpts_never_assume_usd_or_disclose_other_posts(self):
        for text in ("预算 20000 CKB", "Total budget: $400", "Funding requested: 50 USDI",
                     "Required Funding & Breakdown Total: $700", "Amount Requested: Specific amount (USD) 1620$"):
            server.legacy.applicant_snapshot.return_value = {
                "600": [dict(floor=1, text="Proposal\n" + text)],
                "500": [dict(floor=1, text="Other proposal")]}
            result = self.fetch("600")
            self.assertEqual(result["scene"], "新案")
            self.assertEqual(result["funds"], [])
            self.assertNotIn("Other proposal", str(result))
            self.assertIn(text, result["items"][1]["value"])
            self.assertEqual(result["items"][1]["floor"], 1)
        server.legacy.applicant_snapshot.return_value = {"600": [dict(floor=1, text="Budget 400")]}
        self.assertIn("请核对", self.fetch("600")["items"][1]["value"])

    def test_last_public_question_not_the_earliest_deadline_and_not_a_vote(self):
        rows = pending.POSTS + [pending.post(5, "Alice", "Use case 1", "2024-01-15")]
        observed = pending.timeout.observe(rows, server.legacy.COMMITTEE_MEMBERS)
        self.assertEqual(observed["state"], "none")
        with self.panel.store.transaction() as conn:
            pending_timeout.capture(conn, dict(pending_observations={"500": observed}))
        self.panel.cached["items"]["pending"][0].update(latest_op_floor=5, latest_op_content="Use case 1")
        result = self.fetch("500")
        self.assertEqual(result["scene"], "补件")
        self.assertEqual([i["floor"] for i in result["items"]], [4, 5])
        self.assertIn("使用场景", result["items"][0]["value"])
        self.assertEqual(result["items"][1]["value"], "Use case 1")
        self.assertFalse(self.panel.store.query("SELECT * FROM meeting_opinions"))
        self.assertFalse(self.panel.store.query("SELECT * FROM agenda_rounds"))

    def test_pending_does_not_treat_old_update_as_response(self):
        observed = pending.timeout.observe(pending.POSTS, server.legacy.COMMITTEE_MEMBERS)
        self.assertEqual(observed["request_floor"], 2)
        with self.panel.store.transaction() as conn:
            pending_timeout.capture(conn, dict(pending_observations={"500": observed}))
        self.panel.cached["items"]["pending"][0].update(latest_op_floor=1, latest_op_content="old")
        result = self.fetch("500")
        self.assertEqual(result["items"][0]["floor"], 4)
        self.assertNotIn("old", str(result))
        self.assertIn("等待申请人", result["items"][1]["value"])

    def test_agreement_public_only_and_stale_update(self):
        self.panel.cached["items"]["in_progress"][0].update(
            latest_op_floor=7, latest_op_content="Previous update", stale=True)
        result = self.fetch("900")
        self.assertEqual(result["scene"], "在研")
        self.assertEqual(result["items"][0]["value"], "Previous update")
        self.assertIn("未完整", result["warning"])
        self.assertEqual(result["items"][-1]["label"], "更新约定")
        self.assertIn("待核对", [item["value"] for item in result["funds"]])
        self.assertNotIn("0 CKB", str(result))
        detail = dict(focus=dict(items=[]), execution=dict(update_agreement=dict(
            status_label="已确认", original="每周一 10:00 WAT", beijing="北京 17:00",
            first_due="2026-12-14", internal_note="PRIVATE_AGREEMENT")))
        project_focus.with_agreement(detail)
        self.assertIn("17:00", str(detail["focus"]))
        self.assertIn("WAT", str(detail["focus"]))
        self.assertNotIn("PRIVATE_AGREEMENT", str(detail["focus"]))


class ReviewFocus(unittest.TestCase):
    def setUp(self):
        f = self.fixture = ledger.FundingLedgerTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.conn = f.conn
        self.detail = dict(topic_id=ledger.TOPIC, week=ledger.WEEK, number=2, bucket="in_progress", execution=dict(
            scene="milestone", reason="请分别处理", request_floor="7",
            review_items=[
                dict(floor="9", summary="Thanks", kind="progress", status="reference"),
                dict(floor="7", summary="请验收并拨付 20%", kind="payment",
                     matters={"review": "open", "payment": "open"}),
                dict(floor="6", summary="Other request", kind="payment",
                     matters={"review": "handled", "payment": "handled"})],
            evidence="#6 申请人提交，待核验 · unrelated\n#7 申请人提交，待核验 · Demo proof",
            internal_note="PRIVATE"))
        self.f = f

    def focus(self):
        before = deepcopy(self.detail)
        writes = self.conn.total_changes
        view = execution_funds.overview(self.conn, ledger.TOPIC, week=ledger.WEEK, round_number=2, meetings=[])
        merged = execution_context.describe(self.conn, ledger.TOPIC, ledger.WEEK, meetings=[], overview=view)
        merged.update(self.detail["execution"])
        result = project_focus.build(self.conn, dict(self.detail, execution=merged), view)
        self.assertEqual(writes, self.conn.total_changes)
        self.assertEqual(self.detail, before)
        self.assertNotIn("PRIVATE", str(result))
        return result

    def test_waiting_for_an_update_is_not_a_missing_document(self):
        self.detail["execution"] = dict(scene="progress", waiting=True, reason="等待进展更新")
        self.assertEqual(self.focus()["scene"], "在研")

    def test_exact_floor_and_separate_review_payment(self):
        result = self.focus()
        self.assertEqual(result["scene"], "验收")
        self.assertEqual(result["items"][0]["floor"], 7)
        self.assertIn("Demo proof", str(result))
        self.assertNotIn("unrelated", str(result))
        self.assertNotIn("Thanks", str(result))
        requests = [i for i in result["funds"] if i["label"] == "本次申请"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["floor"], 7)
        self.assertIn("20%", requests[0]["value"])
        self.detail["execution"]["review_items"][1]["matters"]["payment"] = "handled"
        self.assertIn("未识别到", str(self.focus()["funds"]))

    def test_supplement_is_scoped_to_prior_committee_reply(self):
        context = self.detail["execution"]
        context["review_items"][1].update(kind="supplement", reply_floor="4")
        context.update(follow_up="请补上测试\n内部备注 PRIVATE", scene="final")
        result = self.focus()
        self.assertEqual(result["scene"], "补件")
        self.assertEqual([i["floor"] for i in result["items"][:2]], [4, 7])
        self.assertEqual(result["items"][0]["value"], "请补上测试")

    def test_confirmed_current_round_is_reserved_once_and_not_paid(self):
        self.f.grant()
        self.f.payment()
        self.f.payment(floor=6)
        self.f.host(ledger.record(internal_note="PRIVATE"))
        current = execution_funds.snapshot(self.conn, ledger.TOPIC, week=ledger.WEEK, round_number="2", meetings=[])
        self.assertEqual(current["reserved_ckb"], "0")
        result = self.focus()
        rows = {i["label"]: i for i in result["funds"]}
        self.assertEqual(rows["批准总额"]["value"], "1000 USD / 200000 CKB")
        self.assertEqual(rows["批准总额"]["floor"], 3)
        self.assertEqual(rows["已批未付"]["value"], "80000 CKB")
        view = execution_funds.overview(self.conn, ledger.TOPIC, week=ledger.WEEK, round_number=2, meetings=[])
        self.assertEqual(execution_context.describe(self.conn, ledger.TOPIC, ledger.WEEK, meetings=[],
                                                    overview=view)["reserved_ckb"], "80000")
        self.assertEqual(rows["实际已付"]["value"], "40000 CKB")
        self.assertEqual(rows["可用余额"]["value"], "80000 CKB")
        self.assertIn("已批", rows["本次拟批"]["value"])
        self.assertEqual(str(result).count("0x" + "a" * 64), 1)
        self.f.payment(floor=8, amount="80000", hash_digit="b")
        after = {i["label"]: i["value"] for i in self.focus()["funds"]}
        self.assertEqual(after["已批未付"], "0 CKB")
        self.assertEqual(after["实际已付"], "120000 CKB")
        self.assertEqual(after["可用余额"], "80000 CKB")

    def test_vote_does_not_authorize_money_and_precision_is_exact(self):
        self.f.grant()
        self.f.payment(amount="0.00000001")
        self.detail.update(suggested_budget="300", suggested_budget_basis="total")
        view = {i["label"]: i["value"] for i in self.focus()["funds"]}
        self.assertIn("累计核定 300 USD", view["本次拟批"])
        self.assertEqual(view["已批未付"], "0 CKB")
        self.assertEqual(view["可用余额"], "199999.99999999 CKB")
        self.detail["budget_conflict"] = True
        self.assertIn("意见不一致", str(self.focus()["funds"]))

    def test_conflict_or_missing_receipt_cannot_invent_available_funds(self):
        self.f.grant()
        self.f.payment(None)
        self.assertNotIn("0x", str(self.focus()))
        self.assertNotIn("0 CKB", str([i for i in self.focus()["funds"] if i["label"] == "已批未付"]))
        self.f.payment()
        self.f.payment(6, amount="10")
        result = self.focus()
        self.assertIn("同一笔交易", result["warning"])
        self.assertNotIn("0x", str(result))
        self.assertEqual(next(i["value"] for i in result["funds"] if i["label"] == "可用余额"), "待核对")
