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
        p.context.add_cookies([dict(name="spark_session", value=f.app.token, url=self.base)])
        p.set_default_timeout(5000)
        p.goto(self.base)
        p.locator('#meetingList button[data-week]').wait_for(state='attached')
        p.locator('.nav-item[data-view=meetings]').click()
        p.locator('.wm-row').first.wait_for()

    def capture(self, request):
        if request.method == "POST" and urlsplit(request.url).path in (api.DRAFT, api.PLAN, api.CONFIRM):
            self.calls.append((urlsplit(request.url).path, request.post_data_json))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def row(self, name):
        return self.page.locator('.wm-row').filter(has=self.page.locator('.wm-toggle', has_text=name))

    def test_minutes_follows_agenda_in_committee_navigation(self):
        nav = self.page.locator(".nav-item[data-view]")
        order = nav.evaluate_all("buttons => buttons.map(button => button.dataset.view)")
        self.assertEqual(order.count("meetings"), 1)
        start = order.index("meeting-items")
        self.assertEqual(order[start:start + 4], ["meeting-items", "meetings", "draft", "review"])
        self.assertTrue(self.page.locator("#view-meetings").is_visible())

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

    def test_confirmation_and_changed_selection(self):
        p = self.page
        self.row('Project 303').locator('.wm-select').check()
        self.row('Project 404').locator('.wm-edit').click()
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
        self.row('Beta').locator('.wm-manual').click()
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
        self.row('#505').locator('.wm-supplement').click()
        self.assertEqual(p.locator('.res-project').count(), 1)
        self.assertEqual(p.locator('.res-main').input_value(), 'https://talk.nervos.org/t/505')
        self.assertEqual(p.locator('.res-decision').input_value(), '拒绝')
        self.assertEqual(p.locator('.res-note').input_value(), '')
        self.assertEqual(p.locator('#meetingDate').input_value(), '2026-12-15')
        p.locator('.res-note').fill('未进入本期资助范围')
        def retain(data):
            self.fixture.app.data.update(data)
        with patch.object(api.server.legacy, 'save_data', side_effect=retain):
            p.locator('#saveMeeting').click()
            self.row('#505').locator('.wm-manual').wait_for()
        self.assertTrue(self.row('#505').locator('.wm-select').is_enabled())
        self.assertEqual(p.locator("#meetingList button").count(), 1)
        self.assertEqual(len(self.fixture.app.data['meetings']), 2)
        self.row('#505').locator('.wm-toggle').click()
        self.assertIn('仅保留在评审原话中', self.row('#505').inner_text())
        self.assertEqual(self.fixture.app.ai_calls, [])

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
