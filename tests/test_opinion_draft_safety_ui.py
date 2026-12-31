"""Drafts, carried votes and new material: what a committee member must never lose or be misled about."""
import unittest

import test_opinion_editor_ui as editor
from test_review_matters_ui import subject


class DraftSafetyUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(editor.OpinionEditorUI.doClassCleanups)
        editor.OpinionEditorUI.setUpClass()

    def setUp(self):
        self.ui = ui = editor.OpinionEditorUI()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.p = ui.p

    def leaving_warns(self):
        return self.p.evaluate("!window.dispatchEvent(new Event('beforeunload',{cancelable:true}))")

    def set_primary(self, floor, kind="progress", *, explicit=False):
        # A routine weekly post may have a request_floor even though requests is empty.
        item = subject(kind, floor, primary=True)
        item.update(id=f"{floor}/{kind}", version=f"{floor}/{kind}-1")
        self.ui.view["matters"]["items"] = [item]
        self.ui.view.update(floor=floor, material=f"floor-{floor}")
        requests = [dict(floor=str(floor), scene=kind, summary=f"申请 #{floor}")] if explicit else []
        self.ui.view["execution"].update(scene=kind, choices=item["choices"], request_floor=str(floor),
                                         requests=requests)

    def reuse_note(self):
        old = self.p.locator(".mi-previous-drafts")
        old.locator("summary").click()
        old.get_by_role("button", name="沿用这段留言").click()

    def save_payment_draft(self):
        self.ui.edit_payment()
        self.ui.comment.fill("先核对付款凭证")
        self.ui.decision.select_option("同意拨款")
        self.ui.amount.fill("200000")
        self.ui.currency.select_option("CKB")
        self.ui.dialog.get_by_role("button", name="暂存并关闭").click()
        self.ui.dialog.wait_for(state="detached")

    def test_a_saved_matter_draft_still_warns_before_the_tab_closes(self):
        self.ui.open()
        self.save_payment_draft()
        self.assertTrue(self.leaving_warns())
        self.p.evaluate("OpinionDrafts.clear()")
        self.assertFalse(self.leaving_warns())

    def test_drafts_warn_after_a_reload_before_the_project_is_reopened(self):
        self.ui.open()
        self.ui.note.fill("刷新前的意见")
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.p.reload()
        self.p.wait_for_function("()=>document.querySelector('#meetingTitle').value==='Fixture'")
        self.assertTrue(self.leaving_warns())

    def test_stored_opinion_drafts_do_not_lock_the_task_list(self):
        self.ui.open()
        self.ui.note.fill("还没写完")
        self.assertTrue(self.p.evaluate("SparkEdits.hasUnsaved()"))
        self.assertFalse(self.p.evaluate("SparkEdits.hasUnsaved(true)"))
        self.assertEqual(self.p.evaluate("document.documentElement.dataset.sparkUnsaved"), "1")

    def test_a_new_main_round_keeps_the_draft_of_an_unchanged_matter(self):
        self.ui.open()
        self.save_payment_draft()
        self.ui.view.update(number=3, material="round-3")
        self.ui.open(reload=True)
        old = self.p.locator(".mi-previous-drafts")
        old.locator("summary").click()
        self.assertNotIn("沿用这段留言", old.inner_text())
        self.assertEqual(self.ui.note.input_value(), "")
        self.assertEqual(self.ui.posts, [])
        old.get_by_role("button", name="恢复本项草稿").click()
        self.assertEqual((self.ui.comment.input_value(), self.ui.decision.input_value(),
                          self.ui.amount.input_value(), self.ui.currency.input_value()),
                         ("先核对付款凭证", "同意拨款", "200000", "CKB"))
        self.ui.dialog.locator("[type=submit]").click()
        self.ui.dialog.wait_for(state="detached")
        self.assertEqual(self.ui.posts[0]["suggested_amount"], "200000")

    def test_only_the_matching_payment_row_offers_to_restore_after_a_new_round(self):
        self.ui.open()
        self.save_payment_draft()
        self.ui.view.update(number=3, material="round-3")
        self.ui.open(reload=True)
        other = self.p.locator('.mi-matter[data-matter="12/payment"]')
        self.assertEqual(other.get_by_role("button", name="恢复本项草稿").count(), 0)
        row = self.p.locator('.mi-matter[data-matter="30/payment"]')
        row.get_by_role("button", name="恢复本项草稿").click()
        self.assertEqual(self.ui.comment.input_value(), "先核对付款凭证")
        self.assertEqual(self.ui.amount.input_value(), "200000")
        self.assertEqual(self.ui.posts, [])

    def test_escape_and_close_keep_a_saved_draft(self):
        self.ui.open()
        self.save_payment_draft()
        self.ui.edit_payment()
        self.p.keyboard.press("Escape")
        self.ui.dialog.wait_for(state="detached")
        self.ui.edit_payment()
        self.assertEqual(self.ui.comment.input_value(), "先核对付款凭证")

    def test_new_material_allows_writing_and_blocks_only_the_submission(self):
        self.ui.view.update(suspended=True)
        self.ui.open()
        self.ui.note.fill("更新材料前先写")
        self.ui.ballot("通过并结项").click()
        self.assertTrue(self.ui.save.is_disabled())
        self.assertIn("可以先写", self.p.locator(".mi-current-vote").inner_text())
        self.assertNotIn("原票", self.p.locator(".mi-current-vote").inner_text())
        self.assertIn("更新已知项目的跟帖", self.p.locator(".mi-current-vote").inner_text())
        self.assertEqual(self.p.locator(".mi-current-vote button").count(), 0)
        self.assertEqual(self.ui.posts, [])

    def test_live_discussion_does_not_recommend_an_unavailable_refresh(self):
        self.ui.view.update(suspended=True, materials=dict(pending=True), can_refresh_topic=True)
        self.ui.open()
        self.p.evaluate("()=>{SparkMeeting.locked=()=>true}")
        self.p.locator(".mi-reload-opinions").click()
        hint = self.p.locator(".mi-current-vote").filter(has_text="会后")
        hint.wait_for()
        self.assertNotIn("更新已知项目的跟帖", hint.inner_text())
        self.assertFalse(self.p.get_by_role("button", name="更新本项目材料").is_visible())
        self.assertTrue(self.ui.save.is_disabled())

    def test_new_weekly_post_keeps_input_but_requires_review_in_the_same_round(self):
        self.set_primary(30)
        self.ui.open()
        self.ui.note.fill("进展符合预期")
        self.ui.ballot("肯定与鼓励").click()
        self.set_primary(31)
        self.p.locator(".mi-reload-opinions").click()
        keep = self.p.locator(".mi-keep-opinion")
        keep.wait_for()
        self.assertEqual(self.ui.note.input_value(), "进展符合预期")
        self.assertIn("#31", self.p.locator(".mi-editor-head").inner_text())
        self.assertTrue(self.ui.save.is_disabled())
        keep.click()
        self.assertEqual(self.ui.posts, [])
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        body, = self.ui.posts
        self.assertEqual((body["material"], body["decision"], body["note"]), ("floor-31", "肯定与鼓励", "进展符合预期"))

    def test_a_previous_draft_brings_back_text_but_never_a_vote(self):
        self.set_primary(30)
        self.ui.open()
        self.ui.note.fill("上一轮的理由")
        self.ui.ballot("肯定与鼓励").click()
        self.set_primary(31)
        self.ui.view.update(number=3)
        self.ui.open(reload=True)
        self.assertEqual(self.ui.note.input_value(), "")
        self.reuse_note()
        self.assertEqual(self.ui.note.input_value(), "上一轮的理由")
        self.assertEqual(self.p.locator(".mi-opinion-buttons [aria-pressed=true]").count(), 0)
        self.assertIn("上一轮的理由", self.p.locator(".mi-previous-drafts").inner_text())
        self.assertEqual(self.ui.posts, [])

    def test_different_requests_of_the_same_kind_cannot_share_a_draft(self):
        for kind, decision in (("progress", "回应问题"), ("final", "关停并部分拨款")):
            with self.subTest(kind=kind):
                self.ui.view["topic_id"] = "101" if kind == "progress" else "202"
                self.set_primary(30, kind, explicit=True)
                self.ui.open()
                self.ui.note.fill("仅针对第 30 楼")
                self.ui.ballot(decision).click()
                if kind == "final":
                    self.p.fill(".mi-vote-budget", "20%")
                self.set_primary(31, kind, explicit=True)
                self.ui.open(reload=True)
                self.assertEqual(self.ui.note.input_value(), "")
                self.assertEqual(self.p.locator(".mi-opinion-buttons [aria-pressed=true]").count(), 0)
                self.assertEqual(self.p.input_value(".mi-vote-budget"), "")
                old = self.p.locator(".mi-previous-drafts")
                old.locator("summary").click()
                self.assertIn("仅针对第 30 楼", old.inner_text())
                self.assertNotIn("沿用这段留言", old.inner_text())
                self.assertEqual(self.ui.posts, [])

    def test_reused_note_clears_both_draft_and_exit_guard_after_visiting_another_project(self):
        self.ui.open()
        self.ui.note.fill("核对后可继续")
        original = self.ui.view
        self.ui.view = dict(original, topic_id="202", material="other")
        self.ui.open()
        self.ui.view = dict(original, number=3, material="round-3")
        self.ui.open()
        self.reuse_note()
        self.assertTrue(self.leaving_warns())
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        self.assertEqual(self.ui.posts[0]["note"], "核对后可继续")
        self.assertFalse(self.leaving_warns())
        self.assertFalse(self.p.evaluate("OpinionDrafts.any()"))
        self.assertEqual(self.p.locator(".mi-previous-drafts").count(), 0)

    def test_refresh_recognizes_a_saved_reused_note_after_response_loss(self):
        self.ui.open()
        self.ui.note.fill("只沿用这段文字")
        self.ui.view.update(number=3, material="round-3")
        self.ui.open(reload=True)
        self.reuse_note()
        self.ui.open(reload=True)
        self.p.route("**/api/meeting-items/opinions", lambda route: route.abort(), times=1)
        self.ui.save.click()
        self.p.locator(".mi-opinion-notice").filter(has_text="尚不确定").wait_for()
        self.assertTrue(self.leaving_warns())
        self.ui.view.update(material="saved", items=[
            dict(username=self.ui.view["username"], decision="", note="只沿用这段文字")])
        self.p.locator(".mi-reload-opinions").click()
        self.ui.save.filter(has_text="无新修改").wait_for()
        self.assertFalse(self.leaving_warns())
        self.assertEqual(self.p.locator(".mi-previous-drafts").count(), 0)

    def test_submitting_a_replacement_note_or_only_part_of_a_draft_preserves_the_original(self):
        for with_amount in (False, True):
            with self.subTest(with_amount=with_amount):
                self.ui.view.update(topic_id="202" if with_amount else "101", number=2, items=[], material="round-2")
                self.ui.open()
                self.ui.note.fill("原稿的理由")
                if with_amount:
                    self.ui.ballot("关停并部分拨款").click()
                    self.p.fill(".mi-vote-budget", "20%")
                self.ui.view.update(number=3, material="round-3")
                self.ui.open(reload=True)
                self.reuse_note()
                if not with_amount:
                    self.ui.note.fill("改写为完全不同的理由")
                self.ui.save.click()
                self.p.locator(".mi-opinion-receipt").wait_for()
                self.assertNotIn("decision", self.ui.posts[-1])
                self.assertNotIn("budget", self.ui.posts[-1])
                self.ui.open(reload=True)
                old = self.p.locator(".mi-previous-drafts")
                old.locator("summary").click()
                self.assertIn("原稿的理由", old.inner_text())
                if with_amount:
                    self.assertIn("20%", old.inner_text())

    def test_removed_payment_draft_cannot_be_moved_into_the_primary(self):
        self.ui.open()
        self.save_payment_draft()
        self.ui.view["matters"]["items"].remove(self.ui.payment)
        self.ui.open(reload=True)
        old = self.p.locator(".mi-previous-drafts")
        old.locator("summary").click()
        self.assertIn("200000 CKB", old.inner_text())
        self.assertEqual(old.locator("button").all_text_contents(), ["丢弃草稿"])
        self.ui.note.fill("只针对交付的意见")
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        self.ui.open(reload=True)
        old.locator("summary").click()
        self.assertIn("先核对付款凭证", old.inner_text())
        self.assertNotIn("suggested_amount", self.ui.posts[0])

    def test_new_payment_revision_across_rounds_never_restores_the_previous_amount(self):
        self.ui.open()
        self.save_payment_draft()
        self.ui.view.update(number=3, material="round-3")
        self.ui.payment["version"] = "another-revision"
        self.ui.open(reload=True)
        old = self.p.locator(".mi-previous-drafts")
        old.locator("summary").click()
        self.assertEqual(old.locator("button").all_text_contents(), ["丢弃草稿"])
        row = self.p.locator('.mi-matter[data-matter="30/payment"]')
        self.assertEqual(row.get_by_role("button", name="恢复本项草稿").count(), 0)
        self.ui.edit_payment()
        self.assertEqual(self.ui.comment.input_value(), "")
        self.assertEqual(self.ui.decision.input_value(), "")
        self.assertEqual(self.ui.amount.input_value(), "")

    def test_another_account_cannot_see_or_clear_markers_or_drafts(self):
        self.ui.open()
        self.save_payment_draft()
        self.ui.ui.data["session"]["username"] = "other"
        self.ui.open(reload=True)
        self.assertFalse(self.leaving_warns())
        self.p.evaluate("OpinionDrafts.clear()")
        self.ui.ui.data["session"]["username"] = "member"
        self.ui.open(reload=True)
        self.assertTrue(self.leaving_warns())
        self.ui.edit_payment()
        self.assertEqual(self.ui.comment.input_value(), "先核对付款凭证")

    def test_local_talk_bindings_with_the_same_login_have_separate_drafts(self):
        session = self.ui.ui.data["session"]
        session.update(username="local-admin", committee_member=False, draft_identity=None, forum_username="reader-a")
        self.ui.view.update(username="local-admin", can_vote=False)
        self.ui.open(reload=True)
        self.ui.note.fill("留在第一个绑定账号")
        session["forum_username"] = "reader-b"
        self.ui.open(reload=True)
        self.assertEqual(self.ui.note.input_value(), "")
        self.assertFalse(self.leaving_warns())
        self.p.evaluate("OpinionDrafts.clear()")
        session["forum_username"] = "@Reader-A"
        self.ui.open(reload=True)
        self.assertEqual(self.ui.note.input_value(), "留在第一个绑定账号")
        self.assertTrue(self.leaving_warns())

    def test_storage_failure_keeps_the_navigation_guard_after_closing_a_payment(self):
        self.ui.open()
        self.p.evaluate("()=>{Storage.prototype.setItem=()=>{throw new DOMException('QuotaExceededError')}}")
        self.save_payment_draft()
        self.assertTrue(self.p.evaluate("SparkEdits.hasUnsaved(true)"))
        self.assertTrue(self.leaving_warns())
        self.ui.edit_payment()
        self.assertEqual(self.ui.comment.input_value(), "先核对付款凭证")
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.ui.dialog.get_by_role("button", name="丢弃草稿").click()
        self.ui.dialog.wait_for(state="detached")
        self.assertFalse(self.leaving_warns())

    def test_pending_material_check_keeps_a_stored_draft_and_requires_review(self):
        self.ui.view.update(suspended=True, materials=dict(pending=True), can_check_topic=True, can_refresh_topic=False)
        self.ui.open()
        self.ui.note.fill("先核对申请人补件")
        self.ui.view.update(suspended=False, materials=dict(pending=False), material="changed")
        self.p.route("**/api/meeting-items/check-topic", lambda route: route.fulfill(json=dict(
            self.ui.view, topic_check=dict(outcome="updated", changed_floors=[]))))
        self.p.get_by_role("button", name="检查本项目更新").click()
        keep = self.p.locator(".mi-keep-opinion")
        keep.wait_for()
        self.assertTrue(self.ui.save.is_disabled())
        self.assertEqual(self.ui.note.input_value(), "先核对申请人补件")
        keep.click()
        self.assertFalse(self.ui.save.is_disabled())
        self.assertEqual(self.ui.posts, [])

    def test_pending_material_check_stops_if_tab_could_not_preserve_the_draft(self):
        self.ui.view.update(suspended=True, materials=dict(pending=True), can_check_topic=True, can_refresh_topic=False)
        self.ui.open()
        self.p.evaluate("()=>{Storage.prototype.setItem=()=>{throw new DOMException('QuotaExceededError')}}")
        self.ui.note.fill("草稿暂存失败")
        calls = []
        self.p.route("**/api/meeting-items/check-topic", lambda route: calls.append(route.request.url) or route.abort())
        self.p.get_by_role("button", name="检查本项目更新").click()
        self.p.locator(".mi-opinion-notice", has_text="有未提交内容").wait_for()
        self.assertEqual(self.ui.note.input_value(), "草稿暂存失败")
        self.assertEqual(calls, [])

    def test_a_single_project_update_keeps_the_draft_but_requires_review(self):
        self.ui.view.update(suspended=True, materials=dict(pending=True), can_refresh_topic=True)
        self.ui.open()
        self.ui.note.fill("待核对的意见")
        self.ui.view.update(suspended=False, materials=dict(pending=False), material="changed")
        self.p.route("**/api/meeting-items/refresh-topic", lambda route: route.fulfill(json=self.ui.view))
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.p.get_by_role("button", name="更新本项目材料").click()
        self.p.locator(".mi-keep-opinion").wait_for()
        self.assertTrue(self.ui.save.is_disabled())
        self.assertEqual(self.ui.note.input_value(), "待核对的意见")
        self.p.locator(".mi-keep-opinion").click()
        self.assertEqual(self.ui.note.input_value(), "待核对的意见")
        self.assertFalse(self.ui.save.is_disabled())
        self.assertEqual(self.ui.posts, [])

    def carried(self):
        del self.ui.view["execution"], self.ui.view["matters"]
        self.ui.view.update(bucket="pending", votes={"待定": 3}, items=[
            dict(username=self.ui.view["username"], decision="待定", note="上周留言", origin_week="2026-12-09")])
        self.ui.open()

    def test_a_carried_vote_can_be_confirmed_or_changed_for_this_week(self):
        self.carried()
        self.assertEqual(self.ui.save.inner_text(), "本周继续「待定」")
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        self.assertEqual(self.ui.posts.pop()["decision"], "待定")
        self.ui.ballot("通过").click()
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").filter(has_text="→ 通过").wait_for()
        self.assertEqual(self.ui.posts.pop()["decision"], "通过")

    def test_carried_note_only_and_explicit_reconfirmation_use_distinct_requests(self):
        self.ui.view.update(carried_confirmation_required=True)
        self.carried()
        self.ui.note.fill("本期仅更新留言")
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        note, = self.ui.posts
        self.assertEqual(note["note"], "本期仅更新留言")
        self.assertFalse({"decision", "confirm_carried", "budget", "review_scene"} & note.keys())
        self.assertEqual(self.ui.save.inner_text(), "本周继续「待定」")
        with self.p.expect_request("**/api/meeting-items/opinions") as req:
            self.ui.save.click()
        body = req.value.post_data_json
        self.assertEqual(body["decision"], "待定")
        self.assertIs(body["confirm_carried"], True)

    def test_only_confirmed_withdrawal_supersedes_a_carried_vote(self):
        self.ui.view.update(carried_confirmation_required=True)
        self.carried()
        self.ui.ballot("待定").click()
        self.ui.save.click()
        warning = self.p.locator(".mi-withdraw-dialog")
        warning.wait_for()
        self.assertFalse(self.ui.posts)
        warning.get_by_text("撤票并留言", exact=True).click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        body, = self.ui.posts
        self.assertEqual(body["decision"], "")
        self.assertIs(body["confirm_carried"], True)

    def test_a_changed_inherited_vote_cannot_be_reconfirmed_by_a_note(self):
        self.ui.view.update(warning="预审材料已有变化", carried_confirmation_required=True)
        self.carried()
        self.assertIn("重新表态", self.p.locator(".mi-current-vote").inner_text())
        self.assertIn("需重新表态", self.p.locator(".mi-editor-meta").first.inner_text())
        self.assertEqual(self.ui.ballot("待定").get_attribute("aria-pressed"), "false")
        self.ui.note.fill("只写意见，不能自动确认旧票")
        self.assertTrue(self.ui.save.is_disabled())
        self.assertEqual(self.ui.posts, [])
        self.ui.ballot("待定").click()
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        self.assertEqual(self.ui.posts[0]["decision"], "待定")
        self.assertIs(self.ui.posts[0]["confirm_carried"], True)

    def test_live_meeting_requires_an_explicit_vote_even_without_a_material_warning(self):
        self.p.evaluate("()=>{SparkMeeting.joinedHere=()=>true}")
        self.carried()
        self.ui.note.fill("本周补充说明")
        self.assertTrue(self.ui.save.is_disabled())
        self.ui.ballot("待定").click()
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        self.assertEqual(self.ui.posts[0]["decision"], "待定")

    def test_a_partial_shutdown_must_leave_a_balance_like_the_formal_decision(self):
        self.ui.open()
        self.ui.ballot("关停并部分拨款").click()
        self.p.fill(".mi-vote-budget", "80%")
        self.assertTrue(self.ui.save.is_disabled())
        self.p.get_by_text("正式决议不接受").wait_for()
        self.p.fill(".mi-vote-budget", "79%")
        self.assertFalse(self.ui.save.is_disabled())

    def test_the_payment_dialog_shows_request_grant_paid_and_balance(self):
        self.ui.view["execution"]["requests"] = [dict(floor="30", summary="申请发放剩余资金 40%")]
        self.ui.open()
        self.ui.edit_payment()
        facts = self.ui.dialog.locator(".mi-funds").inner_text()
        for text in ("申请发放剩余资金 40%", "1,000 USD / 500,000 CKB", "100,000 CKB", "400,000 CKB"):
            self.assertIn(text, facts)

    def test_payment_overspend_is_a_warning_only_and_unknowns_are_not_zero(self):
        self.ui.view["execution"].update(requests=[dict(floor=12, summary="其他楼的请款")])
        self.ui.open()
        self.ui.edit_payment()
        self.assertNotIn("其他楼的请款", self.ui.dialog.locator(".mi-funds").inner_text())
        self.ui.decision.select_option("同意拨款")
        self.ui.currency.select_option("CKB")
        self.ui.amount.fill("400000.00000001")
        self.ui.dialog.get_by_text("建议金额超过可用余额", exact=False).wait_for()
        self.assertTrue(self.ui.dialog.locator("[type=submit]").is_enabled())
        self.ui.amount.fill("400000")
        self.assertNotIn("建议金额超过", self.ui.dialog.inner_text())
        self.ui.view["execution"]["paid_ckb"] = None
        self.ui.open(reload=True)
        self.ui.edit_payment()
        self.assertEqual(self.ui.dialog.locator(".mi-funds dd").last.inner_text(), "待核")

    def test_primary_receipt_links_to_other_matters_without_inventing_vote_tasks(self):
        self.ui.payment.update(kind="question", label="申请人问题")
        self.ui.open()
        self.ui.ballot("通过并结项").click()
        self.ui.save.click()
        receipt = self.p.locator(".mi-opinion-receipt")
        receipt.get_by_role("button", name="查看其他事项").click()
        self.assertNotIn("待你表态", receipt.inner_text())
        self.assertNotIn("待我表态", self.p.locator(".mi-opinion-jump").inner_text())
        self.assertTrue(self.p.locator(".mi-matters").evaluate("node=>node.open"))

    def test_restarting_the_review_is_apart_from_submitting_and_names_the_cost(self):
        self.ui.view.update(can_restart=True, votes={"通过并结项": 3})
        self.ui.open()
        restart = self.p.get_by_role("button", name="开启新一轮评审")
        self.assertFalse(restart.evaluate("(node)=>node.parentElement===document.querySelector('.mi-save-opinion').parentElement"))
        asked = []
        self.p.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
        restart.click()
        self.assertIn("主事项的 3 票将停止计票", asked[0])

    def test_a_draft_left_in_an_earlier_period_is_shown_when_the_project_returns(self):
        self.ui.open()
        self.ui.note.fill("上一期没有提交的意见")
        moved = self.p.evaluate("""()=>{const id=Object.keys(sessionStorage).find(key=>key.startsWith('spark.opinion.v1:'));
          const text=sessionStorage.getItem(id),week=JSON.parse(id.slice(17,id.indexOf(']:')+1))[4];
          const day=new Date(week+'T00:00:00Z');day.setUTCDate(day.getUTCDate()-7);
          sessionStorage.removeItem(id);sessionStorage.setItem(id.replace(week,day.toISOString().slice(0,10)),text);
          meetingOpinionEdits.clear();return text}""")
        self.assertIn("上一期没有提交的意见", moved)
        self.ui.open(reload=True)
        old = self.p.locator(".mi-previous-drafts")
        old.locator("summary").click()
        self.assertIn("上一期没有提交的意见", old.inner_text())
        self.assertEqual(self.ui.note.input_value(), "")
        badge = self.p.evaluate("""([topic,week])=>{
          const row=document.createElement('div');
          OpinionDrafts.mark(row,topic,week);
          return row.textContent
        }""", [self.ui.view["topic_id"], self.ui.view["week"]])
        self.assertIn("草稿", badge)

    def submit_in_view(self):
        return self.p.evaluate("""()=>{const box=document.querySelector('#miDetail').getBoundingClientRect(),
          b=document.querySelector('.mi-save-opinion').getBoundingClientRect();
          return b.top>=Math.max(0,box.top)-1&&b.bottom<=Math.min(innerHeight,box.bottom)+1}""")

    def test_write_shortcut_reaches_the_ballot_on_narrow_windows(self):
        for width, height in ((1200, 800), (1024, 768), (390, 844)):
            with self.subTest(width=width):
                self.p.set_viewport_size(dict(width=width, height=height))
                self.ui.open()
                self.p.evaluate("setMiFocus('detail')")
                self.p.locator(".mi-opinion-jump button").first.click()
                self.assertTrue(self.submit_in_view())

    def test_opening_the_amount_after_a_jump_keeps_submit_visible_on_a_laptop(self):
        self.p.set_viewport_size(dict(width=1366, height=768))
        self.ui.view['execution'].update(scene="milestone", choices=[
            "通过评审", "待补充说明", "关停并部分拨款", "关停且不再拨款"])
        self.ui.view["matters"]["items"][0].update(kind="milestone", label="阶段交付评审", id="30/milestone")
        self.ui.open()
        self.p.locator(".mi-opinion-jump button").first.click()
        self.ui.note.fill("按本期交付范围建议拨付 40%。")
        self.ui.ballot("通过评审").click()
        self.p.fill(".mi-vote-budget", "40%")
        self.assertTrue(self.submit_in_view())

    def test_reusing_an_old_note_brings_the_ballot_into_view(self):
        old = dict(username=self.ui.view["username"], decision="通过并结项", note="上一轮的理由", needs_review=True,
                   updated_at="2026-12-19T10:00:00Z", basis=dict(floor=30))
        self.ui.view.update(period_reviews=[dict(number=1, reason="重新评审", items=[old] * 4)],
                            pending_reviewers=[old["username"]], period_reviewers=1)
        self.ui.open()
        self.p.get_by_role("button", name="沿用留言，重新表态").first.click()
        self.assertEqual(self.ui.note.input_value(), "上一轮的理由")
        self.assertTrue(self.submit_in_view())

    def test_a_lost_response_asks_to_check_before_submitting_again(self):
        self.ui.open()
        self.p.route("**/api/meeting-items/*", lambda route:
                     route.abort() if route.request.method == "POST" else route.fallback())
        self.ui.note.fill("网络断开时的意见")
        self.ui.save.click()
        self.p.locator(".mi-opinion-notice").filter(has_text="尚不确定是否已提交").wait_for()
        self.assertEqual(self.ui.note.input_value(), "网络断开时的意见")
        self.ui.edit_payment()
        self.ui.comment.fill("本项也断网")
        self.ui.dialog.locator("[type=submit]").click()
        alert = self.ui.dialog.get_by_role("alert").filter(has_text="尚不确定是否已提交")
        alert.wait_for()
        self.assertIn("暂存并关闭", alert.inner_text())
        self.assertIn("刷新意见", alert.inner_text())
        self.assertEqual(self.ui.comment.input_value(), "本项也断网")

    def test_a_changed_account_is_not_told_to_refresh_opinions(self):
        self.ui.open()
        self.ui.edit_payment()
        self.ui.comment.fill("换账号前写的意见")
        self.p.route("**/api/meeting-items/matters", lambda route: route.fulfill(
            status=403, json=dict(error="登录身份已变化，请刷新页面核对账号。")))
        self.ui.dialog.locator("[type=submit]").click()
        alert = self.ui.dialog.get_by_role("alert").filter(has_text="核对账号")
        alert.wait_for()
        self.assertNotIn("刷新意见", alert.inner_text())
        self.assertEqual(self.ui.comment.input_value(), "换账号前写的意见")

    def test_late_submission_failure_identifies_the_original_project_and_keeps_input(self):
        self.ui.open()
        self.ui.note.fill("离开前提交的意见")
        held = []
        self.p.route("**/api/meeting-items/opinions", lambda route: held.append(route), times=1)
        with self.p.expect_request("**/api/meeting-items/opinions"):
            self.ui.save.click()
        first = self.ui.view
        self.ui.view = dict(first, topic_id="202", material="other")
        self.ui.open()
        held[0].abort()
        self.p.locator("#toast").filter(has_text="#101").wait_for()
        self.assertEqual(self.ui.note.input_value(), "")
        self.ui.view = first
        self.ui.open()
        self.assertEqual(self.ui.note.input_value(), "离开前提交的意见")

    def test_thousands_separators_are_not_a_new_amount(self):
        self.ui.payment["items"] = [dict(username=self.ui.view["username"], decision="同意拨款", note="金额已核对",
                                         suggested_amount="200000", suggested_currency="CKB")]
        self.ui.open()
        self.ui.edit_payment()
        self.ui.amount.fill("200,000")
        self.ui.comment.fill("只改这一句")
        self.ui.dialog.locator("[type=submit]").click()
        self.ui.dialog.wait_for(state="detached")
        body, = self.ui.posts
        self.assertNotIn("decision", body)
        self.assertNotIn("suggested_amount", body)

    def test_signing_out_leaves_no_opinion_text_for_the_next_account(self):
        self.ui.open()
        self.ui.note.fill("只属于本人的草稿")
        self.p.route("**/api/logout", lambda route: route.fulfill(json={}))
        self.p.evaluate("""()=>{window.__left=null;const remove=Storage.prototype.removeItem;
          Storage.prototype.removeItem=function(key){remove.call(this,key);window.__left=JSON.stringify({...sessionStorage})}}""")
        self.p.on("dialog", lambda dialog: dialog.accept())
        with self.p.expect_navigation():
            self.p.evaluate("document.querySelector('#logout').click()")
        self.assertNotIn("只属于本人的草稿", self.p.evaluate("JSON.stringify({...sessionStorage})"))

    def test_a_response_for_another_member_never_replaces_the_editor(self):
        self.ui.open()
        self.ui.note.fill("本人的意见")
        self.p.route("**/api/meeting-items/opinions", lambda route: route.fulfill(json=dict(self.ui.view, username="other")))
        self.ui.save.click()
        self.p.locator(".mi-opinion-notice").filter(has_text="请回原项目和轮次核对").wait_for()
        self.assertEqual(self.ui.note.input_value(), "本人的意见")
        self.assertEqual(self.p.locator(".mi-opinion-status").inner_text(), "尚未提交")


if __name__ == "__main__":
    unittest.main()
