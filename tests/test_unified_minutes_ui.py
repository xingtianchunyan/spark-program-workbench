"""Run the minutes page against the HTTP handler and a disposable SQLite DB.

Only the external forum, models and prices are simulated by the API fixture.
"""
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import test_unified_minutes_api as api


class WeeklyPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        chromium = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(chromium).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=chromium, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        f = self.fixture = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.vote("101", "拒绝", "仍需保留委员原话")
        f.vote("303")
        f.vote("404", "通过", "预算应当调整为 500 USD")
        self.base = f.app.base
        p = self.page = self.browser.new_page(viewport={"width": 1440, "height": 850})
        self.addCleanup(p.close)
        self.errors = []
        self.calls = []
        p.on("pageerror", lambda err: self.errors.append(str(err)))
        p.on("request", self.capture)
        p.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.base + "/")
                else route.abort())
        # This page never needs to read a live Notion table.
        p.route('**/api/notion/preview*', lambda route: route.fulfill(json={'tabs': []}))
        p.context.add_cookies([dict(name="spark_session", value=f.app.token, url=self.base)])
        p.set_default_timeout(5000)
        p.goto(self.base)
        p.locator('#meetingList button[data-week]').wait_for(state='attached')
        # Both views refresh the same endpoint used for export. A row can
        # render from cached state before either navigation read is done.
        with p.expect_response('**/api/business-records'):
            p.click('#nav [data-section=meeting]')
        with p.expect_response('**/api/business-records'):
            p.locator('.nav-item[data-view=meetings]').click()
        p.locator('.wm-row').first.wait_for()

    def capture(self, request):
        if request.method == "POST" and urlsplit(request.url).path in (api.DRAFT, api.PLAN, api.CONFIRM):
            self.calls.append((urlsplit(request.url).path, request.post_data_json))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def confirm_offline_payment(self, expected_ckb):
        p = self.page
        prompt = p.locator('#offlineMinutes')
        prompt.wait_for()
        self.assertIn(expected_ckb + " CKB", prompt.inner_text())
        self.assertNotIn('PRIVATE', prompt.inner_text())
        prompt.locator('[name=held_on]').fill('2026-12-15')
        prompt.locator('[name=source]').fill('结项复核会')
        prompt.locator('[name=reason]').fill('核对剩余额度，两位委员同意结项和补发')
        prompt.locator('[name=participants]').first.check()
        prompt.locator('[name=participants]').nth(1).check()
        prompt.locator('[type=submit]').click()

    def row(self, name):
        return self.page.locator('.wm-row').filter(has=self.page.locator('.wm-toggle', has_text=name))

    def test_expanded_decision_guide_fits_the_meeting_page(self):
        p = self.page
        guide = p.locator('#view-meetings .week-guide')
        guide.locator('summary').click()
        self.assertTrue(guide.locator('table').is_visible())
        for width in (320, 390, 768, 1024, 1180, 1366):
            with self.subTest(width=width):
                p.set_viewport_size(dict(width=width, height=800))
                self.assertTrue(guide.evaluate("el=>el.scrollWidth<=el.clientWidth+1"))
                self.assertTrue(p.evaluate("document.documentElement.scrollWidth<=innerWidth+1"))

    def test_minutes_follows_agenda_in_committee_navigation(self):
        nav = self.page.locator(".nav-item[data-view]")
        order = nav.evaluate_all("buttons => buttons.map(button => button.dataset.view)")
        self.assertEqual(order.count("meetings"), 1)
        start = order.index("meeting-items")
        self.assertEqual(order[start:start + 4], ["meeting-items", "meetings", "draft", "review"])
        self.assertTrue(self.page.locator("#view-meetings").is_visible())

    def open_as_member(self, role="operator"):
        with self.fixture.store.transaction() as db:
            db.execute("UPDATE users SET role=?,forum_username=? WHERE username='operator'", (role, api.A))
        p = self.page
        p.reload()
        p.click('#nav [data-section=meeting]')
        p.locator('.nav-item[data-view=meetings]').click()
        p.locator('.wm-row').first.wait_for()
        self.assertFalse(p.evaluate('state.can_confirm_week'))

    def test_member_can_download_a_proposal_but_cannot_record_an_approval(self):
        p = self.page
        with self.fixture.store.transaction() as db:
            api.agenda_rounds.sync(db, api.WEEK, {"505": dict(title="Project 505", bucket="pending")},
                                   [], api.server.utcnow())
        self.fixture.vote("505", "通过", "个人意见", members=(api.A,))
        self.open_as_member()
        self.assertTrue(p.locator('#importMeetings').is_hidden())
        self.assertTrue(p.locator('#meetingEditor').is_hidden())
        self.assertEqual(p.locator('.wm-edit,.wm-confirm').count(), 0)
        self.assertTrue(self.row('Alpha').locator('.wm-select').is_enabled())
        original = self.row('505').locator('.wm-state').inner_text()
        self.assertIn('待表决', original)
        writes = []
        def capture_write(request):
            path = urlsplit(request.url).path
            if request.method in ('POST', 'DELETE') and not path.startswith('/api/client/'):
                writes.append(path)
        p.on('request', capture_write)
        p.locator('#newMeeting').click()
        self.assertIn("联络员", p.locator('#minutesDraftHint').inner_text())
        p.locator('#stageResolution').click()
        p.locator('.wm-project-input').fill('Project 505')
        p.locator('.wm-main').fill('https://talk.nervos.org/t/505')
        p.locator('.wm-decision').select_option('通过')
        p.locator('.wm-budget').fill('100')
        p.locator('.wm-save').click()
        with p.expect_download() as file:
            p.locator('#confirmImportMeeting').click()
        text = file.value.path().read_text("utf-8")
        for term in ('未经确认', 'Project 505', '100', '通过'):
            self.assertIn(term, text)
        p.locator('#cancelImportMeeting').click()
        self.assertEqual(writes, [])
        self.assertEqual(self.row('505').locator('.wm-state').inner_text(), original)
        self.assertEqual(self.fixture.app.data["meetings"], [self.fixture.manual])

    def test_member_text_preview_and_viewer_controls(self):
        p = self.page
        self.open_as_member()
        p.locator('#importMeetingText').click()
        p.locator('#importMeetingRaw').fill("2026.12.14 委员会决议纪要\n1. Other: 通过，批准 500 USD")
        p.locator('#parseRegex').click()
        p.locator('#importResolutions strong', has_text='Other').wait_for()
        self.assertIn('下载本地草案', p.locator('#confirmImportMeeting').inner_text())
        self.assertEqual(self.fixture.app.data["meetings"], [self.fixture.manual])
        p.once("dialog", lambda d: d.accept())
        p.locator('#cancelImportMeeting').click()
        self.open_as_member('viewer')
        for selector in ['#newMeeting', '#importMeetingText', '#weeklyAll', '#weeklyGenerate']:
            self.assertTrue(p.locator(selector).is_disabled())
        self.assertTrue(p.locator('#meetingEditor').is_hidden())

    def test_missing_capability_and_empty_week_never_enable_formal_writes(self):
        p = self.page
        # Supersede the refresh started by opening this page before simulating
        # a response from an older server that omits the capability.
        p.evaluate("() => { recordRequest++; delete state.can_confirm_week; renderMeetings() }")
        self.assertEqual(p.locator('.wm-edit,.wm-confirm').count(), 0)
        self.assertTrue(p.locator('#meetingEditor').is_hidden())
        p.evaluate("() => { state.weeks=[]; renderMeetings() }")
        self.assertTrue(p.locator('#importMeetings').is_hidden())
        self.assertTrue(p.locator('#newMeeting').is_enabled())

    def test_cross_source_selection_review_and_export(self):
        p = self.page
        self.assertEqual(p.locator("#meetingList button").count(), 1)
        self.assertEqual(p.locator(".wm-row").count(), 4)
        self.assertFalse(p.locator("#meetingEditor").evaluate("el=>el.open"))
        self.assertEqual(p.locator("#asyncMinutes").count(), 0)
        self.row('Alpha').locator('.wm-toggle').click()
        self.assertIn("仍需保留委员原话", self.row('Alpha').inner_text())
        self.assertIn("请补充集成记录", self.row('Alpha').inner_text())
        self.assertTrue(self.row('Project 404').locator('.wm-select').is_disabled())
        p.locator('#weeklyAll').click()
        self.assertEqual(p.locator('.wm-select:checked').count(), 3)
        self.row('Alpha').locator('.wm-select').uncheck()
        p.locator('#weeklyGenerate').click()
        p.locator('#weeklyMessage',has_text='已进入审阅队列 2 项').wait_for()
        self.assertTrue(self.row('Project 303').locator('.wm-select').is_disabled())
        self.assertTrue(self.row('Beta').locator('.wm-select').is_disabled())
        self.assertTrue(self.row('Alpha').locator('.wm-select').is_enabled())
        self.assertEqual(len(self.calls), 4)
        self.assertEqual({d['meeting_id'] for path, d in self.calls if path == api.DRAFT}, {'m1', 'async-' + api.WEEK})
        for path, obj in self.calls:
            self.assertEqual(len(obj['minutes_selection']), 1)
            self.assertNotIn('target_id', obj)
        with p.expect_download() as downloaded:
            p.locator('#exportMeetingMd').click()
        text = downloaded.value.path().read_text("utf-8")
        for term in ("仍需保留委员原话", "请补充集成记录", "请补充演示", "预算应当调整为 500 USD"):
            self.assertIn(term, text)
        with p.expect_response('**/api/drafts/item?*'):
            p.locator('#weeklyReview').click()
        self.assertEqual(p.evaluate('reviewWeek'), api.WEEK)
        self.assertCountEqual(p.evaluate("reviewList.map(d=>d.topic_id)"), ["202", "303"])

    def test_older_open_editor_keeps_its_token_and_input_after_refresh_and_conflict(self):
        p = self.page
        p.locator("#meetingEditor summary").click()
        original = p.evaluate("originalMeetingRevision()")
        self.assertTrue(original)
        p.locator(".res-note").last.fill("当前待保留的修改")
        self.fixture.manual["resolutions"][0]["note"] = "其他窗口刚保存的内容"
        p.evaluate("refreshRecords('meetings')")
        self.assertNotEqual(original, p.evaluate("state.meeting_revisions.m1"))
        self.assertEqual(original, p.evaluate("originalMeetingRevision()"))
        with p.expect_response("**/api/meetings/m1/update") as response:
            p.locator("#saveMeeting").click()
        self.assertEqual(response.value.status, 409)
        self.assertEqual(response.value.request.post_data_json["revision"], original)
        p.locator("#weeklyMessage", has_text="原纪要已更新").wait_for()
        self.assertEqual(p.locator(".res-note").last.input_value(), "当前待保留的修改")
        p.once("dialog", lambda dialog: dialog.accept())
        with p.expect_response("**/api/meetings/m1") as response:
            p.locator("#deleteMeeting").click()
        self.assertEqual(response.value.status, 409)
        self.assertEqual(p.locator(".res-note").last.input_value(), "当前待保留的修改")
        p.once("dialog", lambda dialog: dialog.accept())
        p.locator("#discardMeeting").click()
        self.assertEqual(p.locator(".res-note").first.input_value(), "其他窗口刚保存的内容")

    def test_confirmation_and_changed_selection(self):
        p = self.page
        self.row('Project 303').locator('.wm-select').check()
        self.row('Project 404').locator('.wm-confirm').click()
        p.locator('.wm-decision').select_option("有条件通过")
        p.locator('.wm-budget').fill('400')
        p.locator('.wm-note').fill('按里程碑拨付')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertIn("400 USD", self.row('Project 404').inner_text())
        self.assertTrue(self.row('Project 404').locator('.wm-select').is_enabled())
        self.assertTrue(self.row('Project 303').locator('.wm-select').is_checked())
        self.fixture.vote("303", "待定", "请更新演示。")
        p.locator('#weeklyRefresh').click()
        p.locator('.wm-select:checked').wait_for(state='detached')
        self.assertIn("取消勾选", p.locator('#weeklyMessage').inner_text())
        self.assertTrue(p.locator('#weeklyGenerate').is_disabled())
        self.row('Beta').locator('.wm-edit').click()
        self.assertFalse(p.locator("#meetingEditor").evaluate("el=>el.open"))
        self.assertEqual(p.locator('.wm-note').input_value(), "请演示本地流程。")
        p.locator('.wm-note').fill("取消时不保存")
        p.once('dialog', lambda dialog: dialog.accept())
        p.locator('.wm-cancel').click()
        p.locator('#meetingEditor summary').click()
        self.assertTrue(p.locator("#meetingEditor").evaluate("el=>el.open"))
        p.locator('.res-note').last.fill("暂时编辑中")
        with p.expect_response('**/api/business-records'):
            p.locator('#weeklyRefresh').click()
        self.assertTrue(p.locator('#weeklyAll').is_disabled())
        self.assertEqual(p.locator('.res-note').last.input_value(), "暂时编辑中")
        p.once('dialog', lambda dialog: dialog.accept())
        p.locator('#discardMeeting').click()
        self.assertTrue(p.locator('#weeklyAll').is_enabled())
        self.assertEqual(p.locator('.res-note').last.input_value(), "请演示本地流程。")
        self.assertEqual(self.fixture.app.ai_calls, [])

    def test_stale_selection_does_not_block_current_rows(self):
        p = self.page
        self.row('Alpha').locator('.wm-select').check()
        self.row('Project 303').locator('.wm-select').check()
        self.fixture.manual['resolutions'][0]['note'] = '决议已更正'
        p.locator('#weeklyGenerate').click()
        p.locator('#weeklyMessage',has_text='失败 1 项').wait_for()
        self.assertEqual([r['topic_id'] for r in self.fixture.store.query('SELECT topic_id FROM review_drafts')], ['303'])
        self.assertEqual(p.locator('.wm-select:checked').count(), 0)
        self.assertIn("请刷新", self.row("Alpha").inner_text())
        self.assertTrue(self.row('Project 303').locator('.wm-select').is_disabled())

    def test_historical_ballot_can_be_supplemented_without_copying_other_projects(self):
        p = self.page
        self.fixture.vote('505', '拒绝', '仅保留在评审原话中')
        p.locator('#weeklyRefresh').click()
        self.row('#505').locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-main').input_value(), 'https://talk.nervos.org/t/505')
        self.assertEqual(p.locator('.wm-decision').input_value(), '')
        self.assertEqual(p.locator('.wm-note').input_value(), '')
        p.locator('.wm-decision').select_option('拒绝')
        p.locator('.wm-note').fill('未进入本期资助范围')
        with patch.object(api.server.legacy, 'save_data', side_effect=self.fixture.app.data.update):
            p.locator('.wm-save').click()
            p.locator('.wm-dialog').wait_for(state='detached')
        self.assertEqual(self.fixture.app.data['meetings'][-1]['date'], '2026-12-15')
        self.assertTrue(self.row('#505').locator('.wm-select').is_enabled())
        self.assertEqual(p.locator("#meetingList button").count(), 1)
        self.assertEqual(len(self.fixture.app.data['meetings']), 2)
        self.row('#505').locator('.wm-toggle').click()
        self.assertIn('仅保留在评审原话中', self.row('#505').inner_text())
        self.assertEqual(self.fixture.app.ai_calls, [])

    def test_week_without_a_manual_or_automatic_source_remains_editable(self):
        p, f = self.page, self.fixture
        f.app.data['meetings'].clear()
        with f.store.transaction() as db:
            db.execute("DELETE FROM async_minutes")
            db.execute("DELETE FROM meeting_opinions")
        f.vote('303', '通过', '保留记录', members=(api.B,))
        p.locator('#weeklyRefresh').click()
        p.locator('.wm-state', has_text='待表决').first.wait_for()
        self.assertTrue(p.locator('#meetingEditor').is_hidden())
        self.assertEqual(p.locator('.wm-edit:enabled').count(), p.locator('.wm-row').count())
        self.row('303').locator('.wm-edit').click()
        self.assertIn('保留记录', p.locator('.wm-dialog').text_content())
        p.locator('.wm-note').fill('会后核对交付日期')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertIn('会后核对交付日期', self.row('303').inner_text())
        self.assertTrue(self.row('303').locator('.wm-select').is_disabled())
        self.assertFalse(f.app.data['meetings'])
        self.row('303').locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-note').input_value(), '会后核对交付日期')
        self.assertEqual(p.locator('.wm-decision').input_value(), '')
        p.locator('.wm-cancel').click()
        f.vote('303', '通过', '保留记录', members=(api.A,))
        p.locator('#weeklyRefresh').click()
        self.row('303').locator('.wm-confirm').click()
        p.locator('.wm-budget').fill('400')
        p.locator('.wm-note').fill('按里程碑拨付')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.row('303').locator('.wm-edit-memo').click()
        self.assertEqual(p.locator('.wm-note').input_value(), '会后核对交付日期')
        p.locator('.wm-note').fill('交付日期已确认')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertIn('交付日期已确认', self.row('303').inner_text())
        self.assertIn('按里程碑拨付', self.row('303').inner_text())
        self.assertIn('400 USD', self.row('303').inner_text())
        self.assertEqual(f.app.ai_calls, [])

    def test_imported_edit_only_changes_its_row_and_clears_its_selection(self):
        p, f = self.page, self.fixture
        p.locator('#weeklyAll').click()
        self.row('Beta').locator('.wm-edit').click()
        p.locator('.wm-note').fill('第一行\n第二行')
        with patch.object(api.server.legacy, 'save_data', side_effect=f.app.data.update):
            p.locator('.wm-save').click()
            p.locator('.wm-dialog').wait_for(state='detached')
        self.assertFalse(p.locator("#meetingEditor").evaluate("el=>el.open"))
        self.assertTrue(self.row('Alpha').locator('.wm-select').is_checked())
        self.assertFalse(self.row('Beta').locator('.wm-select').is_checked())
        self.row('Beta').locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-note').input_value(), '第一行\n第二行')
        self.assertEqual(f.app.ai_calls, [])

    def test_published_topic_uses_agenda_title_in_both_views(self):
        p, f = self.page, self.fixture
        title = 'Spark Program | TalkDID — Bind did:ckb to Nervos Talk'
        draft = f.store.save_review_draft('11206', '', 'https://talk.nervos.org/t/11206', '', 'Saved reply',
                                          replace_untouched=False, reply_week=api.WEEK)
        with f.store.transaction() as db:
            db.execute("""UPDATE review_drafts SET published_post_id=991, published_floor=9,
                          published_at='2026-12-14T10:00:00+00:00' WHERE id=?""", (draft,))
        before = f.store.review_document(draft)
        agenda = {'items': {'pre_review': [{'post_id': '11206', 'title': title}]}}
        with patch.object(api.server.legacy, 'meeting_items_get', return_value=agenda):
            p.locator('#weeklyRefresh').click()
            row = self.row('TalkDID')
            row.locator('.wm-edit').click()
            self.assertEqual(p.locator('.wm-project-input').input_value(), title)
            self.assertEqual(p.locator('.wm-decision').input_value(), '')
            p.locator('.wm-note').fill('已于第九楼回复')
            p.locator('.wm-save').click()
            p.locator('.wm-dialog').wait_for(state='detached')
            self.assertIn('已于第九楼回复', row.inner_text())
            self.assertTrue(row.locator('.wm-select').is_disabled())
            p.locator('#weeklyReview').click()
            with p.expect_response('**/api/drafts/item?*'):
                p.locator('#reviewPublishedTab').click()
            self.assertIn(title, p.locator('#reviewTitle').text_content())
            self.assertNotIn('无标题', p.locator('#reviewTitle').text_content())
            self.assertEqual(p.locator('#reviewOpenOriginal').get_attribute('href'),
                             'https://talk.nervos.org/t/11206')
        self.assertEqual(f.store.review_document(draft), before)

    def test_late_publication_moves_supplement_out_of_counts_and_selection(self):
        p, f = self.page, self.fixture
        first, topic, title = '2026-12-02', '505', 'FiberStream Pay'
        url = 'https://talk.nervos.org/t/' + topic
        cards = {topic: dict(title=title, bucket='pre_review')}
        with f.store.transaction() as db:
            api.agenda_rounds.sync(db, first, cards, [], api.server.utcnow())
        f.store.save_meeting_opinion(topic, first, api.A, '拒绝', '上一周的意见')
        with f.store.transaction() as db:
            api.agenda_rounds.sync(db, api.WEEK, cards, [], api.server.utcnow())
        f.app.data['meetings'].append(dict(id='added', date='2026-12-15', title='手动补充',
            supplement_week=api.WEEK, resolutions=[dict(project=title, main_post_url=url, round='1',
                weekly_phase='pre_review', decision='拒绝', note='', budget='', talk_url='')]))
        draft = f.store.save_review_draft(topic, title, url, 'reply', 'Posted', reply_week=first)
        p.locator('#weeklyRefresh').click()
        self.row(title).locator('.wm-select').check()
        with f.store.transaction() as db:
            db.execute("""UPDATE review_drafts SET published_post_id=2020, published_floor=9,
                          published_at='2026-12-08T16:30:00Z' WHERE id=?""", (draft,))
        p.locator('#weeklyRefresh').click()
        group = p.locator('.wm-prior')
        summary = group.locator('> summary')
        summary.wait_for()
        self.assertEqual(summary.inner_text(), '此前已发布的补录与备注（1）')
        self.assertTrue(self.row(title).is_hidden())
        self.assertEqual(p.locator('#weeklyCounts').inner_text(), '4 项 · 3 项可起草 · 1 项待核对')
        self.assertEqual(p.locator('#meetingList .active small').inner_text(), '4 项 · 3 项可起草')
        self.assertTrue(p.locator('#weeklyGenerate').is_disabled())
        summary.click()
        p.locator('#weeklyAll').click()
        self.assertEqual(p.locator('.wm-select:checked').count(), 3)
        self.assertEqual(group.locator('.wm-state a').get_attribute('href'), url + '/9')
        group.locator('.wm-edit').click()
        p.locator('.wm-note').fill('历史补充')
        with patch.object(api.server.legacy, 'save_data', side_effect=f.app.data.update):
            p.locator('.wm-save').click()
            p.locator('.wm-dialog').wait_for(state='detached')
        self.assertIn('历史补充', group.inner_text())
        exported = p.evaluate('SparkMinutes.markdown(SparkMinutes.currentWeek())')
        decisions, prior = exported.split('## 此前已发布的补录与备注（1）')
        self.assertNotIn(title, decisions)
        self.assertIn('历史补充', prior)
        self.assertIn(url + '/9', prior)
        self.assertEqual(self.calls, [])

    def test_transient_failure_retries_only_the_remaining_row(self):
        p = self.page
        self.row('Beta').locator('.wm-select').check()
        self.row('Project 303').locator('.wm-select').check()
        p.route('**/api/ai/draft', lambda r: r.fulfill(status=502, json={'error':'临时失败'}), times=1)
        p.locator('#weeklyGenerate').click()
        p.locator('#weeklyMessage', has_text='失败 1 项').wait_for()
        self.assertEqual(p.locator('.wm-select:checked').count(), 1)
        self.assertTrue(p.locator('#weeklyGenerate').is_enabled())
        p.locator('#weeklyGenerate').click()
        p.locator('#weeklyMessage', has_text='失败 0 项').wait_for()
        saved = self.fixture.store.query('SELECT topic_id FROM review_drafts')
        self.assertCountEqual([r['topic_id'] for r in saved], ['202','303'])
        self.assertEqual(len(self.fixture.app.ai_calls), 2)

    def test_server_confirms_draft_without_claiming_authorship_after_lost_receipt(self):
        p = self.page
        row = self.row('Beta')
        row.locator('.wm-select').check()

        def drop_receipt(route):
            self.assertTrue(route.fetch().ok)
            route.abort()

        p.route('**/api/ai/draft', drop_receipt, times=1)
        p.click('#weeklyGenerate')
        summary = p.locator('#weeklyMessage', has_text='已有草稿 1 项，无需重试')
        summary.wait_for()
        self.assertNotIn('回执未确认', summary.inner_text())
        self.assertTrue(row.locator('.wm-select').is_disabled())
        self.assertEqual(len(self.fixture.store.query('SELECT id FROM review_drafts')), 1)

    def test_dropped_receipt_and_failed_refresh_never_repeat_a_saved_draft(self):
        p = self.page
        self.row('Beta').locator('.wm-select').check()
        self.row('Project 303').locator('.wm-select').check()

        def drop_receipt(route):
            self.assertTrue(route.fetch().ok)  # Real HTTP handler has committed.
            route.abort()

        p.route('**/api/ai/draft', drop_receipt, times=1)
        p.route('**/api/business-records', lambda route: route.abort(), times=1)
        p.click('#weeklyGenerate')
        summary = p.locator('#weeklyMessage', has_text='1 项回执未确认')
        summary.wait_for()
        self.assertIn('已进入审阅队列 1 项 · 失败 0 项', summary.inner_text())
        p.evaluate('renderMeetings(true)')  # Redrawing stale data is not reconciliation.
        self.assertEqual(p.locator('.wm-state', has_text='结果待核对').count(), 1)
        for name in ('Beta', 'Project 303'):
            self.assertTrue(self.row(name).locator('.wm-select').is_disabled())
        self.assertTrue(p.is_disabled('#weeklyGenerate'))
        p.click('#weeklyRefresh')
        for name in ('Beta', 'Project 303'):
            self.row(name).locator('.wm-state', has_text='已起草').wait_for()
            self.assertTrue(self.row(name).locator('.wm-select').is_disabled())
        self.assertEqual(p.locator('.wm-state', has_text='起草失败').count(), 0)
        self.assertEqual(len(self.fixture.app.ai_calls), 2)
        self.assertEqual(len(self.fixture.store.query('SELECT id FROM review_drafts')), 2)

    def test_validation_error_survives_refresh_until_another_writer_saves(self):
        p = self.page
        row = self.row('Beta')
        row.locator('.wm-select').check()
        reason = '请核对本轮意见，正文未覆盖全部事项。'
        p.route('**/api/ai/draft', lambda route: route.fulfill(status=400, json={'error':reason}), times=1)
        p.click('#weeklyGenerate')
        p.locator('#weeklyMessage', has_text='失败 1 项').wait_for()
        p.evaluate("refreshRecords('meetings')")
        self.assertIn(reason, row.inner_text())
        self.assertTrue(row.locator('.wm-select').is_checked())
        self.fixture.store.save_review_draft('202', 'Beta', 'https://talk.nervos.org/t/202', 'reply',
                                             'Another writer', reply_week=api.WEEK)
        p.click('#weeklyGenerate')
        row.locator('.wm-state', has_text='已起草').wait_for()
        self.assertNotIn('起草失败', row.inner_text())
        self.assertTrue(row.locator('.wm-select').is_disabled())
        self.assertIn('已进入审阅队列 0 项', p.inner_text('#weeklyMessage'))
        self.assertEqual(self.fixture.app.ai_calls, [])
        self.assertEqual([d['draft_content'] for d in self.fixture.store.query(
            'SELECT draft_content FROM review_drafts')], ['Another writer'])

    def test_account_switch_during_plan_stops_the_entire_batch(self):
        p = self.page
        p.click('#weeklyAll')

        def switch_member(route):
            response = route.fetch()
            p.evaluate("state.session.forum_username='hanssen'")
            route.fulfill(response=response)

        p.route('**/api/ai/meeting-drafts/plan', switch_member, times=1)
        p.click('#weeklyGenerate')
        p.locator('#weeklyMessage', has_text='已停止批量起草').wait_for()
        self.assertEqual([path for path, _ in self.calls], [api.PLAN])
        self.assertEqual(p.locator('.wm-select:checked').count(), 0)
        self.assertFalse(self.fixture.store.query('SELECT id FROM review_drafts'))
