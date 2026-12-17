"""Offline, end-to-end replays. Inputs are synthetic, model output is supplied by the test."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_execution_scene_drafts as scenes
from test_reply_titles import SEEDSONG
from spark_web import drafting_characters as characters, legacy, liaison_corpus, review_basis


class XingtianReplay(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(liaison_corpus.config, "DATA_DIR", Path(folder)))
        self.scene = scenes.SceneReplyTests()
        self.addCleanup(self.scene.doCleanups)
        self.scene.setUp()
        self.f = self.scene.f

    def test_completion_review_from_minutes_through_public_assembly(self):
        self.f.post["title"] = SEEDSONG
        self.f.topic["post_stream"]["posts"] = [
            dict(post_number=1, username="alice", cooked="Proposal"),
            dict(post_number=7, username="xingtianchunyan", cooked="Thank you for the demo. EARLIER_RAW"),
            dict(post_number=8, username="alice", cooked="Please review the new demo."),
            dict(post_number=9, username="xingtianchunyan", cooked="A later update. FUTURE_RAW"),
        ]
        self.scene.row("final", "待补充说明", project=SEEDSONG,
                       note="暂不适合委员会协助推广。铸造时间过长。建议调整界面，委员会可以提供帮助。"
                            "钱包连接失败。\n**内部备注**：PRIVATE_HINT 可以重新提交。")
        raw = copy.deepcopy(self.f.meeting)
        plan = self.f.generate()
        context = plan["draft_context"]
        self.assertEqual(len(plan["stages"]), 1)
        self.assertFalse(plan["writing"]["invitation"])
        brief = context["reply_brief"]
        self.assertEqual([i["kind"] for i in brief["items"]],
                         ["arrangement", "observation", "suggestion", "assistance", "observation"])
        self.assertEqual([r["floor"] for r in brief["thread"]], [7, 8])
        self.assertEqual(context["liaison_style"]["match"], "exact")
        sources = review_basis.generation_sources(plan)
        prompt = review_basis.annotate_prompt(plan["stages"][0]["prompt"], sources)
        self.assertIn("项目：Seedsong", prompt)
        self.assertIn("代表委员会直接和申请人对话", prompt)
        self.assertIn("没有指定补件", prompt)
        self.assertNotRegex(prompt, "SeedsSpark|PRIVATE_HINT|EARLIER_RAW|FUTURE_RAW|列出所需补件|个人看法")
        self.assertEqual(prompt.count(context["fixed_decision"]), 1)
        draft = review_basis.finish_draft(plan, (
            "[[thanks]] Thanks for sharing the updated demo.\n[[basis:F]]\n\n"
            "The committee has reviewed the final submission for Seedsong and concluded that "
            "the final review cannot be completed at this stage. Minting takes a long time, "
            "and connecting the wallet failed.\n[[basis:N1]]\n\n"
            "We can help with the interface.\n[[basis:N1]]"), sources)
        self.assertTrue(draft.startswith("Hi @alice,\n\nThanks for sharing"))
        self.assertLess(draft.index("Thanks for sharing"), draft.index(context["fixed_decision"]))
        self.assertEqual(draft.count("final review"), 1)
        self.assertIn("Minting takes a long time", draft)
        self.assertIn("We can help", draft)
        self.assertEqual(draft.count("Best,"), 1)
        self.assertNotRegex(draft, r"\[\[|PRIVATE_HINT|SeedsSpark")
        self.assertEqual(self.f.meeting, raw)
        self.assertEqual(plan["post"]["title"], SEEDSONG)

    def test_progress_and_installment_select_different_examples(self):
        for decision, sample in [("提醒更新", "How have things gone"), ("肯定与鼓励", "Keep it up!")]:
            with self.subTest(decision=decision):
                self.scene.row("progress", decision, note="已收到进度更新。")
                plan = self.f.generate()
                self.assertIn(sample, plan["stages"][0]["prompt"])
        self.scene.row("milestone", "通过评审", milestone_id="M2", funding_action="approve",
                       note="本次演示已核实。", follow_up="M3 提供讲解视频。", budget="40%", paid_ckb="100000")
        plan = self.f.generate()
        self.assertEqual(plan["draft_context"]["liaison_style"]["sources"], [dict(topic_id=10008, floor=36)])
        self.assertIn("本期已通过", plan["stages"][0]["prompt"])
        rendered = self.scene.finish(plan, "Please include a walkthrough video for M3.\n[[basis:T1]]")
        self.assertIn("M2", rendered)
        self.assertIn("200,000 CKB", rendered)
        self.assertIn("M3", rendered)

    def test_personal_and_formal_sections_do_not_cross(self):
        old = characters.public_profile(None)
        prior = old["content"].split("\n\n### 正式回帖指引")[0]
        updated = next(item for item in characters.reconcile_profiles(
            [dict(old, enabled=False, content=prior, formal_style="CUSTOM_TONE")]) if item["id"] == old["id"])
        self.assertFalse(updated["enabled"])
        self.assertIn("### 正式回帖指引", updated["content"])
        self.assertIn("CUSTOM_TONE", characters.formal_guide(updated))
        custom = dict(old, content="PERSONAL\n### 正式回帖指引\nPUBLIC_ONLY\n### 笔记\nPRIVATE")
        self.assertEqual(next(i for i in characters.reconcile_profiles([custom]) if i["id"] == old["id"]), custom)
        self.assertIn("PUBLIC_ONLY", characters.formal_guide(custom))
        self.assertNotRegex(characters.formal_guide(custom), "PERSONAL|PRIVATE")
        self.assertNotIn("PUBLIC_ONLY", characters.prompt_style(custom))
        self.assertNotIn("PERSONAL", characters.formal_guide(dict(old, content="PERSONAL")))
