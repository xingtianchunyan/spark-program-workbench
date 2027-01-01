"""Offline Chromium. Review an item while reading other posts and versions."""
import unittest
from urllib.parse import parse_qsl, urlsplit

import test_opinion_editor_ui as editor


def post(n, text, role="applicant", **fields):
    return dict(floor=n, text=text, username=role, role=role, post_id=n+700, revision=f"rev-{n}",
                created_at="2026-12-19T10:00:00Z", **fields)


class ReviewReaderUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(editor.OpinionEditorUI.doClassCleanups)
        editor.OpinionEditorUI.setUpClass()

    def setUp(self):
        self.ui = ui = editor.OpinionEditorUI()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.p = ui.p
        self.p.set_viewport_size(dict(width=1366, height=768))
        self.rows = [post(1, "计划做一个离线工具"), post(9, "立项范围", "committee"),
                     post(12, "第一笔申请"), post(14, "请提交可复现的步骤", "committee"),
                     post(28, "手机试过一次，仍然断开", "community"), post(30, "本次交付与请款"),
                     post(31, "谢谢大家")]
        self.queries = []
        self.change = lambda data: None
        self.view = ui.view
        self.view["materials"] = dict(version="basis")
        self.p.route("**/api/meeting-items/thread?*", self.thread)
        self.reader = self.p.locator(".mi-reader")
        self.basis = self.reader.locator(".mi-reader-basis")
        self.material = self.reader.locator(".mi-reader-material")
        self.article = self.reader.locator(".mi-reader-article")
        self.subject = self.reader.locator('.mi-reader-todo [aria-pressed="true"]')
        self.directory = self.reader.locator(".mi-directory")
        self.opener = self.p.locator(".mi-expand-review")

    def thread(self, route):
        request = route.request
        self.assertEqual(request.method, "GET")
        args = dict(parse_qsl(urlsplit(request.url).query))
        self.queries.append(args)
        subject = args["subject"]
        primary = subject == "primary"
        target = "30/final" if primary else subject
        floor = int(target.split("/")[0])
        topic, week = args["topic_id"], args["week"]
        self.assertEqual((topic, week), (self.view["topic_id"], self.view["week"]))
        refs = [(floor, "current_submission"), (9, "original_grant")]
        if primary:
            refs.append((14, "prior_requirement"))
        evidence = dict(schema="spark.review.evidence.v1", topic_id=topic, week=week, subject=subject,
                        target_floor=floor, resolved_subject=target, round_number=self.view["number"],
                        items=[dict(topic_id=topic, subject=subject, kind=kind, source_type="talk",
                                    floor=n, post_id=n+700, revision=f"rev-{n}", status="已核实", relation=kind)
                               for n, kind in refs])
        if "floor" in args:
            page = [row for row in self.rows if str(row["floor"]) == args["floor"]]
            if not page:
                return route.fulfill(status=404, json={})
            after = None
        else:
            rows = [row for row in self.rows if row["floor"] > int(args.get("after", 0))]
            limit = int(args["limit"])
            page = rows[:limit]
            after = page[-1]["floor"] if len(rows) > limit else None
        data = dict(schema="spark.review.thread.v1", topic_id=topic, week=week, snapshot="s-"+subject,
                    adopted=dict(available=True, version="basis", basis_floor=30, changed_floors=[]),
                    personal=dict(available=False, primary=primary, subject=target), evidence=evidence,
                    available=True, complete=True, posts=page, next_after=after, total=len(self.rows))
        self.change(data)
        route.fulfill(json=data)

    def expand(self, *, failed=False):
        self.ui.open()
        self.opener.click()
        if failed:
            self.material.get_by_role("alert").wait_for()
        else:
            self.article.wait_for(state="attached")

    def pick(self, subject):
        self.reader.locator(f'.mi-reader-todo [data-subject="{subject}"]').click()

    def read(self, floor):
        self.directory.locator("summary").click()
        self.directory.locator(f'[data-read-floor="{floor}"]').click()
        self.article.locator(f'a[href$="/{floor}"]').wait_for(state="attached")

    def reload(self):
        """Reload the opinions and wait until the reader has been rebuilt."""
        old = self.article.element_handle()
        self.reader.locator(".mi-reader-reload").click()
        old.wait_for_element_state("hidden")
        self.article.locator(".mi-reader-text").wait_for(state="attached")

    def renew(self, prefix="new-"):
        """A routine archive pass: every snapshot is new and no floor has changed."""
        def outdated(route):
            token = dict(parse_qsl(urlsplit(route.request.url).query)).get("snapshot")
            if token and not token.startswith(prefix):
                return route.fulfill(status=409, json=dict(error="论坛内容已变化"))
            route.fallback()

        self.p.route("**/api/meeting-items/thread?*", outdated)
        self.change = lambda data: data.update(snapshot=prefix + data["snapshot"])

    def test_expansion_is_opt_in_and_returns_to_same_position_and_draft(self):
        # The focus summary is inserted above the editor asynchronously. Wait
        # for it before measuring, or scroll anchoring can change scrollTop.
        focus = dict(schema="spark.review.focus.v1", topic_id=self.view["topic_id"], week=self.view["week"],
                     subject="primary", floor=30, number=self.view["number"], scene="final",
                     material_version=self.view["materials"]["version"], version="a" * 64)
        self.p.route("**/api/meeting-items/focus?*", lambda route: route.fulfill(json=focus))
        self.ui.open()
        self.p.locator(".mi-focus-summary[data-version]").wait_for()
        self.assertEqual(self.queries, [])
        self.ui.note.fill("原有留言")
        before = self.p.evaluate("""()=>{
            setMiFocus("detail");
            miDetailPanel.scrollTop=120;
            return miDetailPanel.scrollTop;
        }""")
        self.assertGreater(before, 0)
        self.opener.click()
        self.article.wait_for()
        self.assertIn("本次交付", self.article.inner_text())
        self.assertNotIn("谢谢大家", self.article.inner_text())
        self.assertIn("可复现", self.basis.inner_text())
        self.assertIn("手机试过", self.material.inner_text())
        self.assertIn("谢谢大家", self.material.inner_text())
        self.assertEqual(self.ui.note.input_value(), "原有留言")
        self.ui.note.fill("对照以后补一句")
        self.ui.note.press("Escape")
        self.assertTrue(self.reader.is_visible())
        self.reader.locator(".mi-reader-close").press("Escape")
        self.reader.wait_for(state="detached")
        self.assertEqual(self.p.evaluate("miLayout.dataset.focus"), "detail")
        self.assertEqual(self.p.evaluate("miDetailPanel.scrollTop"), before)
        self.assertTrue(self.opener.evaluate("e=>e===document.activeElement"))
        self.assertEqual(self.ui.note.input_value(), "对照以后补一句")
        self.assertFalse(self.ui.posts)

    def test_separate_same_floor_reviews_and_history_never_retarget_a_submission(self):
        self.expand()
        self.ui.note.fill("验收意见")
        self.pick("30/payment")
        self.article.wait_for()
        # The verified requirement of the acceptance is not claimed for the payment, only listed by role.
        self.assertFalse(self.basis.get_by_role("heading", name="上次要求").count())
        self.assertIn("尚未核实哪条是正式要求", self.basis.inner_text())
        self.assertIn("立项范围", self.basis.inner_text())
        self.assertFalse(self.ui.note.is_visible())
        self.ui.comment.fill("只补一句请款说明")
        self.read(9)
        self.assertEqual(self.queries[-1]["snapshot"], "s-30/payment")
        self.assertIn("仍评", self.article.inner_text())
        self.ui.dialog.locator("[type=submit]").click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        payment, = self.ui.posts
        self.assertEqual(payment["id"], "30/payment")
        self.assertNotIn("decision", payment)
        self.assertEqual(self.subject.get_attribute("data-subject"), "30/payment")
        self.pick("primary")
        self.article.wait_for()
        self.assertEqual(self.ui.note.input_value(), "验收意见")
        self.read(12)
        self.ui.save.click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        main = self.ui.posts[-1]
        self.assertEqual((main["note"], main["number"], main["material"]), ("验收意见", 2, "initial"))
        self.assertNotIn("id", main)

    def test_existing_matter_actions_focus_the_reader_instead_of_opening_a_modal(self):
        self.expand()
        self.reader.locator('[data-matter="12/payment"]').get_by_text("评审此项").click()
        self.article.get_by_text("第一笔申请").wait_for()
        self.assertEqual(self.subject.get_attribute("data-subject"), "12/payment")
        self.assertFalse(self.p.locator("dialog[open]").count())
        self.ui.comment.fill("有疑问")
        self.reader.locator(".mi-reader-close").click()
        self.ui.edit_payment(12)
        self.assertEqual(self.ui.comment.input_value(), "有疑问")
        self.assertFalse(self.ui.posts)

    def test_new_week_sync_is_not_an_edit_and_check_cannot_adopt_or_overwrite(self):
        self.view.update(can_check_topic=True, can_refresh_topic=False)
        self.view["materials"].update(pending=True, awaiting_sync=True)
        checks = []

        def check(route):
            checks.append(route.request.post_data_json)
            change = dict(outcome="review", version="v2", message="请核实补件", changed_floors=[31])
            route.fulfill(json=dict(self.view, topic_check=change))

        self.p.route("**/api/meeting-items/check-topic", check)
        self.expand()
        self.assertIn("本期材料待同步", self.material.locator(".mi-read-changes summary").inner_text())
        self.assertFalse(checks)
        button = self.reader.get_by_role("button", name="检查本项目更新")
        self.assertLess(button.bounding_box()["y"], self.ui.note.bounding_box()["y"])
        self.ui.note.fill("先记一下")
        self.assertTrue(self.ui.save.is_disabled())
        button.click()
        self.reader.locator(".mi-period").get_by_text("#31", exact=True).wait_for()
        self.assertEqual(self.ui.note.input_value(), "先记一下")
        self.assertEqual(checks, [dict(topic_id=self.view["topic_id"], week=self.view["week"])])
        self.assertFalse(self.reader.get_by_role("button", name="采用本项目材料").count())
        self.assertFalse(self.ui.posts)

    def test_a_note_after_a_new_round_does_not_clear_or_transfer_review_status(self):
        old = dict(username=self.view["username"], decision="通过并结项", needs_review=True,
                   note="上次的意见", updated_at="2026-12-19T10:00:00Z")
        self.view.update(period_reviews=[dict(number=1, reason="本次交付有更新", items=[old])],
                         period_reviewers=1, pending_reviewers=[old["username"]])
        self.expand()
        current = self.reader.locator(".mi-current-vote").first
        selected = self.subject
        self.assertIn("待复核", selected.inner_text())
        self.assertIn("第 1 轮你选择了「通过并结项」", current.inner_text())
        self.ui.note.fill("补充材料还要核对")
        self.ui.save.click()
        self.reader.locator(".mi-opinion-receipt").filter(has_text="仍待你复核").wait_for()
        self.assertNotIn("decision", self.ui.posts[0])
        self.assertIn("留言已提交，本项待你复核", current.inner_text())
        self.assertIn("待复核", selected.inner_text())
        self.pick("30/payment")
        self.article.wait_for()
        self.assertNotIn("待复核", selected.inner_text())
        # Now only an independent payment needs review. The aggregate stays the same.
        self.view["period_reviews"] = []
        self.ui.payment["items"] = [dict(old, decision="同意拨款")]
        self.reader.locator(".mi-reader-reload").click()
        self.reader.locator(".mi-reader-inline .mi-current-vote").filter(has_text="同意拨款").wait_for()
        self.assertIn("待复核", selected.inner_text())
        self.pick("primary")
        self.article.wait_for()
        self.assertNotIn("待复核", selected.inner_text())
        self.assertNotIn("待你复核", current.inner_text())

    def test_a_ballot_from_an_earlier_period_is_history_not_a_current_comparison(self):
        earlier, asked = "2026-12-09", []

        def compare(route):
            asked.append(dict(parse_qsl(urlsplit(route.request.url).query)))
            route.fulfill(json=dict(week=earlier, personal=dict(
                available=True, at="2026-12-14T10:00:00Z", added=[30, 31], edited=[1], unavailable=[])))

        self.p.route(f"**/api/meeting-items/thread?*week={earlier}*", compare)
        self.ui.open()
        row = dict(topic_id=self.view["topic_id"], phase="in_progress", round_number=1)
        mine = dict(username=self.view["username"], decision="待补充说明", note="请补步骤")
        self.p.evaluate("rows=>{state.records=[...(state.records||[]),...rows]}", [
            dict(row, week=earlier, current_floor=14, opinions=[mine]),
            dict(row, week="2026-12-12", opinions=[dict(mine, origin_week=earlier)]),
            # The newest own vote was archived when a supplement opened another round.
            dict(row, week="2026-12-12", round_number=3, opinions=[], past_rounds=[
                dict(number=2, bucket="in_progress", floor=16, items=[dict(mine, note="补齐后再看预算")])]),
            dict(row, week="2026-12-13", opinions=[dict(mine, username="someone-else")])])
        self.opener.click()
        self.article.wait_for(state="attached")
        strip = self.material.locator(".mi-read-changes")
        self.assertNotIn("表态后", strip.locator("summary").inner_text())
        history = self.material.locator(".mi-read-history")
        self.assertIn("12月12日", history.locator("summary").inner_text())
        history.locator("summary").click()
        self.assertIn("补齐后再看预算", history.inner_text())
        self.assertIn("#16", history.inner_text())
        self.assertIn("本次提交在 #30", history.inner_text())
        self.assertEqual(asked, [])

    def test_my_pre_review_note_is_still_shown_once_the_application_is_pending(self):
        self.view.update(bucket="pending", floor=30, execution=None, matters=None)

        def pending(data):
            data["personal"]["subject"] = data["evidence"]["resolved_subject"] = "pending"

        self.change = pending
        self.ui.open()
        self.p.evaluate("rows=>{state.records=[...(state.records||[]),...rows]}", [dict(
            topic_id=self.view["topic_id"], phase="pre_review", round_number=1, week="2026-12-09", current_floor=1,
            opinions=[dict(username=self.view["username"], decision="", note="请补测试记录")])])
        self.opener.click()
        self.article.wait_for(state="attached")
        history = self.material.locator(".mi-read-history")
        self.assertIn("仅留言", history.locator("summary").inner_text())
        history.locator("summary").click()
        self.assertIn("请补测试记录", history.inner_text())
        self.assertIn("预审记录，仅供参考", history.inner_text())

    def test_weekly_summary_identifies_carried_votes_that_need_a_new_ballot(self):
        self.view.update(can_check_topic=True, warning="材料有变", period_reviewers=0,
                         pending_reviewers=[self.view["username"]], votes={"通过并结项": 1},
                         items=[dict(username=self.view["username"], decision="通过并结项",
                                     origin_week="2026-12-09", note="上周的意见")])
        self.expand()
        self.ui.note.fill("这周仅留言")
        self.assertTrue(self.ui.save.is_disabled())
        self.assertEqual(self.ui.save.inner_text(), "请重新表态")
        self.assertIn("含待复核的沿用票 · 通过并结项 1 票", self.reader.locator(".mi-tally").inner_text())

    def test_changed_snapshot_discards_all_pages_and_preserves_input(self):
        self.rows.extend(post(n, f"材料 {n}") for n in range(32, 84))
        self.expand()
        self.ui.note.fill("保留草稿")
        self.directory.locator('[data-read-floor="83"]').wait_for(state="attached")
        before = len(self.queries)
        self.change = lambda data: data.update(snapshot="other")
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="83"]').click()
        self.material.get_by_role("alert").wait_for()
        self.assertEqual(len(self.queries) - before, 1)
        self.assertEqual(self.queries[-1]["snapshot"], "s-primary")
        self.assertNotIn("立项范围", self.basis.text_content())
        self.assertNotIn("本次交付与请款", self.material.text_content())
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.assertEqual(self.ui.note.input_value(), "保留草稿")
        self.change = lambda data: None
        self.reader.locator(".mi-reader-reload").click()
        self.article.wait_for()
        self.assertEqual(self.ui.note.input_value(), "保留草稿")

    def test_all_floors_are_reachable_and_search_scrolls_to_literal_match(self):
        self.rows.extend(post(n, "进度") for n in range(32, 100))
        self.rows.append(post(101, "段落\n"*450 + "完成交付 [x]"))
        self.expand()
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="101"]').wait_for()
        self.assertEqual(self.directory.locator("[data-read-floor]").count(), len(self.rows))
        self.reader.locator(".mi-reader-search").fill("交付 [x]")
        self.directory.locator('[data-read-floor="101"]').click()
        mark = self.article.locator("mark")
        mark.wait_for()
        self.assertTrue(mark.evaluate("""m=>{
          const a=m.getBoundingClientRect(), p=m.closest('.mi-reader-material');
          return a.top > p.querySelector('.mi-read-bar').getBoundingClientRect().bottom &&
                 a.bottom <= p.getBoundingClientRect().bottom;
        }"""))
        self.reader.locator(".mi-reader-home").click()
        self.article.get_by_text("本次交付与请款").wait_for()
        self.assertFalse(self.ui.posts)

    def test_no_private_text_or_invented_author_and_no_trusted_html(self):
        self.rows[3].update(restricted=True, text="隐藏正文")
        self.rows[4].update(username=None, role=None, partial=True, text="<b>只是文本</b>")
        self.expand()
        self.directory.locator("summary").click()
        self.assertNotIn("隐藏正文", self.reader.text_content())
        row = self.reader.locator('[data-read-floor="28"]')
        self.assertIn("身份未知", row.inner_text())
        self.assertIn("部分正文", row.inner_text())
        self.assertEqual(row.locator("b").count(), 0)
        self.assertIn("<b>", row.inner_text())
        self.assertNotIn("社区", row.inner_text())

    def test_stale_round_and_misassigned_materials_are_not_shown(self):
        for field, wrong in (("subject", "30/payment"), ("round_number", 1),
                             ("target_floor", 12), ("topic_id", "202"), ("week", "2026-01-01")):
            with self.subTest(field=field):
                self.change = lambda data: data["evidence"].update({field: wrong})
                self.expand(failed=True)
                self.assertNotIn("立项范围", self.reader.text_content())
                self.reader.locator(".mi-reader-close").click()
        self.change = lambda data: data["adopted"].update(version="stale")
        self.expand(failed=True)
        self.assertNotIn("本次交付与请款", self.material.text_content())
        self.assertFalse(self.ui.posts)

    def test_a_login_change_between_opening_the_editor_and_loading_the_thread(self):
        self.ui.open()
        self.ui.note.fill("原来的草稿")
        self.view.update(username="other")
        self.opener.click()
        self.material.get_by_role("alert").filter(has_text="登录身份").wait_for()
        self.assertNotIn("本次交付与请款", self.material.text_content())
        self.assertEqual(self.ui.note.input_value(), "原来的草稿")
        self.assertFalse(self.ui.posts)

    def test_a_failed_reload_under_another_login_cannot_rebind_a_payment_note(self):
        self.expand()
        self.pick("30/payment")
        self.article.wait_for()
        self.ui.comment.fill("付款草稿")
        self.view.update(username="other")
        self.reader.locator(".mi-reader-reload").click()
        self.material.get_by_role("alert").filter(has_text="登录身份").wait_for()
        self.assertNotIn("立项范围", self.basis.text_content())
        self.assertEqual(self.ui.comment.input_value(), "付款草稿")
        self.view.update(username="hanssen")
        self.reader.locator(".mi-reader-reload").click()
        self.article.wait_for()
        self.assertEqual(self.ui.comment.input_value(), "付款草稿")
        self.assertFalse(self.ui.posts)

    def test_narrow_tabs_preserve_the_same_editor_and_material_position(self):
        self.p.set_viewport_size(dict(width=390, height=844))
        self.expand()
        self.reader.locator('.mi-read-tabs [data-tab="write"]').click()
        self.ui.note.fill("手机草稿")
        for tab in ["basis", "material", "write"]:
            self.reader.locator(f'.mi-read-tabs [data-tab="{tab}"]').click()
            self.assertTrue(self.reader.locator(f'.mi-read-col[data-tab="{tab}"]').is_visible())
            self.assertTrue(self.p.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        self.assertEqual(self.ui.note.input_value(), "手机草稿")
        self.assertFalse(self.ui.posts)


    def test_long_proposal_jump_and_version_inspection_do_not_change_the_target(self):
        self.rows[0]["text"] = "计划\n"*420 + "项目预算 375 USD"
        self.view.update(bucket="pending", floor=1, execution=None, matters=None)

        def proposal(data):
            data["personal"]["subject"] = "pending"
            data["evidence"].update(target_floor=1, resolved_subject="pending", items=[], missing=[])
            if len(data["posts"]) == 1:
                active = dict(data["posts"][0], current_revision="rev-1",
                              revisions=[dict(revision="rev-1"), dict(revision="older")])
                if self.queries[-1].get("revision"):
                    active.update(revision="older", text="原申请的旧文字")
                data.update(posts=[active])

        self.change = proposal
        self.expand()
        self.ui.note.fill("只写给新案")
        self.basis.locator(".mi-read-row").filter(has_text="预算").first.click()
        self.article.locator("mark").wait_for()
        self.assertIn("预算", self.article.locator("mark").text_content())
        self.article.get_by_label("原楼版本").select_option("older")
        self.article.get_by_text("原申请的旧文字").wait_for()
        self.assertIn("历史版本", self.article.inner_text())
        self.reader.locator(".mi-reader-home").click()
        self.article.locator(".mi-reader-text").filter(has_text="项目预算").wait_for()
        self.assertEqual(self.ui.note.input_value(), "只写给新案")
        self.assertEqual({q["subject"] for q in self.queries}, {"primary"})
        self.assertFalse(self.ui.posts)

    def test_expired_access_keeps_input_and_retry_available(self):
        self.expand()
        self.pick("30/payment")
        self.article.wait_for()
        self.ui.comment.fill("复制这个草稿")
        pattern = "**/api/meeting-items/opinions?*"
        self.p.route(pattern, lambda route: route.fulfill(status=403, json={"error": "需要登录"}))
        self.reader.locator(".mi-reader-reload").click()
        self.material.get_by_role("alert").wait_for()
        self.assertNotIn("立项范围", self.basis.text_content())
        self.assertTrue(self.ui.comment.evaluate("e=>!e.closest('[inert]')"))
        self.assertTrue(self.ui.dialog.locator("[type=submit]").is_disabled())
        self.p.unroute(pattern)
        self.reader.locator(".mi-reader-reload").click()
        self.article.wait_for()
        self.assertEqual(self.ui.comment.input_value(), "复制这个草稿")
        self.assertFalse(self.ui.posts)

    def test_a_delayed_read_cannot_replace_a_new_matter(self):
        # Simulate an intermediary which resolves even after cancellation.
        self.p.evaluate("""()=>{
          const original=window.api;
          window.api=async (path, options, ...args)=>{
            if(path.includes('/thread?') && path.includes('subject=primary')){
              const data=await original(path,{},...args);
              return new Promise(resolve=>window.releaseOld=()=>resolve(data));
            }
            return original(path,options,...args);
          };
        }""")
        self.ui.open()
        self.opener.click()
        self.p.wait_for_function("typeof window.releaseOld==='function'")
        self.pick("12/payment")
        self.article.get_by_text("第一笔申请").wait_for()
        self.ui.comment.fill("第一笔的留言")
        self.p.evaluate("window.releaseOld()")
        self.assertIn("第一笔申请", self.article.inner_text())
        self.assertNotIn("请提交可复现", self.basis.inner_text())
        self.assertEqual(self.ui.comment.input_value(), "第一笔的留言")
        self.assertFalse(self.ui.posts)

    def test_the_second_page_target_loads_before_browsing_and_does_not_duplicate(self):
        self.rows.extend(post(n, f"进度 {n}") for n in range(32, 123))
        self.view["matters"]["items"][1].update(floor=119, id="119/payment")
        self.expand()
        self.pick("119/payment")
        self.article.get_by_text("进度 119", exact=True).wait_for()
        self.assertEqual(self.queries[-1]["snapshot"], "s-119/payment")
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="122"]').wait_for()
        self.assertEqual(self.directory.locator("[data-read-floor]").count(), len(self.rows))
        self.assertFalse(self.ui.posts)

    def test_missing_legacy_thread_has_a_path_back_to_the_existing_editor(self):
        self.p.route("**/api/meeting-items/thread?*", lambda r: r.fulfill(status=404, json={}))
        self.expand(failed=True)
        self.ui.note.fill("仅写一条留言")
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.reader.locator(".mi-reader-close").click()
        self.ui.save.click()
        self.p.locator(".mi-opinion-receipt").wait_for()
        self.assertEqual(self.ui.posts[0]["note"], "仅写一条留言")

    def unverified(self):
        """No pinned requirement: the usual state of almost every project."""
        self.change = lambda data: data["evidence"].update(
            items=[r for r in data["evidence"]["items"] if r["kind"] != "prior_requirement"])

    def test_committee_posts_before_the_submission_fill_the_gap_left_by_missing_evidence(self):
        self.rows[1:1] = [post(5, "请说明预算", "committee")]
        self.rows.insert(4, post(13, "范围改为四周", "committee"))
        self.rows[0]["updated_at"] = "2026-12-20T10:00:00Z"
        self.view["execution"]["evidence"] = "#13 委员会范围调整，待核对 · 四周"
        self.unverified()
        self.expand()
        text = self.basis.inner_text()
        self.assertLess(text.index("请提交可复现的步骤"), text.index("立项范围"))
        self.assertIn("尚未核实哪条是正式要求", text)
        self.assertIn("范围改为四周", text)
        self.assertIn("#5 委员 @committee · ", text)
        self.assertIn("请核对后续变更", text)
        self.assertIn("此后委员发言", text)
        self.assertNotIn("谢谢大家", text)
        self.assertRegex(self.reader.locator(".mi-reader-later").inner_text(), r"委员 #14 发言以后编辑过\s*#1$")

    def test_later_floors_are_announced_and_the_newest_is_never_dropped(self):
        self.rows.extend(post(n, f"讨论 {n}", "community") for n in range(32, 90))
        self.rows.append(post(90, "更正第 30 楼的数字"))
        self.expand()
        notice = self.reader.locator(".mi-reader-later")
        self.assertIn("本次提交之后又有 60 楼", notice.inner_text())
        self.assertRegex(notice.inner_text(), r"提到 #30 的有\s*#90\s*申请人\s*#31")
        self.assertIn("这一页没有列出 41 楼", self.material.inner_text())
        self.assertIn("更正第 30 楼的数字", self.material.inner_text())
        self.assertIn("另有较早的 40 楼未列出", self.material.inner_text())
        notice.get_by_role("button", name="#90").click()
        row = self.material.locator('[data-context="90"]')
        self.assertTrue(row.evaluate("e=>{const a=e.getBoundingClientRect(),b=e.closest('.mi-reader-material').getBoundingClientRect();return a.top>=b.top&&a.top<b.bottom}"))
        self.assertIn("本次交付与请款", self.article.inner_text())

    def test_a_floor_can_stay_beside_the_submission_and_the_place_is_kept(self):
        self.rows[5]["text"] = "本次交付与请款\n" * 80
        self.expand()
        self.material.evaluate("e=>e.scrollTop=700")
        self.read(28)
        self.article.get_by_role("button", name="放到左栏对照").click()
        self.article.get_by_text("本次交付与请款").first.wait_for()
        self.assertIn("手机试过一次，仍然断开", self.basis.inner_text())
        self.assertAlmostEqual(self.material.evaluate("e=>e.scrollTop"), 700, delta=2)
        self.basis.get_by_role("button", name="取消").click()
        self.assertNotIn("手机试过一次，仍然断开", self.basis.inner_text())

    def test_checking_versions_keeps_its_answer_in_view(self):
        self.rows[5]["text"] = "本次交付与请款\n" * 80
        self.expand()

        def one(data):
            if "floor" in self.queries[-1]:
                data["posts"][0].update(current_revision="rev-30", revisions=[dict(revision="rev-30")])

        self.change = one
        self.article.get_by_role("button", name="核对版本").click()
        answer = self.article.get_by_text("仅收录一个版本")
        answer.wait_for()
        bar = self.reader.locator(".mi-read-bar").bounding_box()
        self.assertGreaterEqual(answer.bounding_box()["y"], bar["y"] + bar["height"])

    def test_every_matter_is_on_the_first_screen_and_an_update_opens_the_question_behind_it(self):
        self.expand()
        labels = self.reader.locator(".mi-reader-todo button").all_inner_texts()
        self.assertEqual(len(labels), 1 + sum(not i.get("primary") for i in self.view["matters"]["items"]))
        self.assertTrue(all("待表态" in label or "已" in label or "待复核" in label or "只读" in label for label in labels))
        self.assertTrue(self.reader.locator(".mi-reader-todo").evaluate("e=>e.getBoundingClientRect().bottom<300"))

    def test_routine_update_opens_a_specific_request_but_preserves_manual_selection(self):
        self.view["matters"]["items"][0].update(kind="progress", label="日常项目跟进", id="30/progress")
        self.view["execution"].update(scene="progress")
        self.view["execution"]["review_items"] = [dict(floor=30, matters={"payment": "waiting"})]

        def progress(data):
            if data["personal"]["primary"]:
                data["personal"]["subject"] = "30/progress"
                data["evidence"]["resolved_subject"] = "30/progress"

        self.change = progress
        self.expand()
        self.assertEqual(self.subject.get_attribute("data-subject"), "12/payment")
        self.assertIn("第一笔申请", self.article.inner_text())
        self.pick("primary")
        self.article.wait_for()
        self.reader.locator(".mi-reader-close").click()
        self.opener.click()
        self.article.wait_for()
        self.assertEqual(self.subject.get_attribute("data-subject"), "primary")
        self.assertIn("待表态", self.subject.inner_text())
        self.assertFalse(self.ui.posts)

    def test_the_home_review_button_opens_the_reader_and_a_list_click_does_not(self):
        self.ui.open()
        self.assertEqual(self.reader.count(), 0)
        self.p.evaluate("([topic,week])=>{showMiDetail({post_id:topic,title:'Demo',detailWeek:week},'验收');"
                        "SparkReader.openNext(topic,week)}", [self.view["topic_id"], self.view["week"]])
        self.article.wait_for()

    def test_the_automatic_change_notice_stays_visible_while_reading(self):
        self.expand()
        line = self.p.locator(".mi-focus-summary")
        line.evaluate("e=>{e.hidden=false;e.textContent='材料或事项已变';e.classList.add('mi-focus-changed')}")
        self.assertTrue(line.is_visible())
        line.evaluate("e=>e.classList.remove('mi-focus-changed')")
        self.assertFalse(line.is_visible())

    def test_bare_addresses_are_links_and_the_text_only_archive_is_announced(self):
        self.rows[5]["text"] = '记录见 https://example.org/m2?a=1。脚本 javascript:alert(1) <a href="https://evil.test">x</a>'
        self.expand()
        links = self.article.locator(".mi-reader-text a")
        self.assertEqual(links.evaluate_all("l=>l.map(a=>[a.href,a.rel,a.textContent])"),
                         [["https://example.org/m2?a=1", "noopener noreferrer", "https://example.org/m2?a=1"],
                          ["https://evil.test/", "noopener noreferrer", "https://evil.test"]])
        self.assertIn('<a href="', self.article.inner_text())
        self.assertIn("归档只有文字", self.article.inner_text())

    def test_two_keys_reach_the_visible_editor(self):
        self.expand()
        self.p.keyboard.press("Tab")
        self.p.keyboard.press("Enter")
        self.assertTrue(self.ui.note.evaluate("e=>e===document.activeElement"))
        self.pick("30/payment")
        self.article.wait_for()
        self.reader.locator(".mi-reader-skip").press("Enter")
        self.assertTrue(self.ui.comment.evaluate("e=>e===document.activeElement"))

    def test_a_running_recording_stops_the_matter_from_changing(self):
        self.expand()
        self.p.locator(".mi-reader-write .spark-voice").first.evaluate("e=>e.dataset.state='on'")
        self.pick("30/payment")
        self.assertEqual(self.subject.get_attribute("data-subject"), "primary")
        self.assertIn("请先结束语音输入", self.p.locator("body").inner_text())

    def test_the_status_names_the_submitted_matter_after_returning_to_the_primary(self):
        self.expand()
        self.pick("30/payment")
        self.ui.comment.fill("请款另议")
        self.ui.dialog.locator("[type=submit]").click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.pick("primary")
        self.assertIn("#30 的意见已提交", self.p.locator(".mi-opinion-status").inner_text())

    def test_a_supplement_shows_the_edited_first_post_under_the_submission(self):
        self.rows[0]["text"] = "离线工具\n" + "\n".join(f"{n}. 第{n}节\n" + "说明文字。" * 40 for n in range(1, 6))
        # The section a member needs most has a long title.
        self.rows[0]["text"] += "\n6. Expected Deliverables / Acceptance Criteria\n运行脚本即可复现。\n1. The tool prints a short report."
        self.view.update(bucket="pending", floor=30, execution=None, matters=None)

        def supplement(data):
            data["personal"]["subject"] = "pending"
            data["evidence"].update(resolved_subject="pending", items=[], missing=[])

        self.change = supplement
        self.expand()
        self.assertIn("离线工具", self.material.inner_text())
        self.assertNotIn("离线工具", self.basis.inner_text())
        self.assertEqual(self.material.locator(".mi-reader-context .mi-read-row strong").all_inner_texts(),
                         [f"{n}. 第{n}节" for n in range(1, 6)] + ["6. Expected Deliverables / Acceptance Criteria"])

    def test_my_opinion_from_the_last_round_is_next_to_the_editor(self):
        self.expand()
        self.p.evaluate("""v=>{state.records=[{topic_id:v.topic_id,week:v.week,phase:v.bucket,past_rounds:[
            {number:1,bucket:v.bucket,floor:12,reason:'上周',items:[{username:v.username,decision:'待补充说明',note:'先补第三方复核'}]}]}]}""",
                        {k: self.view[k] for k in ("topic_id", "week", "bucket", "username")})
        self.reader.locator(".mi-reader-reload").click()
        line = self.reader.locator(".mi-last-own")
        line.wait_for()
        self.assertEqual(line.inner_text(), "你在第 1 轮的意见 · 待补充说明\n先补第三方复核")
        self.assertLess(line.bounding_box()["y"], self.ui.save.bounding_box()["y"])

    def test_pinned_text_is_rechecked_after_reload_and_never_resurrects_a_hidden_floor(self):
        self.expand()
        self.read(28)
        self.article.get_by_role("button", name="放到左栏对照").click()
        self.article.get_by_text("本次交付与请款").wait_for()
        self.reload()
        self.assertIn("手机试过一次", self.basis.inner_text())
        self.rows[4].update(restricted=True)
        self.reload()
        self.assertNotIn("手机试过一次", self.reader.text_content())
        self.assertNotIn("对照中", self.basis.inner_text())
        self.assertFalse(self.ui.posts)

    def test_a_routine_archive_pass_keeps_the_page_the_pin_and_the_draft(self):
        self.expand()
        self.read(28)
        self.article.get_by_role("button", name="放到左栏对照").click()
        self.article.get_by_text("本次交付与请款").wait_for()
        self.ui.note.fill("读到一半")
        self.renew()
        self.read(9)
        self.article.get_by_text("立项范围").wait_for()
        self.assertFalse(self.material.get_by_role("alert").count())
        self.assertIn("对照中 · #28", self.basis.inner_text())
        self.assertEqual(self.ui.note.input_value(), "读到一半")
        # The next pass, two hours later, is absorbed as well.
        self.p.unroute("**/api/meeting-items/thread?*")
        self.p.route("**/api/meeting-items/thread?*", self.thread)
        self.renew("later-")
        self.read(14)
        self.article.get_by_text("请提交可复现的步骤").wait_for()
        self.ui.save.click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.assertEqual(self.ui.posts[0]["note"], "读到一半")

    def test_an_expired_third_page_has_only_one_automatic_reread(self):
        self.rows.extend(post(i, "后续材料") for i in range(32, 160))
        attempts = []

        def expired(route):
            after = int(dict(parse_qsl(urlsplit(route.request.url).query)).get("after", 0))
            if after > 100:
                attempts.append(after)
                # Cap a faulty retry loop so a regression cannot hang the browser.
                return route.fulfill(status=409 if len(attempts) <= 2 else 503, json={})
            route.fallback()

        self.p.route("**/api/meeting-items/thread?*", expired)
        self.ui.open()
        self.ui.note.fill("核对最后一页")
        self.opener.click()
        self.material.get_by_role("alert").wait_for()
        self.assertEqual(attempts, [124, 124])
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.assertEqual(self.ui.note.input_value(), "核对最后一页")

    def test_a_removed_matter_stops_the_payment_without_losing_its_note(self):
        self.expand()
        self.pick("30/payment")
        self.article.wait_for()
        self.ui.comment.fill("仍在对照请款")
        self.p.route("**/api/meeting-items/thread?*", lambda route: route.fulfill(
            status=400, json=dict(error="事项与本期材料不符")))
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="28"]').click()
        self.material.get_by_role("alert").wait_for()
        self.assertEqual(self.article.count(), 0)
        self.ui.dialog.locator("[type=submit]").click()
        self.assertFalse(self.ui.posts)
        self.assertEqual(self.ui.comment.input_value(), "仍在对照请款")

    def test_a_changed_submission_cannot_be_silently_accepted_after_a_scan(self):
        self.expand()
        self.ui.note.fill("按原楼撰写")
        self.renew()
        self.rows[5].update(revision="different", text="申请人改写了提交")
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="28"]').click()
        self.material.get_by_role("alert").wait_for()
        self.assertNotIn("申请人改写了提交", self.material.inner_text())
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.assertEqual(self.ui.note.input_value(), "按原楼撰写")

    def test_a_malformed_response_is_not_a_temporary_network_error(self):
        self.expand()
        self.ui.note.fill("先核实归属")
        self.change = lambda data: data.update(posts=[None])
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="28"]').click()
        self.material.get_by_role("alert").wait_for()
        self.assertEqual(self.article.count(), 0)
        self.ui.save.click()
        self.assertFalse(self.ui.posts)
        self.assertEqual(self.ui.note.input_value(), "先核实归属")

    def test_a_floor_hidden_by_the_same_pass_does_not_survive_the_quiet_reread(self):
        self.expand()
        self.read(28)
        self.article.get_by_role("button", name="放到左栏对照").click()
        self.article.get_by_text("本次交付与请款").wait_for()
        self.renew()
        self.rows[4].update(restricted=True)
        self.read(9)
        self.article.get_by_text("立项范围").wait_for()
        self.assertNotIn("手机试过一次", self.reader.text_content())
        self.assertIn("#28 已有变化", self.p.locator("#toast").inner_text())
        self.assertNotIn("对照中", self.basis.inner_text())

    def test_one_failed_request_keeps_the_text_and_can_be_repeated_in_place(self):
        self.rows.extend(post(n, f"进度 {n}") for n in range(32, 92))
        broken = {"after", "floor"}

        def fault(route):
            args = dict(parse_qsl(urlsplit(route.request.url).query))
            if broken & set(args):
                return route.fulfill(status=502, json=dict(error="暂不可用"))
            route.fallback()

        self.p.route("**/api/meeting-items/thread?*", fault)
        self.expand()
        notice = self.reader.locator(".mi-reader-later")
        notice.get_by_text("还有楼层未载入").wait_for()
        self.assertIn("本次交付与请款", self.article.inner_text())
        self.assertIn("请提交可复现的步骤", self.basis.inner_text())
        self.directory.locator("summary").click()
        self.directory.locator('[data-read-floor="28"]').click()
        self.article.get_by_text("暂时读不到 #28").wait_for()
        self.assertIn("请提交可复现的步骤", self.basis.inner_text())
        broken.clear()
        self.article.get_by_role("button", name="重试").click()
        self.article.get_by_text("手机试过一次").wait_for()
        notice.get_by_role("button", name="还有楼层未载入").click()
        self.directory.get_by_role("button", name="加载更多楼层").click()
        notice.get_by_text("本次提交之后又有 61 楼").wait_for()
        self.ui.note.fill("补一句")
        self.ui.save.click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.assertEqual(len(self.ui.posts), 1)

    def test_money_and_dates_show_what_the_committee_last_wrote(self):
        self.rows.insert(5, post(29, "这是最后一次延期，剩余部分不再拨款", "committee"))
        self.expand()
        self.pick("30/payment")
        self.article.wait_for()
        text = self.basis.inner_text()
        self.assertIn("这是最后一次延期，剩余部分不再拨款", text)
        self.assertIn("其他事项的要求不自动适用于本项", text)
        self.assertNotIn("上次要求\n", text)

    def test_the_application_stays_on_the_left_until_the_committee_has_written(self):
        self.rows[0]["text"] = "计划做一个离线工具"
        self.rows[1:] = [post(n, f"讨论 {n}", "community") for n in range(2, 30)] + [post(30, "补充材料")]
        self.view.update(bucket="pending", floor=30, execution=None, matters=None)

        def supplement(data):
            data["personal"]["subject"] = "pending"
            data["evidence"].update(resolved_subject="pending", items=[], missing=[])

        self.change = supplement
        self.expand()
        self.assertIn("计划做一个离线工具", self.basis.inner_text())
        self.assertNotIn("计划做一个离线工具", self.material.inner_text())

    def test_an_answer_given_only_by_editing_the_first_post_is_announced(self):
        self.rows[:] = [post(1, "计划做一个离线工具"), post(2, "请补验收办法", "committee")]
        self.rows[0]["updated_at"] = "2026-12-20T10:00:00Z"
        self.view.update(bucket="pending", floor=1, execution=None, matters=None)

        def proposal(data):
            data["personal"]["subject"] = "pending"
            data["evidence"].update(target_floor=1, resolved_subject="pending", items=[], missing=[])

        self.change = proposal
        self.expand()
        self.assertRegex(self.reader.locator(".mi-reader-later").inner_text(), r"委员 #2 发言以后编辑过\s*#1$")

    def test_a_new_round_is_a_project_action_not_the_button_under_the_submission(self):
        self.view.update(can_restart=True)
        self.expand()
        self.assertFalse(self.reader.locator(".mi-restart").is_visible())
        actions = self.reader.locator(".mi-read-actions")
        actions.locator("summary").click()
        with self.p.expect_event("dialog") as dialog:
            self.p.once("dialog", lambda prompt: prompt.dismiss())
            actions.get_by_role("button", name="开启新一轮评审").click()
        self.assertIn("开始新的项目评审", dialog.value.message)

    def test_search_in_current_submission_does_not_reset_position_or_split_a_link(self):
        addr = "https://example.org/path/unique-marker/check"
        self.rows[5]["text"] += "\n测试段落" * 120 + "\n" + addr
        self.expand()
        self.directory.locator("summary").click()
        self.reader.locator(".mi-reader-search").fill("unique-marker")
        self.directory.locator('[data-read-floor="30"]').click()
        self.article.locator("mark").wait_for()
        self.assertTrue(self.article.locator("mark").evaluate("""m=>{
          const a=m.getBoundingClientRect(), p=m.closest('.mi-reader-material');
          return a.top >= p.querySelector('.mi-read-bar').getBoundingClientRect().bottom &&
                 a.bottom <= p.getBoundingClientRect().bottom;
        }"""))
        self.assertEqual(self.article.locator(".mi-reader-text a").get_attribute("href"), addr)

    def test_mobile_pin_from_basis_and_submission_keep_the_place_and_receipt(self):
        self.p.set_viewport_size(dict(width=390, height=844))
        self.rows[5]["text"] += "\n逐条说明" * 80
        self.expand()
        self.material.evaluate("e=>e.scrollTop=700")
        self.reader.locator('button[data-tab="basis"]').click()
        self.basis.get_by_role("button", name="#14", exact=True).first.click()
        self.article.get_by_role("button", name="放到左栏对照").click()
        self.article.get_by_text("本次交付与请款").first.wait_for()
        self.assertAlmostEqual(self.material.evaluate("e=>e.scrollTop"), 700, delta=2)
        self.pick("30/payment")
        self.article.wait_for()
        self.read(9)
        self.reader.locator('button[data-tab="write"]').click()
        self.ui.comment.fill("请款留言")
        self.ui.dialog.locator("[type=submit]").click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.article.get_by_text("立项范围").wait_for(state="attached")
        self.assertEqual(self.reader.get_attribute("data-tab"), "write")
        self.assertTrue(self.reader.locator(".mi-opinion-receipt").is_visible())
        self.assertEqual(self.ui.posts[0]["id"], "30/payment")

    def test_live_meeting_keeps_the_main_ballot_open_and_payment_read_only(self):
        # During a meeting the matters endpoint locks all rows, including the
        # main row whose ballot is submitted through the opinions endpoint.
        for item in self.view["matters"]["items"]:
            item["read_only"] = True
        self.expand()
        primary = self.reader.locator('[data-subject="primary"] span')
        payment = self.reader.locator('[data-subject="30/payment"] span')
        self.assertEqual(primary.inner_text(), "待表态")
        self.assertEqual(payment.inner_text(), "只读")
        self.ui.ballot("通过并结项").click()
        self.ui.save.click()
        self.reader.locator(".mi-opinion-receipt:visible").wait_for()
        self.assertEqual(primary.inner_text(), "已表态")
        self.assertEqual(payment.inner_text(), "只读")
        self.assertEqual(len(self.ui.posts), 1)

    def test_closed_project_or_period_still_marks_the_main_opinion_read_only(self):
        self.expand()
        for flag in ("period_closed", "closed"):
            with self.subTest(flag=flag):
                self.view.update(period_closed=False, closed=False)
                self.view[flag] = True
                self.reload()
                self.assertEqual(self.subject.locator("span").inner_text(), "只读")
                self.assertFalse(self.ui.save.is_enabled())
        self.assertFalse(self.ui.posts)

    def test_personal_next_action_skips_waiting_and_questions_without_auto_submission(self):
        items = self.view["matters"]["items"]
        items.append(dict(items[2], kind="question", label="申请人问题", id="12/question"))
        self.view["execution"]["review_items"] = [dict(floor="12", matters={"payment": "waiting", "question": "open"})]
        self.expand()
        self.assertIn("待补件", self.reader.locator('[data-subject="12/payment"]').inner_text())
        self.assertIn("待处理 · 可留言", self.reader.locator('[data-subject="12/question"]').inner_text())
        self.ui.ballot("通过并结项").click()
        self.ui.save.click()
        receipt = self.reader.locator(".mi-opinion-receipt:visible")
        receipt.get_by_role("button", name="下一项：拨款申请 · #30").wait_for()
        self.assertEqual(self.subject.get_attribute("data-subject"), "primary")
        receipt.get_by_role("button").click()
        self.article.wait_for()
        self.assertEqual(len(self.ui.posts), 1)
        self.ui.decision.select_option(index=1)
        self.ui.dialog.locator("[type=submit]").click()
        receipt.get_by_role("button", name="回到待办").wait_for()
        self.assertNotIn("本项目已处理完", receipt.inner_text())
        self.assertEqual(len(self.ui.posts), 2)

    def test_blocked_project_check_explains_why_next_to_the_action(self):
        self.view.update(can_check_topic=True)
        self.expand()
        self.ui.note.fill("写到一半")
        actions = self.reader.locator(".mi-read-actions")
        actions.locator("summary").click()
        actions.get_by_role("button", name="检查本项目更新").click()
        notice = self.reader.locator(".mi-read-message")
        self.assertIn("有未提交内容", notice.inner_text())
        self.assertLess(abs(notice.bounding_box()["y"] - actions.bounding_box()["y"]), 100)
        self.assertEqual(self.ui.note.input_value(), "写到一半")
        self.assertFalse(self.ui.posts)

    def test_project_actions_keep_their_original_permissions_on_a_payment(self):
        self.view.update(can_check_topic=True, can_refresh_topic=False)
        checks = []

        def check(route):
            checks.append(route.request.post_data_json)
            route.fulfill(json=dict(self.view, topic_check=dict(
                outcome="review", version="v2", message="需核实申请", changed_floors=[31])))

        self.p.route("**/api/meeting-items/check-topic", check)
        self.expand()
        self.pick("30/payment")
        self.article.wait_for()
        self.ui.comment.fill("只在请款里保存这句")
        actions = self.reader.locator(".mi-read-actions")
        actions.locator("summary").click()
        actions.get_by_role("button", name="检查本项目更新").click()
        self.reader.locator(".mi-read-check").get_by_text("#31").wait_for()
        self.assertEqual(self.ui.comment.input_value(), "只在请款里保存这句")
        self.assertEqual(checks, [dict(topic_id=self.view["topic_id"], week=self.view["week"])])
        self.assertFalse(actions.locator("button", has_text="采用本项目材料").count())
        self.assertFalse(self.ui.posts)

    def test_first_screen_loads_the_target_without_waiting_for_the_second_page(self):
        self.rows.extend(post(n, "后续") for n in range(32, 92))
        self.p.evaluate("""()=>{
          const read=window.api;
          window.api=async (path,...args)=>{
            if(path.includes('/thread?') && path.includes('after=')){
              await new Promise(resolve=>window.resumePage=resolve);
            }
            return read(path,...args);
          };
        }""")
        self.expand()
        self.assertIn("本次交付与请款", self.article.inner_text())
        self.assertIn("正在核对后续楼层", self.material.inner_text())
        self.p.evaluate("window.resumePage()")
        self.reader.locator(".mi-reader-later").get_by_text("本次提交之后又有 61 楼").wait_for()
        self.assertFalse(self.ui.posts)

    def test_an_unmatched_source_is_not_labelled_verified_and_other_committee_posts_stay_visible(self):
        self.rows[1].update(revision="changed")
        self.rows.insert(4, post(16, "请查后续调整", "committee"))
        self.expand()
        grant = self.basis.locator("section", has_text="original_grant")
        self.assertIn("无法匹配完整原文和版本", grant.inner_text())
        self.assertNotIn("已核实", grant.inner_text())
        self.assertIn("请查后续调整", self.basis.inner_text())
        self.assertIn("请提交可复现的步骤", self.basis.inner_text())


    def test_restoring_a_payment_draft_in_place_populates_the_open_editor(self):
        self.expand()
        self.pick("30/payment")
        self.article.wait_for()
        self.ui.comment.fill("先核对付款凭证")
        self.ui.decision.select_option("同意拨款")
        self.ui.amount.fill("200000")
        self.reader.locator(".mi-reader-close").click()
        self.view.update(number=3, material="round-3")
        self.ui.open(reload=True)
        self.opener.click()
        self.pick("30/payment")
        self.article.wait_for()
        self.assertEqual(self.ui.comment.input_value(), "")
        self.reader.locator(".mi-read-independent").get_by_text("恢复本项草稿", exact=False).first.click()
        self.assertEqual(self.ui.comment.input_value(), "先核对付款凭证")
        self.assertEqual(self.ui.decision.input_value(), "同意拨款")
        self.assertEqual(self.ui.amount.input_value(), "200000")
        self.assertFalse(self.ui.posts)
