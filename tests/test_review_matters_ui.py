"""Offline Chromium. CellCat 11308/23 and Tranfr 10644/30 are public posts.
Reviewer actions, revisions, timestamps and permissions are simulated here.
"""
import unittest

import test_live_meeting_frontend as live
from spark_web.execution_scenes import SCENES


def subject(kind, floor, **extra):
    labels = dict(progress="日常项目跟进", final="最终交付评审", milestone="阶段交付评审", payment="拨款申请")
    return dict(id=kind, kind=kind, label=labels[kind], floor=floor, version=kind+"-1",
                choices=SCENES.get(kind, ["同意拨款", "待补充说明", "暂缓拨款"]), items=[], **extra)


class ReviewMattersUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        self.ui = ui = live.MeetingUI()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.addCleanup(ui.tearDown)
        self.p, self.posts = ui.page, []
        self.dialog = self.p.locator(".mi-matter-dialog")
        self.data = dict(version="list-1", kinds=dict(final="最终交付评审", milestone="阶段交付评审"),
                         floors=[20], items=[subject("progress", 20, primary=True)],
                         hint="请核对申请人最新楼层。")
        self.p.route("**/api/meeting-items/matters", self.submit)

    def open(self, member="zz_tovarishch", *, payment=False, old_server=False, advice=None, checks=None):
        can_vote = member != live.LIAISON
        self.data.update(can_propose=can_vote, can_vote=can_vote, can_merge=not can_vote,
                         can_comment=True, can_discover=can_vote)
        topic, title, week, floor, excerpt = ("11308", "CellCat", "2026-12-23", 23, "请委员会审阅并确认 M4 结项验收。")
        if payment:
            topic, title, week, floor = "10644", "Tranfr", "2026-11-04", 30
            excerpt = "requesting remaining milestone payment. Thank you."
            self.data.update(floors=[30], items=[subject("final", 30, primary=True), subject("payment", 30)])
            if advice is not None:
                self.data["items"][1].update(suggestion_scales={"CKB": 8, "USD": 2}, **advice)
        self.payload = dict(topic_id=topic, week=week, username=member, number=4, items=[], votes={},
                            bucket="in_progress", can_vote=can_vote, material="primary-4",
                            execution=dict(scene=self.data["items"][0]["kind"],
                                           choices=self.data["items"][0]["choices"]))
        if checks is not None:
            self.payload.update(materials=dict(basis_floor=20, latest_floor=20), can_refresh_topic=not can_vote)
            if checks:
                self.payload["can_check_topic"] = True
        if not old_server:
            self.payload["matters"] = self.data
        self.ui.room["member"] = member
        self.ui.show(popup=True)
        self.p.route("**/api/meeting-items/opinions*", lambda route: route.fulfill(json=self.payload))
        self.p.evaluate("""agenda=>{
           state.agenda=agenda;renderMeetingItems();
        }""", dict(week=week, items=dict(in_progress=[dict(post_id=topic, title=title,
                                                            latest_op_floor=floor, latest_op_content=excerpt)])))
        self.p.locator("#mi-in_progress .mi-item").click()
        self.p.locator(".mi-own-opinion:enabled").wait_for()

    def submit(self, route):
        body = route.request.post_data_json
        self.posts.append(body)
        if body["action"] == "discover":
            self.data.update(floors=[20, 23], version="list-2")
        elif body["action"] == "propose":
            self.data["items"].append(subject(body["kind"], body["floor"]))
        elif body["action"] == "vote":
            item = next(row for row in self.data["items"] if row["id"] == body["id"])
            item["items"].append(dict(username=self.payload["username"], note=body["note"],
                                      decision=body.get("decision", ""), updated_at="2026-12-29T11:00:00Z"))
        elif body["action"] == "merge":
            self.data["items"][0]["merged_reviews"] = self.data["items"].pop()["items"]
        route.fulfill(json=self.payload)

    def click(self, name):
        self.p.get_by_role("button", name=name, exact=True).click()

    def submit_matter(self):
        self.dialog.get_by_role("button", name="提交本项意见", exact=True).click()

    def material_check(self, member, *, legacy=False):
        import test_cellcat_replay as cell
        floor = cell.source_posts()[-1]["post_number"]
        self.change = dict(outcome="review", version="week-and-evidence", changed_floors=[floor],
                           message="新材料待联络员核对")
        self.open(member, checks=not legacy)

        def reply(route):
            self.posts.append(route.request.post_data_json)
            if route.request.url.endswith("/check-topic"):
                return route.fulfill(json=dict(self.payload, topic_check=self.change))
            route.fulfill(json=dict(self.payload, number=5, materials=dict(basis_floor=floor, latest_floor=floor)))

        self.p.route("**/api/meeting-items/check-topic", reply)
        self.p.route("**/api/meeting-items/refresh-topic", reply)

    def test_check_links_to_real_floor_without_permission_to_adopt(self):
        self.material_check("hanssen")
        editor = self.p.locator(".mi-own-opinion")
        editor.fill("尚未写完")
        self.click("检查本项目更新")
        self.assertFalse(self.posts)
        self.assertEqual(editor.input_value(), "尚未写完")
        self.p.locator(".mi-opinion-notice", has_text="有未提交内容").wait_for()
        editor.fill("")
        self.click("检查本项目更新")
        period = self.p.locator(".mi-period").filter(has_text=self.change["message"])
        self.assertEqual(period.get_by_text("#23", exact=True).get_attribute("href"), "https://talk.nervos.org/t/11308/23")
        self.assertFalse(self.p.get_by_role("button", name="采用本项目材料", exact=True).count())
        self.assertEqual(self.posts, [dict(topic_id="11308", week="2026-12-23")])

        editor.fill("待核对第 23 楼")
        self.p.locator(".mi-opinion-buttons").get_by_role("button", name="提醒更新", exact=True).click()
        self.assertTrue(self.p.locator(".mi-save-opinion").is_disabled())
        self.assertEqual(editor.input_value(), "待核对第 23 楼")
        self.assertIn("请联络员核对并采用材料", self.p.locator(".mi-current-vote").inner_text())
        self.click("刷新意见")
        self.p.locator(".mi-own-opinion:enabled").wait_for()
        self.assertTrue(self.p.locator(".mi-save-opinion").is_disabled())
        self.assertEqual(editor.input_value(), "待核对第 23 楼")

    def test_material_conflict_allows_check_with_a_saved_local_draft(self):
        self.material_check("zz_tovarishch")
        editor = self.p.locator(".mi-own-opinion")
        text = "请核对 https://talk.nervos.org/t/11308/23"
        editor.fill(text)
        self.p.locator(".mi-opinion-buttons").get_by_role("button", name="提醒更新", exact=True).click()
        self.p.route("**/api/meeting-items/opinions", lambda route:
                     route.fulfill(status=409, json=dict(error="请先检查本项目更新并核对评审事项")))
        self.p.locator(".mi-save-opinion").click()
        self.p.locator(".mi-opinion-notice", has_text="请先检查本项目更新").wait_for()
        self.click("检查本项目更新")
        self.p.locator(".mi-period", has_text=self.change["message"]).wait_for()
        self.assertEqual(editor.input_value(), text)
        self.assertTrue(self.p.locator(".mi-save-opinion").is_disabled())

    def test_liaison_must_confirm_the_checked_version(self):
        self.material_check(live.LIAISON)
        self.assertFalse(self.p.get_by_role("button", name="采用本项目材料", exact=True).count())
        self.click("检查本项目更新")
        prompts = []
        self.p.once("dialog", lambda d: (prompts.append(d.message), d.dismiss()))
        self.click("采用本项目材料")
        self.assertIn("其他委员计票", prompts[0])
        self.assertIn("11308", prompts[0])
        self.assertEqual(len(self.posts), 1)
        self.p.once("dialog", lambda d: d.accept())
        self.click("采用本项目材料")
        self.p.locator(".mi-period").filter(has_text="评审依据 #23").wait_for()
        subject = dict(topic_id="11308", week="2026-12-23")
        self.assertEqual(self.posts, [subject, dict(subject, version=self.change["version"])])

    def test_mismatched_session_or_stale_result_cannot_adopt(self):
        self.material_check(live.LIAISON)
        self.click("检查本项目更新")
        self.p.get_by_role("button", name="采用本项目材料", exact=True).wait_for()
        self.p.evaluate("state.session.forum_username='hanssen'")
        self.click("采用本项目材料")
        self.assertEqual(len(self.posts), 1)
        self.p.evaluate("state.session.forum_username='xingtianchunyan'")
        self.p.route("**/api/meeting-items/refresh-topic", lambda route:
                     route.fulfill(status=409, json=dict(error="请重新检查材料")))
        self.p.once("dialog", lambda d: d.accept())
        self.click("采用本项目材料")
        self.p.locator(".mi-opinion-status").filter(has_text="请重新检查材料").wait_for()
        self.assertFalse(self.p.get_by_role("button", name="采用本项目材料", exact=True).count())
        self.assertTrue(self.p.get_by_text("检查本项目更新").is_enabled())

    def test_slow_check_does_not_replace_another_project(self):
        self.material_check(live.LIAISON)
        held = []
        self.p.route("**/api/meeting-items/check-topic", lambda route: held.append(route))
        with self.p.expect_request("**/api/meeting-items/check-topic"):
            self.click("检查本项目更新")
        self.p.evaluate("showMiDetail({post_id:'10644',title:'Tranfr'},'In-Progress')")
        self.p.locator(".mi-own-opinion:enabled").fill("保留新项目输入")
        with self.p.expect_response("**/api/meeting-items/check-topic"):
            held[0].fulfill(json=dict(self.payload, topic_check=self.change))
        self.assertEqual(self.p.locator("#miDetailBody").get_attribute("data-topic"), "10644")
        self.assertEqual(self.p.locator(".mi-own-opinion").input_value(), "保留新项目输入")
        self.assertFalse(self.p.get_by_role("button", name="采用本项目材料", exact=True).count())

    def test_legacy_liaison_refresh_retains_original_contract(self):
        self.material_check(live.LIAISON, legacy=True)
        self.assertFalse(self.p.get_by_text("检查本项目更新").count())
        self.p.once("dialog", lambda d: d.accept())
        self.click("更新本项目材料")
        self.p.locator(".mi-period").filter(has_text="评审依据 #23").wait_for()
        self.assertEqual(self.posts, [dict(topic_id="11308", week="2026-12-23")])

    def test_batch_only_reports_pending_and_failed_results_preserving_input(self):
        self.material_check(live.LIAISON)
        self.p.locator(".mi-own-opinion").fill("保留当前意见")
        checks = {"11308": self.change, "10644": dict(outcome="failed", message="采集不完整")}
        self.p.route("**/api/meeting-items/refresh", lambda route:
                     route.fulfill(json=dict(message="已核对两个项目", checks=checks)))
        self.p.route("**/api/meeting-items/summarize", lambda route:
                     (self.posts.append("summary"), route.fulfill(json={})))
        self.p.locator("#miRefresh").click()
        self.p.locator("#miRefresh:enabled").wait_for()
        status = self.p.locator("#miStatus")
        for label in ("已核对两个项目", "CellCat", "新材料待联络员核对", "10644", "采集不完整"):
            self.assertIn(label, status.inner_text())
        self.assertIn("/t/11308/23", status.get_by_text("#23", exact=True).get_attribute("href"))
        self.assertEqual(self.p.locator(".mi-own-opinion").input_value(), "保留当前意见")
        self.assertFalse(self.posts)

    def test_large_batch_keeps_details_accessible_and_safe_batch_can_summarize(self):
        self.material_check("hanssen")
        checks = {topic: self.change for topic in ("11308", "10644", "10562")}
        def scan(route):
            route.fulfill(json=dict(message="请核对", checks=checks))
        def summarize(route):
            self.posts.append("summary")
            route.fulfill(json={})
        self.p.route("**/api/meeting-items/refresh", scan)
        self.p.route("**/api/meeting-items/summarize", summarize)
        self.p.locator("#miRefresh").click()
        self.p.locator("#miRefresh:enabled").wait_for()
        links = self.p.locator("#miStatus a")
        self.assertTrue(links.first.is_hidden())
        self.click("查看本次检查明细")
        self.assertEqual(links.count(), 3)
        self.assertTrue(links.first.is_visible())
        self.assertFalse(self.posts)
        checks = {"11308": dict(outcome="updated", changed_floors=[])}
        self.p.locator("#miRefresh").click()
        self.p.locator("#miRefresh:enabled").wait_for()
        self.assertEqual(links.count(), 0)
        self.assertEqual(self.posts, ["summary"])

    def test_question_correction_requires_confirmation_and_preserves_note(self):
        self.data["question_corrections"] = [dict(floor=22, dismissed=False, action="dismiss_question")]
        self.open(payment=True)
        self.p.locator(".mi-own-opinion").fill("正在核对原文")
        self.p.once("dialog", lambda dialog: dialog.dismiss())
        self.click("标记问题误报")
        self.assertEqual(self.posts, [])
        self.data["question_corrections"] = [dict(floor=22, dismissed=True, actor="zz_tovarishch",
                                                 action="restore_question")]
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.click("标记问题误报")
        self.p.get_by_role("button", name="撤销误报标记").wait_for()
        self.assertEqual(self.posts[0]["action"], "dismiss_question")
        self.assertEqual(self.posts[0]["floor"], 22)
        self.assertEqual(self.p.locator(".mi-own-opinion").input_value(), "正在核对原文")

    def test_discover_then_propose_and_vote_does_not_replace_primary_input(self):
        self.open()
        self.p.locator(".mi-own-opinion").fill("主事项未提交留言")
        self.p.locator(".mi-matters summary").click()
        self.click("查找申请人新楼层")
        self.p.get_by_text("已核对申请人楼层", exact=True).wait_for()
        self.click("补充评审事项")
        self.dialog.get_by_label("申请人楼层").select_option("23")
        self.dialog.get_by_label("事项类型").select_option("final")
        self.click("添加事项")
        self.click("评审此项")
        self.dialog.get_by_label("本项表态").select_option("待补充说明")
        self.dialog.get_by_label("本项留言").fill("请确认 M4 交付")
        self.submit_matter()
        self.p.locator(".mi-matter").filter(has_text="请确认 M4 交付").wait_for()
        self.assertEqual(self.p.locator(".mi-own-opinion").input_value(), "主事项未提交留言")
        self.assertNotIn("请确认 M4 交付", self.p.locator(".mi-opinion-list").inner_text())
        base = dict(topic_id="11308", week="2026-12-23")
        self.assertEqual(self.posts, [
            dict(**base, action="discover", version="list-1"),
            dict(**base, action="propose", kind="final", floor=23, version="list-2"),
            dict(**base, action="vote", id="final", version="final-1", decision="待补充说明", note="请确认 M4 交付")])

    def test_payment_note_omits_stale_vote_and_advice(self):
        previous = dict(username="hanssen", decision="同意拨款", suggested_amount="45", suggested_currency="USD",
                        needs_review=True, note="原话")
        self.open("hanssen", payment=True, advice=dict(items=[previous]))
        self.click("评审此项")
        self.dialog.get_by_label("本项留言").fill("仅补充理由")
        self.submit_matter()
        self.dialog.wait_for(state="detached")
        self.assertEqual(self.posts, [dict(action="vote", topic_id="10644", week="2026-11-04", id="payment",
                                           version="payment-1", note="仅补充理由")])

    def test_current_payment_note_preserves_advice_without_reconfirming(self):
        previous = dict(username="hanssen", decision="同意拨款", suggested_amount="45", suggested_currency="USD")
        self.open("hanssen", payment=True, advice=dict(items=[previous]))
        self.click("评审此项")
        self.dialog.get_by_label("本项留言").fill("核对凭证")
        self.submit_matter()
        self.dialog.wait_for(state="detached")
        self.assertEqual(self.posts, [dict(action="vote", topic_id="10644", week="2026-11-04", id="payment",
                                           version="payment-1", note="核对凭证")])

    def test_optional_advice_is_attached_only_to_an_approval(self):
        self.open("hanssen", payment=True, advice={})
        self.click("评审此项")
        amount = self.dialog.get_by_label("建议金额（选填）")
        self.assertTrue(amount.is_hidden())
        self.dialog.get_by_label("本项表态").select_option("同意拨款")
        amount.fill("1000.00000001")
        self.submit_matter()
        self.assertFalse(self.posts)
        self.dialog.get_by_label("币种").select_option("CKB")
        self.submit_matter()
        self.dialog.wait_for(state="detached")
        self.assertEqual(self.posts, [dict(action="vote", topic_id="10644", week="2026-11-04", id="payment",
                                           version="payment-1", decision="同意拨款", note="",
                                           suggested_amount="1000.00000001", suggested_currency="CKB")])

    def test_advisory_conflicts_and_confirmed_withdrawal(self):
        previous = dict(username="hanssen", decision="同意拨款", suggested_amount="45", suggested_currency="USD")
        self.open("hanssen", payment=True, advice=dict(items=[previous], suggestion_conflict=True,
                                                      history=[dict(previous, suggested_amount="80")]))
        self.assertIn("金额或币种有分歧", self.p.locator(".mi-matter").inner_text())
        self.assertIn("建议 45 USD", self.p.locator(".mi-matter").inner_text())
        self.p.locator(".mi-matter summary").click()
        self.assertIn("建议 80 USD", self.p.locator(".mi-matter").inner_text())
        self.click("评审此项")
        amount = self.dialog.get_by_label("建议金额（选填）")
        self.assertEqual(amount.input_value(), "45")
        self.assertEqual(self.dialog.get_by_label("币种").input_value(), "USD")
        self.dialog.get_by_label("本项表态").select_option("暂缓拨款")
        self.assertTrue(amount.is_hidden())
        self.p.once("dialog", lambda dialog: dialog.dismiss())
        self.submit_matter()
        self.assertFalse(self.posts)
        self.p.once("dialog", lambda dialog: dialog.accept())
        self.submit_matter()
        self.dialog.wait_for(state="detached")
        self.assertEqual((self.posts[0]["suggested_amount"], self.posts[0]["suggested_currency"]), ("", ""))

    def test_stale_payment_input_survives_conflict_and_cannot_retry(self):
        self.open("hanssen", payment=True)
        self.p.route("**/api/meeting-items/matters", lambda r: r.fulfill(status=409, json=dict(error="材料已更新")))
        self.click("评审此项")
        self.dialog.get_by_label("本项表态").select_option("暂缓拨款")
        self.dialog.get_by_label("本项留言").fill("核对尾款凭证")
        self.submit_matter()
        self.dialog.get_by_role("alert").filter(has_text="材料已更新").wait_for()
        self.assertTrue(self.p.evaluate("SparkEdits.hasUnsaved()"))
        self.assertTrue(self.dialog.locator("[type=submit]").is_disabled())
        self.assertEqual(self.dialog.get_by_label("本项留言").input_value(), "核对尾款凭证")
        self.p.once("dialog", lambda dialog: dialog.dismiss())
        self.dialog.get_by_role("button", name="丢弃草稿", exact=True).click()
        self.assertTrue(self.dialog.is_visible())

    def test_liaison_previews_dispute_without_transferring_votes(self):
        primary = subject("final", 23, primary=True, disputed=True)
        duplicate = subject("milestone", 23, disputed=True, merge_targets=["final"])
        duplicate["items"].append(dict(username="hanssen", decision="通过评审", note="阶段交付"))
        self.data.update(items=[primary, subject("payment", 23), duplicate])
        self.open(live.LIAISON)
        self.assertEqual(self.p.get_by_text("评审此项", exact=True).count(), 0)
        self.click("预览归并")
        self.assertEqual(self.dialog.locator("select option").all_text_contents(), ["请选择", "最终交付评审 · #23"])
        self.dialog.get_by_label("归入事项").select_option("final")
        self.assertIn("通过评审", self.dialog.inner_text())
        self.assertEqual(self.posts, [])
        self.click("确认归并")
        self.p.locator(".mi-matter").filter(has_text="归并意见，未转票").wait_for()
        self.assertEqual(self.posts, [dict(action="merge", topic_id="11308", week="2026-12-23",
                                           id="milestone", target="final", version="list-1")])
        self.assertIn("拨款申请", self.p.locator(".mi-matters").inner_text())

    def test_no_submission_under_changed_identity_and_no_mixed_content(self):
        self.open("yixiu.ckbfans.bit", payment=True)
        self.click("评审此项")
        self.dialog.get_by_label("本项留言").fill("核对申请依据")
        self.p.evaluate("state.session.forum_username='hanssen'")
        self.submit_matter()
        self.dialog.get_by_role("alert").filter(has_text="身份已变化").wait_for()
        self.assertEqual(self.posts, [])

    def test_history_is_separate_and_stale_choice_requires_confirmation(self):
        changed = dict(username="hanssen", decision="待补充说明", note="提交完整证明", needs_review=True)
        original = dict(username="hanssen", decision="通过评审", note="前一版 <img src=x>")
        item = subject("milestone", 23, votes={"待补充说明": 1}, history=[original])
        item["items"] = [changed, dict(username="zz_tovarishch", decision="待补充说明")]
        self.data["items"] += [item, subject("final", 23, read_only=True, hint="请核实原材料")]
        self.open("hanssen")
        section = self.p.locator(".mi-matter[data-matter=milestone]")
        self.assertIn("本项有效表态 · 待补充说明 1 票", section.inner_text())
        self.assertIn("待本人复核，不计票", section.inner_text())
        section.locator("summary").click()
        self.assertIn("前一版 <img src=x>", section.inner_text())
        self.assertEqual(section.locator("img").count(), 0)
        self.assertEqual(self.p.locator(".mi-matter[data-matter=final] button").count(), 0)
        self.click("评审此项")
        self.assertEqual(self.dialog.get_by_label("本项表态").input_value(), "")
        self.assertEqual(self.dialog.get_by_label("本项留言").input_value(), "提交完整证明")
        self.assertEqual(self.posts, [])

    def test_detached_comment_stays_on_the_selected_payment_during_talk_navigation(self):
        self.open(live.LIAISON, payment=True)
        p = self.p
        with p.context.expect_page(timeout=5000) as detached:
            p.locator("#miDetailFloat").click()
        popup = detached.value
        self.addCleanup(popup.close)
        popup.set_default_timeout(3800)
        popup.get_by_text("对此项留言", exact=True).click()
        dialog = popup.locator(".mi-matter-dialog")
        self.assertEqual(dialog.locator("select").count(), 0)
        dialog.get_by_label("本项留言").fill("请核对 Tranfr 尾款")
        p.evaluate("""window.postMessage({source:'spark-talk-extension',type:'active-topic',
            topic:{topicId:'11308',floor:'23'}},location.origin)""")
        popup.locator("#miFollowStatus").filter(has_text="核对其他评审事项").wait_for()
        self.assertEqual(popup.locator("#miDetailBody").get_attribute("data-topic"), "10644")
        dialog.get_by_text("提交本项意见", exact=True).click()
        dialog.wait_for(state="detached")
        self.assertEqual(self.posts, [dict(action="vote", topic_id="10644", week="2026-11-04",
                                           id="payment", version="payment-1", note="请核对 Tranfr 尾款")])
        # After the editor closes, following Talk is allowed to resume. Reload
        # the original topic and verify its saved comment stayed with it.
        p.evaluate("""window.postMessage({source:'spark-talk-extension',type:'active-topic',
            topic:{topicId:'10644',floor:'30'}},location.origin)""")
        popup.locator(".mi-matter").filter(has_text="请核对 Tranfr 尾款").wait_for()

    def test_legacy_payload_keeps_the_original_card(self):
        self.open(old_server=True)
        self.assertEqual(self.p.locator(".mi-matters").count(), 0)
        self.assertEqual(self.p.locator(".mi-opinion-buttons button").all_text_contents(), SCENES["progress"])

    def test_adoption_shows_pending_then_confirmed_without_counting_the_original(self):
        prior = dict(username="hanssen", decision="通过评审", original_kind="milestone",
                     needs_review=True, note="阶段评审原话")
        self.data["items"] = [subject("final", 23, primary=True, merged_reviews=[prior])]
        self.open("hanssen")
        self.payload.update(period_reviewers=1, pending_reviewers=["hanssen"], period_reviews=[])
        self.p.locator(".mi-reload-opinions").click()
        self.p.locator(".mi-period").filter(has_text="包含你的意见").wait_for()
        self.assertIn("待你复核", self.p.locator(".mi-matters summary").inner_text())
        row = self.p.locator(".mi-matter")
        self.assertIn("待本人复核，不计票", row.inner_text())
        self.assertTrue(self.p.locator(".mi-tally").is_hidden())
        prior["needs_review"] = False
        self.payload.update(items=[dict(username="hanssen", decision="待补充说明", note="重新确认")],
                            votes={"待补充说明": 1}, pending_reviewers=[])
        self.p.locator(".mi-reload-opinions").click()
        row.filter(has_text="已复核，原意见不计入目标票数").wait_for()
        self.assertIn("0 人待复核", self.p.locator(".mi-period").inner_text())
        self.assertNotIn("通过评审", self.p.locator(".mi-tally").inner_text())
        self.assertIn("重新确认", self.p.locator(".mi-opinion-list").inner_text())

    def test_closed_period_is_read_only_and_prior_week_is_distinct(self):
        history = [dict(username="hanssen", decision="待补充说明", note="上期跟进", origin_week="2026-12-16")]
        self.data["items"].append(subject("milestone", 20, history=history))
        self.open()
        self.payload.update(period_closed=True, can_refresh_topic=True, can_restart=True,
                            materials={"latest_floor": 23, "basis_floor": 23}, scene_edit={"token": "old"})
        self.p.locator(".mi-reload-opinions").click()
        self.p.locator(".mi-period").filter(has_text="已结束，仅供查阅").wait_for()
        row = self.p.locator(".mi-matter")
        row.locator("summary").click()
        self.assertIn("上期意见，不计本期票", row.inner_text())
        self.assertIn("2026年12月16日", row.inner_text())
        self.assertTrue(self.p.locator(".mi-own-opinion").evaluate("el=>el.readOnly"))
        self.assertTrue(self.p.locator(".mi-save-opinion").is_disabled())
        self.assertEqual(self.p.locator(".mi-matters button,.mi-scene-edit,.mi-period button").count(), 0)
        self.assertEqual(self.posts, [])

    def test_uncounted_reminders_when_independent_submission_arrives_first(self):
        final = subject("final", 23, votes={"通过并结项": 1})
        final["items"] = [dict(username="hanssen", decision="通过并结项", note="结项意见")]
        self.data["items"].append(final)
        self.open()
        self.payload.update(items=[dict(username=name, decision="提醒更新")
                                   for name in ("zz_tovarishch", "yixiu.ckbfans.bit")],
                            period_reviewers=3, pending_reviewers=["zz_tovarishch", "yixiu.ckbfans.bit"],
                            materials=dict(latest_floor=23, basis_floor=20, pending=True), suspended=True)
        self.p.locator(".mi-reload-opinions").click()
        self.p.locator(".mi-period").filter(has_text="材料尚未纳入主评审").wait_for()
        self.assertIn("3 人发表意见 · 2 人待复核", self.p.locator(".mi-period").inner_text())
        self.assertEqual(self.p.locator(".mi-opinion-list").inner_text().count("待本人复核，不计票"), 2)
        self.assertTrue(self.p.locator(".mi-tally").is_hidden())
        self.assertIn("通过并结项 1 票", self.p.locator(".mi-matter").inner_text())
