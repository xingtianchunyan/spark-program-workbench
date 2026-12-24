"""Partial completion notices use confirmed instructions, never votes or edited payments."""
import unittest

from spark_web import completion_prose, decision_guard, execution_decisions, execution_replies
import test_completion_notice as notices
from test_final_receipts import TX


NOTE = "建议认可技术部分，要求修正 H3 的验收结论并补充资金使用明细。"
OLD = dict(project="MeterNet", decision="部分通过并结项", review_scene="final", weekly_phase="in_progress",
           grant_ckb="580700", grant_usd="680", paid_ckb="348420", reserved_ckb="0", grant_source="立项第 4 楼",
           funding_action="approve", budget="192", settlement_status="approved", note=NOTE)
NEW = dict(OLD, settlement_basis="total", settlement_input="600", settlement_condition="after",
           follow_up="修正 H3 的验收结论并补充资金使用明细")


class CompletionProseTests(unittest.TestCase):
    def render(self, row):
        case = notices.CompletionNoticeTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case.render(**execution_decisions.check_record(row))

    def test_legacy_notice_and_edited_resolution_have_the_same_explanation_and_ledger(self):
        for row, key in ((OLD, "N1"), (NEW, "T1")):
            with self.subTest(key=key):
                body, basis = self.render(row)
                context = basis["draft_context"]
                fixed = context["fixed_decision"]
                self.assertIn("No further development is required.", fixed)
                self.assertIn("report corrections after closure", fixed)
                self.assertIn("approved a final payment of 163,962.35294117 CKB (192 USD)", fixed)
                self.assertNotRegex(body, r"No further work|has been disbursed|600 USD|confirm receipt|[\u4e00-\u9fff]")
                detail = next(p for p in basis["paragraph_evidence"]["paragraphs"] if "H3" in p["text"])
                self.assertEqual(detail["source_ids"], [key])
                self.assertIn("breakdown of how the funds were used", detail["text"])
                self.assertNotIn(detail["text"], fixed)
                self.assertIn(detail["text"], body)
                self.assertEqual("settlement_condition" in basis["resolution"], row is NEW)
                document = dict(basis=basis, draft_content=body)
                edited = body.replace("revise the assessment", "correct the assessment")
                decision_guard.validate_edit(document, edited)
                for target in ("163,962.35294117", "192 USD", "after closure", "approved a final payment"):
                    with self.assertRaises(ValueError):
                        decision_guard.validate_edit(document, edited.replace(target, "other"), human_edit=True)

    def test_legacy_instructions_require_explicit_public_mandate(self):
        for note in ("建议修正 H3 的验收结论并补充资金使用明细。", "不要求补充资金使用明细。",
                     "可选，要求修正 H3。", "是否要求修正 H3？", "委员原话：“要求修正 H3”。",
                     "按技术部分验收。\n内部备注：要求修正 H3 的验收结论并补充资金使用明细。"):
            with self.subTest(note=note):
                body, _ = self.render(dict(OLD, note=note, internal_note=NOTE, checklist=NOTE))
                self.assertNotRegex(body, "H3|corrections|breakdown")
        body, _ = self.render(dict(OLD, note=NOTE + "若有必要，要求修正 H9。"))
        self.assertIn("H3", body)
        self.assertNotIn("H9", body)

    def test_custom_follow_up_is_not_copied_to_english(self):
        body, _ = self.render(dict(NEW, follow_up="更正附录中的版本号\n内部备注：修正 H4。"))
        self.assertIn("report corrections after closure", body)
        self.assertNotRegex(body, r"[\u4e00-\u9fff]|H3|H4|breakdown")
        body, _ = self.render(dict(NEW, follow_up="修正 H8 验收记录。仅供内部：补充资金使用明细"))
        self.assertIn("H8", body)
        self.assertNotRegex(body, r"H3|breakdown")

    def test_conditions_that_would_delay_or_reverse_the_outcome_are_blocked(self):
        for note in ("先补再付", "先补齐再决定是否结项", "未补正报告不得发放尾款",
                     "补正报告后再支付尾款。", "补齐报告才能结项", "付款前必须修正 H3。",
                     "Please submit the corrections before the final payment.",
                     "Payment is conditional on revisions.", "We will pay after the report is corrected."):
            with self.subTest(note=note):
                with self.assertRaisesRegex(ValueError, "付款条件"):
                    execution_decisions.check_record(dict(OLD, note=note))
                with self.assertRaisesRegex(ValueError, "付款条件"):
                    execution_replies.fixed_decision(dict(NEW, follow_up=note),
                                                     execution_decisions.reply_options(NEW), "en")
        for changes in (dict(settlement_condition="none"), dict(follow_up="建议补充资金使用明细"),
                        dict(follow_up="内部备注：要求修正 H3。")):
            with self.assertRaises(ValueError):
                execution_decisions.check_record(dict(NEW, **changes))
        execution_decisions.check_record(dict(NEW, follow_up="请在结项后补正报告，不影响付款。"))
        execution_decisions.check_record(dict(NEW, note="报告补正不作为付款条件。"))

    def test_report_and_short_reply_agree_and_an_old_notice_can_be_repaired(self):
        for zh in (True, False):
            lang = "zh" if zh else "en"
            options = execution_decisions.reply_options(OLD)
            report = execution_replies.fixed_decision(OLD, dict(options, notice_format="report"), lang)
            self.assertIn("结项后补正报告" if zh else "correct the report after closure", report)
            self.assertFalse(completion_prose.equivalents(report))
            old = execution_replies.completion_notice("MeterNet", "163,962.35294117 CKB", TX,
                                                       partial=True, zh=zh, pending="18 CKB")
            old = old.replace("No further development is required.", "No further work is required.")
            self.assertTrue(completion_prose.requires_regeneration(OLD, old))
            repaired, = completion_prose.repair_options(OLD, old)
            self.assertEqual(old.split("\n\n")[1:], repaired.split("\n\n")[1:])
            self.assertFalse(completion_prose.requires_regeneration(OLD, repaired))
            self.assertFalse(completion_prose.repair_options(dict(OLD, note="已验收"), old))
            self.assertFalse(completion_prose.repair_options(dict(OLD, note="先补再付"), old))
            for full in (False, True):
                fixed = execution_replies.completion_notice("Example", "15 CKB", TX, partial=not full, zh=zh)
                alternate, = completion_prose.equivalents(fixed)
                self.assertNotEqual(alternate, fixed)
                self.assertEqual(completion_prose.equivalents(alternate), (fixed,))
                self.assertEqual(fixed.split("\n\n")[1:], alternate.split("\n\n")[1:])
