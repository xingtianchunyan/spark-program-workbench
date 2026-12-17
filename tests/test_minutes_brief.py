"""Compact committee minutes use the same weekly rows as the host's screen."""
from copy import deepcopy
import unittest

from spark_web import legacy, minutes_brief, minutes_view


def brief(*rows, records=()):
    return minutes_brief.markdown(dict(week="2026-12-02", rows=list(rows)), records)


class MinutesBrief(unittest.TestCase):
    def test_numbered_import_keeps_the_original_shape_and_renumbers_across_sections(self):
        raw = """2026.12.08 委员会决议纪要：
In-progress
1. Corven :
- 将报告放到 GitHub 仓库中
- 确认 Joy-id 签名问题
2. SeedSong :
提供内容后可以考虑帮忙转发
3. Tranfr ：需要单独测试
4. MeterNet ：暂无更新，委员会无意见
5. NNCBN ：暂无更新，委员会无意见

Pending ：
6. FiberContinuity : Pending
- 将提案内容改到主帖
- 补充测试方法
7. Sigsheet : Pending
暂无更新，委员会无意见
8. ShareCut : Pending
暂无更新，委员会无意见
8. CellCat : 通过
邀请提案人补发收款地址和联系方式"""
        parsed = dict(legacy.parse_meeting_text(raw), id="m1")
        week, = minutes_view.build([parsed], [])
        before = deepcopy(week)
        text = minutes_brief.markdown(week)
        self.assertEqual(week, before)
        self.assertEqual(text, (
            "2026.12.08 委员会决议纪要：\n\nIn-progress\n\n"
            "1. Corven：\n   - 将报告放到 GitHub 仓库中\n   - 确认 Joy-id 签名问题\n\n"
            "2. SeedSong：提供内容后可以考虑帮忙转发\n\n"
            "3. Tranfr：需要单独测试\n\n"
            "4. MeterNet：暂无更新，委员会无意见\n\n"
            "5. NNCBN：暂无更新，委员会无意见\n\n"
            "Pending：\n\n6. FiberContinuity：Pending\n   - 将提案内容改到主帖\n   - 补充测试方法\n\n"
            "7. Sigsheet：Pending  \n   暂无更新，委员会无意见\n\n"
            "8. ShareCut：Pending  \n   暂无更新，委员会无意见\n\n"
            "9. CellCat：通过  \n   邀请提案人补发收款地址和联系方式\n"))

    def test_sections_keep_agenda_order_and_unlinked_entries(self):
        text = brief(
            dict(project="No link", note="说明"),
            dict(project="New", phase="submitted", decision="拒绝"),
            dict(project="Zeta", phase="pending", decision="有条件通过", budget="400"),
            dict(project="Alpha", phase="pending", decision="待定", source="carried"),
            dict(project="Quiet", phase="in_progress", status="本周无更新"),
            dict(project="No link", note="第二份记录"),
            dict(project="Continued", phase="pre_review", decision="待定"),
        )
        self.assertIn("In-progress\n\n1. Quiet：本周无更新", text)
        self.assertIn("Pending：\n\n2. Zeta：有条件通过 400 USD\n\n3. Alpha：Pending（沿用）", text)
        self.assertIn("预审项目：\n\n4. New：拒绝\n\n5. Continued：Pending", text)
        self.assertIn("其他纪要：\n\n6. No link：说明\n\n7. No link：第二份记录", text)
        self.assertNotIn("无意见", text)

    def test_no_vote_inference_no_internal_records_or_appendix(self):
        base = dict(topic_id="10", project="Alpha", phase="pending", source="pending")
        text = brief(
            dict(base, past_round=True, decision="拒绝", note="旧决议"),
            dict(base, majority="通过", status="待表决", opinions=["内部投票"], memo="不复制",
                 memo_budget="100 USD", reason="待核验", history=["讨论"], talk_url="论坛",
                 main_post_url="提案链接"),
            dict(base, topic_id="20", source="manual", project="历史", past_round=True, note="仅此一轮"),
            dict(base, topic_id="30", prior_publication={"floor": 9}, status="此前已发布", note="归档"),
            dict(base, topic_id="40", project="Beta", source="manual", decision="通过",
                 reason="同轮有不同人工决议，请在原纪要中核对", note="有冲突", budget="500"),
        )
        self.assertEqual(text, "2026.12.08 委员会决议纪要：\n\nPending：\n\n1. Alpha：未决\n\n"
                         "2. 历史：仅此一轮\n\n3. Beta：决议待核对\n")

    def test_explicit_execution_choices_leave_no_ambiguity(self):
        examples = [
            (dict(decision="通过评审 + 同意拨款", milestone_id="M2", budget="40%"),
             "M2 通过评审 + 同意拨款 40%"),
            (dict(decision="通过评审", funding_action="defer"), "通过评审，暂缓拨款"),
            (dict(decision="同意拨款", budget="200"), "同意拨款 200 USD"),
            (dict(decision="未通过评审", reply_matter="funding", funding_action="decline"), "本期不予拨款"),
            (dict(decision="未通过评审", reply_matter="completion"), "结项待补材料"),
            (dict(decision="提醒更新", reply_matter="progress"), "回应日常进展"),
            (dict(decision="提醒更新", reminder_level="final"), "最终通知"),
            (dict(decision="关闭", closure_scope="funding"), "终止资助"),
            (dict(decision="暂无沟通"), "暂无沟通"),
            (dict(decision="反馈", note="1. 观察\n（2）核对 2.5%\n• 不变"), "\n    - 观察\n    - 核对 2.5%\n    - 不变"),
        ]
        text = brief(*(dict(entry, phase="in_progress", project="P") for entry, _ in examples))
        for i, (_, result) in enumerate(examples, 1):
            self.assertIn(f"\n{i}. P：{result}\n", text)
        self.assertNotIn("已支付", text)

    def test_link_removal_and_short_names(self):
        text = brief(
            dict(project="[Spark Program | MeterNet: Pay-per-MB Wi-Fi](https://talk.nervos.org/t/12)",
                 note="请看[项目报告](https://example.org/report_(v2))及 [演示][1]\n"
                      "[1]: https://example.org/record\n"
                      "主帖：https://talk.nervos.org/t/99\n"
                      "请核对 <a href='https://example.org/secret'>结果</a>。\n"
                      "<https://example.org>\nwww.example.org\n(https://example.org)\n"
                      "github.com/spark/code\n核对比例 2.5%。"),
            dict(project="[Spark Program] SeedsSpark Program | Seedsong: Music", note="保留"),
            dict(project="CKB Eco Fund Proposal — CKB Lending Validation Kit | V1", note="保留"),
            dict(project="Title: Spark Program | TalkDID — Bind did:ckb", note="保留"),
        )
        self.assertIn("1. MeterNet：\n   - 请看项目报告及 演示\n   - 请核对 结果。\n   - 核对比例 2.5%。", text)
        self.assertIn("2. Seedsong：保留", text)
        self.assertIn("3. CKB Lending Validation Kit：保留", text)
        self.assertIn("4. TalkDID：保留", text)
        for target in ("http", "github.com", "www.", "href", "example.org", "[1]", "Spark Program"):
            self.assertNotIn(target, text)

    def test_private_memo_title_and_note_sections_are_never_copied(self):
        row = dict(source="async", project="内部项目名", topic_id="10", memo_project="内部项目名",
                   memo="秘密", memo_budget="80", decision="通过", phase="pre_review")
        records = [dict(topic_id="10", week="2026-12-02", title="Spark Program | Correct"),
                   dict(topic_id="10", week="2026-12-09", title="Wrong week")]
        self.assertIn("1. #10：通过", brief(row))
        for heading in ("【仅供内部】", "- 内部备注", "### 内部记录", "[internal only]", "2. 私人备注",
                        "## **不对外公开**", "[[minutes]]", "**Private notes**"):
            with self.subTest(heading=heading):
                note = "请补充\n- 提交记录\n" + heading + " 秘密\n下一段"
                self.assertEqual(minutes_brief.public_note(note), "请补充\n- 提交记录")
                text = brief(dict(row, note=note), records=records)
                self.assertTrue(text.endswith("1. Correct：通过\n   - 请补充\n   - 提交记录\n"))
        self.assertEqual(minutes_brief.public_note("正文[[minutes]]内部内容[[/minutes]]"), "正文")

    def test_older_manual_import_with_extra_space_before_section_colon(self):
        rows = [dict(project="A", note="请测试\nPending ：", weekly_phase="in_progress"),
                dict(project="B", note="Pending\n- 请补充资料", weekly_phase="in_progress"),
                dict(project="C", note="通过\n请留联系方式", weekly_phase="in_progress")]
        original = dict(id="m1", date="2026-12-08", resolutions=rows)
        other = dict(id="m2", date="2026-12-08", resolutions=[
            dict(project="D", note="请测试", weekly_phase="in_progress")])
        week, = minutes_view.build([original, other], [])
        text = minutes_brief.markdown(week)
        self.assertIn("1. A：请测试\n\n2. D：请测试\n\nPending：\n\n3. B：Pending  \n   请补充资料", text)
        self.assertIn("4. C：通过  \n   请留联系方式", text)
        self.assertEqual(week["rows"][1]["decision"], "")

    def test_no_eligible_entries_cross_year(self):
        self.assertEqual(minutes_brief.markdown(dict(week="2026-12-30", rows=[])),
                         "2027.01.05 委员会决议纪要：\n\n本周暂无纪要条目。\n")
