"""Tranfr-shaped minutes. All identifiers and balances here are synthetic."""
from copy import deepcopy
from unittest.mock import patch
import unittest

from spark_web import execution_decisions, execution_replies, meeting_drafts, minutes_brief, server, settlement
import test_meeting_draft_api as api

TX = "0x8f99" + "a" * 60
URL = "https://explorer.nervos.org/en/transaction/" + TX
NOTE = "成功结项，80%的剩余资助已拨付， 金额 558,107 CKB，交易链接 " + URL
BASE = dict(project="Tranfr", weekly_phase="in_progress", decision="通过并结项", round="1",
            main_post_url="https://talk.nervos.org/t/101", review_scene="final", grant_ckb="697634",
            grant_source="立项公告", grant_usd="1000", paid_ckb="139527", reserved_ckb="0",
            funding_action="all", payout_ckb="558107", budget="", notice_format="short",
            note=NOTE, checklist="恢复流程已核验", internal_note="DONT_SHOW")
PAID = dict(settlement_status="paid", settlement_tx=URL, settlement_ckb="558,107")


class ReceiptRules(unittest.TestCase):
    def test_legacy_canonical_amount_and_percent_rounding(self):
        before = deepcopy(BASE)
        proof = settlement.receipt(BASE)
        self.assertEqual(proof, dict(amount="558107", currency="CKB", tx_hash=TX, percent="80%"))
        self.assertEqual(BASE, before)
        for n in (NOTE, "尾款已付 558107 CKB。交易哈希 " + TX, "结项，已发放 558,107 CKB。\n" + URL,
                  "结项，尾款已付，558,107 CKB，" + URL):
            self.assertEqual(meeting_drafts._template_choice(dict(BASE, note=n))[0],"generate")
        self.assertEqual(settlement.receipt({k:v for k,v in BASE.items() if k!="funding_action"}),proof)
        opt = execution_decisions.reply_options(BASE)
        zh = execution_replies.fixed_decision(BASE, opt, "zh", proof)
        self.assertIn("尾款 558,107 CKB", zh)
        self.assertIn("约占立项总额的 80%", zh)
        self.assertIn(URL, zh)
        self.assertNotIn("批准尾款", zh)

    def test_only_documented_payment_is_public(self):
        for n in ("", "尾款尚未发放。", "确认结项。\n仅供内部\n"+NOTE, "首款已发放 139527 CKB "+URL,
                  "批准尾款 558,107 CKB "+URL, "提交最终报告。", "已付出努力，审核通过。"):
            self.assertFalse(settlement.receipt(dict(BASE, note=n)))
        self.assertFalse(settlement.receipt(dict(BASE, settlement_status="approved")))
        self.assertFalse(settlement.receipt(dict(BASE, decision="关停项目")))
        with self.assertRaises(ValueError):
            execution_decisions.reply_options(dict(BASE, **PAID, decision="关停项目"))

    def test_inconsistent_payment_is_actionable_in_preview(self):
        for note in (NOTE.replace("80%", "70%"), NOTE.replace("558,107","558,108"),
                     NOTE.replace(URL, ""), NOTE.replace("已拨付","是否已拨付"), "申请人表示" + NOTE,
                     NOTE + " 0x"+"f"*64, NOTE.replace("explorer.nervos.org","example.org"),
                     NOTE.replace("已拨付", "已拨付？"), NOTE.replace("558,107","558,107.00000001")):
            with self.subTest(note=note):
                outcome, _, reason = meeting_drafts._template_choice(dict(BASE,note=note))
                self.assertEqual(outcome, "blocked")
                self.assertIn("尾款",reason)
        with self.assertRaises(ValueError):
            execution_decisions.check_record(dict(BASE,note="",**{**PAID,"settlement_ckb":"200"}))
        for n in ("558,108 CKB", "交易链接 0x" + "b" * 64):
            with self.assertRaises(ValueError):
                execution_decisions.check_record(dict(BASE, note=n, **PAID))

    def test_direct_partial_receipt_uses_locked_grant_only(self):
        row=dict(BASE,**{**PAID,"settlement_ckb":"100,000.00"},note="已验收其中两项。",
                 decision="部分通过并结项",grant_ckb="500000",paid_ckb="100000",
                 funding_action="approve",budget="20%",payout_ckb="100000")
        saved=execution_decisions.check_record(row)
        self.assertEqual((saved["settlement_ckb"], saved["settlement_tx"]),("100000",TX))
        proof=settlement.receipt(saved)
        self.assertEqual(proof["percent"],"20%")
        self.assertNotIn("批准",minutes_brief._outcome(dict(saved, settlement_receipt=proof)))
        with self.assertRaises(ValueError):
            execution_decisions.check_record(dict(saved,paid_ckb="400000"))


class FinalReceiptAPI(unittest.TestCase):
    def setUp(self):
        self.f=api.MeetingDraftApiTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        server.legacy.fetch_topic.side_effect=lambda _:dict(id=101, title="Tranfr",tags=["In-Progress"],
            post_stream=dict(posts=[dict(username="alice",post_number=1,cooked="Recovery")]))
        self.f.meeting.update(date="2026-12-17",resolutions=[deepcopy(BASE)])
        self.f.data["core_templates"] = {"结项报告模板": {"fields": {"format": "报告语言：英文"}}}

    def generate(self, *, separate_report=True):
        status,data=self.f.call("/api/business-records")
        self.assertEqual(status,200,data)
        week=next(w for w in data["weeks"] if w["week"]=="2026-12-16")
        entry=week["rows"][0]
        self.assertTrue(entry["selectable"], entry)
        self.assertEqual(entry["settlement_receipt"]["tx_hash"],TX)
        selected=dict(week=week["week"],meeting_id="m1",
                      minutes_selection=[dict(key=entry["key"],revision=entry["revision"])])
        status,preview=self.f.call("/api/ai/meeting-drafts/plan",selected)
        self.assertEqual(status,200,preview)
        item=preview["items"][0]
        self.assertTrue(item["selected"],item)
        payload={**self.f.draft_payload(item),**selected,"opinion_fingerprint":entry["opinion_fingerprint"],
                 "knowledge_mode":"off"}
        self.assertEqual(item["notice_format"], "short")
        self.assertNotEqual(item["template"], "结项报告模板")
        with patch.object(server, "_call_ai", side_effect=AssertionError("Report was not requested")) as model:
            status, data = self.f.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, data)
            model.assert_not_called()
        self.assertNotIn("companion_id", data)
        self.assertEqual(len(self.f.store.review_drafts()), 1)
        short = self.f.store.review_document(data["draft_id"])
        self.assertEqual(short["basis"]["notice_format"], "short")
        self.assertEqual(short["basis"]["resolution"], self.f.meeting["resolutions"][0])
        if not separate_report:
            return short
        payload = dict(topic_id="101", meeting_id="m1", template="结项报告模板", knowledge_mode="off")
        model_text="""## 1. Project Overview
A recovery demo was reviewed.
[[basis:V1]]

## 5. Budget Utilization
558,107 CKB. The grant was disbursed. [[review]]

## 7. Committee Assessment
We verified the recovery path."""
        with patch.object(server,"_call_ai",return_value=(model_text,None)) as model:
            status,data=self.f.call("/api/ai/draft",payload)
            self.assertEqual(status,200,data)
            self.assertEqual(model.call_count,1)
            self.assertNotIn(TX,str(model.call_args))
            self.assertNotIn("DONT_SHOW",str(model.call_args))
        self.assertNotIn("companion_id", data)
        report = self.f.store.review_document(data["draft_id"])
        self.assertEqual(report["basis"]["notice_format"], "report")
        self.assertNotEqual(report["id"], short["id"])
        self.assertEqual(self.f.store.review_document(short["id"])["revision"], short["revision"])
        return short, report

    def test_report_heading_failure_leaves_the_saved_reply_untouched(self):
        self.f.meeting["resolutions"][0]["notice_format"] = "report"
        short = self.generate(separate_report=False)
        self.assertIn("558,107 CKB", short["draft_content"])
        self.assertIn(URL, short["draft_content"])
        self.assertNotIn("Completion Report", short["draft_content"])
        single = dict(topic_id="101", meeting_id="m1", template="结项报告模板")
        with patch.object(server, "_call_ai", return_value=("## Unknown heading\nBody.", None)):
            status, result = self.f.call("/api/ai/draft", single)
        self.assertEqual(status, 400, result)
        self.assertIn("结项报告章节", result["error"])
        self.assertEqual(len(self.f.store.review_drafts()), 1)
        self.assertEqual(short["revision"], self.f.store.review_document(short["id"])["revision"])
        status, _ = self.f.call("/api/ai/draft", dict(single, template=short["template"]))
        self.assertEqual(status, 409)

    def test_standalone_report_does_not_create_a_reply_or_duplicate_itself(self):
        single = dict(topic_id="101", meeting_id="m1", template="结项报告模板")
        status, result = self.f.call("/api/ai/draft", single)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["draft_basis"]["notice_format"], "report")
        self.assertNotIn("companion_id", result)
        self.assertEqual(self.f.call("/api/ai/draft", single)[0], 409)
        self.assertEqual(len(self.f.store.review_drafts()), 1)

    def test_saved_legacy_minutes_allow_two_independent_requests_without_editing_source(self):
        original=deepcopy(self.f.meeting["resolutions"])
        short,report=self.generate()
        self.assertEqual(self.f.meeting["resolutions"],original)
        for doc in (short,report):
            text=doc["draft_content"]
            self.assertEqual(text.count("558,107 CKB"),1)
            self.assertEqual(text.count(URL),1)
            self.assertIn("has been disbursed",text)
            self.assertNotIn("approved a final payment",text)
            self.assertNotIn("DONT_SHOW",text)
            self.assertEqual(doc["basis"]["draft_context"]["settlement_receipt"]["amount"],"558107")
            with self.assertRaises(ValueError):
                self.f.store.edit_review_draft(doc["id"],doc["revision"],text.replace(TX,"0x"+"a"*64))
        self.assertNotIn("recovery demo",short["draft_content"])
        self.assertIn("## 2. Budget Utilization",report["draft_content"])

    def test_partial_payment_keeps_its_own_receipt_in_both_documents(self):
        self.f.meeting["resolutions"][0].update(decision="部分通过并结项",funding_action="approve",
            budget="20%",grant_ckb="500000",paid_ckb="100000",payout_ckb="100000",
            settlement_tx=TX,settlement_ckb="100000",settlement_status="paid",note="部分验收，已核实恢复流程。")
        for doc in self.generate():
            self.assertIn("100,000 CKB (20% of the total grant) has been disbursed",doc["draft_content"])
            self.assertNotIn("558,107",doc["draft_content"])
            self.assertIn("accepted portion",doc["draft_content"])
