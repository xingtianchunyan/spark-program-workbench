"""No provider or live data. The immutable decision is deliberately separate from free prose."""
import unittest
from unittest.mock import patch

from spark_web import comment_rewrite, decision_guard, execution_replies, review_basis
from spark_web.execution_decisions import COMBINED, INTERIM, reply_options


class DecisionGuardTests(unittest.TestCase):
    def blocked(self, decision, *texts, **extra):
        row = dict(decision=decision, note="需提供录像", **extra)
        for text in texts:
            with self.subTest(decision=decision, text=text), self.assertRaisesRegex(ValueError, "待核对"):
                decision_guard.validate_body(text, row)

    def test_funding_does_not_attest_to_payment(self):
        self.blocked("同意拨款",
                     "We have already sent the funds.", "The installment has been released.",
                     "The payment was made.", "We will disburse it tomorrow.",
                     "Your 40% payment has been wired.", "The 40% will be paid tomorrow.",
                     "The milestone has passed and 80% has already been paid.",
                     "Payment has **already** been transferred.", "已向您支付 40%。",
                     "已转出40%。", "款项已发放。", "已打款。", "已向你转账。", "请确认到账。",
                     "We have completed the payment.", "We will release your next payment next week.", budget="40%")

    def test_percentages_amounts_and_scope(self):
        self.blocked(COMBINED,
                     "This installment was approved for 80%.", "本期拨款为４１％",
                     "The committee authorizes 80 per cent.", "本次批准拨款 40 美元。", budget="40%")
        self.blocked("同意拨款", "The committee approved 400 CKB.", "$410", "USD 80", "M2 已验收通过。",
                     "The committee accepted this milestone.", "We are holding this installment.",
                     "The payment request has been declined.", "本期资金申请暂不批准。",
                     "本次不予拨款", "不批准本期拨款", "暂不拨款", budget="400 USD")
        for text, budget in (("The committee has approved this 40% installment.", "40％"),
                             ("本期批准金额为 400.00 美元。", "$400"),
                             ("Approved disbursement of $1,000.", "1000 USD")):
            decision_guard.validate_body(text, dict(decision="同意拨款", budget=budget))

    def test_acceptance_and_nonacceptance(self):
        self.blocked("通过评审",
                     "M2 has not been approved.", "This milestone failed review.",
                     "The submitted work does not yet meet the acceptance criteria for M2.",
                     "里程碑未通过验收。", "本次评审没有通过。", "M3 已通过。", "We approve Milestone 3.",
                     "已批准本期拨款。", "The committee authorized the payment.", milestone_id="M2")
        self.blocked("未通过评审", "M2 passed.", "本次里程碑验收通过。",
                     "The review has passed.", "M2 meets all acceptance criteria.",
                     "The submitted work has been accepted.", "We have decided to close this project.")
        self.blocked("未通过评审", "The committee deferred this payment.", "M2 did not pass.",
                     reply_matter="funding", funding_action="decline")
        self.blocked("通过评审", "付款申请已获批准。", "We declined your installment request.", funding_action="defer")
        decision_guard.validate_body("本次里程碑通过评审，暂缓本期拨款。",
                                     dict(decision="通过评审", funding_action="defer", note="缺少录像"))

    def test_unrelated_mentions_are_not_claims(self):
        for text in ("请在 #21 楼提供 v2.27.2 的视频。", "Coverage reached 80%.",
                     "The SDK supports a paid service.", "Please run the tests on M3 too.",
                     "All 40 tests passed.", "We appreciate your weekly payment SDK updates.",
                     "We completed 80% of the work.", "We have received your payment request."):
            decision_guard.validate_body(text, dict(decision="未通过评审", milestone_id="M2"))
        decision_guard.validate_body("请细化拨款安排，说明里程碑验收标准。", dict(decision="待定"))
        decision_guard.validate_body("Milestone acceptance criteria are missing.", dict(decision="拒绝"))

    def test_grants_closure_and_progress(self):
        self.blocked("待定", "Your proposal is rejected.", "We have approved the grant proposal.")
        self.blocked("拒绝", "本次提案已通过。", "Your application remains pending.")
        self.blocked("有条件通过", "We have declined your application.")
        self.blocked("未通过评审", "The project has been completed.", "同意结项。", reply_matter="completion")
        self.blocked("完成", "The committee did not approve project completion.", "项目已终止。")
        self.blocked("关闭", "委员会决定终止项目。", "The project is closed.", closure_scope="funding")
        self.blocked("关闭", "The committee will terminate funding.", closure_scope="project")
        self.blocked("提醒更新", "Final notice", "最后通牒。", "The project is complete.")
        self.blocked(INTERIM, "We approved this milestone.", "The installment is on hold.")
        decision_guard.validate_body("Final notice", dict(decision="提醒更新", reminder_level="final"))

    def test_all_prepared_execution_sentences_are_consistent(self):
        for decision, fields in (
            ("通过评审", dict(milestone_id="M2")), ("未通过评审", dict(milestone_id="M2")),
            ("通过评审", dict(funding_action="defer")), ("未通过评审", dict(funding_action="decline")),
            ("未通过评审", dict(reply_matter="completion")), ("完成", {}),
            ("关闭", dict(closure_scope="project")), ("关闭", dict(closure_scope="funding")),
            ("同意拨款", dict(budget="400")), (COMBINED, dict(budget="40%")),
        ):
            row = dict(decision=decision, note="需补证", **fields)
            for lang in ("en", "zh"):
                with self.subTest(row=row, lang=lang):
                    sentence = execution_replies.fixed_decision(row, reply_options(row), lang)
                    decision_guard.validate_body(sentence, row)
                    self.blocked(INTERIM, sentence)

    def test_generated_wording_cannot_disagree_even_in_a_separate_paragraph(self):
        for decision in ("同意拨款", "未通过评审"):
            row = dict(decision=decision, budget="40%" if decision == "同意拨款" else "", note="缺少录像")
            ctx = dict(fixed_decision=execution_replies.fixed_decision(row, reply_options(row), "en"),
                       draft_situation={"recorded_decision": decision})
            plan = dict(draft_context=ctx, draft_basis=dict(resolution=row, draft_context=ctx),
                        signature="", opening="", ending="")
            with self.assertRaisesRegex(ValueError, "待核对"):
                review_basis.finish_draft(plan, "Thanks.\n\nThe milestone has passed and 80% has already been paid.", {})

    def test_comments_protect_the_sentence_and_the_adjacent_prose(self):
        fixed = "The committee has approved a disbursement of 400 USD."
        old = fixed + "\n\nPlease share the log."
        doc = dict(draft_content=old, basis=dict(resolution=dict(decision="同意拨款", budget="400"),
                                                draft_context=dict(fixed_decision=fixed)))

        def note(quote):
            start = old.index(quote)
            return dict(start_offset=start, end_offset=start+len(quote), quote=quote, body="精简")

        self.assertIsNone(comment_rewrite.usd_change(doc, dict(note("400"), body="500")))
        for quote, replacement in (("approved", "not approved"), ("approved", "declined"),
                                   ("Please share the log.", "We have already sent the funds.")):
            with self.subTest(quote=quote), self.assertRaisesRegex(ValueError, "待核对"):
                comment_rewrite.validate_replacement(doc, note(quote), replacement)
        with patch.object(comment_rewrite, "_model", return_value="M2 has passed."):
            with self.assertRaisesRegex(ValueError, "待核对"):
                comment_rewrite.rewrite(doc, note("Please share the log."))
        self.assertEqual(comment_rewrite.validate_replacement(doc, note("log"), "demo"), "demo")
        self.assertEqual(doc["draft_content"], old)

    def test_legacy_usd_exception_cannot_override_structured_installment(self):
        for decision in ("同意拨款", COMBINED):
            doc = dict(draft_content="$400", basis={"resolution": {
                "decision": decision, "weekly_phase": "in_progress", "budget": "$400"}})
            comment = dict(start_offset=0, end_offset=4, quote="$400", body="500")
            self.assertIsNone(comment_rewrite.usd_change(doc, comment))
            with self.assertRaisesRegex(ValueError, "金额"):
                comment_rewrite.validate_replacement(doc, comment, "$500", confirmed_usd=True)

    def test_vote_only_proposals_protect_the_decision_in_other_paragraphs(self):
        for outcome in ("待定", "拒绝"):
            doc = dict(draft_content="Decision.\n\nReasons.", basis={"draft_context": {
                "writing": {"outcome": outcome}, "fixed_decision": "Decision."}})
            with self.assertRaisesRegex(ValueError, "待核对"):
                decision_guard.validate_edit(doc, "Decision.\n\nWe approved your proposal.")

    def test_import_without_explicit_phase_retains_recorded_guard(self):
        doc = dict(draft_content="Please share an update.", basis={
            "draft_context": {"draft_situation": {"recorded_decision": "提醒更新"}},
            "resolution": {"decision": "提醒更新"}})
        with self.assertRaisesRegex(ValueError, "待核对"):
            decision_guard.validate_edit(doc, "Final notice")


class ClarificationFundsTests(unittest.TestCase):
    # Reduced public example from Corven (Talk 10807, floor 48).
    row = dict(decision="待补充说明", review_scene="milestone",
               note="请展示 Fiber 测试记录，说明基础设施追加费用并提供凭据。",
               request_summary="Request for the $256 hosting and infrastructure balance.")

    def test_public_questions_can_pass_generation_evidence_and_manual_edits(self):
        context = {"fixed_decision": "More information is needed."}
        basis = {"resolution": self.row, "draft_context": context}
        plan = dict(draft_context=context, draft_basis=basis, signature="", opening="", ending="")
        doc = dict(draft_content=context["fixed_decision"], basis=basis)
        for text in ("Could you explain why you need the additional $256 for hosting?",
                     "Please clarify why an additional 256 USD is needed.",
                     "Please share receipts for the $256.", "请说明为什么还需要额外的 256 美元？",
                     "Why is the additional $256 needed?", "3、为何仍需追加 256 美元？",
                     "Could you show a completed payment in the Fiber panel?",
                     "请在 Fiber 面板展示一笔已支付的测试交易。"):
            with self.subTest(text=text):
                decision_guard.validate_body(text, self.row)
                edited = doc["draft_content"] + "\n\n" + text
                decision_guard.validate_edit(doc, edited, human_edit=True)
                review_basis.check_evidence(plan, edited, {})
                self.assertTrue(context["evidence_review"]["needs_review"])

    def test_inquiry_must_match_public_source_and_is_not_a_payment_authorization(self):
        ask = "Please explain why you need an additional $256."
        for row in (dict(self.row, request_summary="Request for 256 USDT."),
                    dict(self.row, request_summary="内部备注：$256"),
                    dict(self.row, request_summary="Unrelated $256M valuation."),
                    dict(self.row, decision="通过评审", request_summary="Request for $256.")):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "金额"):
                decision_guard.validate_body(ask, row)
        for text in ("Please explain why you need an additional $2560.",
                     "Please explain why you need an additional 256 CKB.",
                     "Please share receipts for the $256 and $400.",
                     "Why was the payment of $256 approved?",
                     "Could you provide receipts for the $256 we paid?",
                     "We have completed the payment in the Fiber panel.",
                     "Could you show a completed payment in the Fiber panel and confirm receipt of payment?",
                     "Please show a completed payment in the Fiber panel. We will release your payment.",
                     "请在 Fiber 面板展示一笔已支付的测试交易，我们已支付款项。"):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "待核对"):
                decision_guard.validate_body(text, self.row)
        with self.assertRaisesRegex(ValueError, "支付"):
            decision_guard.validate_body("Could you show a completed payment in the Fiber panel?",
                                         dict(self.row, note="请说明支出。"))
