"""Editable profiles retain the task-specific routes and verified financial text."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import test_execution_scene_drafts as scenes
from spark_web import approval_notice, data_export, first_payment, legacy, meeting_drafts, review_basis
from spark_web import role_reply_templates, template_catalog as catalog


def edit(name, *, language=None, **sections):
    item = legacy.merged_templates()[name]
    structure = deepcopy(item["structure"])
    structure["sections"].update(sections)
    if language:
        structure["opening"] = language
    return legacy.save_template(name, name, item["desc"], item["source_text"], structure)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        setting = patch.object(legacy, "DATA_PATH", self.directory / "spark_task_data.json")
        setting.start()
        self.addCleanup(setting.stop)

    def test_ten_profiles_and_distinct_archive_and_personal_names(self):
        legacy.save_data({"templates": {"旧文": "template", "空白": ""}})
        items = legacy.merged_templates()
        core = sorted((v for v in items.values() if v["template_group"] == "core"), key=lambda v: v["order"])
        self.assertEqual([v["display_name"] for v in core],
                         ["立项通过通知", "待定及补充说明", "拒绝通知", "进展回应与鼓励", "更新提醒",
                          "交付评审回复", "实际拨款通知", "结项确认通知", "正式结项报告", "项目关停通知"])
        self.assertEqual([v["category"] for v in core],
                         ["立项前"] * 3 + ["日常跟进"] * 2 + ["交付评审", "资金"] + ["项目结束"] * 3)
        self.assertEqual(items["旧文"]["template_group"], "other")
        self.assertTrue(items["空白"]["can_edit"])
        self.assertFalse(items["空白"]["can_select"])
        self.assertFalse(items["空白"]["can_batch_select"])
        for name in role_reply_templates.library():
            expected = "archive" if name == "角色 · xingtianchunyan · 执行 · 已打款与查收" else "personal"
            self.assertEqual(items[name]["template_group"], expected, name)
        for name, item in items.items():
            if item["template_group"] == "archive":
                self.assertFalse(item["can_select"] or item["can_batch_select"] or item["can_edit"])
        self.assertEqual(items["关停 · 酌情拨款"]["core_key"], "关闭 · 简短通知")

    def test_only_unmodified_liaison_payment_picker_is_archived(self):
        name = "角色 · xingtianchunyan · 执行 · 已打款与查收"
        builtin = role_reply_templates.library()[name]
        legacy.save_data({"templates": {}})
        before = legacy.DATA_PATH.read_bytes()
        items = legacy.merged_templates()
        entry = items[name]
        self.assertEqual((entry["template_group"], entry["core_key"]), ("archive", "打款通知"))
        self.assertIn("实际拨款通知", entry["hints"])
        self.assertEqual(entry["role_template"], builtin["role_template"])
        self.assertEqual(entry["source_text"], builtin["source_text"])
        self.assertFalse(entry["can_edit"] or entry["can_select"] or entry["can_batch_select"])
        self.assertTrue(items["角色 · zz_tovarishch · 执行 · 付款确认"]["can_select"])
        self.assertTrue(items["打款通知"]["can_select"])
        with self.assertRaisesRegex(ValueError, "归档"):
            edit(name, format="No replacement")
        self.assertEqual(legacy.DATA_PATH.read_bytes(), before)

        for custom in ("Saved text", {"desc": "Saved description", "template": "Saved text"}):
            legacy.save_data({"templates": {name: custom}})
            entry = legacy.merged_templates()[name]
            self.assertEqual(entry["template_group"], "personal")
            self.assertTrue(entry["can_edit"] and entry["can_select"] and entry["can_batch_select"])
            self.assertEqual(entry["source_text"], "Saved text")
            self.assertEqual(legacy.load_data()["templates"][name], custom)

    def test_archives_locked_fields_and_reserved_names_are_not_writable(self):
        with self.assertRaisesRegex(ValueError, "归档"):
            edit("进展 · 首次更新提醒", reasons="override")
        for name, value in [("里程碑评审", {"decision": "同意"}),
                            ("周报互动-轻柔提醒", {"closing": "someone else"}),
                            (catalog.CONFIRMATION, {"format": "add an evaluation"}),
                            (catalog.APPROVAL, {"format": "Paid USD\nWeekly sync\nLock"}),
                            (catalog.APPROVAL, {"format": "$99\nWeekly sync\nLock"}),
                            (catalog.PAYMENT, {"format": "Please confirm receipt. We promise to pay $10."})]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                edit(name, **value)
        with self.assertRaisesRegex(ValueError, "不能更改"):
            legacy.save_template("其他名称", "里程碑评审", "", "rename")
        with self.assertRaisesRegex(ValueError, "自动匹配"):
            legacy.save_template(role_reply_templates.AUTO_TEMPLATE, "", "", "test")
        self.assertFalse(legacy.DATA_PATH.exists())

    def test_paid_completion_preview_is_separate_from_saved_template(self):
        templates = legacy.merged_templates()
        item = templates[catalog.CONFIRMATION]
        preview = item["preview_text"]
        for part in ("Hi @申请人,", "Congratulations on the successful completion of {项目简称}!",
                     "{金额} CKB ({比例} of the total grant)", "Transaction hash: [{交易哈希}]",
                     "Please confirm receipt.", "Best,\n{署名}\nOn behalf of the Spark Program Committee"):
            self.assertIn(part, preview)
        self.assertNotIn("preview_text", templates[catalog.REPORT])
        self.assertNotIn("{交易哈希}", str(item["route_structure"]))
        self.assertNotIn("{交易哈希}", item["source_text"])
        edit(catalog.CONFIRMATION, language="zh")
        self.assertEqual(legacy.load_data()["core_templates"][catalog.CONFIRMATION]["fields"], {"opening": "zh"})
        translated = legacy.merged_templates()[catalog.CONFIRMATION]["preview_text"]
        self.assertIn("@申请人，你好！", translated)
        self.assertIn("{项目简称}", translated)
        self.assertNotIn("Please confirm receipt.", translated)

    def test_desktop_save_and_export_preserve_independent_profiles(self):
        old = {"进展 · 首次更新提醒": "历史格式", "用户模板": "旧文"}
        legacy.save_data({"templates": old})
        edit("周报互动-轻柔提醒", reasons="一条提示")
        profile = legacy.load_data()["core_templates"]
        self.assertEqual(profile["周报互动-轻柔提醒"]["fields"], {"reasons": "一条提示"})
        self.assertEqual(legacy.load_data()["templates"], old)
        desktop = legacy.tracker_module()
        with patch.object(desktop, "DATA_FILE", str(legacy.DATA_PATH)):
            data = desktop.load_data()
            self.assertEqual(data["core_templates"], profile)
            data["templates"] = {}
            desktop.save_data(data)
        self.assertEqual(legacy.load_data()["core_templates"], profile)
        legacy.save_data({"templates": old})
        db = self.directory / "state.db"
        sqlite3.connect(db).close()
        with data_export.build_archive(db, self.directory, self.directory / "knowledge") as path:
            with ZipFile(path) as archive:
                saved = json.loads(archive.read("state/spark_task_data.json"))
        self.assertEqual(saved["core_templates"], profile)
        self.assertEqual(saved["templates"], old)

    def test_first_payment_legacy_formats_require_verified_fields(self):
        custom = "Sent {amount} CKB ({percent}%) to {wallet}. Transaction {tx_hash}. Please confirm receipt."
        self.assertEqual(catalog.first_payment_format(custom), custom)
        self.assertEqual(catalog.payment_wording(custom, True, "Kindly confirm receipt."),
                         custom.replace("Please confirm receipt.", "Kindly confirm receipt."))
        for stale in (custom.replace("{amount}", "9200"), custom + " Including 99 USD.",
                      custom.replace("{tx_hash}", "0x" + "a" * 64),
                      custom.replace("{wallet}", "ckb1" + "z" * 55),
                      custom.replace("{percent}", "20"), custom + " {amount:.2}"):
            self.assertEqual(catalog.first_payment_format(stale), first_payment.BODY)


class SharedDraftTests(unittest.TestCase):
    def setUp(self):
        self.scene = scenes.SceneReplyTests()
        self.addCleanup(self.scene.doCleanups)
        self.scene.setUp()
        self.f = self.scene.f
        save = patch.object(legacy, "save_data")
        save.start()
        self.addCleanup(save.stop)

    def application(self, decision, name, note="仅本轮的意见"):
        self.f.row.update(decision=decision, weekly_phase="pending", budget="400", note=note)
        self.f.topic.update(tags=["Pending"])
        return dict(meeting_id="m", topic_id="101", template=name, knowledge_mode="off",
                    resolution_index=0, resolution_fingerprint=meeting_drafts.resolution_fingerprint(
                        "m", 0, self.f.row))

    def test_approval_and_conditional_share_headings_but_use_their_own_decisions(self):
        old = {"立项 · 有条件通过": "Old example $7000"}
        legacy.load_data()["templates"] = old
        edit(catalog.APPROVAL, format="Funding Terms\nProgress Updates\nProject Scope", reasons="SCOPE_GUIDE")
        for decision in ("通过", "有条件通过"):
            payload = self.application(decision, catalog.APPROVAL)
            with self.assertRaises(approval_notice.ConfirmTerms) as preview:
                legacy.ai_draft_plan(payload)
            conditional = decision == "有条件通过"
            terms = dict(preview.exception.details, rate="0.001", scope="", budget_only=conditional)
            plan = legacy.ai_draft_plan(dict(payload, approval_terms=terms))
            self.assertFalse(plan["stages"])
            text = review_basis.finish_draft(
                plan, "", review_basis.generation_sources(plan))
            for token in ("1. Funding Terms", "2. Progress Updates", "3. Project Scope",
                          "400 USD", "400,000 CKB", "20%", "80%"):
                self.assertIn(token, text)
            self.assertNotRegex(text, "SCOPE_GUIDE|7000")
            self.assertEqual("conditionally approved" in text, conditional)
            self.assertEqual(legacy.load_data()["templates"], old)
            if conditional:
                terms.update(scope="只核对演示。", budget_only=False)
                translated = legacy.ai_draft_plan(dict(payload, approval_terms=terms))
                self.assertIn("SCOPE_GUIDE", translated["stages"][0]["prompt"])

    def test_application_pending_and_rejection_guide_reaches_formal_prompt_once(self):
        for decision, name in (("拒绝", "立项 · 拒绝"), ("待定", "立项 · 待补材料")):
            edit(name, format="SHARED_FORMAT", reasons="SHARED_REASON", next_steps="SHARED_STEPS")
            plan = legacy.ai_draft_plan(self.application(decision, name))
            prompt = plan["stages"][0]["prompt"]
            for marker in ("SHARED_FORMAT", "SHARED_REASON", "SHARED_STEPS"):
                self.assertEqual(prompt.count(marker), 1)
            self.assertTrue(plan["proposal_rejection"] or plan["proposal_pending"])

    def test_formal_application_keeps_body_instructions_not_an_older_letter(self):
        for decision, name in (("拒绝", "立项 · 拒绝"), ("待定", "立项 · 待补材料")):
            structure = legacy.merged_templates()[name]["structure"]
            structure["sections"].update(
                reasons="REASON_GUIDE", next_steps="Please resubmit your proposal.",
                format="OLD_FORM_LETTER\ncc @old")
            saved = {"template": "OLD_FORM_LETTER", "structure": structure}
            legacy.load_data()["templates"] = {name: deepcopy(saved)}
            prompt = legacy.ai_draft_plan(self.application(decision, name))["stages"][0]["prompt"]
            self.assertEqual(prompt.count("REASON_GUIDE"), 1)
            self.assertNotRegex(prompt, "OLD_FORM_LETTER|cc @old|Please resubmit your proposal")
            self.assertEqual(legacy.load_data()["templates"][name], saved)

    def test_replaced_legacy_example_does_not_reappear_in_prompt(self):
        legacy.load_data()["templates"] = {"周报互动-压力提醒": "OLD_EXAMPLE"}
        self.scene.row("progress", "提醒更新", reminder_level="strong")
        self.assertIn("OLD_EXAMPLE", self.f.generate()["stages"][0]["prompt"])
        edit("周报互动-轻柔提醒", format="NEW_GUIDE")
        prompt = self.f.generate()["stages"][0]["prompt"]
        self.assertNotIn("OLD_EXAMPLE", prompt)
        self.assertEqual(prompt.count("NEW_GUIDE"), 1)

    def test_first_disbursement_uses_shared_confirmation_without_altering_records(self):
        wallet = ("ckb1qrg6n7rh4mfltcruh8zjkcdtjmgx7fg2u6yre3ls5fprmvyhdlyzzqvmyhr4"
                  "mge5cz0rfgtqfqyygvku2mkfcnsqw0g8f")
        tx_hash = "0x" + "1" * 64
        receipt = "Could you please confirm receipt?"
        edit(catalog.PAYMENT, format=receipt)
        for template in (role_reply_templates.AUTO_TEMPLATE, catalog.PAYMENT, first_payment.NAME):
            plan = legacy.ai_draft_plan(dict(topic_id="101", template=template, knowledge_mode="off",
                                             supplement=f"首次已打款 20%，129,032 CKB {wallet} {tx_hash}"))
            self.assertFalse(plan["stages"])
            text = plan["fixed_body"]
            for token in (receipt, "first update", wallet, tx_hash, "129,032 CKB", "20%"):
                self.assertIn(token, text)
            self.assertEqual(text.count("confirm receipt"), 1)

    def test_confirmation_language_and_report_writing_are_independent(self):
        edit(catalog.CONFIRMATION, language="zh")
        edit(catalog.REPORT, format="REPORT_GUIDE")
        self.scene.row("final", "部分通过并结项", checklist="已验证")
        short = self.f.generate()
        self.assertFalse(short["stages"])
        self.assertEqual(short["draft_context"]["language"], "zh")
        self.assertIn("100,000 CKB", self.scene.finish(short))
        report = legacy.ai_draft_plan(dict(
            meeting_id="m", topic_id="101", template=catalog.REPORT, notice_format="report",
            knowledge_mode="off", resolution_index=0,
            resolution_fingerprint=self.f.preview()["resolution_fingerprint"]))
        self.assertIn("REPORT_GUIDE", report["stages"][0]["prompt"])
        self.assertIn("## 2. Deliverables Checklist", report["stages"][0]["prompt"])
        self.assertEqual(report["draft_context"]["language"], "en")
