"""Offline opinion editing with real navigation, browser storage and simulated votes."""
import unittest

import test_unsaved_edits_ui as guard
from test_review_matters_ui import subject
from spark_web.meeting_agenda import ballot_rules


class OpinionEditorUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(guard.EditGuardUI.doClassCleanups)
        guard.EditGuardUI.setUpClass()

    def setUp(self):
        self.ui = ui = guard.EditGuardUI()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.addCleanup(ui.tearDown)
        self.p = ui.page
        self.p.set_default_timeout(5000)
        self.posts = []
        delivery = subject("final", 30, primary=True)
        self.payment = subject("payment", 30, suggestion_scales={"CKB": 8, "USD": 2})
        matters = [delivery, self.payment, subject("payment", 12)]
        for item in matters:
            item["id"] = f"{item['floor']}/{item['kind']}"
            item["version"] = item["id"] + "-1"
        self.view = dict(topic_id="101", week=guard.WEEK, number=2, floor=30, bucket="in_progress",
                         username="hanssen", items=[], votes={}, can_vote=True, material="initial",
                         ballot_rules=ballot_rules(),
                         execution=dict(scene="final", choices=delivery["choices"], request_floor="30",
                                        grant_usd="1000", grant_ckb="500000", paid_ckb="100000", reserved_ckb="0"),
                         matters=dict(items=matters, can_vote=True, can_comment=True, version="matters-1"))
        self.p.route("**/api/meeting-items/opinions*", self.respond)
        self.p.route("**/api/meeting-items/matters", self.respond)
        self.note = self.p.locator(".mi-own-opinion")
        self.save = self.p.locator(".mi-save-opinion")
        self.dialog = self.p.locator(".mi-matter-dialog")
        self.decision = self.dialog.get_by_label("本项表态")
        self.comment = self.dialog.get_by_label("本项留言")
        self.amount = self.dialog.get_by_label("建议金额（选填）")
        self.currency = self.dialog.get_by_label("币种")

    def respond(self, route):
        if route.request.method == "POST":
            data = route.request.post_data_json
            self.posts.append(data)
            item = self.view
            if data.get("action") == "vote":
                item = next(row for row in self.view["matters"]["items"] if row["id"] == data["id"])
                item["version"] += "-saved"
            else:
                item["material"] += "-saved"
            # An omitted decision edits the note without reconfirming or clearing a ballot.
            review = dict(item["items"][0]) if item["items"] else {"decision": ""}
            if "decision" in data:
                review = {key: data[key] for key in ("decision", "review_scene", "budget", "budget_basis",
                                                     "suggested_amount", "suggested_currency") if key in data}
            review.update(username=self.view["username"], note=data["note"], updated_at="2026-12-19T11:00:00Z")
            item["items"] = [review]
        route.fulfill(json=self.view)

    def open(self, *, reload=False):
        if reload:
            self.p.reload()
            self.p.wait_for_function("document.querySelector('#meetingTitle').value==='Fixture'")
        self.p.evaluate("""([topic,week,bucket])=>{
          switchView('meeting-items');
          showMiDetail({post_id:topic,title:'Demo',detailWeek:week},MEETING_BUCKET_LABELS[bucket]);
        }""", [self.view["topic_id"], self.view["week"], self.view["bucket"]])
        self.p.locator(".mi-own-opinion:enabled").wait_for()

    def edit_payment(self, floor=30):
        row = self.p.locator(f'.mi-matter[data-matter="{floor}/payment"]')
        row.get_by_role("button", name="评审此项").click()
        self.dialog.wait_for()

    def ballot(self, label):
        return self.p.locator(".mi-opinion-buttons").get_by_text(label, exact=True)

    def test_write_shortcut_and_submission_follow_the_current_project(self):
        first, second = self.view, dict(self.view, topic_id="202", material="other")
        self.open()
        self.note.fill("甲项目意见")
        self.view = second
        self.open()
        self.assertEqual(self.note.input_value(), "")
        self.note.fill("乙项目意见")
        self.view = first
        self.open()
        self.p.locator(".mi-opinion-jump").get_by_role("button", name="写意见").click()
        self.assertTrue(self.note.evaluate("field => field === document.activeElement"))
        self.assertEqual(self.note.input_value(), "甲项目意见")
        self.save.dblclick()
        receipt = self.p.locator(".mi-opinion-receipt")
        receipt.filter(has_text="仅留言").wait_for()
        self.view = second
        self.open()
        self.assertEqual(self.note.input_value(), "乙项目意见")
        self.assertEqual(receipt.count(), 0)
        body, = self.posts
        self.assertEqual((body["topic_id"], body["material"], body["note"]), ("101", "initial", "甲项目意见"))
        self.assertNotIn("decision", body)

    def test_editing_a_note_keeps_the_primary_ballot_and_its_settlement_basis(self):
        self.view["items"] = [dict(username="hanssen", decision="部分通过并结项", note="原意见",
                                   review_scene="final", budget="25%", budget_basis="add")]
        self.open()
        self.note.fill("补充材料出处")
        self.save.click()
        self.p.locator(".mi-opinion-receipt").filter(has_text="25%").wait_for()
        self.assertEqual(self.posts, [dict(topic_id="101", week=guard.WEEK, number=2,
                                          material="initial", note="补充材料出处")])
        self.assertEqual(self.ballot("部分通过并结项").get_attribute("aria-pressed"), "true")
        self.assertEqual(self.p.input_value(".mi-opinions .partial-mode"), "add")

    def test_cancelling_a_note_clear_does_not_reconfirm_either_ballot(self):
        self.view["items"] = [dict(username="hanssen", decision="通过并结项", note="通过")]
        self.payment["items"] = [dict(username="hanssen", decision="同意拨款", note="按阶段付款",
                                      suggested_amount="80", suggested_currency="USD")]
        prompts = []

        def cancel(dialog):
            prompts.append(dialog.message)
            dialog.dismiss()

        self.open()
        self.note.fill("")
        self.p.once("dialog", cancel)
        self.save.click()
        self.edit_payment()
        self.comment.fill("")
        self.p.once("dialog", cancel)
        self.dialog.locator("[type=submit]").click()
        self.assertEqual(len(prompts), 2)
        self.assertTrue(all("重新表态" in message for message in prompts))
        self.assertTrue(self.dialog.is_visible())
        self.assertEqual(self.posts, [])

    def test_discarding_a_previous_round_draft_also_releases_the_exit_guard(self):
        self.open()
        self.note.fill("上轮的意见")
        self.view.update(topic_id="202")
        self.open()
        self.view.update(topic_id="101", number=3)
        self.open()
        drafts = self.p.locator(".mi-previous-drafts")
        drafts.locator("summary").click()
        self.assertIn("上轮的意见", drafts.inner_text())
        self.assertEqual(self.note.input_value(), "")
        self.p.once("dialog", lambda dialog: dialog.accept())
        drafts.get_by_role("button", name="丢弃草稿").click()
        self.assertFalse(drafts.is_visible())
        self.ui.protected(False)
        self.assertEqual(self.posts, [])

    def test_explicit_discard_only_clears_the_current_subject(self):
        self.open()
        self.note.fill("放弃这条意见")
        self.edit_payment()
        self.comment.fill("保留拨款意见")
        self.dialog.get_by_text("暂存并关闭", exact=True).click()
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.p.locator(".mi-discard-opinion").click()
        self.open(reload=True)
        self.assertEqual(self.note.input_value(), "")
        self.edit_payment()
        self.assertEqual(self.comment.input_value(), "保留拨款意见")
        self.assertEqual(self.posts, [])

    def test_unrecognized_subjects_are_read_only(self):
        self.view["execution"].update(scene="future", choices=["new"])
        self.payment.update(kind="future", choices=["new"])
        self.open()
        self.assertTrue(self.note.evaluate("field => field.readOnly"))
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(self.p.locator(".mi-opinion-buttons button").count(), 0)
        row = self.p.locator('.mi-matter[data-matter="30/payment"]')
        self.assertIn("暂不支持", row.inner_text())
        self.assertEqual(row.locator("button").count(), 0)
        self.assertEqual(self.posts, [])

    def test_closed_period_keeps_local_inputs_for_copy(self):
        self.open()
        self.note.fill("编辑中的验收意见")
        self.edit_payment()
        self.comment.fill("编辑中的拨款意见")
        self.dialog.get_by_text("暂存并关闭", exact=True).click()
        self.view.update(period_closed=True)
        self.open(reload=True)
        self.assertTrue(self.note.evaluate("field => field.readOnly"))
        self.assertEqual(self.note.input_value(), "编辑中的验收意见")
        self.assertTrue(self.save.is_disabled())
        self.p.locator(".mi-previous-drafts summary").click()
        self.assertIn("编辑中的拨款意见", self.p.locator(".mi-previous-drafts").inner_text())
        self.assertEqual(self.posts, [])

    def test_reload_keeps_separate_votes_for_same_floor_and_same_kind(self):
        self.open()
        self.ballot("部分通过并结项").click()
        self.p.fill(".mi-vote-budget", "25%")
        self.note.fill("主事项交付")
        for floor, choice in [(30, "暂缓拨款"), (12, "待补充说明")]:
            self.edit_payment(floor)
            self.decision.select_option(choice)
            self.comment.fill(f"核对第 {floor} 楼凭证")
            self.dialog.get_by_text("暂存并关闭", exact=True).click()
        self.open(reload=True)
        self.assertEqual(self.note.input_value(), "主事项交付")
        self.assertEqual(self.ballot("部分通过并结项").get_attribute("aria-pressed"), "true")
        self.assertEqual(self.p.input_value(".mi-vote-budget"), "25%")
        self.assertEqual(self.p.input_value(".mi-opinions .partial-mode"), "add")
        self.edit_payment()
        self.assertEqual(self.decision.input_value(), "暂缓拨款")
        self.assertEqual(self.comment.input_value(), "核对第 30 楼凭证")
        self.assertEqual(self.posts, [])
        self.dialog.locator("[type=submit]").click()
        self.p.locator('.mi-matter[data-matter="30/payment"] .mi-opinion-receipt').wait_for()
        self.assertEqual(self.posts, [dict(action="vote", topic_id="101", week=guard.WEEK,
                                          id="30/payment", version="30/payment-1",
                                          decision="暂缓拨款", note="核对第 30 楼凭证")])
        self.open(reload=True)
        self.assertEqual(self.note.input_value(), "主事项交付")
        self.save.click()
        self.p.locator(".mi-opinion-receipt").filter(has_text="25%").wait_for()
        body = self.posts[-1]
        self.assertEqual((body["decision"], body["budget_basis"], body["budget"]), ("部分通过并结项", "add", "25%"))
        self.edit_payment(12)
        self.assertEqual(self.decision.input_value(), "待补充说明")
        self.assertEqual(self.comment.input_value(), "核对第 12 楼凭证")

    def test_draft_never_moves_to_another_member_period_or_round(self):
        self.open()
        self.note.fill("本人的本轮草稿")
        self.ballot("通过并结项").click()
        for user, week, number in [("other", guard.WEEK, 2), ("member", "2026-12-23", 2),
                                   ("member", guard.WEEK, 3)]:
            with self.subTest(user=user, week=week, number=number):
                self.ui.data["session"]["username"] = user
                self.view.update(week=week, number=number)
                self.open(reload=True)
                self.assertEqual(self.note.input_value(), "")
                self.assertEqual(self.p.locator(".mi-opinion-buttons [aria-pressed=true]").count(), 0)
        self.view.update(number=2)
        self.open(reload=True)
        self.assertEqual(self.note.input_value(), "本人的本轮草稿")
        self.assertEqual(self.ballot("通过并结项").get_attribute("aria-pressed"), "true")
        self.assertEqual(self.posts, [])

    def test_reload_does_not_rebase_a_draft_onto_changed_material(self):
        self.open()
        self.note.fill("原材料对应的意见")
        self.view["material"] = "changed"
        self.open(reload=True)
        self.assertEqual(self.note.input_value(), "原材料对应的意见")
        self.assertTrue(self.save.is_disabled())
        self.p.locator(".mi-keep-opinion").click()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.save.inner_text(), "仅提交留言")
        self.save.click()
        self.p.locator(".mi-opinion-receipt").filter(has_text="留言").wait_for()
        body, = self.posts
        self.assertEqual((body["material"], body["note"]), ("changed", "原材料对应的意见"))
        self.assertFalse(body.get("decision"))
        self.ui.protected(False)

    def test_changed_payment_requires_review_without_replaying_the_draft_vote(self):
        self.open()
        self.edit_payment()
        self.comment.fill("原请款依据")
        self.decision.select_option("同意拨款")
        self.amount.fill("123.45")
        self.currency.select_option("USD")
        self.dialog.get_by_text("暂存并关闭", exact=True).click()
        self.payment["version"] = "30/payment-2"
        self.open(reload=True)
        self.edit_payment()
        self.assertEqual(self.comment.input_value(), "原请款依据")
        self.assertIn("123.45", self.dialog.inner_text())
        self.assertIn("USD", self.dialog.inner_text())
        self.assertEqual(self.decision.input_value(), "")
        self.assertTrue(self.dialog.locator("[type=submit]").is_disabled())
        self.dialog.get_by_role("button", name="已核对，继续编辑").click()
        self.assertEqual(self.posts, [])
        self.dialog.locator("[type=submit]").click()
        self.p.locator('.mi-matter[data-matter="30/payment"] .mi-opinion-receipt').filter(has_text="仅留言").wait_for()
        self.assertEqual(self.posts, [dict(action="vote", topic_id="101", week=guard.WEEK, id="30/payment",
                                          version="30/payment-2", note="原请款依据")])

    def test_payment_note_does_not_resubmit_an_approval_or_confirm_changed_evidence(self):
        self.payment["items"] = [dict(username="hanssen", decision="同意拨款", note="待查",
                                      suggested_amount="80", suggested_currency="USD")]
        for pending in (False, True):
            with self.subTest(needs_review=pending):
                self.payment["items"][0]["needs_review"] = pending
                self.open()
                self.edit_payment()
                self.assertEqual(self.decision.input_value(), "" if pending else "同意拨款")
                note = "收到新材料，稍后复核" if pending else "补充说明"
                self.comment.fill(note)
                version = self.payment["version"]
                self.dialog.locator("[type=submit]").click()
                self.dialog.wait_for(state="detached")
                self.assertEqual(self.posts.pop(), dict(action="vote", topic_id="101", week=guard.WEEK,
                                                        id="30/payment", version=version, note=note))
                receipt = self.p.locator('.mi-matter[data-matter="30/payment"] .mi-opinion-receipt')
                self.assertEqual("待复核" in receipt.inner_text(), pending)

    def test_payment_amount_only_draft_restores_then_clears_by_explicit_confirmation(self):
        self.payment["items"] = [dict(username="hanssen", decision="同意拨款", note="按阶段付款",
                                      suggested_amount="80", suggested_currency="USD")]
        self.open()
        self.edit_payment()
        self.amount.fill("120.00000001")
        self.currency.select_option("CKB")
        self.dialog.get_by_text("暂存并关闭", exact=True).click()
        self.open(reload=True)
        self.edit_payment()
        self.assertEqual(self.amount.input_value(), "120.00000001")
        self.assertEqual(self.currency.input_value(), "CKB")
        self.dialog.locator("[type=submit]").click()
        self.dialog.wait_for(state="detached")
        body, = self.posts
        self.assertEqual((body["decision"], body["suggested_amount"], body["suggested_currency"]),
                         ("同意拨款", "120.00000001", "CKB"))
        self.edit_payment()
        self.amount.fill("")
        self.p.once("dialog", lambda dialog: dialog.dismiss())
        self.dialog.locator("[type=submit]").click()
        self.assertEqual(len(self.posts), 1)
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.dialog.locator("[type=submit]").click()
        self.dialog.wait_for(state="detached")
        _, cleared = self.posts
        self.assertEqual((cleared["decision"], cleared["suggested_amount"], cleared["suggested_currency"]),
                         ("同意拨款", "", ""))

    def test_empty_payment_amount_and_unchanged_vote_do_not_reconfirm_a_ballot(self):
        self.payment["items"] = [dict(username="hanssen", decision="同意拨款", note="")]
        self.open()
        self.edit_payment()
        self.currency.select_option("CKB")
        self.dialog.locator("[type=submit]").click()
        self.dialog.get_by_role("alert").filter(has_text="没有新的修改").wait_for()
        self.assertEqual(self.posts, [])
        self.comment.fill("请核对付款时间")
        self.dialog.locator("[type=submit]").click()
        self.dialog.wait_for(state="detached")
        self.assertEqual(self.posts, [dict(action="vote", topic_id="101", week=guard.WEEK,
                                          id="30/payment", version="30/payment-1", note="请核对付款时间")])

    def test_reserved_funds_limit_the_proposal_before_submission(self):
        self.view["execution"]["reserved_ckb"] = "50000"
        self.open()
        self.ballot("关停并部分拨款").click()
        self.p.fill(".mi-vote-budget", "75%")
        self.p.get_by_text("超过可用余额").wait_for()
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(self.posts, [])
        self.p.fill(".mi-vote-budget", "69%")
        self.ballot("部分通过并结项").click()
        self.assertEqual(self.p.input_value(".mi-vote-budget"), "")
        self.p.fill(".mi-vote-budget", "20%")
        self.ballot("关停并部分拨款").click()
        self.assertEqual(self.p.input_value(".mi-vote-budget"), "69%")
        self.save.click()
        receipt = self.p.locator(".mi-opinion-receipt").filter(has_text="关停并部分拨款")
        self.assertIn("69%", receipt.inner_text())
        body, = self.posts
        self.assertEqual((body["review_scene"], body["decision"], body["budget"]), ("final", "关停并部分拨款", "69%"))
        self.assertFalse(body.get("budget_basis"))

    def test_unavailable_storage_warns_and_preserves_in_memory_edits(self):
        self.open()
        self.p.evaluate("""() => {
          const save=Storage.prototype.setItem;
          Storage.prototype.setItem=function(...args){
            if (this===sessionStorage) throw new DOMException("Quota exceeded","QuotaExceededError");
            return save.apply(this,args);
          };
        }""")
        self.note.fill("请提交证明")
        warning = self.p.locator(".mi-storage-warning")
        self.assertIn("复制", warning.inner_text())
        self.open()
        self.assertEqual(self.note.input_value(), "请提交证明")
        self.assertTrue(warning.is_visible())
        self.ui.protected()
        self.assertEqual(self.posts, [])

    def test_a_note_on_an_inherited_vote_keeps_it_in_one_click(self):
        del self.view["execution"], self.view["matters"]
        self.view.update(bucket="pending", items=[dict(username="hanssen", decision="待定",
                                                      note="上周留言", origin_week="2026-12-09")])
        self.open()
        self.assertEqual(self.ballot("待定").get_attribute("aria-pressed"), "true")
        self.note.fill("请核实样章的授权")
        self.save.click()
        self.p.locator(".mi-opinion-receipt").filter(has_text="待定").wait_for()
        self.assertEqual(self.p.locator(".mi-withdraw-dialog").count(), 0)
        body, = self.posts
        self.assertEqual(body["note"], "请核实样章的授权")
        self.assertNotIn("decision", body)

    def test_cancelling_payment_withdrawal_keeps_the_vote_and_new_note(self):
        self.payment["items"] = [dict(username="hanssen", decision="暂缓拨款", note="待核")]
        self.open()
        self.edit_payment()
        self.comment.fill("核对收款凭证")
        self.decision.select_option("")
        self.dialog.locator("[type=submit]").click()
        warning = self.p.locator(".mi-withdraw-dialog")
        warning.wait_for()
        self.p.keyboard.press("Enter")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.comment.input_value(), "核对收款凭证")
        self.assertEqual(self.decision.input_value(), "暂缓拨款")

    def test_withdrawal_is_not_the_default_when_editing_an_existing_vote(self):
        self.view["items"] = [dict(username="hanssen", decision="通过并结项", note="已审")]
        self.open()
        self.note.fill("还要补一份记录")
        self.ballot("通过并结项").click()
        self.save.click()
        warning = self.p.locator(".mi-withdraw-dialog")
        warning.wait_for()
        self.assertIn("保留原票", warning.locator(":focus").inner_text())
        self.p.keyboard.press("Enter")
        self.assertEqual(self.posts, [])
        self.assertEqual(self.note.input_value(), "还要补一份记录")
        self.assertEqual(self.ballot("通过并结项").get_attribute("aria-pressed"), "true")
        self.ballot("通过并结项").click()
        self.save.click()
        warning.get_by_text("撤票并留言", exact=True).click()
        self.p.locator(".mi-opinion-receipt").filter(has_text="通过并结项").wait_for()
        body, = self.posts
        self.assertEqual((body["decision"], body["note"]), ("", "还要补一份记录"))
