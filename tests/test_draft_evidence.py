"""Offline evidence review of visible drafts, including stale edits and all write paths."""
import json
import unittest
from unittest.mock import patch

import test_first_payment as payment
import test_meeting_draft_api as api
from spark_web import first_payment, funding_evidence, review_basis


class EvidenceRules(unittest.TestCase):
    def run_check(self, paragraph, refs=(), *, choice="拒绝", budget="", **extra):
        fixed = "本轮决定：" + choice
        context = dict(fixed_decision=fixed, **extra)
        basis = dict(draft_context=context, resolution=dict(decision=choice, note="缺少两份测试报告。", budget=budget))
        plan = dict(topic_id="101", draft_context=context, draft_basis=basis, is_pre_review=False,
                    opening="", ending="", signature="")
        sources = review_basis.generation_sources(plan)
        sources.update(P=dict(label="主帖", text="原申请 $900"), C1=dict(label="会前意见", text="通过\n演示完整"),
                       S1=dict(label="起草人补充", text="缺少两份测试报告。"),
                       N2=dict(label="决议", text="申请人未提供验收报告。"),
                       N3=dict(label="决议", text="The tests did not pass."))
        basis["paragraph_evidence"] = dict(sources={}, paragraphs=[dict(text=paragraph, source_ids=list(refs))])
        review_basis.check_evidence(plan, fixed + "\n\n" + paragraph, sources)
        self.assertTrue(all(key in basis["paragraph_evidence"]["sources"]
                            for row in context["evidence_review"]["rows"] for key in row["source_ids"]))
        return context["evidence_review"]

    def test_authoritative_public_record_and_exact_quote(self):
        report = self.run_check("缺少两份测试报告。", ["N1"])
        self.assertFalse(report["needs_review"])
        self.assertEqual(report["rows"][-1]["source_ids"], ["N1"])
        self.assertEqual(report["rows"][-1]["status"], "有依据")

    def test_verdict_alone_cannot_supply_a_reason(self):
        report = self.run_check("")
        self.assertTrue(report["needs_review"])
        self.assertEqual(report["rows"][-1]["label"], "理由")

    def test_false_citation_and_missing_citation_are_not_proof(self):
        for text, refs in (("缺少两份测试报告。", ["S1"]), ("演示完整", ["C1"]),
                           ("已完成链上测试。", ["N1"]), ("缺少两份测试报告。", []),
                           ("缺少两份测试报告。", ["UNKNOWN"]), ("原申请 $900", ["P"])):
            with self.subTest(text=text, refs=refs):
                report = self.run_check(text, refs)
                self.assertTrue(report["needs_review"])
                self.assertEqual(report["rows"][-1]["status"], "待人工核对")

    def test_metrics_proposal_and_award_do_not_share_a_basis(self):
        self.run_check("原申请 $900，本次批准 $500。", ["P", "D"], choice="通过", budget="$500")
        self.run_check("测试覆盖率 96%，复核 3 个接口。", ["N1"], choice="通过", budget="500")
        for claim in ("本次批准 900 USD。", "本次批准 500 CKB。", "批准 CKB 500。", "批准 700$。", "We approved $4,999.",
                      "本期拨款 30%。", "首款 25%。", "本次批准 500 USDT。", "核定 **＄700**。"):
            with self.subTest(claim=claim), self.assertRaisesRegex(ValueError, "金额"):
                self.run_check(claim, ["D", "P"], choice="通过", budget="500")

    def test_no_currency_or_receipt_can_be_invented_from_a_citation(self):
        for statement in ("本次批准 $500。", "现已发放 20%。", "The payment has been transferred.",
                          "We approve this proposal.", "0x" + "a"*64):
            with self.subTest(statement=statement), self.assertRaises(ValueError):
                self.run_check(statement, ["D", "N1"])

    def test_inverting_the_cited_reason_is_blocked(self):
        for text, source in (("申请人提供验收报告。", "N2"), ("The tests did pass.", "N3")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "否定"):
                self.run_check(text, [source])

    def test_same_amount_distinguishes_percentage_and_dollars(self):
        self.run_check("本期拨款 20%", choice="同意拨款", budget="20%")
        with self.assertRaisesRegex(ValueError, "金额"):
            self.run_check("本期拨款 20 USD", choice="同意拨款", budget="20%")

    def test_unlinked_free_form_is_not_bound_to_minutes(self):
        context = {}
        basis = dict(standalone=True, draft_context=context)
        review_basis.check_evidence(dict(draft_context=context, draft_basis=basis), "原申请 $100。", {})
        self.assertNotIn("evidence_review", context)


class EvidenceAPI(unittest.TestCase):
    def setUp(self):
        self.app = api.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.store = self.app.store

    def generate(self, text):
        row = self.app.plan()["items"][0]
        payload = dict(self.app.draft_payload(row), draft_matter="funding",
                       template="Approved (通过通知)", knowledge_mode="off")
        with patch.object(self.app.tracker, "call_ai_api", return_value=(text, None)):
            return self.app.call("/api/ai/draft", payload)

    def test_arbitrary_decision_citation_cannot_authorize_another_amount(self):
        code, result = self.generate("We approved 900 USD.\n[[basis:D]]")
        self.assertEqual(code, 400, result)
        self.assertIn("金额", result["error"])
        self.assertFalse(self.store.review_drafts())

    def test_review_visible_but_not_in_public_text_and_invalidated_on_edit(self):
        code, result = self.generate("Possibly unrelated explanation.\n[[basis:N1]]")
        self.assertEqual(code, 200, result)
        report = result["draft_context"]["evidence_review"]
        self.assertTrue(report["needs_review"])
        self.assertNotIn("待人工核对", result["content"])
        doc = self.store.review_document(result["draft_id"])
        self.assertEqual(report, doc["basis"]["draft_context"]["evidence_review"])
        self.assertNotIn("BETA_ONLY_REASON", json.dumps(report))
        self.store.edit_review_draft(doc["id"], doc["revision"], doc["draft_content"] + "\n\nNew text.", "operator")
        doc = self.store.review_document(doc["id"])
        view = doc["basis"]["draft_context"]["evidence_review"]
        self.assertTrue(view["stale"] and view["needs_review"])
        self.assertEqual(len(view["rows"]), 1)
        saved = json.loads(self.store.review_draft(doc["id"])["basis_json"])
        self.assertEqual(saved["draft_context"]["evidence_review"], report)

    def test_receipt_missing_local_output_needs_review_and_wrong_amount_blocks(self):
        self.enterContext(patch.object(api.server.legacy, "fetch_topic", return_value=dict(
            id=101, title="Example", tags=["In-Progress"])))
        payload = dict(topic_id="101", template=first_payment.GENERAL_NAME, supplement=payment.FULL)
        endpoint = "/api/ai/draft"
        code, response = self.app.call(endpoint, payload)
        self.assertEqual(code, 409, response)
        payload["first_payment_confirmation"] = dict(response["first_payment_confirmation"], confirmed=True)
        with patch.object(funding_evidence, "verified", return_value={
                payment.TX: dict(amount="76922", part="first", floor=4)}):
            code, result = self.app.call(endpoint, payload)
            self.assertEqual(code, 400, result)
            self.assertFalse(self.store.review_drafts())
        code, result = self.app.call(endpoint, payload)
        self.assertEqual(code, 200, result)
        report = result["draft_context"]["evidence_review"]
        row = next(item for item in report["rows"] if item["label"] == "付款凭证")
        self.assertEqual(row["status"], "待人工核对")
        self.assertEqual(row["source_ids"], ["PAY"])
        self.assertNotIn(payment.WALLET, str(report))
