"""Only test the reconciliation UI here. No real accounts or network requests."""
from pathlib import Path
import os
import unittest
from urllib.parse import parse_qs, urlsplit

STATIC = Path(__file__).resolve().parents[1] / 'spark_web' / 'static'
WEEK, PRIOR, FIRST = '2026-12-23', '2026-12-16', '2026-12-09'


class ReconcilePanel(unittest.TestCase):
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
        self.page = self.browser.new_page(offline=True, timezone_id='America/Los_Angeles')
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(12000)
        self.writes, self.reads, self.errors = [], [], []
        self.member, self.conflict = False, False
        self.mode = ''
        self.page.on('pageerror', lambda err: self.errors.append(str(err)))
        self.page.route('**/*', self.serve)
        self.actions = self.page.get_by_role('dialog', name='跨周评审归并')

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.path == '/':
            return route.fulfill(content_type='text/html', body='''<!doctype html>
              <meta charset="utf-8"><button id="weeklyReconcile" hidden>跨周评审归并</button><section id="cycleBar"></section><section id="cycleSettings"></section>''')
        if url.path == '/api/meeting-calendar':
            period = dict(week=WEEK, end='2026-12-29', planned='2026-12-29T15:00', status='scheduled')
            return route.fulfill(json=dict(week=WEEK, meeting_week=WEEK, can_manage=not self.member,
                                           can_reconcile=not self.member, periods=[period],
                                           rule=dict(weekday=2, clock='15:00', lead=30)))
        if url.path != '/api/review-reconcile':
            return route.abort()
        if route.request.method == 'POST':
            body = route.request.post_data_json
            self.writes.append(body)
            if self.conflict:
                return route.fulfill(status=409, json={'error': '两期记录已变化'})
            week = body['week']
        else:
            week = parse_qs(url.query)['week'][0]
            self.reads.append(week)
        action = self.writes[-1]['action'] if self.writes and not self.conflict else ''
        merged = action in ('merge', 'review')
        check = action == 'merge'
        before = dict(week=PRIOR, phase='in_progress', round='4', request_floor=19, floor=23, scene='final',
                      status='可起草', decision='部分通过并结项', budget='192',
                      opinions=[dict(username='A', updated_at='2026-12-22T02:43:26+00:00',
                                     decision='部分通过并结项', budget='600', budget_basis='',
                                     note='<img src=x> <script>alert(1)</script>')])
        after = dict(week=WEEK, phase='in_progress', round='5', request_floor=19, floor=23, scene='final',
                     status='待定论', decision='', budget='', opinions=[
                      dict(username='B', updated_at='2026-12-23T03:01:57+00:00', decision='部分通过并结项',
                           budget='', note='同意')])
        item = dict(topic_id='11041', title='MeterNet', state='已归并' if merged else '可归并',
                    revision='v'+str(len(self.writes)), reason='请核对两期是否为同一申请', can_merge=not merged,
                    can_undo=merged, can_review=check, review_required=check, affected_drafts=1, periods=[before, after])
        blocked = dict(topic_id='11308', title='CellCat', state='分开保留', reason='有新楼层，请分期核对',
                       periods=[dict(before, opinions=[]), dict(after, request_floor="19 / 20", floor=24, opinions=[])])
        if self.mode:
            late = self.mode == 'late_round'
            blocked.update(mode=self.mode, can_merge=not merged, revision='cell-v1',
                           state='已处理' if merged else '待核对', reason='检查两期材料',
                           material_at='2026-12-22T08:33:12Z' if late else '',
                           periods=[dict(before, status='暂缓', decision='', budget=''),
                                    dict(after, floor=24 if late else 23, opinions=[])])
        single = dict(topic_id='11500', title='Stella', state='仅后期', reason='只有一个评审期',
                      periods=[None, dict(after, week=PRIOR, opinions=[dict(before['opinions'][0],
                                    budget_basis='total',origin_week=FIRST)])])
        return route.fulfill(json=dict(week=week, previous=PRIOR if week == WEEK else FIRST,
                                       weeks=[WEEK, PRIOR], items=[item, blocked] if week == WEEK else [single]))

    def start(self):
        p = self.page
        p.goto('https://workbench.invalid/')
        for name in ('style.css', 'live_meeting.css'):
            p.add_style_tag(path=str(STATIC/name))
        p.evaluate("""() => {
          window.state={session:{}};window.isGuest=()=>false;
          window.updates=[];window.refreshRecords=view=>updates.push(view);window.toast=()=>{};
          window.api=async(url,opts)=>{
            const response=await fetch(url,opts), data=await response.json();
            if(!response.ok)throw new Error(data.error);
            return data;
          };
        }""")
        p.add_script_tag(path=str(STATIC/'review_calendar.js'))
        p.get_by_label('会议所属评审期').wait_for()
        btn = p.locator('#cycleBar').get_by_role('button',name='跨周评审归并',exact=True)
        if self.member:
            self.assertEqual(btn.count(), 0)
            self.assertTrue(p.locator("#weeklyReconcile").is_hidden())
            return
        btn.click()
        self.actions.get_by_role('heading', name='#11041 MeterNet').wait_for()

    def click(self, label):
        self.actions.get_by_role('button',name=label,exact=True).click()

    def test_compare_merge_review_and_undo_with_fresh_revisions(self):
        self.start()
        d = self.actions
        content = d.inner_text()
        for expected in ('第 4 轮', '申请 #19', '第 5 轮', '本次补发 192 USD', '10:43:26 北京时间',
                         '旧建议 · 口径待核 600 USD', '11:01:57 北京时间', '金额未填', '<img src=x>'):
            self.assertIn(expected, content)
        self.assertEqual(d.locator("img,script").count(), 0)
        self.assertEqual(d.get_by_role('link',name='申请 #19').first.get_attribute('href'),
                         'https://talk.nervos.org/t/11041/19')
        self.click('归并至原期')
        self.click('返回核对')
        self.assertEqual(self.writes, [])
        for i,(action,start,label) in enumerate([
                ('merge','归并至原期','确认归并'), ('review','复核新增意见','确认保留原决议'),
                ('undo','撤销归并','确认撤销归并')]):
            self.click(start)
            self.assertEqual(len(self.writes),i)
            self.click(label)
            d.locator('.cr-main[aria-busy=false]').wait_for()
            self.assertEqual(self.writes[-1],dict(topic_id='11041',week=WEEK,revision='v'+str(i),action=action))
            self.assertEqual(d.locator('.cr-confirm').count(),0)
            self.assertEqual('再起草' in d.inner_text(),action=='merge')
        self.assertEqual(self.page.evaluate('updates'), ['meeting-items']*3)
        self.click('关闭')
        d.wait_for(state='detached')

    def check_special_route(self, start, confirm, detail, explanation, result):
        self.start()
        d = self.actions
        d.get_by_role('searchbox').fill('11308')
        self.assertIn(detail, d.inner_text())
        self.assertEqual(d.get_by_role('button', name='归并至原期').count(), 0)
        self.click(start)
        pane = d.locator('.cr-confirm').inner_text()
        self.assertIn(explanation, pane)
        self.assertIn(PRIOR, pane)
        self.assertNotIn('每位委员只计', pane)
        self.assertEqual(self.writes, [])
        self.click(confirm)
        d.locator('.cr-main[aria-busy=false]').wait_for()
        self.assertEqual(self.writes, [dict(topic_id='11308', week=WEEK, revision='cell-v1', action='merge')])
        self.assertIn(result, d.locator('.cr-notice').inner_text())

    def test_tuesday_material_gets_separate_round_in_original_period(self):
        self.mode = 'late_round'
        self.check_special_route('归回原期另开一轮', '确认归回并另开一轮',
                                 '16:33:12 北京时间', '原轮的表决和决议不会带入新轮', '已归回原期并另开一轮')

    def test_continue_without_new_votes(self):
        self.mode = 'continue'
        self.check_special_route('继续原期评审', '确认继续原期评审',
                                 '后期没有新增表决', '原轮次继续评审', '已回到原期继续评审')

    def test_minutes_opens_selected_pair_and_refreshes_minutes(self):
        self.start()
        self.click('关闭')
        self.page.evaluate("""() => {
          state.weeks=[{week:"2026-12-09"},{week:"2026-12-16"},{week:"2026-12-23"}];
          window.SparkMinutes={currentWeek:()=>state.weeks[0]};
        }""")
        self.page.locator('#weeklyReconcile').click()
        self.actions.get_by_role('heading', name='#11500 Stella').wait_for()
        self.assertEqual(self.reads[-1], PRIOR)
        self.click('关闭')
        self.page.evaluate("() => SparkMinutes.currentWeek=()=>state.weeks[1]")
        self.page.locator('#weeklyReconcile').click()
        self.click('归并至原期')
        self.click('确认归并')
        self.actions.get_by_role('button',name='复核新增意见').wait_for()
        self.assertEqual(self.page.evaluate('updates'), ['meetings'])

    def test_no_management_for_voter(self):
        self.member = True
        self.start()
        self.assertEqual(self.reads+self.writes,[])

    def test_filter_blocked_project_narrow_viewport_and_previous_pair(self):
        self.start()
        d = self.actions
        for width in (320, 565, 880, 1280):
            self.page.set_viewport_size(dict(width=width,height=675))
            self.assertTrue(d.evaluate("""el=>[el,...el.querySelectorAll('.cr-main,.cr-details,.cr-period,.cr-tools')]
                                               .every(e=>e.scrollWidth<=e.clientWidth+1)"""),width)
        query = d.get_by_role('searchbox')
        query.fill('11308')
        self.assertIn('有新楼层，请分期核对',d.inner_text())
        self.assertIn('申请 #20',d.inner_text())
        self.assertFalse(d.locator('.cr-details button').count())
        query.fill('ABC')
        self.assertIn('没有符合条件的项目', d.inner_text())
        d.get_by_label('相邻评审期').select_option(PRIOR)
        d.get_by_role('heading', name='#11500 Stella').wait_for()
        self.assertIn('本期没有该项目记录',d.inner_text())
        self.assertIn('沿用 2026-12-09 期意见',d.inner_text())
        self.assertIn('累计核定 600 USD',d.inner_text())
        self.assertEqual(self.reads,[WEEK,PRIOR])
        self.assertEqual(self.writes,[])

    def test_conflict_preserves_preview_and_requires_explicit_retry(self):
        self.start()
        self.conflict = True
        self.click('归并至原期')
        self.click('确认归并')
        d = self.actions
        d.get_by_role('alert').wait_for()
        self.assertIn('两期记录已变化',d.inner_text())
        self.assertTrue(d.get_by_role('button',name='确认归并').is_disabled())
        self.assertEqual(self.page.evaluate('updates'),[])
        self.assertIn('本次补发 192 USD',d.inner_text())
        self.click('返回核对')
        self.assertEqual(d.get_by_role('button',name='归并至原期').count(),0)
        self.click('刷新核对')
        d.get_by_role('button',name='归并至原期').wait_for()
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.reads,[WEEK,WEEK])
