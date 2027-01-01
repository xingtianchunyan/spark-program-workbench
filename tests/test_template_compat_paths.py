"""Verify saved shared rules through the weekly planner and the actual generation path."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_execution_scene_drafts as scenes
import test_meeting_draft_api as api
from spark_web import legacy, mcp_weekly, role_reply_templates


class TemplateCompatibilityTests(unittest.TestCase):
    def setUp(self):
        # Reuse offline forum and funding fixtures but exercise real JSON round trips.
        read = legacy.load_data
        self.scene = scenes.SceneReplyTests()
        self.addCleanup(self.scene.doCleanups)
        self.scene.setUp()
        self.f = self.scene.f
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key, value in (("DATA_PATH", Path(tmp.name) / "state.json"), ("load_data", read)):
            replacement = patch.object(legacy, key, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.old = {"私人回复": "Legacy personal text",
                    "周报互动-压力提醒": {"template": "Legacy reminder wording"}}
        legacy.save_data(dict(templates=self.old, meetings=[self.f.meeting]))

    def save_reasons(self, key, text):
        template = legacy.merged_templates()[key]
        structure = deepcopy(template["structure"])
        structure["sections"]["reasons"] = text
        legacy.save_template(key, key, template["desc"], template["source_text"], structure)

    def test_templates_work_without_desktop_catalog(self):
        with patch.object(legacy, "tracker_module", side_effect=ImportError):
            templates = legacy.merged_templates()
        self.assertEqual(sum(t["template_group"] == "core" for t in templates.values()), 10)
        for key in ("里程碑评审", "打款通知", "结项报告模板", "立项 · 通过"):
            self.assertEqual(templates[key]["template_group"], "core")
        self.assertEqual(templates["私人回复"]["template"], self.old["私人回复"])

    def test_existing_text_override_survives_unrelated_edit_and_reload(self):
        self.save_reasons("里程碑评审", "CHECK_MILESTONE")
        legacy.save_tone("Please keep it brief.")
        self.assertEqual(legacy.load_data()["templates"], self.old)
        self.assertEqual(legacy.merged_templates()["里程碑评审"]["structure"]["sections"]["reasons"],
                         "CHECK_MILESTONE")
        self.scene.row("progress", "提醒更新", reminder_level="strong")
        self.assertIn("Legacy reminder wording", self.generate()["stages"][0]["prompt"])

    def test_reverting_core_edit_restores_old_variant_without_copying_mild_reminder(self):
        key = "周报互动-轻柔提醒"
        default = legacy.merged_templates()[key]["structure"]["sections"]["reasons"]
        self.scene.row("progress", "提醒更新", reminder_level="strong")
        baseline = self.generate()["stages"][0]["prompt"]
        self.save_reasons(key, "SHARED_REMINDER")
        self.assertIn("SHARED_REMINDER", self.generate()["stages"][0]["prompt"])
        self.save_reasons(key, default)
        self.assertEqual(self.generate()["stages"][0]["prompt"], baseline)

    def generate(self, requested=None):
        data = legacy.load_data()
        data["meetings"] = [self.f.meeting]
        legacy.save_data(data)
        preview = self.f.preview()
        self.assertTrue(preview["selected"], preview)
        plan = legacy.ai_draft_plan(dict(meeting_id="m", topic_id="101", resolution_index=0,
                                         resolution_fingerprint=preview["resolution_fingerprint"],
                                         template=requested or preview["template"], knowledge_mode="off"),
                                    forum_username="xingtianchunyan", committee_opinions=self.f.votes)
        # MCP and a persisted draft must continue to identify the actual scenario.
        mcp_row = dict(self.f.row, key="row", revision="r1", round="1", status="可起草",
                       past_round=False, selectable=True, source="manual", reason="",
                       budget=self.f.row.get("budget", ""))
        item = mcp_weekly._item("2026-12-09", mcp_row, {})
        self.assertEqual(item["suggested_template"], preview["template"])
        self.assertEqual(plan["template_name"], preview["template"])
        self.assertEqual(plan["draft_context"]["selected_template"], preview["template"])
        self.assertEqual(plan["draft_basis"]["resolution"], self.f.row)
        return plan

    def test_shared_rules_reach_the_prompt_without_changing_the_recorded_outcome(self):
        rules = {"周报互动-轻柔提醒": "RULE_REMIND", "里程碑评审": "RULE_MILESTONE",
                 "关闭 · 简短通知": "RULE_CLOSE"}
        for key, text in rules.items():
            self.save_reasons(key, text)
        for scene, decision, level, core in [
                *(("progress", "提醒更新", level, "周报互动-轻柔提醒")
                  for level in ("first", "gentle", "strong", "final")),
                ("milestone", "待补充说明", "", "里程碑评审"),
                ("final", "待补充说明", "", "里程碑评审"),
                ("milestone", "通过评审", "", "里程碑评审"),
                ("progress", "关停项目", "", "关闭 · 简短通知"),
                ("milestone", "关停并部分拨款", "", "关闭 · 简短通知"),
                ("final", "关停且不再拨款", "", "关闭 · 简短通知")]:
            with self.subTest(scene=scene, decision=decision, level=level):
                self.scene.row(scene, decision, **({"reminder_level": level} if level else {}))
                plan = self.generate()
                prompt = plan["stages"][0]["prompt"]
                for key, marker in rules.items():
                    self.assertEqual(marker in prompt, key == core)
                if decision == "关停并部分拨款":
                    self.assertIn("100,000 CKB", plan["draft_context"]["fixed_decision"])
        self.assertEqual(legacy.load_data()["templates"], self.old)

    def test_manual_choice_of_core_still_uses_the_exact_variant_from_minutes(self):
        for scene, decision, core in [("progress", "提醒更新", "周报互动-轻柔提醒"),
                                      ("milestone", "待补充说明", "里程碑评审"),
                                      ("final", "关停并部分拨款", "关闭 · 简短通知")]:
            with self.subTest(core=core):
                self.scene.row(scene, decision, **({"reminder_level": "first"} if scene == "progress" else {}))
                self.assertNotEqual(self.generate(requested=core)["template_name"], core)


class TemplateCompatibilityApiTests(unittest.TestCase):
    def setUp(self):
        self.api = api.MeetingDraftApiTests()
        self.api.setUp()
        self.addCleanup(self.api.tearDown)

    def test_wholesale_template_replacement_cannot_bypass_editor(self):
        for name in ("templates", "core_templates"):
            with self.subTest(section=name), patch.object(legacy, "save_data") as save:
                status, result = self.api.call("/api/legacy/section", {"section": name, "value": {}})
                self.assertEqual(status, 400, result)
                save.assert_not_called()

    def test_auto_payment_with_personal_route_uses_shared_receipt_and_verified_transaction(self):
        key = "打款通知"
        receipt = "Kindly confirm receipt."
        item = self.api.call("/api/templates")[1]["templates"][key]
        item["structure"]["sections"]["format"] = receipt
        with patch.object(legacy, "save_data", side_effect=self.api.data.update):
            status, result = self.api.call("/api/templates/save", dict(
                name=key, original=key, template=item["source_text"], structure=item["structure"]))
        self.assertEqual(status, 200, result)
        tx = "0x" + "a3" * 32
        week = "2026-12-09"
        self.api.store.save_meeting_opinion("101", week, "hanssen", "", f"第二笔已打款 45,000 CKB。交易哈希：{tx}")
        status, result = self.api.call("/api/ai/draft", dict(
            topic_id="101", opinion_week=week, template=role_reply_templates.AUTO_TEMPLATE))
        self.assertEqual(status, 200, result)
        draft = self.api.store.review_document(result["draft_id"])
        self.assertIn("已打款与查收", draft["template"])
        self.assertIn(receipt, draft["draft_content"])
        self.assertIn("45,000 CKB", draft["draft_content"])
        self.assertIn("https://explorer.nervos.org/en/transaction/" + tx, draft["draft_content"])
        self.assertFalse(self.api.ai_calls)

    def test_regenerating_a_saved_partial_acceptance_keeps_both_ids_and_the_report(self):
        legacy.fetch_topic.side_effect = lambda _: dict(
            id=101, title="Example", tags=["In-Progress"],
            post_stream=dict(posts=[dict(username="alice", post_number=1, cooked="Recovery")]))
        self.api.meeting["resolutions"] = [dict(
            project="Example", decision="部分通过并结项", weekly_phase="in_progress", review_scene="final",
            main_post_url="https://talk.nervos.org/t/101", note="已核对项目材料。", checklist="恢复功能缺少文件",
            grant_usd="1000", grant_ckb="500000", grant_source="立项", paid_ckb="300000",
            reserved_ckb="50000", budget="20%")]
        payload = self.api.draft_payload(self.api.plan()["items"][0])
        self.assertEqual(payload["template"], "结项 · 部分验收")
        status, result = self.api.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, result)
        store = self.api.store
        short = store.review_document(result["draft_id"])
        self.assertEqual(len(store.review_drafts()), 1)
        self.api.data["core_templates"] = {"结项报告模板": {"fields": {"format": "报告语言：英文"}}}
        status, separate = self.api.call("/api/ai/draft", dict(payload, template="结项报告模板"))
        self.assertEqual(status, 200, separate)
        report = store.review_document(separate["draft_id"])
        self.assertEqual(short["template"], "结项 · 部分验收")
        self.assertEqual(report["template"], "结项报告模板")
        status, choices = self.api.call("/api/ai/drafts/choices", payload)
        self.assertEqual(status, 200, choices)
        self.assertEqual([d["notice_format"] for d in choices["drafts"]], ["short", "report"])
        for target, other in [(short, report), (report, short)]:
            status, conflict = self.api.call("/api/ai/draft", dict(
                payload, template=other["template"], target_id=target["id"], target_revision=target["revision"]))
            self.assertEqual(status, 409, conflict)
            self.assertEqual(store.review_document(target["id"])["revision"], target["revision"])
        status, result = self.api.call("/api/ai/draft", dict(
            payload, template="结项 · 确认完成", target_id=short["id"], target_revision=short["revision"]))
        self.assertEqual(status, 200, result)
        updated = store.review_document(short["id"])
        self.assertEqual(updated["template"], short["template"])
        self.assertIn("100,000 CKB", updated["draft_content"])
        self.assertEqual(store.review_document(report["id"])["revision"], report["revision"])
        self.assertEqual(len(store.review_drafts()), 2)
