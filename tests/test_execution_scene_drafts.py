"""Replay confirmed execution scenarios offline, without changing production records."""
import unittest
from unittest.mock import patch

import test_execution_drafts as base
from spark_web import decision_guard, draft_situations, legacy, meeting_drafts, review_basis
from spark_web.execution_scenes import SCENES
from spark_web.execution_signals import applicant_text, request_digest


class SceneReplyTests(unittest.TestCase):
    def setUp(self):
        self.f = base.ExecutionDraftTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.f.topic["post_stream"] = {"posts": [
            dict(post_number=1, username="alice", cooked="Proposal"),
            dict(post_number=8, username="alice", cooked="M2 delivery ready for review."),
            dict(post_number=9, username="alice", cooked="Just a thank-you message."),
        ]}
        no_rate = patch.object(legacy, "get_ckb_usd_rate", side_effect=AssertionError)
        no_rate.start()
        self.addCleanup(no_rate.stop)

    def row(self, scene, decision, **values):
        fields = dict(project="Example", decision=decision, weekly_phase="in_progress", review_scene=scene,
                      main_post_url="https://talk.nervos.org/t/101", request_floor="8",
                      request_summary="提交演示", note="已核对项目材料。", internal_note="SECRET_COMMENT")
        if decision in ("关停并部分拨款", "部分通过并结项", "通过并结项") or values.get("funding_action") == "approve":
            fields.update(grant_usd="1000", grant_ckb="500000", grant_source="SECRET_REFERENCE",
                          paid_ckb="300000", reserved_ckb="50000")
            if decision != "通过并结项":
                fields["budget"] = "20%"
        fields.update(values)
        self.f.row.clear()
        self.f.row.update(fields)

    def finish(self, plan, body="The demonstration was recorded.\n[[basis:N1]]"):
        sources = review_basis.generation_sources(plan)
        prompt = str(plan["stages"]) + str(sources) + str(plan["draft_context"]["draft_situation"])
        self.assertNotRegex(prompt, "SECRET_|PRIVATE_OPINION|Just a thank-you message")
        self.assertIn("M2 delivery ready", sources["F"]["text"])
        return review_basis.finish_draft(plan, body, sources)

    def test_all_routes_both_review_stages_and_regular_updates(self):
        routes = {
            "progress": ["周报互动-鼓励", "周报互动-轻柔提醒", "进展 · 日常回应", "", "关闭 · 简短通知"],
            "milestone": ["里程碑 · 通过评审", "里程碑 · 待补材料", "关停 · 酌情拨款", "关停 · 不再拨款"],
            "final": ["结项 · 确认完成", "结项 · 部分验收", "结项 · 待补材料", "关停 · 酌情拨款", "关停 · 不再拨款"],
        }
        for scene, decisions in SCENES.items():
            for decision, template in zip(decisions, routes[scene], strict=True):
                with self.subTest(scene=scene, decision=decision):
                    self.row(scene, decision)
                    if not template:
                        self.assertEqual(self.f.preview()["action"], "skip")
                        continue
                    plan = self.f.generate()
                    self.assertEqual(plan["template_name"], template)
                    text = self.finish(plan)
                    category = draft_situations.review_category(plan["draft_basis"], template)["id"]
                    if decision.startswith("关停"):
                        self.assertIn("terminate the project", text)
                        self.assertIn("No further funding", text)
                        self.assertNotIn("approved the project’s completion", text)
                        self.assertEqual(category, "closed")
                    if decision == "待补充说明":
                        self.assertIn("we’d like to clarify", text)
                        self.assertNotRegex(text, "rejected|failed|terminated|approved")
                        self.assertEqual(category, "deferred")
                    if decision.endswith("结项"):
                        self.assertEqual(category, "completed")

    def test_reminder_type_and_explicit_floor(self):
        self.row("progress", "提醒更新")
        for level, template in [("first", "进展 · 首次更新提醒"), ("strong", "周报互动-压力提醒"),
                                ("final", "周报互动-最后通牒")]:
            plan = self.f.generate(reminder_level=level)
            self.assertEqual(plan["template_name"], template)
            self.finish(plan)
        self.f.topic["post_stream"]["posts"][1]["username"] = "third_party"
        self.assertEqual(self.f.preview()["action"], "blocked")

    def test_meternet_stage_and_follow_up_do_not_change_the_funding_base(self):
        self.row("milestone", "通过评审", project="MeterNet", milestone_id="M2", note="", follow_up="M3 提供讲解视频。",
                 funding_action="approve", budget="40%", paid_ckb="100000")
        plan = self.f.generate()
        self.assertIn("M3 提供讲解视频", plan["stages"][0]["prompt"])
        text = self.finish(plan, "Please include a walkthrough video for M3.\n[[basis:T1]]")
        self.assertIn("accepted the deliverables for M2", text)
        self.assertIn("200,000 CKB (40% of the total grant)", text)
        self.assertNotIn("paid", text)
        self.assertIn("M3", text)
        self.assertIn("T1", plan["draft_basis"]["paragraph_evidence"]["sources"])
        for body in ("The committee approves 40% of the remaining grant.", "本次批准拨款为剩余资金的 40%。"):
            with self.assertRaisesRegex(ValueError, "立项总额"):
                self.finish(plan, body)
        self.row("milestone", "通过评审", milestone_id="M2", note="")
        plan = self.f.generate()
        self.assertFalse(plan["stages"])
        self.assertNotRegex(self.finish(plan, ""), r"CKB|%|payment|installment")

    def test_same_floor_edit_stops_draft_until_the_request_is_verified_again(self):
        post = self.f.topic["post_stream"]["posts"][1]
        post["cooked"] += '<blockquote>UNRELATED</blockquote><a href="https://example.org/v1">Demo</a>'
        self.row("milestone", "待补充说明", request_hash=request_digest(applicant_text(post)))
        plan = self.f.generate()
        original = plan["draft_context"]["materials"]["applicant_reply"]["text"]
        self.assertIn("https://example.org/v1", original)
        self.assertNotIn("UNRELATED", original)
        self.assertNotIn("https://example.org/v1", str(plan["stages"]))
        post["cooked"] = post["cooked"].replace("/v1", "/v2")
        self.assertEqual(self.f.preview()["action"], "blocked")
        del self.f.topic["post_stream"]["posts"][1]
        self.assertEqual(self.f.preview()["action"], "blocked")

    def test_tranfr_final_confirmation_and_report_are_independent(self):
        self.row("final", "通过并结项", project="Tranfr", checklist="已核对恢复操作。", notice_format="short")
        short = self.f.generate()
        self.assertFalse(short["stages"])
        text = self.finish(short, "A spurious addition.")
        self.assertIn("final payment of 150,000 CKB", text)
        self.assertIn("50,000 CKB remains outstanding", text)
        self.assertNotRegex(text, "spurious|report|has been paid")
        preview = meeting_drafts.plan_meeting_drafts(
            self.f.meeting, templates=legacy.merged_templates(), topic_loader=lambda _: self.f.topic,
            post_matcher=self.fail, notice_format="report")["items"][0]
        self.assertEqual(preview["notice_format"], "report")
        report = legacy.ai_draft_plan(dict(
            meeting_id="m", topic_id="101", resolution_index=0, resolution_fingerprint=preview["resolution_fingerprint"],
            template=preview["template"], notice_format="report", knowledge_mode="off"))
        self.assertEqual(report["draft_basis"]["resolution"], self.f.row)
        self.assertEqual(self.f.row["notice_format"], "short")
        self.assertIn("已核对恢复操作", report["stages"][0]["prompt"])
        doc = self.finish(report, "# Untrusted title\n\n## 2. Deliverables Checklist\n\nRecovery flow.\n[[basis:V1]]"
                                 "\n\n## 7. Committee Assessment\n\nWe reviewed the recovery demo.\n[[basis:N1]]")
        self.assertTrue(doc.startswith("# Spark Program | Tranfr Completion Report"))
        self.assertEqual([line for line in doc.splitlines() if line.startswith("## ")],
                         ["## 1. Deliverables Checklist", "## 2. Budget Utilization", "## 3. Committee Assessment"])
        self.assertLess(doc.index("Deliverables Checklist"), doc.index("Budget Utilization"))
        self.assertLess(doc.index("Budget Utilization"), doc.index("Committee Assessment"))
        self.assertIn("fixed at 500,000 CKB", doc)
        self.assertIn("a final payment of 150,000 CKB in this review", doc)
        self.assertNotRegex(doc, r"\[\[|Untrusted title|Hi @|Best,")
        for before, after in [("500,000", "500,001"), ("approved the project", "rejected the project")]:
            with self.assertRaisesRegex(ValueError, "待核对"):
                decision_guard.validate_edit(dict(draft_content=doc, basis=report["draft_basis"]), doc.replace(before, after))

    def test_partial_completion_and_termination_same_amount_opposite_outcomes(self):
        self.row("final", "部分通过并结项")
        complete = self.finish(self.f.generate())
        self.row("final", "关停并部分拨款")
        stopped = self.finish(self.f.generate())
        self.assertIn("100,000 CKB", complete)
        self.assertIn("100,000 CKB", stopped)
        self.assertIn("accepted portion", complete)
        self.assertIn("discretionary payment", stopped)
        self.assertNotRegex(complete, "terminated|discretionary")
        self.assertNotIn("accepted portion", stopped)

    def test_different_decision_or_terms_never_enter_ai_or_edits(self):
        for scene, decision, forbidden in [
                ("final", "待补充说明", "The project has been completed."),
                ("final", "关停并部分拨款", "All deliverables are complete."),
                ("milestone", "通过评审", "We approved the payment."),
                ("milestone", "关停且不再拨款", "We have already sent the funds."),
                ("progress", "回应问题", "The committee approved a disbursement of 200 CKB.")]:
            with self.subTest(decision=decision):
                self.row(scene, decision)
                plan = self.f.generate()
                with self.assertRaisesRegex(ValueError, "待核对"):
                    self.finish(plan, forbidden)
                clean = self.finish(plan)
                with self.assertRaisesRegex(ValueError, "待核对"):
                    decision_guard.validate_edit(dict(draft_content=clean, basis=plan["draft_basis"]),
                                                 clean + "\n\n" + forbidden)

    def test_fully_covered_grants_not_reapproved(self):
        self.row("final", "通过并结项", paid_ckb="500000", reserved_ckb="0")
        text = self.finish(self.f.generate(), "")
        self.assertIn("No grant balance remains", text)
        self.assertNotIn("0 CKB", text)
