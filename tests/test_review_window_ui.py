"""The minutes entry point and its shared agenda use the same isolated HTTP calendar."""
from pathlib import Path
import os
import re
import unittest
from urllib.parse import urlsplit

import test_review_reconcile_api as fixtures

STATIC = Path(__file__).resolve().parents[1] / 'spark_web' / 'static'


class WindowPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Playwright required')
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get('SPARK_TEST_CHROMIUM', pw.chromium.executable_path)
        if not Path(exe).is_file():
            raise unittest.SkipTest('Chromium required')
        cls.browser = pw.chromium.launch(executable_path=exe, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.r = fixtures.Reconciliation()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()
        self.r._seed(manual=True)
        self.calls, self.errors = [], []
        page = self.page = self.browser.new_page(offline=True, timezone_id='America/Los_Angeles',
                                                viewport=dict(width=390, height=810))
        self.addCleanup(page.close)
        page.set_default_timeout(15000)
        page.on('pageerror', lambda err: self.errors.append(str(err)))
        page.route('**/*', self.serve)
        page.goto('https://workbench.invalid/')
        for name in ('style.css','live_meeting.css'):
            page.add_style_tag(path=str(STATIC/name))
        page.evaluate("""() => {
            window.state = {session:{}}; window.isGuest=()=>false;
            window.SparkMinutes={currentWeek:()=>({week:'2026-12-16'}),editing:()=>false};
            window.views=[];window.refreshRecords=view=>views.push(view);
            window.toast=()=>{};
            window.api=async(url, options)=>{
                const response=await fetch(url,options),data=await response.json();
                if(!response.ok)throw new Error(data.error);
                return data;
            };
        }""")
        page.add_script_tag(path=str(STATIC/'review_calendar.js'))
        self.panel=page.locator('#weeklyCycle')
        self.panel.wait_for()

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == '/':
            html = (STATIC/'index.html').read_text('utf-8')
            groups = re.findall(r'<section [^>]*id="(?:cycleBar|cycleSettings|weeklyCycle)"[^>]*></section>',html)
            return route.fulfill(body='<!doctype html><meta charset=utf-8>'+''.join(groups),content_type='text/html')
        if path != fixtures.calendar.URL:
            return route.abort()
        params = route.request.post_data_json if route.request.method=='POST' else None
        if params:
            self.calls.append(params['action'])
        status, data = self.r.fixture.app.call(path, params)
        route.fulfill(status=status,json=data)

    def test_cancel_choose_range_confirm_review_and_resist_stale_preview(self):
        page, panel = self.page,self.panel
        click = lambda text: panel.get_by_role('button', name=text, exact=True).click()
        click('临时取消会议')
        page.get_by_role('dialog').get_by_role('button',name='确认取消会议').click()
        start = panel.get_by_label('补评开始')
        start.wait_for()
        self.assertEqual(start.input_value(), '2026-12-23T00:00')
        end=panel.get_by_label('补评截止')
        end.fill('2026-12-23T11:00')
        click('预览归并')
        panel.get_by_text('将归并 0 项',exact=False).wait_for()
        self.assertIn('时段之外',panel.inner_text())
        end.fill('2026-12-23T11:01')
        self.assertEqual(panel.get_by_text('确认时段并归并').count(),0)
        click('预览归并')
        panel.get_by_text('将归并 1 项',exact=False).wait_for()
        self.assertIn('需复核',panel.inner_text())
        self.assertIn('MeterNet',panel.inner_text())
        self.assertTrue(self.r.item()['can_merge'])
        self.r._vote(fixtures.B,'hanssen','已改动')
        click('确认时段并归并')
        panel.get_by_text('请重新预览',exact=False).wait_for()
        self.assertTrue(self.r.item()['can_merge'])
        click('预览归并')
        click('确认时段并归并')
        panel.get_by_text('补评时段已保存',exact=False).wait_for()
        self.assertIn('11:01 北京时间',panel.inner_text())
        self.assertIn('归并待复核',panel.inner_text())
        self.assertTrue(self.r.item()['can_review'])
        self.assertEqual(self.r.row(fixtures.A)['budget'],'192')
        self.assertEqual(self.calls,['cancel','preview_window','preview_window','window','preview_window','window'])
        self.assertEqual(page.evaluate('views'),['meetings','meetings'])
        page.get_by_label('会议所属评审期').select_option(fixtures.A)
        self.assertIn('11:01 北京时间',page.locator('#cycleBar').inner_text())
        self.assertFalse(panel.evaluate('(e)=>e.scrollWidth>e.clientWidth+2'))
        self.assertFalse(self.errors,self.errors)
