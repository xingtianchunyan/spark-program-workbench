"""Settlement report generation keeps only validated public prose from the model."""
import unittest

import test_execution_scene_drafts as fixtures
from spark_web import decision_guard, execution_decisions, legacy, review_basis, settlement


_HASH = "0x8f99" + "a" * 60
_URL = "https://explorer.nervos.org/en/transaction/" + _HASH


class SettlementReportTests(unittest.TestCase):
    def plan(self, *, paid=False, partial=False):
        decision = "部分通过并结项" if partial else "通过并结项"
        amount = "139526.75" if partial else "558107"
        note = "已核对恢复流程。"
        if paid:
            note += f"\n尾款已支付，金额 {amount} CKB，交易链接 {_URL}"
        row = dict(project="Tranfr", review_scene="final", decision=decision, weekly_phase="in_progress",
                   notice_format="report", grant_source="立项通知", grant_usd="1000", grant_ckb="697633.75",
                   paid_ckb="139526.75", reserved_ckb="0", note=note, budget="20%" if partial else "")
        options = execution_decisions.reply_options(row)
        situation = dict(recorded_decision=decision, reply_options=options,
                         conclusion=dict(label=decision, detail=f"本次新增批准 {amount} CKB"))
        ctx = dict(kind="report", draft_situation=situation, fixed_decision="Completion confirmed.")
        if paid:
            ctx["settlement_receipt"] = settlement.receipt(dict(row, **options))
        return dict(draft_basis=dict(resolution=row, draft_context=ctx), draft_context=ctx, is_pre_review=False,
                    opening="", ending="", signature="", post={"title": "Tranfr"})

    def finish(self, plan, body):
        return review_basis.finish_draft(plan, body, review_basis.generation_sources(plan))

    def test_legacy_tranfr_minutes_do_not_send_payment_data_back_to_the_report_writer(self):
        case = fixtures.SceneReplyTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        # The installment was rounded to whole CKB. The percentage is approximate.
        case.row("final", "通过并结项", project="Tranfr",
                 grant_ckb="697634", paid_ckb="139527", reserved_ckb="0", notice_format="report",
                 note=f"成功结项，80%的剩余资助已拨付，金额 558,107 CKB，交易链接 {_URL}。已核对恢复操作。")
        plan = legacy.ai_draft_plan(dict(
            meeting_id="m", topic_id="101", template="结项报告模板", knowledge_mode="off",
            resolution_index=0, resolution_fingerprint=case.f.preview()["resolution_fingerprint"]))
        sources = review_basis.generation_sources(plan)
        prompt = review_basis.annotate_prompt(plan["stages"][0]["prompt"], sources)
        self.assertIn("已核对恢复操作", prompt)
        self.assertNotRegex(prompt, "558,?107|80%|0x8f99")
        body = "## Project Overview\nRecovery workflow.\n## 5. Budget Utilization\n558,107 CKB\n[[review]]"
        report = review_basis.finish_draft(plan, body, sources)
        self.assertIn("558,107 CKB (approximately 80% of the total grant) has been disbursed", report)
        self.assertEqual(report.count(_URL), 1)

    def test_generated_money_and_review_markers_in_replaced_sections_cannot_block_or_leak(self):
        for heading in ("## Budget Utilization", "## 5. Budget Utilization", "## **5. Budget Utilization**",
                        "## 5. **Budget Utilization:**", "**Budget Utilization**",
                        "### __5) BUDGET UTILIZATION__ [[basis:G]]", "5. **Budget Utilization**"):
            with self.subTest(heading=heading):
                plan = self.plan()
                result = self.finish(plan, f"""
# Invented title 100 CKB [[review]]
## 1. Project Overview
Recovery workflow.

{heading}
558,107 CKB
The payment was sent. [[review]]
999,999 CKB
[[basis:G]]

## **6. Next Steps / Future Plans**
Documentation is public.

**7. Committee Assessment**
We reviewed the recovery workflow.
[[basis:N1]]
""")
                self.assertTrue(result.startswith("# Spark Program | Tranfr Completion Report"))
                self.assertEqual(result.count("Budget Utilization"), 1)
                self.assertEqual(result.count("558,107 CKB"), 1)
                self.assertIn("## 3. Next Steps / Future Plans\n\nDocumentation is public.", result)
                self.assertIn("## 4. Committee Assessment\n\nCompletion confirmed.", result)
                self.assertNotRegex(result, r"999,999|Invented|\[\[|payment was sent")
                evidence = plan["draft_basis"]["paragraph_evidence"]["paragraphs"]
                self.assertIn(dict(text="We reviewed the recovery workflow.", source_ids=["N1"]), evidence)

    def test_published_prose_remains_checked_outside_the_budget(self):
        for line in ("998,000 CKB", "The payment has been sent.", "[[review]]",
                     "The committee has decided to terminate the project.",
                     "The report discusses **Budget Utilization**. We paid 500 CKB."):
            for before in ("## 1. Project Overview", "## 5. Budget Utilization\n[[review]]\n## 7. Committee Assessment",
                           "**Budget Utilization**\n100 CKB\n**Next Steps / Future Plans**"):
                with self.subTest(line=line, before=before), self.assertRaisesRegex(ValueError, "草稿待核对"):
                    self.finish(self.plan(), before + "\n" + line)

    def test_no_blank_report_or_silently_removed_unrecognized_section(self):
        for body in ("## Budget Utilization\n558,107 CKB",
                     "## Budget Utilization\n558,107 CKB\n## Committee Assessment",
                     "Report text.\n## Budget Utilization\n100 CKB\n## Important Risks\nRisks.",
                     "Report text.\n## Budget Utilization\n100 CKB\n**6. Other Risks**\nRisks.",
                     "Report text.\n## Budget Utilization and Outlook\n100 CKB",
                     "Report text.\n## Budget Utilization\n## Next Steps / Future Plans [[review]]"):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "草稿待核对"):
                self.finish(self.plan(), body)

    def test_paid_receipt_is_reviewable_and_fixed_but_not_duplicated_in_model_source_index(self):
        for partial in (False, True):
            with self.subTest(partial=partial):
                plan = self.plan(paid=True, partial=partial)
                src = review_basis.generation_sources(plan)
                self.assertEqual(src["G"]["url"], _URL)
                self.assertIn("本次已支付", src["G"]["text"])
                self.assertIn(_HASH, src["G"]["text"])
                index = review_basis.annotate_prompt("Generate", src)
                self.assertIn("已核对恢复流程", index)
                self.assertNotRegex(index, "558107|139526|697633|0x8f99|已支付|20%")
                result = self.finish(plan, "## Project Overview\nRecovery workflow.\n## Budget Utilization\n500 CKB")
                funding = plan["draft_context"]["fixed_funding"]
                self.assertIn(funding, result)
                self.assertIn("has been disbursed", funding)
                self.assertIn(_URL, funding)
                self.assertIn("20% of the total grant" if partial else "80% of the total grant", funding)
                self.assertNotIn("500 CKB", result)
                evidence = plan["draft_basis"]["paragraph_evidence"]
                self.assertEqual(evidence["sources"]["G"]["url"], _URL)
                self.assertIn(dict(text=funding, source_ids=["G"]), evidence["paragraphs"])
                with self.assertRaisesRegex(ValueError, "草稿待核对"):
                    decision_guard.validate_edit(dict(draft_content=result, basis=plan["draft_basis"]),
                                                 result.replace(funding, "The grant was sent."))

    def test_milestone_reports_do_not_bypass_checks(self):
        plan = self.plan()
        plan["draft_basis"]["resolution"] = dict(review_scene="milestone", decision="通过评审")
        with self.assertRaisesRegex(ValueError, "草稿待核对"):
            self.finish(plan, "## Budget Utilization\n500 CKB")
