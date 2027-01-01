"""Replay public completion formats against isolated decision/receipt fixtures."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import test_execution_scene_drafts as scenes
from test_completion_prose import NEW
from test_final_receipts import TX
from test_template_catalog import edit
from spark_web import decision_guard, execution_decisions, legacy, template_catalog


# Public layout from Talk 10338/33, 10562/34 and 10448/32. The content below
# summarizes the first post. The proposed funding block is deliberately wrong.
BODY = """## 1. 结项评价 / Final Evaluation
研究交付可复核的数据与行为特征。
[[basis:V1]]

## 2. 评审过程 / Review Process
先确认样本来自主网，再核对特征定义。

## 3. 资金发放详情 / Funding Details
已支付 999,999 CKB。[[review]]

## 4. 委员会复盘 / Spark Committee Reflection
先验证标签，再评价准确率。代理标签不能直接证明钱包使用者的真实身份。

## 5. 总结 / Conclusion
结论只适用于所选的观察窗口。"""

CONDITION = "请先将最终特征定义文档同步到 GitHub，委员会确认后再发放剩余资助。"


class BilingualCompletionTests(unittest.TestCase):
    def setUp(self):
        self.scene = scenes.SceneReplyTests()
        self.addCleanup(self.scene.doCleanups)
        self.scene.setUp()
        self.scene.row("final", "通过并结项", project="CKB Wallet Behaviour Intelligence",
                       grant_usd="900", grant_ckb="947369", paid_ckb="189474", reserved_ckb="0",
                       checklist="已核实主网数据和行为特征。", settlement_status="approved")
        self.data = legacy.load_data()
        save = patch.object(legacy, "save_data")
        save.start()
        self.addCleanup(save.stop)

    def plan(self, author="xingtianchunyan", *, short=False):
        return legacy.ai_draft_plan(
            dict(meeting_id="m", topic_id="101", knowledge_mode="off",
                 template=template_catalog.CONFIRMATION if short else template_catalog.REPORT),
            forum_username=author)

    def test_chinese_report_replaces_only_funding_and_preserves_authority(self):
        self.scene.f.row.update(settlement_status="paid", settlement_tx=TX, settlement_ckb="757895")
        plan = self.plan()
        self.assertEqual(plan["draft_context"]["language"], "zh")
        prompt = plan["stages"][0]["prompt"]
        self.assertIn("## 4. 委员会复盘 / Spark Committee Reflection", prompt)
        self.assertNotRegex(prompt, "使用英文撰写|Budget Utilization|用【】标记|" + TX)
        signature = "Best,\nxingtian\nOn behalf of the Spark Program Committee"
        doc = self.scene.finish(plan, BODY + "\n\n## 交付物链接\n提案主帖中的公开 API。\n\n" + signature)
        self.assertEqual(doc.count("Best,"), 1)
        self.assertTrue(doc.endswith(signature))
        self.assertTrue(doc.startswith("# CKB Wallet Behaviour Intelligence 项目结项报告"))
        self.assertEqual([h for h in doc.splitlines() if h.startswith("## ")], [
            "## 1. 结项评价 / Final Evaluation", "## 2. 评审过程 / Review Process",
            "## 3. 资金发放详情 / Funding Details", "## 4. 委员会复盘 / Spark Committee Reflection",
            "## 5. 总结 / Conclusion", "## 交付物链接"])
        self.assertNotRegex(doc, r"999,999|\[\[|SECRET_")
        for token in ("委员会同意项目结项。", "尾款 757,895 CKB 已发放", TX, "先验证标签，再评价准确率"):
            self.assertEqual(doc.count(token), 1)
        basis = plan["draft_basis"]
        evidence = basis["paragraph_evidence"]["paragraphs"]
        self.assertIn(dict(text="研究交付可复核的数据与行为特征。", source_ids=["V1"]), evidence)
        self.assertIn(dict(text=plan["draft_context"]["fixed_funding"], source_ids=["G"]), evidence)
        for old in ("757,895", TX, "委员会同意项目结项。"):
            with self.assertRaises(ValueError):
                decision_guard.validate_edit(dict(draft_content=doc, basis=basis), doc.replace(old, "变更"))

    def test_missing_evidence_cannot_be_disguised_as_a_filled_section(self):
        for slot in ("【待补充委员会复盘】", "【实际交付内容、核验依据及结果待补充】", "【】", "[TBD]"):
            with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, "占位符"):
                self.scene.finish(self.plan(), BODY.replace("先验证标签，再评价准确率", slot))

    def test_unknown_or_missing_sections_and_money_outside_funding_are_blocked(self):
        for text in (BODY.partition("## 5.")[0], BODY.replace("评审过程", "活动回顾"),
                     BODY + "\n已向申请人支付 90 CKB。", BODY + "\n[[review]]",
                     BODY + "\nBest,\nOther\ncc: @someone",
                     BODY + "\n## 5. 总结 / Conclusion\n重复章节。"):
            with self.subTest(text=text[-25:]), self.assertRaisesRegex(ValueError, "草稿待核对"):
                self.scene.finish(self.plan(), text)
        checked = self.scene.finish(self.plan(), BODY)
        self.assertIn("本轮批准尾款 757,895 CKB。", checked)
        self.assertNotRegex(checked, "查看交易|交付物链接|尾款 .* 已发放")

    def test_author_default_and_existing_shared_format_are_independent_from_short_notice(self):
        self.assertEqual(self.plan("Hanssen")["draft_context"]["language"], "en")
        self.assertEqual(self.plan(short=True)["draft_context"]["language"], "en")
        edit(template_catalog.REPORT, format="原有报告要求")
        self.assertEqual(self.plan()["draft_context"]["language"], "en")
        for language, account, expected in (("中文", "Hanssen", "zh"), ("英文", "xingtianchunyan", "en")):
            edit(template_catalog.REPORT, format=f"报告语言：{language}\n保留实际限制")
            before = deepcopy(self.data)
            plan = self.plan(account)
            self.assertEqual(plan["draft_context"]["language"], expected)
            self.assertFalse(plan["signature"])
            self.assertEqual(self.data, before)
            self.assertEqual(plan["stages"][0]["prompt"].count("保留实际限制"), 1)
            self.assertNotIn("报告语言：", plan["stages"][0]["prompt"])

    def test_standalone_does_not_claim_a_confirmed_settlement(self):
        items = legacy.merged_templates()
        template = template_catalog.REPORT
        profile, _ = template_catalog.resolve(items, template, template, author="xingtianchunyan")
        self.assertIn("没有正式结项决定时只整理材料", profile["sections"]["format"])
        self.assertNotIn("## 4. 委员会复盘", profile["sections"]["format"])

    def test_public_release_condition_is_not_an_unconditional_transfer(self):
        # Talk 10338/31 explicitly required the committee to verify the GitHub update.
        edit(template_catalog.CONFIRMATION, language="zh")
        for field, key in (("follow_up", "T1"), ("checklist", "V1")):
            self.scene.f.row.update(checklist="", follow_up="")
            self.scene.f.row[field] = CONDITION + "\n内部备注：拒绝披露"
            plan = self.plan(short=True)
            self.assertFalse(plan["stages"])
            draft = self.scene.finish(plan, "")
            self.assertEqual(draft.count(CONDITION), 1)
            self.assertNotRegex(draft, "拒绝披露|请确认收款|已发放")
            basis = plan["draft_basis"]
            refs = next(p["source_ids"] for p in basis["paragraph_evidence"]["paragraphs"]
                        if p["text"] == CONDITION)
            self.assertIn(key, refs)
            with self.assertRaises(ValueError):
                decision_guard.validate_edit(dict(draft_content=draft, basis=basis), draft.replace(CONDITION, ""))
        for altered in ("请不要将", "请确认是否将", "请先将200 CKB"):
            self.scene.f.row.update(checklist="", follow_up=CONDITION.replace("请先将", altered))
            with self.subTest(altered=altered), self.assertRaisesRegex(ValueError, "尾款发放条件"):
                self.plan(short=True)
        self.scene.f.row.update(follow_up=CONDITION, settlement_status="paid", settlement_tx=TX, settlement_ckb="757895")
        with self.assertRaisesRegex(ValueError, "尾款发放条件"):
            self.plan(short=True)

    def test_partial_corrections_are_independent_of_permitted_funding(self):
        # Talk 11041/24 requests testing caveats and the actual expenditure breakdown.
        self.scene.f.row.update(execution_decisions.check_record(dict(
            NEW, follow_up="请补正 H3 的测试环境和局限，并列明资助用途和每项金额。")))
        draft = self.scene.finish(self.plan(short=True), "")
        self.assertIn("testing conditions and limitations for H3", draft)
        self.assertIn("list each use of the grant and the amount spent", draft)
        self.assertIn("approved a final payment of 163,962.35294117 CKB (192 USD)", draft)
        self.assertNotRegex(draft, "has been disbursed|confirm receipt|Congratulations")

    def test_mismatched_or_missing_previous_amounts_are_never_backfilled(self):
        # 10448/32 explicitly documents a 2 CKB discrepancy. 10562/34 marks
        # the first disbursement as unconfirmed rather than equating it to plan.
        for grant, prior, final in [("1084338", "216868", "867472"), ("1204820", "", "963856")]:
            self.scene.f.row.update(grant_ckb=grant, paid_ckb=prior, settlement_status="paid",
                                    settlement_tx=TX, settlement_ckb=final)
            before = deepcopy(self.scene.f.row)
            with self.assertRaises(ValueError):
                self.plan()
            self.assertEqual(before, self.scene.f.row)


class BilingualReportApiTests(unittest.TestCase):
    def test_automatic_signature_comes_from_login_and_remains_visible_in_chooser(self):
        import test_meeting_draft_api as api
        from spark_web import server

        fixture = api.MeetingDraftApiTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        legacy.fetch_topic.side_effect = lambda _: dict(id=101, title="Wallet", tags=["In-Progress"],
            post_stream=dict(posts=[dict(username="alice", post_number=1, cooked="Wallet")]))
        fixture.meeting.update(date="2026-12-17", resolutions=[dict(
            project="Wallet", main_post_url="https://talk.nervos.org/t/101", weekly_phase="in_progress",
            review_scene="final", decision="通过并结项", note="已核实主网数据。", checklist="实际特征",
            grant_source="立项公告", grant_usd="900", grant_ckb="947369", paid_ckb="189474",
            reserved_ckb="0", settlement_status="paid", settlement_ckb="757895", settlement_tx=TX)])
        payload = dict(topic_id="101", meeting_id="m1", template=template_catalog.REPORT, knowledge_mode="off")
        with patch.object(server, "_call_ai", return_value=(BODY, None)) as model:
            status, result = fixture.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, result)
        self.assertNotIn(TX, str(model.call_args))
        draft = fixture.store.review_document(result["draft_id"])
        self.assertTrue(draft["draft_content"].endswith("Best,\nxingtian\nOn behalf of the Spark Program Committee"))
        choices = fixture.store.draft_generation_choices("101", draft["reply_week"], "operator")
        self.assertEqual(choices[0]["signer"], {"account": "xingtianchunyan", "name": "xingtian"})
