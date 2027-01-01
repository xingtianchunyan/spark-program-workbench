"""The model must see independent reasons, without changing saved templates or evidence."""
from copy import deepcopy
import unittest

import test_execution_scene_drafts as scenes
import test_template_catalog as catalog_tests
from spark_web import approval_notice, draft_templates, legacy, template_catalog


class ReasonGuidanceTests(unittest.TestCase):
    def test_builtin_and_fallback_keep_all_independent_reasons(self):
        for name in ("Rejection (拒绝通知)", "简洁决议通知"):
            with self.subTest(name=name):
                structure = draft_templates.defaults(name, builtin=True)
                prompt = legacy._standard_prompt(name, "", {}, structure=structure)
                self.assertNotRegex(prompt, "最多三[条项]")
                self.assertIn("独立理由", prompt)
        self.assertNotIn("两三项", draft_templates.PROPOSAL_PENDING_BODY)

    def test_old_template_and_project_facts_use_separate_rules(self):
        old = "说明已确认且有区分度的理由，最多三条；仅认可对方实际做过的工作。"
        structure = draft_templates.defaults("简洁决议通知", builtin=True)
        structure["sections"]["reasons"] = old
        fact = "原讨论稿写的是最多三条理由。"
        prompt = legacy._standard_prompt("简洁决议通知", "", {}, structure=structure, resolution_info=fact)
        self.assertNotIn("最多三条", prompt.split("## 项目事实")[0])
        self.assertIn("仅认可对方实际做过的工作", prompt)
        self.assertIn(fact, prompt)
        self.assertEqual(structure["sections"]["reasons"], old)

    def test_shared_guide_in_the_complete_model_prompt(self):
        case = catalog_tests.SharedDraftTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        for decision, name in (("拒绝", "立项 · 拒绝"), ("待定", "立项 · 待补材料")):
            with self.subTest(name=name):
                catalog_tests.edit(name, reasons="最多三项已确认的理由；没有理由就省去。",
                                   format="理由最多 3 条。按交付顺序组织。",
                                   next_steps="后续安排最多三句。")
                saved = deepcopy(legacy.load_data()["core_templates"])
                plan = legacy.ai_draft_plan(case.application(decision, name))
                prompt = plan["stages"][0]["prompt"]
                self.assertNotRegex(prompt, r"最多\s*[三3]\s*[条项]")
                for instruction in ("没有理由就省去", "按交付顺序组织", "后续安排最多三句"):
                    self.assertEqual(prompt.count(instruction), 1)
                self.assertEqual(legacy.load_data()["core_templates"], saved)

    def test_independent_limits_and_report_guide_are_unchanged(self):
        other = "每轮最多三个里程碑，每项最多三条交付记录。"
        guide = template_catalog.writing_guide("里程碑评审", {"reasons": other})
        self.assertIn(other, guide)
        report = "报告摘要最多三条理由。"
        self.assertIn(report, template_catalog.writing_guide(template_catalog.REPORT, {"format": report}))
        prompt = approval_notice.prompt(dict(language="en", conditional=True, scope="已确认范围"), "")
        self.assertIn("最多三句", prompt)

    def test_clarification_rebuilds_the_prompt_without_the_old_limit(self):
        scene = scenes.SceneReplyTests()
        self.addCleanup(scene.doCleanups)
        scene.setUp()
        name = "结项 · 待补材料"
        structure = draft_templates.defaults(name, builtin=True)
        structure["sections"]["reasons"] = "需要说明理由时最多三条；说明每次复现路径。"
        legacy.load_data()["templates"] = {name: {"template": "示例", "structure": structure}}
        scene.row("final", "待补充说明", checklist="尚未演示首次打开体验。")
        prompt = scene.f.generate()["stages"][0]["prompt"]
        self.assertIn("尚未演示首次打开体验", prompt)
        self.assertNotIn("[[point]]", prompt)
        self.assertIn("说明每次复现路径", prompt)
        self.assertNotIn("最多三条", prompt)

    def test_count_only_in_a_reason_field_is_not_a_limit_on_other_sections(self):
        edited = {"reasons": "最多三条。", "next_steps": "最多三条。"}
        guide = template_catalog.writing_guide("立项 · 拒绝", edited)
        self.assertIn("保留全部独立理由", guide)
        self.assertIn("【下一步】\n最多三条。", guide)
