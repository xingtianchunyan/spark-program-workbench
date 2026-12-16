"""A proposal, milestone, installment and transfer have distinct public meanings."""
from unittest.mock import patch
import unittest

import test_execution_drafts as base
import test_execution_weekly_api as weekly
from spark_web import approval_notice, execution_replies, legacy, review_basis
from spark_web.execution_decisions import COMBINED


class PublicReplyTests(unittest.TestCase):
    def setUp(self):
        self.f = base.ExecutionDraftTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.tracker = legacy.tracker_module()
        for name in ("结项报告模板", "关停通知"):
            self.f.tracker.TEMPLATES[name] = dict(template=name)

    def finish(self, plan, body):
        return review_basis.finish_draft(plan, body, review_basis.generation_sources(plan))

    def test_approval_and_transfer_are_separate_with_exact_evidence(self):
        for decision, amount, printed in [("同意拨款", "$400", "400 USD"),
                                           ("同意拨款", "250.25 USD", "250.25 USD"),
                                           (COMBINED, "40％", "40%")]:
            with self.subTest(decision=decision, amount=amount):
                plan = self.f.generate(decision=decision, budget=amount, note="",
                                       milestone_id="M2" if decision == COMBINED else "")
                self.assertFalse(plan["stages"])
                line = plan["draft_context"]["fixed_decision"]
                text = self.finish(plan, "")
                self.assertEqual(text.count(printed), 1)
                self.assertNotRegex(text.lower(), "paid|sent|issued|transfer|received")
                self.assertEqual("M2" in text, decision == COMBINED)
                evidence = plan["draft_basis"]["paragraph_evidence"]
                self.assertIn(dict(text=line, source_ids=["D"]), evidence["paragraphs"])
                self.assertIn(amount, evidence["sources"]["D"]["text"])

    def test_explicit_milestone_and_deferred_funding_have_independent_outcomes(self):
        plan = self.f.generate(decision="通过评审", funding_action="defer",
                               milestone_id="M3", note="请补充发票后再核对资金申请")
        prompt = plan["stages"][0]["prompt"]
        self.assertNotIn("still needs [evidence]", prompt)
        self.assertNotIn("holding [installment]", prompt)
        text = self.finish(plan, "Please provide an invoice.\n[[basis:N1]]")
        self.assertIn("approved the deliverables for M3", text)
        self.assertIn("deferred its decision", text)
        self.assertNotIn("approved the requested installment", text)
        self.assertEqual(text.count("Please provide an invoice."), 1)
        self.assertIn("暂缓", plan["draft_basis"]["paragraph_evidence"]["sources"]["D"]["text"])
        self.assertNotIn("[[", text)

    def test_missing_reasons_or_reversed_result_require_review(self):
        for fields, forbidden in [
                (dict(decision="未通过评审"), "The milestone has passed."),
                (dict(decision="通过评审", funding_action="defer"), "The payment has been approved."),
                (dict(decision="未通过评审", reply_matter="funding", funding_action="decline"),
                 "We approved the payment."),
                (dict(decision="未通过评审", reply_matter="completion"), "The project is closed.")]:
            with self.subTest(fields=fields):
                self.f.row.update(reply_matter="", funding_action="")
                plan = self.f.generate(note="请补充验证视频", **fields)
                for body in ("[[decision_only]]", "[[review]]", forbidden, plan["draft_context"]["fixed_decision"]):
                    with self.assertRaisesRegex(ValueError, "待核对"):
                        self.finish(plan, body)

    def test_pure_funding_or_daily_update_does_not_announce_failed_review(self):
        for fields, label in [
            (dict(decision="未通过评审", reply_matter="funding", funding_action="defer"), "暂缓拨款"),
            (dict(decision="未通过评审", reply_matter="funding", funding_action="decline"), "本期不予拨款"),
            (dict(decision="未通过评审", reply_matter="completion", funding_action=""), "结项待补材料"),
            (dict(decision="提醒更新", reply_matter="progress"), "日常进展回应"),
        ]:
            plan = self.f.generate(note="请提供试点记录", **fields)
            self.assertIn(label, plan["stages"][0]["prompt"])
            self.assertIn(label, review_basis.generation_sources(plan)["D"]["text"])
            self.assertNotIn("未通过评审", plan["stages"][0]["prompt"])
            text = self.finish(plan, "Please share the pilot results.")
            self.assertNotIn("milestone", text)
            self.assertEqual(self.f.row, plan["draft_basis"]["resolution"])

    def test_short_closure_and_public_report_keep_the_confirmed_scope(self):
        plan = self.f.generate(decision="关闭", closure_scope="funding", note="此前曾提醒更新")
        text = self.finish(plan, "The requested records are still missing.")
        self.assertIn("discontinue funding", text)
        self.assertNotIn("close this project", text)
        plan = self.f.generate(decision="关闭", closure_scope="funding", notice_format="report")
        text = self.finish(plan, "# 项目通告\n\n## 说明\n尚未提交所需资料。")
        self.assertTrue(text.startswith("# 项目通告\n\n委员会决定终止对该项目的资助。\n\n## 说明"))
        with self.assertRaisesRegex(ValueError, "待核对"):
            self.finish(plan, "# 项目通告")

    def test_generated_grant_scope_cannot_replace_the_decision(self):
        terms = dict(scope="交付文档", conditional=True, confirmed=True, language="en")
        self.assertEqual(approval_notice._scope(terms, "Deliver the documentation."), "Deliver the documentation.")
        for text in ("The funds have already been released.", "Your application remains pending.",
                     "Your milestone has passed."):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "待核对"):
                approval_notice._scope(terms, text)

    def test_legacy_pending_history_and_custom_template_language(self):
        old = legacy.draft_templates.PROPOSAL_PENDING_LEGACY
        posts = [{"post_number": 1, "username": "alice", "cooked": "Demo"},
                 {"post_number": 2, "username": "xingtianchunyan", "cooked": old}]
        history = legacy.draft_templates.reply_history({"post_stream": {"posts": posts}}, legacy.COMMITTEE_MEMBERS)
        self.assertEqual(history["pending_posts"], [2])
        self.assertEqual(legacy.draft_templates.PROPOSAL_PENDING_AGAIN, "Your proposal remains **Pending**.")
        templates = legacy.merged_templates()
        self.assertTrue(all(templates[key]["minutes_template"] for key in execution_replies.TEMPLATES))
        key = "里程碑 · 通过评审"
        templates[key]["structure"]["opening"] = "zh"
        with patch.object(legacy, "merged_templates", return_value=templates):
            plan = self.f.generate(note="", milestone_id="M3")
        self.assertIn("里程碑 M3", self.finish(plan, ""))
        self.assertNotIn("approved", plan["draft_context"]["fixed_decision"])


class ExecutionQueueTests(unittest.TestCase):
    def setUp(self):
        self.f = weekly.ExecutionWeeklyApi()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_wrong_amount_and_transfer_block_insertion_then_valid_retry_succeeds(self):
        f, api = self.f, weekly.api
        f.fixture.vote("601", "通过", "核对本期")
        f.send("同意拨款", budget="40%", note="已核对第二期材料")
        request = f.fixture.plan(f.row())
        for wrong in ["The milestone has passed and 80% has already been paid.",
                      "[[closing]] The committee has approved an 80% installment."]:
            with patch.object(f.fixture.app.tracker, "call_ai_api", return_value=(wrong, None)):
                code, reply = f.fixture.call(api.DRAFT, request)
            self.assertEqual(code, 400, reply)
            self.assertIn("待核对", reply["error"])
            self.assertTrue(f.row()["selectable"])
        code, reply = f.fixture.call(api.DRAFT, request)
        self.assertEqual(code, 200, reply)
        doc = f.fixture.store.review_document(reply["draft_id"])
        self.assertIn("40%", doc["basis"]["draft_context"]["fixed_decision"])
        self.assertFalse(f.row()["selectable"])

    def test_no_reason_needed_uses_no_model_and_does_not_issue_transfer(self):
        f = self.f
        f.fixture.vote("601", "通过")
        f.send(COMBINED, milestone_id="M2", budget="40%", note="")
        code, reply = f.fixture.call(weekly.api.DRAFT, f.fixture.plan(f.row()))
        self.assertEqual(code, 200, reply)
        self.assertFalse(f.fixture.app.ai_calls)
        self.assertIn("M2", reply["content"])
        self.assertIn("40%", reply["content"])
        self.assertNotIn("paid", reply["content"])
