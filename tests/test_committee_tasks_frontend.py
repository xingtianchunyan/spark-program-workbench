"""Offline task-to-project and task-to-draft navigation, with deliberately late responses."""
import os
import re
from pathlib import Path
import unittest
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parents[1] / 'spark_web' / 'static'
WEEK = '2026-12-23'


class CommitteeWeb(unittest.TestCase):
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
        self.errors, self.urls = [], []
        self.member = 'xingtianchunyan'
        self.drafts = [dict(id=n, topic_id='118', topic_bucket='pending', title='Same', reply_week=WEEK,
                           viewer_status='pending', reply_number=n, round_number=1, draft_content='Text '+str(n),
                           approvals=[], reviewers=[], comments=[], history=[], other_reviews=[]) for n in (2, 9)]
        ctx = self.browser.new_context(offline=True, service_workers='block')
        self.addCleanup(ctx.close)
        ctx.route('**/*', self.serve)
        p = self.p = ctx.new_page()
        p.on('pageerror', lambda e: self.errors.append(str(e)))
        p.set_default_timeout(12000)
        p.goto('https://workbench.invalid/', timeout=60000)
        for name in ('talk_brief.js','committee_tasks.js','app.js','publication_work.js'):
            js = (ROOT/name).read_text(encoding='utf8')
            p.add_script_tag(content=re.sub(r'(?m)^loadInitialWorkbench\(\).*', '', js))
        p.evaluate("""async () => {
          state={session:{username:'tester',role:'operator',committee_member:true,forum_username:'@Xingtianchunyan'},
            records:[],board:{classified:{}},meetings:[],config:{team_mode:true}};
          await CommitteeTasks.refresh();
        }""")

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.hostname!='workbench.invalid':
            return route.abort()
        if url.path=='/':
            html=(ROOT/'index.html').read_text(encoding='utf8')
            return route.fulfill(body=re.sub(r'<script.*?</script>', '', html), content_type='text/html')
        if url.path.startswith('/static/'):
            return route.fulfill(path=ROOT/Path(url.path).name)
        self.urls.append(url.path)
        if url.path=='/api/committee-tasks':
            review=dict(title='Same', topic_id='118', draft_id=9, kind='review', next='核对原文', week=WEEK,
                        status='待审阅 · 同意措辞', missing=['A'], automatic=['B'])
            vote=dict(kind='vote', week=WEEK, title='<img src=x onerror=alert(1)>', topic_id='118',
                      next='跟进未表决委员', status='仅留言', missing=['A'])
            return route.fulfill(json=dict(tasks=dict(waiting=[vote],review=[review]),member=self.member,week=WEEK))
        if url.path=='/api/committee-tasks/detail':
            topic=parse_qs(url.query)['topic_id'][0]
            focus=dict(scene='验收',items=[dict(label='交付物',value='测试材料',floor=4)],
                       funds=[dict(label='本次申请',value='待核对')])
            return route.fulfill(json=dict(focus=focus,member=self.member,week=WEEK,topic_id=topic))
        if url.path=='/api/drafts/item':
            return route.fulfill(json=next(d for d in self.drafts if d['id']==int(parse_qs(url.query)['id'][0])))
        if url.path=='/api/business-records':
            return route.fulfill(json=dict(records=[],agenda=dict(week=WEEK,items=dict(pending=[dict(post_id='118',title='A')]))))
        return route.fulfill(json=dict(drafts=self.drafts,records=[],items=[],agenda=[]))

    def tearDown(self):
        self.assertFalse(self.errors)

    def test_select_exact_draft_with_duplicate_topic_and_status_breakdown(self):
        p=self.p
        self.assertIn('同意措辞', p.inner_text('.ct-line'))
        self.assertIn('超期自动已阅 B', p.inner_text('.ct-line'))
        p.click('.ct-line')
        p.wait_for_function('reviewDocument?.id===9')
        self.assertEqual(p.evaluate('reviewEditor().value'), 'Text 9')

    def test_disappeared_draft_does_not_open_first(self):
        self.drafts.pop()
        self.p.click('.ct-line')
        self.p.wait_for_function("document.querySelector('#toast').textContent.includes('移出')")
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')

    def test_waiting_link_opens_matching_detail_with_evidence_and_unknown_amount(self):
        p=self.p
        p.get_by_text('等待他人',exact=False).first.click()
        self.assertIn('仅留言',p.inner_text('.ct-line'))
        self.assertEqual(p.locator('.ct-line img').count(),0)
        p.evaluate("""() => {renderMeetingOpinions=()=>{}; loadMeetingItems=()=>{}; loadForumWeekly=()=>{};}""")
        p.click('.ct-line')
        p.locator('.ct-focus dd').first.wait_for()
        self.assertIn('待核对',p.inner_text('.ct-focus'))
        self.assertTrue(p.get_attribute('.ct-focus a','href').endswith('/118/4'))

    def test_no_navigation_after_delayed_queue_and_view_switch(self):
        p=self.p
        p.evaluate("""() => {
            const call=api;
            api=(path,...args)=>path.includes('drafts?work')?
                new Promise(res=>window.resumeQueue=()=>res(call(path,...args))):call(path,...args);
        }""")
        p.evaluate("""async () => {
            const pending=document.querySelector('.ct-line').onclick();
            switchView('board');
            resumeQueue();
            await pending;
        }""")
        self.assertEqual(p.evaluate("reviewQueues.pending.length"),0)
        self.assertIsNone(p.evaluate('reviewDocument'))
        self.assertEqual(p.evaluate("document.querySelector('.view.active').id"),'view-board')

    def test_stale_detail_cannot_replace_new_card(self):
        p=self.p
        p.evaluate("""async () => {
          const original=api;
          let resume;
          api=(path)=>path.endsWith('101')?new Promise(r=>resume=r):original(path);
          const body=miDetailBody;
          body.dataset.topic='101';
          const prev=CommitteeTasks.focus(body,'101','2026-12-23');
          body.replaceChildren();body.dataset.topic='118';
          await CommitteeTasks.focus(body,'118','2026-12-23');
          resume({member:'xingtianchunyan',topic_id:'101',week:'2026-12-23',focus:{scene:'OLD'}});
          await prev;
        }""")
        self.assertNotIn('OLD',p.text_content('#miDetailBody'))
        self.assertIn('测试材料',p.text_content('#miDetailBody'))

    def test_new_account_and_guest_cannot_read_old_tasks(self):
        p=self.p
        self.member='hanssen'
        p.evaluate('CommitteeTasks.refresh()')
        self.assertNotIn('未审',p.text_content('#committeeTasks'))
        self.assertIn('身份已变化',p.text_content('#committeeTasks'))
        count=len(self.urls)
        p.evaluate("()=>{state.session.role='guest';return CommitteeTasks.refresh()}")
        self.assertEqual(len(self.urls),count)
        self.assertTrue(p.is_hidden('#committeeTasks'))
