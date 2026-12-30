"""Exercise the shared edit guard with real DOM events and synthetic workbench data."""
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import unittest

from spark_web.meeting_agenda import ballot_rules

STATIC = Path(__file__).resolve().parents[1] / 'spark_web' / 'static'
WEEK = '2026-12-16'
ORIGIN = 'https://offline.example.test'
TOPICS = ['https://talk.nervos.org/t/101', 'https://talk.nervos.org/t/202']


class EditGuardUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Playwright required')
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        chromium = os.environ.get('SPARK_TEST_CHROMIUM', pw.chromium.executable_path)
        if not Path(chromium).is_file():
            raise unittest.SkipTest('Chromium required')
        cls.browser = pw.chromium.launch(executable_path=chromium, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.errors, self.writes = [], []
        self.data = dict(config=dict(team_mode=True), session=dict(username='member', role='operator',
                         forum_username='hanssen', csrf_token='sample'), can_confirm_week=True,
                         meetings=[dict(title='Fixture', id='12', date=WEEK, resolutions=[
                             dict(project='Alpha', note='old', decision='待定')])],
                         meeting_revisions={'12':'initial'}, weeks=[dict(week=WEEK, meeting_ids=['12'], rows=[])],
                         board=dict(classified=dict(pending=[dict(id=k, title=str(k), url=url)
                                                             for k, url in zip((101, 202), TOPICS)])),
                         ai={}, templates={}, tasks=[], jobs=[], records=[], characters=[])
        context = self.browser.new_context(offline=True, service_workers='block', viewport={'width':1550,'height':940})
        self.addCleanup(context.close)
        context.route('**/*', self.serve)
        p = self.page = context.new_page()
        p.set_default_timeout(15000)
        p.on('pageerror', lambda error:self.errors.append(str(error)))
        p.goto(ORIGIN + '/')
        p.wait_for_function("document.querySelector('#meetingTitle').value==='Fixture'")
        self.protected(False)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        parsed = urlsplit(route.request.url)
        if parsed.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        path = parsed.path
        if path == '/':
            return route.fulfill(path=STATIC/'index.html')
        if path.startswith('/static/'):
            return route.fulfill(path=STATIC/Path(path).name)
        if path in ('/api/workbench', '/api/business-records'):
            return route.fulfill(json=self.data)
        if path == '/api/meeting-items/opinions':
            if route.request.method == 'POST':
                self.writes.append(route.request.post_data_json)
                return route.fulfill(status=409, json=dict(error='本人意见已更新'))
            topic = parse_qs(parsed.query)['topic_id'][0]
            return route.fulfill(json=dict(username='hanssen', can_vote=True, number=1, material=topic,
                                           ballot_rules=ballot_rules(), bucket='pending', items=[], votes={}))
        if path == '/api/ai/drafts/choices':
            return route.fulfill(json={'drafts':[]})
        if path == '/api/ai/draft':
            self.writes.append(route.request.post_data_json)
            return route.fulfill(json=dict(content='自动生成的预览', prompt='prompt', topic_id='101', draft_id=1))
        if path.startswith('/api/'):
            return route.fulfill(json={})
        route.abort()

    def protected(self, expected=True):
        actual = self.page.evaluate("""()=>{
          const unload=new Event('beforeunload',{cancelable:true});
          window.dispatchEvent(unload);
          return [SparkEdits.hasUnsaved(),document.documentElement.dataset.sparkUnsaved==='1',unload.defaultPrevented];
        }""")
        self.assertEqual(actual, [expected]*3)

    def test_meeting_and_draft_are_independent_across_full_refresh(self):
        p = self.page
        p.click('#nav [data-section=meeting]')
        p.click('[data-view=meetings]')
        p.click('#meetingEditor>summary')
        p.fill('.res-note', '正在编辑')
        self.protected()
        self.data['meeting_revisions']['12'] = 'new'
        self.data['meetings'][0]['resolutions'][0]['note'] = '远端修改'
        p.evaluate("load()")
        self.assertEqual(p.input_value('.res-note'), '正在编辑')
        self.assertEqual(p.evaluate('originalMeetingRevision()'), 'initial')
        p.click('#nav [data-section=reply]')
        p.fill('#draftSupplement','我的补充')
        p.fill('#draftOutput','手工改稿')
        p.evaluate("load()")
        self.assertEqual(p.input_value('#draftOutput'), '手工改稿')
        p.click('#nav [data-section=meeting]')
        p.click('[data-view=meetings]')
        p.once('dialog', lambda dialog:dialog.accept())
        p.click('#discardMeeting')
        self.assertEqual(p.input_value('.res-note'), '远端修改')
        self.protected()
        p.click('#nav [data-section=reply]')
        p.once('dialog', lambda dialog:dialog.dismiss())
        p.click('#discardDraftInput')
        self.assertEqual(p.input_value('#draftSupplement'), '我的补充')
        p.once('dialog', lambda dialog:dialog.accept())
        p.click('#discardDraftInput')
        self.protected(False)

    def test_generated_preview_switch_requires_consent_and_a_late_result_cannot_replace_typing(self):
        p = self.page
        p.click('#nav [data-section=reply]')
        p.select_option('#draftProject', TOPICS[0])
        p.evaluate('generateDraft()')
        self.assertEqual(p.input_value('#draftOutput'), '自动生成的预览')
        self.protected()
        p.once('dialog', lambda dialog:dialog.dismiss())
        p.select_option('#draftProject', TOPICS[1])
        self.assertEqual(p.input_value('#draftUrl'), TOPICS[0])
        self.assertEqual(p.input_value('#draftProject'), TOPICS[0])
        p.once('dialog', lambda dialog:dialog.accept())
        p.evaluate("""()=>{
          const call=api;
          api=(path,...args)=>path==='/api/ai/draft'?new Promise(done=>window.finish=done):call(path,...args);
          window.generation=generateDraft();
        }""")
        p.wait_for_function('typeof window.finish==="function"')
        p.fill('#draftOutput', '我在等待时刚改的正文')
        p.evaluate("finish({content:'迟到的回复',prompt:'提示'});generation")
        self.assertEqual(p.input_value('#draftOutput'), '我在等待时刚改的正文')
        p.once('dialog', lambda dialog:dialog.accept())
        p.select_option('#draftProject', TOPICS[1])
        self.assertEqual(p.input_value('#draftOutput'), '')
        self.protected(False)

    def test_pending_opinion_follows_its_owner_and_topic_even_after_failed_submit(self):
        p = self.page
        def open_topic(topic):
            p.evaluate("""topic=>showMiDetail({post_id:topic,title:topic,detailWeek:'2026-12-16'},'Pending')""",topic)
            p.wait_for_function("!document.querySelector('.mi-own-opinion').disabled")
        p.evaluate("switchView('meeting-items')")
        open_topic('101')
        p.fill('.mi-own-opinion', '仅供第一个项目')
        self.protected()
        p.click('.mi-save-opinion')
        p.locator('.mi-opinion-notice',has_text='本人意见已更新').wait_for()
        self.assertEqual(p.locator('.mi-opinion-status').text_content(), '尚未提交')
        self.assertTrue(p.locator('.mi-save-opinion').is_disabled())
        self.protected()
        open_topic('202')
        self.assertEqual(p.input_value('.mi-own-opinion'), '')
        self.protected()
        open_topic('101')
        self.assertEqual(p.input_value('.mi-own-opinion'), '仅供第一个项目')
        p.fill('.mi-own-opinion', '')
        self.protected(False)
        self.assertEqual([body['topic_id'] for body in self.writes], ['101'])

    def test_manual_draft_and_comment_cancellation_can_be_reversed(self):
        p = self.page
        p.evaluate("switchView('review')")
        p.click('#reviewAddManual')
        p.select_option('#manualDraftProject', TOPICS[0])
        p.fill('#manualDraftContent','手工内容')
        self.protected()
        p.once('dialog',lambda d:d.dismiss())
        p.select_option('#manualDraftProject', TOPICS[1])
        self.assertEqual(p.input_value('#manualDraftUrl'), TOPICS[0])
        p.once('dialog',lambda d:d.dismiss())
        p.keyboard.press('Escape')
        self.assertEqual(p.input_value('#manualDraftContent'), '手工内容')
        p.once('dialog',lambda d:d.accept())
        p.click('#manualDraftCancel')
        self.protected(False)
        p.evaluate("showReviewCommentDialog('rewrite')")
        p.fill('#reviewCommentText','新批注')
        self.protected()
        p.once('dialog',lambda d:d.dismiss())
        p.click('#reviewCommentCancel')
        self.assertTrue(p.is_visible('#reviewCommentDialog'))
        p.once('dialog',lambda d:d.accept())
        p.click('#reviewCommentCancel')
        self.protected(False)
        self.assertEqual(self.writes, [])

    def test_review_and_public_floor_gaps_remain_visible_separately_from_real_errors(self):
        from spark_web import forum_refresh
        p = self.page
        scan = dict(status='ok', snapshot_updated=True, errors=[],
                    intake=[dict(topic_id='11421', gaps=[[2, 2]]), dict(topic_id='11308')],
                    agenda_review=[dict(topic_id='11308', before=20, after=23, reason='PRIVATE')])
        status = dict(last_success_at='2026-12-29T14:46:31Z', has_snapshot=True, last_status='ok',
                      running=False, last_intake=forum_refresh._intake_summary(scan))
        scan['refresh_status'] = self.data['refresh_status'] = status
        p.route('**/api/refresh', lambda route: route.fulfill(json=scan))
        p.evaluate('ForumScan.run(false)')
        self.assertIn('待复核 1', p.inner_text('#scanSummary'))
        self.assertNotIn('失败', p.inner_text('#scanSummary'))
        self.assertEqual(p.get_attribute('#scanState', 'data-warning'), 'false')
        for selector in ('#toast', '#scanInfo'):
            text = p.text_content(selector)
            self.assertIn('#11308（原依据第 20 楼，新材料第 23 楼）', text)
            self.assertIn('#11421 第 2 楼', text)
            self.assertNotIn('删除', text)
            self.assertNotIn('PRIVATE', text)
        scan.update(status='partial', errors=['论坛 10644: 楼层尾部不完整'])
        status.update(last_status='partial', last_intake=forum_refresh._intake_summary(scan))
        p.evaluate('ForumScan.run(false)')
        self.assertIn('部分失败', p.inner_text('#scanSummary'))
        self.assertIn('待复核 1', p.inner_text('#scanSummary'))
        self.assertIn('楼层尾部不完整', p.text_content('#toast'))
        self.assertIn('未完成 1 项 · #10644', p.text_content('#scanInfo'))

    def test_repeated_click_failure_and_recovery_show_correct_snapshot_and_preserve_inputs(self):
        p=self.page
        p.click('#nav [data-section=reply]')
        p.fill('#draftSupplement','本地输入')
        status=dict(last_success_at='2026-12-24T02:15:00+00:00',has_snapshot=True,last_status='partial',
                    running=False,last_error='标签读取超时',schedule=dict(reason='cooldown'))
        calls=[]
        def scan(route):
            calls.append(route.request.url)
            response=dict(status=status['last_status'],refresh_status=status,snapshot_updated=status['last_status']=='ok')
            route.fulfill(json=response)
        p.route('**/api/refresh',scan)
        p.evaluate('Promise.all([ForumScan.run(false), ForumScan.run(true)])')
        self.assertEqual(len(calls),1)
        self.assertIn('10:15',p.inner_text('#scanSummary'))
        self.assertIn('部分失败',p.inner_text('#scanSummary'))
        self.assertIn('标签读取超时',p.text_content('#scanInfo'))
        self.assertIn('保留上次完整快照',p.inner_text('#toast'))
        self.assertEqual(p.input_value('#draftSupplement'),'本地输入')
        status.update(last_success_at='2026-12-24T05:20:00Z',last_status='ok')
        self.data['refresh_status']=status
        p.evaluate('ForumScan.run(false)')
        self.assertEqual(len(calls),2)
        self.assertIn('13:20',p.inner_text('#scanSummary'))
        self.assertNotIn('部分失败',p.inner_text('#scanSummary'))
        self.assertEqual(p.input_value('#draftSupplement'),'本地输入')
        self.protected()

    def test_handoff_checks_before_and_after_queue_read_without_reloading(self):
        p=self.page
        draft=dict(id=17, topic_id='101',title='Fixture',revision='r1',round_token='t1',
                   decision_stamp='d1',reply_week=WEEK,viewer_status='pending',draft_content='New draft',
                   round_number=1,history=[],reviewers=[],other_reviews=[],approvals=[],comments=[])
        p.route('**/api/drafts?work=1',lambda route:route.fulfill(json={'drafts':[draft]}))
        p.route('**/api/drafts/item?*',lambda route:route.fulfill(json={'draft':draft,**draft}))
        p.click('#nav [data-section=reply]')
        p.fill('#draftSupplement','保留')
        p.evaluate("""() => {
          window.receive=[];
          window.addEventListener('message',e=>{if(e.data?.type==='draft-handoff')receive.push(e.data.accepted)});
          window.askDraft=()=>window.postMessage({source:'spark-talk-extension',type:'open-pending-draft',
            requestId:'test',draftId:17},location.origin);
          askDraft();
        }""")
        p.wait_for_function('receive.length===1')
        self.assertEqual(p.evaluate('receive'),[False])
        self.assertEqual(p.input_value('#draftSupplement'),'保留')
        p.once('dialog',lambda d:d.accept())
        p.click('#discardDraftInput')
        self.protected(False)
        p.evaluate("""() => {
          const real=api;
          api=async(path,...args)=>{
            if (path==='/api/drafts?work=1')await new Promise(resolve=>window.release=resolve);
            return real(path,...args);
          };
          askDraft();
        }""")
        p.wait_for_function('!!window.release')
        p.fill('#draftSupplement','刚开始编辑')
        with p.expect_response('**/api/drafts?work=1'):
            p.evaluate("release()")
        p.wait_for_function("receive.length===2")
        self.assertEqual(p.input_value('#draftSupplement'),'刚开始编辑')
        self.assertTrue(p.is_visible('#view-draft'))
        p.once('dialog',lambda d:d.accept())
        p.click('#discardDraftInput')
        p.evaluate('window.release=null;askDraft()')
        p.wait_for_function('!!window.release')
        p.evaluate('release()')
        p.wait_for_function('reviewDocument?.id===17')
        self.assertEqual(p.url,ORIGIN+'/')
        self.assertTrue(p.is_visible('#view-review'))
        self.assertEqual(p.evaluate('receive'),[False,True,True])
        self.assertEqual(self.writes,[])

    def test_notion_floor_is_visible_and_manual_correction_can_be_kept(self):
        p=self.page
        self.data['jobs']=[dict(workflow='weekly',topic_id='345',status='needs_input',idempotency_key='demo',
                                payload=dict(topic_id='345',progress='',post_number=9))]
        p.evaluate("load()")
        p.click('#nav [data-section=more]')
        p.click('[data-view=notion]')
        row=p.locator('#projectJobs')
        self.assertEqual(row.locator('a').get_attribute('href'),'https://talk.nervos.org/t/345/9')
        row.locator('.load-job').click()
        self.assertEqual(p.input_value('#workflow'),'weekly')
        self.protected(False)
        p.fill('#payload','{"progress":"需要核对"}')
        self.protected()
        p.once('dialog',lambda d:d.dismiss())
        row.locator('.load-job').click()
        self.assertEqual(p.input_value('#payload'),'{"progress":"需要核对"}')
        messages=[]
        def dismiss(d):
            messages.append(d.message)
            d.dismiss()
        p.once('dialog',dismiss)
        row.locator('.dismiss-job').click()
        self.assertIn('第 9 楼',messages[0])
        self.assertEqual(self.writes,[])

    def test_daily_backup_toggle_and_read_only_inspection_are_separate_from_repair(self):
        p=self.page
        self.data['business_backup']=dict(enabled=False)
        p.evaluate("load()")
        requests=[]
        def backup(route):
            requests.append(route.request.post_data_json)
            route.fulfill(json=dict(enabled=True,last_day='2026-12-24',last_file='daily-2026-12-24.zip'))
        p.route('**/api/data/daily-backup',backup)
        p.click('#nav [data-section=more]')
        p.click('[data-view=settings]')
        p.check('#dailyBackup')
        p.wait_for_function("document.querySelector('#dailyBackupStatus').textContent.includes('daily-2026-12-24.zip')")
        self.assertEqual(requests,[{'enabled':True}])
        def inspect(route):
            requests.append('inspect')
            route.fulfill(json=dict(inspect_only=True,ticket='inspect-ticket',sources={},conflicts=[],missing_values=[],
                missing_columns={'ongoing_projects':['Topic ID']}))
        p.route('**/api/notion/inspect',inspect)
        p.route('**/api/notion/reconcile',lambda r:(requests.append('repair'),r.fulfill(json={})))
        p.click('#nav [data-section=more]')
        p.click('[data-view=notion]')
        p.click('#inspectNotion')
        p.locator('#notionDifferences').wait_for()
        self.assertIn('Topic ID',p.inner_text('#notionDifferences'))
        p.once('dialog',lambda d:d.dismiss())
        p.click('#reconcileNotion')
        self.assertEqual(requests,[{'enabled':True},'inspect'])

    def test_notion_preview_is_read_only_until_specific_confirmation(self):
        p=self.page
        self.data['jobs']=[dict(workflow='weekly',topic_id='345',status='ready',idempotency_key='one',
                                payload=dict(topic_id='345',progress='before',post_number=9))]
        p.evaluate("load()")
        plans, writes=[], []
        def preview(route):
            req=route.request.post_data_json
            plans.append(req)
            route.fulfill(json=dict(req,key=req['selected'],ticket='preview-'+str(len(plans)),
                                    original=dict(progress='before'),effective=req['payload'],
                                    targets=dict(action='<b>新建周报</b>')))
        p.route('**/api/notion/plan',preview)
        p.route('**/api/notion/weekly',lambda r:(writes.append(r.request.post_data_json),r.fulfill(json={})))
        p.click('#nav [data-section=more]')
        p.click('[data-view=notion]')
        p.click('#projectJobs .load-job')
        p.click('#execute')
        p.locator('#notionJobPreview').wait_for()
        self.assertIn('<b>新建周报</b>',p.inner_text('#notionJobDiff'))
        self.assertEqual(p.locator('#notionJobDiff b').count(),0)
        p.click('#cancelNotionJob')
        self.assertTrue(p.is_hidden('#notionJobPreview'))
        p.click('#execute')
        p.locator('#notionJobPreview').wait_for()
        p.fill('#payload','{"topic_id":"345","progress":"after","post_number":9}')
        self.assertTrue(p.is_hidden('#notionJobPreview'))
        self.assertEqual(writes,[])
        p.click('#execute')
        p.locator('#notionJobPreview').wait_for()
        self.assertIn('"before" → "after"',p.inner_text('#notionJobDiff'))
        self.assertEqual(writes,[])
        p.click('#confirmNotionJob')
        self.assertTrue(p.is_hidden('#notionJobPreview'))
        self.assertEqual(writes,[dict(ticket='preview-3',confirm=True,selected='one',
                                      payload=dict(topic_id='345',progress='after',post_number=9))])
