"""Offline Chromium. Members' statements are shown in full and in a useful order, and reading writes nothing."""
import re
import unittest

import test_review_reader_ui as reader
from test_review_reader_ui import post

PAID = "你好，\n第一笔款项已拨付，请查收。\n交易哈希 0x1234567890"
# The wording of a public payment notice, with made-up sums. The archive hides addresses and hashes.
RECEIPT = """Hi @applicant ,

The first installment (20%, 80,000 CKB) has been disbursed.

The funding has been transferred to the project’s multi-signature wallet, multi-signature wallet address : [已隐藏] .

Transaction hash [已隐藏] .

Please confirm receipt of the funds and we look forward to your first update.

Best,

sample

On behalf of the Spark Program Committee"""
LONG_ITEM = "Evidence from outside testers: " + "name the place, the day and the device of every run, " * 8 + "or the second payment stays on hold."
DECISION = f"""Hi @applicant,

The committee has completed its review and keeps the status Pending.

Please answer these points:

Which shops take part?
Who keeps the receipts?
What happens to a lost receipt?
How long does a test run?
Who pays for the devices?
Where can we read the results?
{LONG_ITEM}

The threshold of ten testers no longer applies. Without an answer by 20 December the topic will be closed."""


class ReviewCuesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(reader.ReviewReaderUI.doClassCleanups)
        reader.ReviewReaderUI.setUpClass()

    def setUp(self):
        self.r = r = reader.ReviewReaderUI()
        self.addCleanup(r.doCleanups)
        r.setUp()
        self.p, self.ui, self.basis = r.p, r.ui, r.basis

    def unverified(self):
        """Most projects have no requirement that a person has checked."""
        def change(data):
            data["evidence"]["items"] = [i for i in data["evidence"]["items"] if i["kind"] != "prior_requirement"]
        self.r.change = change

    def cue(self, name, text):
        return self.p.evaluate("([f,t])=>SparkReviewCues[f](t)", [name, text])

    def headings(self):
        return self.basis.locator("h3").all_inner_texts()

    def row(self, floor):
        """A member's post as an open block or as a folded line."""
        return self.basis.locator(".mi-reader-source").filter(
            has=self.p.locator("button.mi-read-link", has_text=re.compile(rf"^#{floor}$")))

    def is_open(self, floor):
        return self.row(floor).evaluate("e=>e.tagName==='SECTION'")

    def test_a_statement_keeps_its_decision_every_condition_and_its_deadline(self):
        self.unverified()
        self.r.rows[3]["text"] = DECISION
        self.r.expand()
        shown = self.row(14).locator(".mi-reader-text").inner_text()
        for line in DECISION.split("\n"):
            self.assertIn(line, shown)

    def test_a_verified_notice_keeps_the_conditions_at_its_end(self):
        notice = "Approved for 300 USD.\n" + "Thank you for the detailed plan. " * 30 + "\nThe last 80 USD depend on the user report."
        self.r.rows[1]["text"] = notice
        self.r.expand()
        self.assertIn("The last 80 USD depend on the user report.", self.basis.inner_text())

    def test_a_very_long_statement_says_how_much_is_left(self):
        self.unverified()
        self.r.rows[3]["text"] = text = "请补充使用记录。" * 200 + "逾期未补充将关闭本帖。"
        self.r.expand()
        row = self.row(14)
        self.assertNotIn("逾期未补充", row.inner_text())
        row.get_by_role("button", name=f"展开全文，余下 {len(text)-1200} 字").click()
        self.assertIn("逾期未补充将关闭本帖。", row.inner_text())
        self.r.reload()
        self.assertIn("逾期未补充将关闭本帖。", row.inner_text())
        self.r.rows[3].update(revision="changed", text=text + "已更正。")
        self.r.reload()
        self.assertNotIn("逾期未补充", row.inner_text())

    def test_the_newest_substantial_statement_is_open_and_short_ones_keep_one_line(self):
        self.unverified()
        self.r.rows[3]["text"] = DECISION
        self.r.rows[4:4] = [post(20, "Thanks, the recording arrived. The link to the log is broken.", "committee"),
                            post(21, PAID, "committee")]
        self.r.expand()
        self.assertEqual([self.is_open(n) for n in (21, 20, 14)], [False, False, True])
        self.assertIn("已拨付", self.row(21).locator("summary").inner_text())
        # Nothing of a short post is left out, not even its thanks.
        self.assertIn("Thanks, the recording arrived. The link to the log is broken.",
                      self.row(20).locator("summary").inner_text())
        self.assertIn("仅作线索，尚未核实哪条是正式要求", self.basis.inner_text())

    def test_one_statement_is_open_even_when_all_are_short(self):
        self.unverified()
        self.r.rows[4:4] = [post(15, "Please keep the log.", "committee"), post(16, PAID, "committee")]
        self.r.expand()
        self.assertEqual([self.is_open(n) for n in (16, 15, 14)], [False, True, False])

    def test_only_enough_statements_are_open(self):
        self.unverified()
        self.r.rows[4:4] = [post(n, f"第 {n} 楼。" + "请补充使用记录和错误记录。" * 60, "committee") for n in (15, 16, 17)]
        self.r.expand()
        self.assertEqual([self.is_open(n) for n in (17, 16, 15)], [True, False, False])
        self.assertEqual(self.basis.locator("h3:first-child + p").get_by_role("button").all_inner_texts(), ["#17", "#16"])
        self.assertIn("…", self.row(16).locator("summary").inner_text())

    def test_a_statement_after_the_submission_comes_first(self):
        self.unverified()
        self.r.rows += [post(33, DECISION, "committee"), post(34, PAID, "committee")]
        self.r.expand()
        self.assertEqual(self.headings()[:3], ["本次提交后的委员发言", "委员在本次提交前的发言", "立项约定"])
        self.assertEqual([self.is_open(n) for n in (34, 33)], [False, True])

    def test_verified_conditions_stay_above_later_statements(self):
        self.r.rows[4:4] = [post(20, DECISION, "committee")]
        self.r.rows.append(post(33, DECISION, "committee"))
        self.r.expand()
        self.assertEqual(self.headings()[:2], ["上次要求", "本次提交后的委员发言"])
        self.assertEqual([self.is_open(n) for n in (33, 20)], [True, False])

    def test_what_was_said_before_the_approval_comes_last(self):
        self.unverified()
        self.r.rows.insert(1, post(5, DECISION, "committee"))
        self.r.expand()
        self.assertEqual(self.headings()[-1], "立项前的委员发言")
        self.assertFalse(self.is_open(5))

    def test_an_older_side_matter_names_later_statements_without_opening_them(self):
        self.r.rows.append(post(33, "请说明另一笔费用的依据。", "committee"))
        self.r.expand()
        self.r.pick("12/payment")
        self.r.article.locator('a[href$="/12"]').wait_for(state="attached")
        self.assertNotIn("本次提交后的委员发言", self.headings())
        self.assertNotIn("请提交可复现", self.basis.inner_text())
        later = self.basis.locator("details").filter(has=self.p.locator("summary", has_text="其后另有事项")).first
        self.assertIn("2 楼", later.locator("summary").first.inner_text())
        self.assertEqual(self.basis.locator("p.mi-read-warning").get_by_role("button").all_inner_texts(), ["#33", "#14"])
        later.locator("summary").first.click()
        self.assertIn("请说明另一笔费用的依据。", later.inner_text())

    def test_the_registered_total_stands_above_an_older_plan(self):
        self.r.rows[0]["text"] = "M1\n页面上线\n$250\n\n合计 900 USD"
        self.r.rows[5]["text"] = "M1 验收申请"
        grant = dict(grant_usd="600", grant_ckb="400000", paid_ckb="80000",
                     grant_source=f"https://talk.nervos.org/t/{self.r.view['topic_id']}/9")
        self.r.view["execution"].update(grant)
        self.r.expand()
        first = self.basis.locator("> :first-child")
        self.assertIn("600 USD / 400,000 CKB，已付 80,000 CKB", first.inner_text())
        self.assertLess(first.bounding_box()["y"], self.basis.get_by_text("$250").first.bounding_box()["y"])
        first.get_by_role("button", name="#9").click()
        self.r.article.locator('a[href$="/9"]').wait_for(state="attached")
        self.assertEqual(self.r.subject.get_attribute("data-subject"), "primary")
        # The service leaves the paid sum empty until a payment is verified. That does not mean nothing was paid.
        self.r.view["execution"]["paid_ckb"] = ""
        self.r.reload()
        self.assertIn("已付金额待核对", first.inner_text())
        # The service can know the announcement and still doubt its sum.
        def doubted(data):
            for item in data["evidence"]["items"]:
                if item["kind"] == "original_grant":
                    item.update(status="部分核实", reason="公告定位已核实，金额仍有争议")
        self.assertNotIn("争议", first.inner_text())
        self.r.change = doubted
        self.r.reload()
        self.assertIn("金额仍有争议", first.inner_text())
        self.assertNotIn("600 USD", first.inner_text())
        # A sum without its own floor in this thread is not shown.
        for source in ("", "https://talk.nervos.org/t/999/9", "https://elsewhere.invalid/t/101/9"):
            self.r.view["execution"]["grant_source"] = source
            self.r.reload()
            self.assertNotIn("登记的立项总额", self.basis.inner_text())

    def test_funding_requires_matching_evidence_and_a_reliable_payment(self):
        self.r.view["execution"].update(grant_source="https://talk.nervos.org/t/101/9",
                                        warning="历史通知的实付合计待核实")
        self.r.expand()
        first = self.basis.locator("> :first-child")
        self.assertIn("登记的立项总额", first.inner_text())
        self.assertIn("已付金额待核对", first.inner_text())
        self.assertNotIn("100,000 CKB", first.inner_text())
        first.locator("summary").click()
        self.assertIn("历史通知的实付合计待核实", first.inner_text())
        self.r.view["execution"]["warning"] = ""
        for change in (dict(subject="12/payment"), dict(kind="lead"), dict(revision="different"),
                       dict(post_id=722), dict(topic_id="999"), dict(floor=14)):
            with self.subTest(change=change):
                def alter(data):
                    next(i for i in data["evidence"]["items"] if i["kind"] == "original_grant").update(change)
                self.r.change = alter
                self.r.reload()
                self.assertNotIn("登记的立项总额", self.basis.inner_text())
        self.r.change = lambda data: data.update(stale=True)
        self.r.reload()
        self.assertNotIn("登记的立项总额", self.basis.inner_text())

    def test_opened_rows_and_their_position_survive_a_new_rendering(self):
        self.unverified()
        self.r.rows[4:4] = [post(n, f"第 {n} 楼。" + "请补充使用记录和错误记录。" * 60, "committee") for n in (15, 16, 17)]
        self.r.expand()
        self.row(15).locator("summary").click()
        self.row(15).evaluate("e=>e.scrollIntoView({block:'start'})")
        def place():
            return self.row(15).evaluate("e=>[e.open,Math.round(e.getBoundingClientRect().top)]")
        before = place()
        self.assertTrue(before[0])
        self.r.reload()
        self.assertEqual(place(), before)
        self.ui.note.fill("已核对第 15 楼")
        self.ui.save.click()
        self.r.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.r.article.locator(".mi-reader-text").wait_for(state="attached")
        self.assertEqual(place(), before)
        # Two parts with the same title keep their own state.
        self.r.rows[0]["text"] = "1. 交付\n页面上线\n2. 验收\n录屏\n1. 交付\n页面下线\n" + "。" * 500
        self.r.reload()
        parts = self.basis.locator("details").filter(has=self.p.locator("summary", has_text="1. 交付"))
        self.assertEqual(parts.count(), 2)
        parts.nth(0).evaluate("e=>e.open=true")
        self.r.reload()
        self.assertEqual([parts.nth(i).evaluate("e=>e.open") for i in (0, 1)], [True, False])
        # Another matter starts from its own default.
        self.r.pick("30/payment")
        self.r.article.locator(".mi-reader-text").wait_for(state="attached")
        self.assertFalse(self.row(15).evaluate("e=>e.open"))

    def test_a_payment_notice_that_asks_for_something_is_no_routine_notice(self):
        for text in (PAID, RECEIPT, "第二笔资助 40% 已发放，交易哈希：[已隐藏]\n\n请及时查收。", "已拨付，请及时查收。", "Hi,\nThe first installment has been disbursed. Please check your account.\n0x1234567890"):
            self.assertTrue(self.cue("notice", text), text)
        for text in ("款项已拨付，请在下周前补交证明。", "已拨付，请查收。9 月 13 日前若无正式答复，项目即终止。",
                     "First payment has been sent. Please check your account and submit a report.",
                     PAID + "\n祝好\n请于周五前补交材料。", "Hi @dev请在周五前补件\n已拨付。",
                     "The second installment has been sent.\nBest,\nCanceled",
                     "已拨付。第二笔 100 CKB 已发放。", "The payment (80 CKB, 100 USD) has been sent.",
                     PAID + "\n请在下周补充复测记录。", RECEIPT + "\n\nPS: M2 needs a new repository.",
                     RECEIPT.replace("your first update.", "your first update by 3 January."),
                     RECEIPT.replace("has been disbursed.", "has been disbursed. The remaining 80% depends on ten users."),
                     RECEIPT.replace("has been disbursed.", "has been disbursed. The total grant is now 300 USD."),
                     RECEIPT.replace("80,000 CKB)", "80,000 CKB, subject to review)"), RECEIPT.replace("has been", "has not been"),
                     RECEIPT.replace("sample", "closed unless a video arrives"),
                     RECEIPT.replace("\n\nBest,", "\n\nWithout an update by 3 January the project will be closed.\n\nBest,"), "The final payment has been sent. I hope you can return the excess 400 CKB.",
                     "Could you share the test log?", DECISION):
            self.assertFalse(self.cue("notice", text), text)

    def test_the_committees_payment_notice_does_not_take_the_place_of_a_request(self):
        self.unverified()
        self.r.rows[3]["text"] = DECISION
        self.r.rows[4:4] = [post(21, RECEIPT, "committee")]
        self.r.expand()
        self.assertEqual([self.is_open(n) for n in (21, 14)], [False, True])
        self.assertIn("has been disbursed", self.row(21).locator("summary").inner_text())

    def test_a_greeting_may_also_contain_a_condition(self):
        self.r.rows.insert(1, post(5, "Thank you, but approval is still conditional. " + DECISION, "committee"))
        self.r.expand()
        self.assertIn("approval is still conditional.", self.row(5).locator("summary").inner_text())

    def test_a_receipt_with_a_deadline_keeps_the_full_message(self):
        self.r.rows.append(post(33, "本次款项已拨付，请查收。" + "交易核对说明。" * 40 +
                                "9 月 13 日前若无正式答复，项目即终止。", "committee"))
        self.r.expand()
        self.assertTrue(self.is_open(33))
        self.assertIn("若无正式答复，项目即终止。", self.basis.inner_text())

    def test_the_first_post_opens_by_its_own_headings_and_each_part_is_complete(self):
        plan = "\n\n".join(["一句话说明", "1. 背景", "每周手抄收据", "2. 交付成果", "Week 1", "录屏", "800 USD", "3. 验收标准", "新手照文档完成一次转账"])
        self.r.rows[0].update(text=plan + "。" * 500, updated_at="2026-12-25T10:00:00Z")
        self.r.expand()
        self.assertIn("首帖各节", self.headings())
        part = self.basis.locator("details").filter(has=self.p.locator("summary", has_text="2. 交付成果"))
        self.assertFalse(part.evaluate("e=>e.open"))
        part.locator("summary").click()
        self.assertEqual(part.locator(".mi-reader-text").inner_text(), "2. 交付成果\n\nWeek 1\n\n录屏\n\n800 USD")
        self.assertIn("首帖在立项后编辑过", self.basis.inner_text())
        self.assertIn("金额和范围请核对立项公告及已确认的变更", self.basis.inner_text())
        self.assertEqual(self.r.subject.get_attribute("data-subject"), "primary")

    def test_the_stage_a_report_names_opens_complete_next_to_it(self):
        self.unverified()
        self.r.rows[0]["text"] = ("做一个工具。" * 90 + "\nM1\n页面上线\n第 1 周\n$100\nM2\n部署与录屏\n第 2 周\n$200\n"
                                  "1. 仓库附部署说明。\n2. 两名店主独立完成退款，缺一不可。\nM3\n推广\n$50\n\n"
                                  "M2：部署与录屏（第 2 周）\n\n录屏两分钟\n\n## 预算\n\n350 USD")
        self.r.rows[5]["text"] = "你好，委员会：\n以下是结项报告（M2：部署与录屏）。\n仓库已经公开。\nM1 和 M3 见附录。"
        self.r.rows[4:4] = [post(20, "一名店主完成退款即可。", "committee"), post(21, PAID, "committee")]
        self.r.expand()
        self.assertEqual(self.headings()[:2], ["首帖中的 M2", "委员在本次提交前的发言"])
        parts = self.basis.locator("h3:first-child ~ details").filter(has=self.p.locator("summary", has_text="M2"))
        self.assertEqual(parts.locator("summary").all_inner_texts()[:2], ["M2（第 1 处）", "M2：部署与录屏（第 2 周）（第 2 处）"])
        self.assertEqual([parts.nth(i).evaluate("e=>e.open") for i in (0, 1)], [True, False])
        shown = parts.first.locator(".mi-reader-text").inner_text()
        self.assertTrue(shown.startswith("M2") and shown.endswith("缺一不可。"), shown)
        note = self.basis.locator("h3:first-child + p")
        self.assertIn("金额和范围请核对立项公告及已确认的变更", note.inner_text())
        self.assertEqual(note.get_by_role("button").all_inner_texts(), ["#20", "#14"])
        self.assertNotIn("编辑过", note.inner_text())

    def test_an_edit_after_the_approval_is_stated_beside_the_stage(self):
        self.r.rows[0].update(text="Week 2\nRefund path", updated_at="2026-12-21T10:00:00Z")
        self.r.rows[5]["text"] = "Week 2 update"
        self.r.expand()
        title = self.basis.get_by_role("heading", name="首帖中的 Week 2")
        self.assertIn("首帖在立项后编辑过", title.locator("+ p .mi-read-warning").inner_text())

    def test_only_a_report_opens_a_stage(self):
        self.r.rows[0]["text"] = "Plan\n\nWeek 2\n\nRefund path"
        self.r.rows[2]["text"] = self.r.rows[5]["text"] = "Week 2 update"
        self.ui.view["matters"]["items"][2].update(kind="question", label="申请人问题", id="12/question")
        self.r.expand()
        self.assertIn("首帖中的 Week 2", self.headings())
        self.r.pick("12/question")
        self.r.article.locator('a[href$="/12"]').wait_for(state="attached")
        self.assertNotIn("首帖中的 Week 2", self.headings())

    def test_a_revised_application_opens_no_stage(self):
        self.r.rows[0]["text"] = "Plan\n\nWeek 2\n\nRefund path"
        self.r.rows[5]["text"] = "Week 2 is now described in the plan."
        self.r.view.update(bucket="pending", floor=30, execution=None, matters=None)
        def change(data):
            data["personal"]["subject"] = "pending"
            data["evidence"].update(resolved_subject="pending", items=[], missing=[])
        self.r.change = change
        self.r.expand()
        self.assertEqual(self.headings(), ["委员在本次提交前的发言"])

    def test_a_report_without_one_named_stage_gets_no_guess(self):
        plan = "Plan\n\nWeek 1\n\nPage\n\nWeek 2\n\nRefund path\n\n## Milestones\n\nM1\n\nPilot"
        def stage(report, first=plan):
            return self.p.evaluate("([a,b])=>SparkReviewCues.stage(a,b)?.parts.map(p=>p.text)", [first, report])
        self.assertIsNone(stage("Week 2 update\nNext: Week 3"))
        self.assertIsNone(stage("M1 已交。\n申请验收 M2。"))
        self.assertIsNone(stage("第 1 周\n第 2 周"))
        self.assertIsNone(stage("M1 update", "M1\n\nM2\nOnly M2 has details"))
        self.assertIsNone(stage("M1 update", "M1"))
        self.assertIsNone(stage("M1 update", "M1 and M2\nTogether"))
        self.assertEqual(stage("M1 update", "M1\nFirst\nM2–3\nLater"), ["M1\nFirst"])
        self.assertIsNone(stage("> M1 update\nMy answer"))
        self.assertEqual(stage("Week 2 (M1) update"), ["M1\n\nPilot"])
        for report in ("Report for Milestone 1, week 2", "M1-0.2.0 is out"):
            self.assertEqual(stage(report), ["M1\n\nPilot"], report)
        for report in ("Final report\nAll work is done.\nThanks.\nWeek 1: page\nWeek 2: refund", "Milestones 1 and 2 are done",
                       "M1 and M2 are done", "M1 is finished, M2 has started", "Weeks 1-2 update", "M1、M2 已完成", "Week 7 update", "The refund path works."):
            self.assertIsNone(stage(report), report)
        self.assertIsNone(stage("Week 2 update", "Risks\nWeek 2 确认。优先检查链接；否则退回。"))

    def test_numbered_deliverables_stay_with_their_stage_and_locate_the_original(self):
        self.r.rows[0]["text"] = "M3\n初版\nM4\n1. 交付视频\n\n2. 附部署说明\nM5\n推广"
        self.r.rows[5]["text"] = "请确认 M4 结项验收。"
        self.r.expand()
        self.ui.note.fill("看完第二条再决定")
        part = self.basis.locator(".mi-cue-section[open]")
        self.assertEqual(part.locator(".mi-reader-text").inner_text(), "M4\n1. 交付视频\n\n2. 附部署说明")
        part.get_by_text("在原文中定位").click()
        self.r.article.locator("mark").wait_for()
        self.assertTrue(self.r.article.locator("mark").inner_text().startswith("M4"))
        self.assertEqual(self.r.subject.get_attribute("data-subject"), "primary")
        self.assertEqual(self.ui.note.input_value(), "看完第二条再决定")
        self.assertFalse(self.ui.posts)

    def test_a_stage_is_not_selected_from_a_changed_submission(self):
        self.r.rows[0]["text"] = "M1\n交付脚本"
        self.r.rows[5].update(text="M1 验收申请", revision="new-version")
        self.r.expand()
        self.assertNotIn("首帖中的 M1", self.headings())

    def test_a_non_applicant_post_is_not_taken_as_the_submission(self):
        self.r.rows[0]["text"] = "M1\n交付脚本"
        self.r.rows[5].update(text="M1 需要再次核对。", role="committee")
        self.r.expand()
        self.assertFalse(self.basis.locator(".mi-cue-section").count())

    def test_a_partial_submission_does_not_identify_a_stage(self):
        self.r.rows[0]["text"] = "M1\n交付脚本"
        self.r.rows[5].update(text="M1 验收申请", partial=True)
        self.r.expand()
        self.assertFalse(self.basis.locator(".mi-cue-section").count())

    def test_committee_questions_quoted_by_an_applicant_do_not_replace_the_prompt(self):
        self.r.rows[5]["text"] = "请说明：是否计划支持可配置资产注册表？\n答：以后再加。"
        self.r.expand()
        self.assertNotIn("注册表", self.r.reader.locator(".mi-reader-prompt").inner_text())
        self.assertIn("注册表", self.r.article.inner_text())

    def test_a_long_stage_part_stays_folded(self):
        self.r.rows[0]["text"] = "Week 2\n" + "Keep the log. " * 120
        self.r.rows[5]["text"] = "Week 2 update"
        self.r.expand()
        part = self.basis.locator("details").filter(has=self.p.locator("summary", has_text="Week 2")).first
        self.assertFalse(part.evaluate("e=>e.open"))

    def test_a_first_post_without_headings_keeps_its_jump_buttons(self):
        self.r.rows[0]["text"] = "做一个工具。" * 90 + "\n交付一份录屏。\n预算 800 USD。"
        self.r.expand()
        self.assertIn("在首帖中定位", self.headings())
        self.basis.locator("button.mi-read-row", has_text="预算").click()
        self.r.article.locator('a[href$="/1"]').wait_for(state="attached")

    def test_the_answer_before_a_reminder_can_be_read_next_to_it(self):
        self.r.rows.insert(5, post(29, "Here is the answer. " + "The log covers one day at the shop. " * 20 + "It does not cover lost receipts."))
        self.r.rows[6]["text"] = "Any news?"
        self.r.expand()
        context = self.r.reader.locator('.mi-reader-context [data-context="29"]')
        self.assertIn("It does not cover lost receipts.", context.inner_text())

    def test_jump_to_grant_and_back_without_changing_the_submission_or_draft(self):
        self.r.rows[3]["text"] = DECISION * 2
        self.r.expand()
        self.ui.note.fill("核对第一次批准的范围")
        self.r.material.evaluate("e=>e.scrollTop=60")
        material_y = self.r.material.evaluate("e=>e.scrollTop")
        for width in (1366, 390, 320):
            self.p.set_viewport_size(dict(width=width, height=768))
            if width < 1000:
                self.r.reader.locator('.mi-read-tabs [data-tab="basis"]').click()
            menu = self.r.reader.get_by_role("combobox", name="定位评审依据")
            menu.select_option(label="立项约定")
            self.assertGreater(self.basis.evaluate("e=>e.scrollTop"), 0)
            self.assertEqual(self.p.evaluate("document.activeElement.textContent"), "立项约定")
            self.assertTrue(self.r.reader.evaluate("e=>e.scrollWidth<=e.clientWidth"))
            self.assertEqual(self.r.subject.get_attribute("data-subject"), "primary")
            menu.select_option(label="回到开头")
            self.assertEqual(self.basis.evaluate("e=>e.scrollTop"), 0)
            if width == 1366:
                self.assertEqual(self.r.material.evaluate("e=>e.scrollTop"), material_y)
        self.assertEqual(self.ui.note.input_value(), "核对第一次批准的范围")
        self.assertFalse(self.ui.posts)

    def test_basis_destinations_refresh_when_changing_matter(self):
        self.r.expand()
        menu = self.r.reader.get_by_role("combobox", name="定位评审依据")
        self.assertIn("上次要求", menu.inner_text())
        self.r.pick("12/payment")
        self.r.article.locator('a[href$="/12"]').wait_for(state="attached")
        self.assertNotIn("上次要求", menu.inner_text())
        self.assertEqual(menu.count(), 1)

    def test_reading_writes_nothing(self):
        self.unverified()
        self.r.expand()
        self.ui.note.fill("只写一句")
        for row in self.basis.locator("details").all():
            row.locator("summary").first.click()
        self.assertEqual(self.ui.note.input_value(), "只写一句")
        self.assertFalse(self.ui.posts)


if __name__ == "__main__":
    unittest.main()
