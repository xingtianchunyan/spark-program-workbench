"""Offline task-to-project and task-to-draft navigation, with deliberately late responses."""
import json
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
        self.errors, self.urls, self.responses = [], [], {}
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
        if url.path in self.responses:
            return route.fulfill(json=self.responses[url.path])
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

    def test_account_badge_distinguishes_committee_duties_from_local_permissions(self):
        labels = self.p.evaluate("""() => {
          const badge=(member,vote,confirm,role='administrator')=>{
            Object.assign(state.session,{committee_member:member, role});
            Object.assign(state,{can_vote:vote, can_confirm_week:confirm});
            renderAccountBadge();
            return document.querySelector('#userBadge').textContent;
          };
          return [badge(true,true,false), badge(true,false,true), badge(false,false,true),
                  badge(true,true,true), badge(false,false,false,'guest')];
        }""")
        self.assertEqual(labels, ['tester · 表决委员', 'tester · 联络员', 'tester · administrator',
                                  'tester · 表决委员', '访客'])

    def test_shared_reminder_cancellation_and_refresh_failure_after_success(self):
        p, prompts = self.p, []
        task = '跟进付款并核对交易'
        row = dict(topic_id='118', title='Map', week=WEEK, tasks=[task], task_keys={task:'record_done:1'},
                   votes={}, alerts=[], formal=[], history=[], drafts=[], publications=[], opinions=[])
        self.responses['/api/business-records'] = dict(records=[row])
        self.responses['/api/business-records/complete'] = dict(ok=True)
        p.evaluate("switchView('tasks')")
        p.locator('#recordTasks > summary').click()
        button = p.locator('[data-finish-record]')
        p.once('dialog', lambda d: (prompts.append(d.message), d.dismiss()))
        button.click()
        for term in (task, 'Map', '#118', WEEK, '共用', '其他人', '不能撤回', '不更改决议、付款'):
            self.assertIn(term, prompts[0])
        self.assertNotIn('/api/business-records/complete', self.urls)
        p.route('**/api/business-records', lambda route: route.fulfill(status=503, json={'error':'offline'}), times=1)
        p.once('dialog', lambda d: d.accept())
        button.click()
        p.get_by_text('业务记录读取失败', exact=False).wait_for()
        self.assertIn('已关闭', button.inner_text())
        self.assertTrue(button.is_disabled())
        self.assertEqual(self.urls.count('/api/business-records/complete'), 1)

    def test_select_exact_draft_with_duplicate_topic_and_status_breakdown(self):
        p=self.p
        self.assertIn('同意措辞', p.inner_text('.ct-line'))
        self.assertIn('超期自动已阅 B', p.inner_text('.ct-line'))
        p.click('.ct-line')
        p.wait_for_function('reviewDocument?.id===9')
        self.assertEqual(p.evaluate('reviewEditor().value'), 'Text 9')

    def test_direct_review_and_cancelled_exit_keep_navigation_in_sync(self):
        p = self.p
        p.click('.ct-action')
        p.wait_for_function('reviewDocument?.id===9')
        p.click('#reviewEditMode')
        p.fill('#reviewDraft', 'Still editing')
        p.once('dialog', lambda dialog: dialog.dismiss())
        p.click('#nav [data-section=projects]')
        self.assertEqual(p.locator('#nav [aria-current]').get_attribute('data-section'), 'reply')
        self.assertEqual(p.locator('#sectionNav [aria-current]').get_attribute('data-view'), 'review')
        self.assertEqual(p.input_value('#view-review.active #reviewDraft'), 'Still editing')
        p.once('dialog', lambda dialog: dialog.accept())
        p.click('#nav [data-section=projects]')
        self.assertTrue(p.locator('#view-board.active').is_visible())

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

    def test_opt_in_uses_machine_fields_and_reply_number(self):
        p = self.p
        p.evaluate("""async () => {
          const call=api;
          window.paths=[];
          api=async (path,...args)=>{
            paths.push(path);
            const data=await call(path,...args);
            if (data.tasks) {
              data.contract='v1'; data.is_liaison=true;
              Object.assign(data.tasks, {vote:[],followup:[],reviewed:[]});
              Object.assign(data.tasks.review[0], {number:81,reply_number:4});
            }
            if (data.focus) {
              data.contract='v1'; data.focus.code='acceptance';
              data.focus.scene='阶段性交付';
            }
            return data;
          };
          await CommitteeTasks.refresh();
          miDetailBody.dataset.topic='118';
          await CommitteeTasks.focus(miDetailBody,'118','2026-12-23');
        }""")
        self.assertEqual(p.evaluate("paths"), ["/api/committee-tasks?contract=v1",
                                             "/api/drafts?work=1", "/api/business-records",
                                             "/api/committee-tasks/detail?contract=v1&topic_id=118"])
        self.assertIn("回复 4", p.inner_text(".ct-line"))
        self.assertNotIn("回复 81", p.inner_text(".ct-line"))
        self.assertTrue(p.locator(".ct-focus details").evaluate("el=>el.open"))
        self.assertIn("联络员总览", p.inner_text("#committeeTasks"))

    def test_unknown_wire_version_is_not_legacy(self):
        self.p.evaluate("""async () => {
          const call=api;
          api=async (path,...args)=>({...await call(path,...args),contract:'v9'});
          await CommitteeTasks.refresh();
        }""")
        self.assertEqual(self.p.locator(".ct-line").count(), 0)
        self.assertIn("版本不兼容", self.p.inner_text("#committeeTasks"))

    def show_task(self, row, group='followup'):
        tasks = {g: [] for g in ('vote', 'review', 'waiting', 'followup', 'reviewed')}
        tasks[group] = [row]
        self.responses['/api/committee-tasks'] = dict(contract='v1', tasks=tasks, member=self.member,
                                                      can_vote=False, is_liaison=True, week=WEEK)
        self.p.evaluate('CommitteeTasks.refresh()')
        self.p.get_by_text({'review':'待我核稿', 'followup':'待我跟进'}[group], exact=False).first.click()
        self.urls.clear()

    def minutes_fixture(self):
        for name in ('minutes_table.js', 'weekly_minutes.js'):
            self.p.add_script_tag(content=(ROOT / name).read_text(encoding='utf8'))
        owner = '2026-12-16'
        def entry(week, number):
            return dict(project='Same title', topic_id='118', round=str(number),
                        key=json.dumps([week, 'topic', '118', str(number)], separators=(',', ':')),
                        status='暂缓', phase='pre_review', source='pending', selectable=False)
        row = entry(owner, 2)
        target = dict(type='minutes', topic_id='118', week=owner, round_number=2, key=row['key'])
        self.responses['/api/business-records'] = dict(
            meetings=[], records=[], weeks=[
                dict(week=WEEK, meeting_ids=[], rows=[entry(WEEK, 2)]),
                dict(week=owner, meeting_ids=[], rows=[entry(owner, 1), row])])
        self.show_task(dict(topic_id='118', kind='vote', week=owner, title='Same title',
                            round_number=2, target=target, followup_kind='minutes'))
        return row

    def test_exact_minutes_week_and_row_under_duplicate_titles(self):
        row = self.minutes_fixture()
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-meetings')
        self.assertEqual(self.p.evaluate('SparkMinutes.currentWeek().week'), '2026-12-16')
        self.assertEqual(self.p.locator('#weeklyTable .wm-row.is-open').get_attribute('data-key'), row['key'])
        self.assertEqual(self.p.locator('#weeklyTable input:checked').count(), 0)
        self.assertEqual(self.urls, ['/api/business-records'])

    def test_changed_minutes_do_not_fall_back_to_first_row(self):
        row = self.minutes_fixture()
        for field, changed in [('round', '3'), ('topic_id', '119'), ('past_round', True), ('key', 'other')]:
            original = row.get(field)
            row[field] = changed
            self.p.evaluate("document.querySelector('.ct-line').onclick()")
            self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
            self.assertIn('更新待办', self.p.inner_text('#toast'))
            row[field] = original

    def test_only_explicit_review_opens_the_reader_after_home_task_validation(self):
        target = dict(topic_id='118', week=WEEK, round_number=2)
        row = dict(**target, kind='vote', title='A', target=dict(type='project', **target))
        tasks = dict(vote=[row], review=[], waiting=[], followup=[], reviewed=[])
        self.responses['/api/committee-tasks'] = dict(contract='v1', tasks=tasks, member=self.member,
                                                      can_vote=True, is_liaison=False, week=WEEK)
        detail = dict(**target, contract='v1', member=self.member, focus=dict(code='proposal', scene='新案', items=[]))
        self.responses['/api/committee-tasks/detail'] = detail
        self.p.evaluate('''()=>{
          renderMeetingOpinions=()=>{};
          window.expanded=[];
          window.SparkReader={close(){},detach(){},openNext:(...args)=>expanded.push(args)};
          return CommitteeTasks.refresh();
        }''')
        self.p.locator('.ct-line').first.wait_for()
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-meeting-items')
        self.assertEqual(self.p.evaluate('expanded'), [])
        self.p.evaluate("()=>{switchView('overview');return CommitteeTasks.refresh()}")
        self.p.locator('.ct-action').first.wait_for()
        click = "document.querySelector('.ct-line').onclick({target:document.querySelector('.ct-action')})"
        detail['round_number'] = 3
        self.p.evaluate(click)
        self.assertEqual(self.p.evaluate('expanded'), [])
        detail['round_number'] = 2
        self.p.evaluate(click)
        self.assertEqual(self.p.evaluate('expanded'), [['118', WEEK]])

    def test_project_revalidates_round_and_uses_one_detail_without_sync(self):
        self.p.evaluate("() => {renderMeetingOpinions=()=>{};}")
        self.show_task(dict(kind='vote', topic_id='118', week=WEEK, round_number=2, title='A',
                            target=dict(type='project', topic_id='118', week=WEEK, round_number=2)))
        path = '/api/committee-tasks/detail'
        self.responses[path] = dict(contract='v1', member=self.member, week=WEEK, topic_id='118',
                                    round_number=3, focus=dict(code='proposal', scene='新案', items=[]))
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
        self.assertIn('更新待办', self.p.inner_text('#toast'))
        self.responses[path]['round_number'] = 2
        self.urls.clear()
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-meeting-items')
        self.assertIn('新案', self.p.text_content('.ct-focus'))
        self.assertCountEqual(self.urls, ['/api/business-records', '/api/committee-tasks/detail'])

    def test_saved_opinion_can_be_reopened_from_tasks_but_a_failed_backup_still_blocks_navigation(self):
        p = self.p
        target = dict(topic_id='118', week=WEEK, round_number=2)
        row = dict(**target, kind='vote', title='A', target=dict(type='project', **target))
        self.responses['/api/committee-tasks/detail'] = dict(**target, contract='v1', member=self.member,
                                                             focus=dict(code='proposal', scene='新案', items=[]))
        self.responses['/api/meeting-items/opinions'] = dict(topic_id='118', username=self.member, number=2,
                                                            week=WEEK, material='v1', items=[], votes={}, bucket='pending')
        self.show_task(row)
        p.evaluate("document.querySelector('.ct-line').onclick()")
        note = p.locator('.mi-own-opinion')
        note.fill('还在核对的意见')
        p.evaluate("switchView('overview')")
        self.show_task(row)
        self.assertTrue(p.locator('.ct-line .mi-draft-marker').is_visible())
        p.evaluate("document.querySelector('.ct-line').onclick()")
        p.locator('#view-meeting-items.active .mi-own-opinion:enabled').wait_for()
        self.assertEqual(note.input_value(), '还在核对的意见')
        p.evaluate("setMiFocus('all')")
        self.assertTrue(p.locator('.mi-item .mi-draft-marker').is_visible())
        p.evaluate("()=>{Storage.prototype.setItem=()=>{throw new DOMException('QuotaExceededError')}}")
        note.fill('未能暂存的意见')
        p.evaluate("switchView('overview')")
        self.show_task(row)
        p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertTrue(p.locator('#view-overview.active').is_visible())
        self.assertIn('请先保留', p.inner_text('#toast'))
        self.assertEqual(note.input_value(), '未能暂存的意见')

    def payment_fixture(self):
        target = dict(topic_id='118', week=WEEK, round_number=2)
        focus = dict(matters=[dict(kind='payment', floor=f, status='open', review_reply_floor=r)
                              for f, r in [(7, 8), (11, None)]])
        row = dict(**target, kind='vote', title='A', followup_kind='payment', missing=[],
                   target=dict(type='project', **target), focus=focus)
        items = [dict(floor=12, summary='另一个事项', matters=dict(change='open')),
                 dict(floor=11, summary='另一次请款', matters=dict(payment='open'), review_reply_floor=None),
                 dict(floor=7, summary='<img src=x>', matters=dict(review='handled', payment='open'),
                      review_reply_floor=8),
                 dict(floor=5, summary='已处理', matters=dict(payment='handled'))]
        detail = dict(**target, contract='v1', member=self.member, is_liaison=True, closed=True, archived=False,
                      execution=dict(request_floor=12, payment_requested=False, review_items=items))
        self.responses['/api/committee-tasks/detail'] = detail
        return row, detail

    def test_closed_payment_shows_all_open_floors_without_loading_a_ballot(self):
        row, _ = self.payment_fixture()
        self.show_task(row)
        requests = []
        self.p.on('request', lambda req: requests.append((req.method, urlsplit(req.url).path)))
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(requests, [('GET', '/api/committee-tasks/detail')])
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
        panel = self.p.locator('.ct-payment')
        self.assertIn('只读', panel.inner_text())
        self.assertIn('<img src=x>', panel.inner_text())
        self.assertNotIn('另一个事项', panel.inner_text())
        self.assertEqual(panel.locator('img,input,textarea,form').count(), 0)
        self.assertEqual(panel.locator('a').evaluate_all("links=>links.map(a=>new URL(a.href).pathname)"),
                         ['/t/118/11', '/t/118/7', '/t/118/8'])
        panel.locator('button').click()
        self.assertEqual(panel.count(), 0)

    def test_closed_payment_rejects_changed_identity_round_and_requests(self):
        row, detail = self.payment_fixture()
        self.show_task(row)
        items = detail['execution']['review_items']
        variants = [dict(member='another'), dict(is_liaison=False), dict(closed=False), dict(archived=True),
                    dict(topic_id='119'), dict(week='2026-12-16'), dict(round_number=3), dict(execution=None)]
        for changed in [dict(floor=9), dict(review_reply_floor=10), dict(matters=dict(payment='handled'))]:
            variants.append(dict(execution=dict(review_items=[items[1], dict(items[2], **changed)])))
        variants.append(dict(execution=dict(review_items=items+[dict(floor=14, matters=dict(payment='open'))])))
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(self.p.locator('.ct-payment').count(), 1)
        for changed in variants:
            with self.subTest(changed=changed):
                self.responses['/api/committee-tasks/detail'] = dict(detail, **changed)
                self.p.evaluate("""async () => {
                  document.getElementById('toast').textContent='';
                  await document.querySelector('.ct-line').onclick();
                }""")
                self.assertIn('更新待办', self.p.inner_text('#toast'))
                self.assertEqual(self.p.locator('.ct-payment').count(), 0)
                self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
        self.assertEqual(set(self.urls), {'/api/committee-tasks/detail'})

    def test_closed_project_requires_a_liaison_payment_followup_without_missing_votes(self):
        row, _ = self.payment_fixture()
        for changed in [dict(missing=['A']), dict(followup_kind='applicant')]:
            self.show_task(dict(row, **changed))
            self.p.evaluate("document.querySelector('.ct-line').onclick()")
            self.assertEqual(self.p.locator('.ct-payment').count(), 0)
            self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
            self.assertIn('更新待办', self.p.inner_text('#toast'))
        self.responses['/api/committee-tasks']['is_liaison'] = False
        self.responses['/api/committee-tasks']['tasks']['followup'] = [row]
        self.p.evaluate('CommitteeTasks.refresh()')
        self.assertEqual(self.p.locator('.ct-line').count(), 0)
        self.assertNotIn('待我跟进', self.p.inner_text('#committeeTasks'))

    def test_unknown_or_cross_topic_target_cannot_navigate(self):
        for target in [dict(type='draft', topic_id='119', draft_id=9),
                       dict(type='draft', topic_id='118', draft_id=2),
                       dict(type='unknown', topic_id='118', draft_id=9)]:
            self.show_task(dict(kind='review', topic_id='118', draft_id=9, target=target), 'review')
            self.p.evaluate("document.querySelector('.ct-line').onclick()")
            self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
            self.assertEqual(self.urls, [])

    def test_same_talk_account_does_not_authorize_stale_signer_or_login(self):
        self.p.evaluate("""async () => {
          state.session.draft_identity={account:'signer_A'};
          await CommitteeTasks.refresh();
          const call=api;
          api=(path,...args)=>path.includes('drafts?work')?
            new Promise(res=>window.resumeQueue=()=>res(call(path,...args))):call(path,...args);
          const pending=document.querySelector('.ct-line').onclick();
          state.session.draft_identity.account='signer_B';
          resumeQueue();
          await pending;
          api=call; // The next refresh reads the independent publication counts.
        }""")
        self.assertEqual(self.p.evaluate("reviewQueues.pending.length"), 0)
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"), 'view-overview')
        self.p.evaluate("CommitteeTasks.refresh()")
        self.urls.clear()
        self.p.evaluate("""async () => {
          state.session.username='another';
          await document.querySelector('.ct-line').onclick();
        }""")
        self.assertEqual(self.urls, [])
        self.assertIn('身份已变化', self.p.inner_text('#toast'))

    def draft_target(self, expected_round):
        self.show_task(dict(kind='review', topic_id='118', draft_id=9, week=WEEK, reply_number=9,
                            review_round_number=expected_round, target=dict(type='draft', topic_id='118', draft_id=9)),
                       'review')

    def test_v1_reply_sequence_and_review_round_are_independent(self):
        self.draft_target(1)
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertEqual(self.p.evaluate("[reviewDocument.id,reviewDocument.round_number]"), [9, 1])
        self.assertEqual(self.p.evaluate('reviewEditor().value'), 'Text 9')

    def test_v1_advanced_review_round_never_opens_other_draft(self):
        self.draft_target(2)
        self.p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertIsNone(self.p.evaluate('reviewDocument'))
        self.assertIn('核稿轮次已变化', self.p.text_content('#reviewEditStatus'))

    def test_v1_late_draft_text_is_discarded_when_local_identity_changes(self):
        self.draft_target(1)
        self.p.evaluate("""() => {
          const call=api;
          api=(path,...args)=>path.includes('/drafts/item')?
            new Promise(res=>window.showLateDraft=()=>res(call(path,...args))):call(path,...args);
          window.draftNavigation=document.querySelector('.ct-line').onclick();
        }""")
        self.p.wait_for_function("typeof window.showLateDraft==='function'")
        self.p.evaluate("""async () => {
          state.session.username='another';
          showLateDraft();
          await draftNavigation;
        }""")
        self.assertIsNone(self.p.evaluate('reviewDocument'))
        self.assertEqual(self.p.evaluate('reviewEditor().value'), '')

    def dashboard_sample(self, name):
        return json.loads((ROOT.parents[1] / 'docs' / 'committee-v1' / (name+'.json')).read_text(encoding='utf8'))

    def dashboard(self, data):
        self.responses['/api/committee-tasks'] = data
        self.p.evaluate("""member=>{
            state.session.forum_username=member;
            return CommitteeTasks.refresh();
        }""", data['member'])

    def test_dashboard_counts_actions_not_projects_and_uses_draft_identity(self):
        data = self.dashboard_sample('tasks-member')
        tasks = data['tasks']
        tasks['vote'] = [dict(tasks['vote'][2], topic_id='118', title='Same')]
        tasks['review'] = [dict(tasks['review'][0], topic_id='118', title='Same', draft_id=n,
                                reply_number=n, target=dict(topic_id='118', type='draft', draft_id=n))
                           for n in (2, 9)]
        self.p.evaluate('updateReviewBadge(8,3)')
        self.urls.clear()
        self.dashboard(data)
        p = self.p
        self.assertEqual(self.urls, ['/api/committee-tasks'])
        self.assertEqual(p.text_content('#reviewNavBadge'), '待审 2')
        self.assertEqual(p.text_content('#reviewDueBadge'), '待发 3')
        self.assertEqual(p.locator('.ct-line').count(), 3)
        for text in ('1 项表决', '2 份核稿', '涉及 1 个项目'):
            self.assertIn(text, p.inner_text('.ct-summary'))
        self.assertIn('仅留言', p.locator('.ct-line').first.inner_text())
        self.assertIn('同意措辞', p.locator('.ct-line').last.inner_text())
        p.get_by_role('button', name='核稿，Same，回复 9').click()
        p.wait_for_function('reviewDocument?.id===9')

    def test_dashboard_deferred_tasks_stay_with_original_week_and_reason(self):
        p = self.p
        for day in ('day', 'next-week'):
            data = self.dashboard_sample('tasks-deferred-'+day)
            data['tasks']['followup'][-1]['comment_only'] = ['voter_b']
            self.dashboard(data)
            self.assertEqual(p.locator('.ct-line').count(), 4)
            self.assertIn('4 项跟进', p.inner_text('.ct-summary'))
            self.assertIn('voter_b（仅留言）', p.inner_text('.ct-list'))
            self.assertEqual(p.get_by_role('button', name='看纪要').count(), 4)
            if day == 'next-week':
                self.assertIn('归属周 2026-12-16', p.inner_text('.ct-list'))
                self.assertIn('材料周 2026-12-23', p.inner_text('.ct-list'))
        p.locator('.ct-tabs').get_by_text('等待他人').click()
        self.assertEqual(p.locator('.ct-line').count(), 1)
        self.assertIn('#505', p.inner_text('.ct-line'))
        self.assertNotIn('看纪要', p.inner_text('.ct-line'))

    def test_dashboard_distinguishes_meeting_and_applicant_deferrals_on_one_row(self):
        data = self.dashboard_sample('tasks-deferred-next-week')
        task = data['tasks']['followup'][0]
        data['tasks']['followup'] = [task]
        task.update(followup_kind='both', status='待核对', minutes_reason='同轮有不同人工决议',
                    followup_deferred=True, next='已暂缓，仅跟进 · 需回复')
        self.dashboard(data)
        self.assertIn('1 项跟进', self.p.inner_text('.ct-summary'))
        line = self.p.locator('.ct-line')
        self.assertEqual(line.count(), 1)
        for text in ('会议暂缓', '申请人跟进暂缓', '同轮有不同人工决议', '需回复', '看纪要'):
            self.assertIn(text, line.inner_text())
        task['meeting_deferred'] = False
        self.dashboard(data)
        self.assertNotIn('会议暂缓', line.inner_text())
        self.assertIn('申请人跟进暂缓', line.inner_text())

    def test_dashboard_minutes_actions_follow_current_record_permissions(self):
        self.minutes_fixture()
        p = self.p
        p.evaluate('state.can_confirm_week=true')
        p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertIn('草拟纪要', p.inner_text('#newMeeting'))
        self.assertTrue(p.locator('#importMeetings').is_hidden())
        self.responses['/api/business-records']['can_confirm_week'] = True
        p.evaluate("switchView('overview')")
        p.locator('.ct-line').wait_for()
        p.evaluate("document.querySelector('.ct-line').onclick()")
        self.assertIn('新建手动纪要', p.inner_text('#newMeeting'))
        self.assertTrue(p.locator('#importMeetings').is_visible())

    def test_dashboard_closed_payment_keeps_its_floor_after_a_later_acceptance_request(self):
        self.dashboard(self.dashboard_sample('tasks-other-floor'))
        self.responses['/api/committee-tasks/detail'] = self.dashboard_sample('detail-other-floor')
        links = self.p.locator('.ct-info a')
        self.assertEqual(links.evaluate_all('links=>links.map(a=>new URL(a.href).pathname)'),
                         ['/t/900/5', '/t/900/6'])
        self.urls.clear()
        self.p.get_by_role('button', name='核对请款').click()
        panel = self.p.locator('.ct-payment')
        self.assertIn('只读', panel.inner_text())
        self.assertEqual(panel.locator('a').evaluate_all('links=>links.map(a=>new URL(a.href).pathname)'),
                         ['/t/900/5'])
        self.assertEqual(self.urls, ['/api/committee-tasks/detail'])

    def test_dashboard_matters_use_their_own_floors_and_never_trust_markup(self):
        data = self.dashboard_sample('tasks-acceptance')
        row = data['tasks']['followup'][0]
        row['focus']['excerpt'] = '<img src=x onerror=alert(1)>'
        row['focus']['matters'].append(dict(kind='question', floor=5, status='waiting'))
        self.dashboard(data)
        p = self.p
        self.assertEqual(p.locator('.ct-line img').count(), 0)
        self.assertIn('<img', p.inner_text('.ct-line'))
        self.assertIn('请款 · 待处理', p.inner_text('.ct-line'))
        self.assertIn('问题 · 待补件', p.inner_text('.ct-line'))
        self.assertEqual(p.locator('.ct-info a').evaluate_all('links=>links.map(a=>new URL(a.href).pathname)'),
                         ['/t/900/7', '/t/900/8', '/t/900/5'])
        self.urls.clear()
        p.evaluate("""()=>{
          const a=document.querySelector('.ct-info a');
          a.addEventListener('click', e=>e.preventDefault());
          a.click();
        }""")
        self.assertEqual(self.urls, [])
        self.assertEqual(p.locator('.view.active').get_attribute('id'), 'view-overview')

    def test_dashboard_scan_warning_survives_a_timeline_refresh(self):
        data = self.dashboard_sample('tasks-cached-week')
        scan = self.dashboard_sample('scan-partial')
        scan.update(member=data['member'], is_liaison=True)
        scan['scan'].update(last_status='ok', last_source='timeline')
        self.responses['/api/refresh/status'] = scan
        self.p.evaluate('state.refresh_status={last_status:"ok"}')
        self.dashboard(data)
        self.p.locator('#committeeTasks > .ct-warning').wait_for()
        self.assertIn('后续处理未完成', self.p.inner_text('#committeeTasks'))
        self.assertIn('材料可能已过期', self.p.inner_text('.ct-line'))
        self.assertIn('原期材料', self.p.inner_text('.ct-line'))
        self.assertTrue(self.p.get_attribute('.ct-info a', 'href').endswith('/903/23'))

    def test_dashboard_switch_to_member_clears_private_lists_and_stale_filters(self):
        self.dashboard(self.dashboard_sample('tasks-deferred-next-week'))
        p = self.p
        p.locator('.ct-tabs').get_by_text('等待他人').click()
        data = self.dashboard_sample('tasks-member')
        data['tasks']['vote'][0].update(missing=['PRIVATE'], comment_only=['PRIVATE'], minutes_reason='PRIVATE')
        self.dashboard(data)
        self.assertEqual(p.locator('.ct-line').count(), 7)
        self.assertNotIn('PRIVATE', p.inner_text('#committeeTasks'))
        self.assertEqual(p.locator('.ct-shortcuts').count(), 0)
        self.assertEqual(p.locator('.ct-line').nth(1).locator('.ct-info a').count(), 0)
        self.dashboard(self.dashboard_sample('tasks-closed-member'))
        self.assertIn('当前清单未列出', p.inner_text('#committeeTasks'))
        self.assertEqual(p.locator('.ct-line').count(), 0)

    def test_dashboard_is_first_and_fits_a_narrow_screen(self):
        self.dashboard(self.dashboard_sample('tasks-member'))
        for width in (320, 390, 768, 1366):
            self.p.set_viewport_size(dict(width=width, height=768))
            self.assertTrue(self.p.evaluate("""()=>{
                const el=document.querySelector('#committeeTasks');
                return el.getBoundingClientRect().top<document.querySelector('.metrics').getBoundingClientRect().top
                    && el.scrollWidth<=el.clientWidth+1 && document.documentElement.scrollWidth<=innerWidth+1;
            }"""), width)

    def empty_liaison(self):
        data = self.dashboard_sample('tasks-liaison')
        data['tasks'] = {key: [] for key in data['tasks']}
        self.dashboard(data)
        self.assertEqual(self.p.locator('.ct-line').count(), 0)

    def test_liaison_counts_are_independent_read_only_and_refresh_together(self):
        p = self.p
        self.responses['/api/drafts'] = dict(
            drafts=[*self.drafts, dict(self.drafts[0], id=10, reply_week='2026-12-16', viewer_status='reviewed'),
                    dict(self.drafts[0], id=11, viewer_status='published')], undrafted=[])
        self.responses['/api/business-records'] = dict(records=[
            dict(tasks=['起草正式回复', '跟进付款并核对交易'], topic_id='118', week='2026-12-16'),
            dict(tasks=['付款通知 · 1 条批注待处理'], topic_id='118', week=WEEK)])
        requests = []
        p.on('request', lambda req: requests.append((req.method, urlsplit(req.url).path)))
        self.dashboard(self.dashboard_sample('tasks-deferred-next-week'))
        self.assertCountEqual(requests, [('GET', '/api/committee-tasks'), ('GET', '/api/business-records'),
                                         ('GET', '/api/drafts')])
        self.assertIn('4 项跟进', p.inner_text('.ct-summary'))
        links = p.locator('.ct-shortcuts button')
        self.assertEqual(links.all_text_contents(), ['待起草 0 · 未发布 3', '联络员待办 3（付款提醒 1）'])
        self.assertEqual(p.evaluate('[state.records,reviewQueues.pending,reviewDocument]'), [[], [], None])
        for width in (320, 390, 768, 1366):
            p.set_viewport_size(dict(width=width, height=768))
            self.assertTrue(p.locator('#committeeTasks').evaluate("el=>el.scrollWidth<=el.clientWidth"), width)
        requests.clear()
        self.responses['/api/drafts'] = dict(drafts=[], undrafted=[])
        self.responses['/api/business-records'] = dict(records=[])
        p.get_by_role('button', name='更新待办').click()
        p.get_by_text('联络员待办 0（付款提醒 0）').wait_for()
        p.get_by_text('待起草 0 · 未发布 0').wait_for()
        self.assertCountEqual(requests, [('GET', '/api/committee-tasks'), ('GET', '/api/business-records'),
                                         ('GET', '/api/drafts')])

    def test_liaison_counts_reuse_fresh_records_and_fail_independently(self):
        self.responses['/api/drafts'] = dict(drafts=[])  # Missing undrafted must not imply zero.
        self.responses['/api/business-records'] = dict(records=[{}])
        self.empty_liaison()
        p = self.p
        links = p.locator('.ct-shortcuts button')
        self.assertEqual(links.all_text_contents(), ['起草与发布 · 数量暂不可用', '联络员待办 · 数量暂不可用'])
        self.urls.clear()
        self.responses['/api/drafts'] = dict(drafts=[{}], undrafted=[])
        p.evaluate("CommitteeTasks.refresh({records:[{tasks:['跟进付款并核对交易']}]})")
        self.assertNotIn('/api/business-records', self.urls)
        self.assertEqual(links.all_text_contents(), ['起草与发布 · 数量暂不可用', '联络员待办 1（付款提醒 1）'])
        self.responses['/api/drafts'] = dict(drafts=self.drafts, undrafted=[])
        p.route('**/api/business-records', lambda route: route.abort(), times=1)
        p.evaluate("CommitteeTasks.refresh()")
        self.assertEqual(links.all_text_contents(), ['待起草 0 · 未发布 2', '联络员待办 · 数量暂不可用'])
        self.assertTrue(links.last.is_enabled())

    def test_late_shortcut_counts_cannot_land_after_refresh_leave_or_account_change(self):
        self.responses['/api/drafts'] = dict(drafts=[], undrafted=[])
        self.empty_liaison()
        for action in ('refresh','account','leave'):
            with self.subTest(action=action):
                self.p.evaluate("""async action=>{
                  const original=api;
                  const username=state.session.username;
                  let finish;
                  api=path=>path.startsWith('/api/drafts?work')?
                    new Promise(resolve=>finish=()=>resolve({drafts:[{viewer_status:'reviewed'}],undrafted:[]})):original(path);
                  const pending=CommitteeTasks.refresh();
                  for(let i=0;!finish&&i<300;i++)await new Promise(resolve=>setTimeout(resolve,5));
                  if(!finish)throw Error('count was not requested');
                  const link=document.querySelector('.ct-shortcuts button');
                  api=original;
                  if(action==='refresh')await CommitteeTasks.refresh();
                  else if(action==='leave')switchView('board');
                  else state.session.username='new';
                  finish();
                  await pending;
                  state.session.username=username;
                  if(link.textContent.includes('未发布 1'))throw Error('late count');
                }""", action)
                self.assertNotIn('未发布 1', self.p.text_content('#committeeTasks'))

    def test_dashboard_cross_week_publication_work_is_independent_of_personal_tasks(self):
        self.responses['/api/drafts'] = dict(
            drafts=[dict(self.drafts[0], reply_week='2026-12-16', viewer_status='reviewed', publish_stage='已审待发')],
            undrafted=[dict(week='2026-12-16', topic_id='123', project='Older decision', decision='通过')])
        self.empty_liaison()
        p = self.p
        p.locator('.ct-shortcuts').get_by_text('待起草 1 · 未发布 1').click()
        p.locator('#publicationWork[open]').wait_for()
        for text in ('已审待发', '已决议待起草', 'Older decision', 'Same'):
            self.assertIn(text, p.inner_text('#publicationList'))

    def test_dashboard_payment_reminders_open_read_only_and_handle_failed_reads(self):
        self.empty_liaison()
        p = self.p
        requests = []
        p.on('request', lambda req: requests.append(req.method))
        link = p.locator('.ct-shortcuts').get_by_text('联络员待办')
        self.responses['/api/business-records'] = {}
        link.click()
        p.wait_for_function("document.querySelector('#toast').textContent.includes('业务提醒暂不可用')")
        record = dict(week='2026-12-16',topic_id='123',title='Old payment',tasks=['跟进付款并核对交易'],
                      task_keys={'跟进付款并核对交易':'key'},votes={},alerts=[],formal=[],history=[],
                      drafts=[],publications=[],opinions=[])
        self.responses['/api/business-records'] = dict(records=[record])
        link.click()
        p.locator('#recordTasks[open]').wait_for()
        self.assertIn('跟进付款并核对交易',p.inner_text('#recordTasks'))
        self.assertIn('2026-12-16',p.inner_text('#recordTasks'))
        self.assertEqual(requests, ['GET','GET'])

    def test_dashboard_navigation_drops_late_record_response_after_switch(self):
        self.empty_liaison()
        self.p.evaluate("""async ()=>{
          let finish;
          const original=api;
          api=path=>path==='/api/business-records'?new Promise(resolve=>finish=resolve):original(path);
          const pending=document.querySelector('.ct-shortcuts button:last-child').onclick();
          switchView('board');
          finish({records:[{title:'Wrong view'}]});
          await pending;
        }""")
        self.assertEqual(self.p.evaluate("document.querySelector('.view.active').id"),'view-board')
        self.assertEqual(self.p.evaluate("state.records"),[])

    def test_dashboard_failed_refresh_clears_counts_and_can_retry(self):
        data = self.dashboard_sample('tasks-member')
        self.dashboard(data)
        for partial in ({}, {k:v for k,v in data['tasks'].items() if k != 'review'}):
            self.dashboard(dict(data, tasks=partial))
            self.assertIn('待办暂不可用', self.p.inner_text('#committeeTasks'))
            self.assertEqual(self.p.locator('.ct-summary,.ct-line').count(),0)
        self.responses['/api/committee-tasks'] = data
        self.p.get_by_text('更新待办',exact=True).click()
        self.p.locator('.ct-line').first.wait_for()
        self.assertEqual(self.p.locator('.ct-line').count(),7)

    def test_dashboard_unscanned_week_is_not_reported_as_finished(self):
        data = self.dashboard_sample('tasks-closed-member')
        scan = self.dashboard_sample('scan-partial')
        scan.update(member=data['member'])
        self.responses['/api/refresh/status'] = scan
        self.p.evaluate('state.refresh_status={last_status:"ok"}')
        start = '2026-12-15T16:00:00+00:00'  # Wednesday midnight in Beijing
        for finished, status, warned in ((None, 'ok', True), ('2026-12-15T15:59:59+00:00', 'ok', True),
                                         (start, 'failed', True), (start, 'partial', True),
                                         (start, None, True), (start, 'ok', False)):
            scan['scan'].update(last_full_status=status, last_full_snapshot_updated=True, last_full_at=finished)
            self.dashboard(data)
            self.p.locator('#committeeTasks > .ct-warning[aria-busy=false]').wait_for(state='attached')
            self.assertEqual('待办可能不全' in self.p.inner_text('#committeeTasks'), warned, finished)
        scan['scan'].update(last_full_at=None)
        busy = self.dashboard_sample('tasks-member')
        scan.update(member=busy['member'])
        self.dashboard(busy)
        self.p.locator('#committeeTasks > .ct-warning[aria-busy=false]').wait_for(state='attached')
        self.assertNotIn('待办可能不全', self.p.inner_text('#committeeTasks'))

    def test_dashboard_update_leaves_an_emptied_tab(self):
        data = self.dashboard_sample('tasks-deferred-day')
        self.assertTrue(data['tasks']['followup'] and data['tasks']['waiting'])
        self.dashboard(data)
        p = self.p
        p.locator('.ct-tabs').get_by_text('等待他人').click()
        data['tasks']['waiting'] = []
        p.get_by_role('button', name='更新待办').click()
        p.wait_for_function("document.querySelector('.ct-tabs')?.textContent.includes('等待他人0')")
        self.assertIn('待我跟进', p.inner_text('.ct-tabs [aria-pressed=true]'))
        self.assertEqual(p.locator('.ct-line').count(), len(data['tasks']['followup']))
        # An empty tab the reader opens on purpose still shows its empty state.
        p.locator('.ct-tabs').get_by_text('等待他人').click()
        self.assertIn('暂无', p.inner_text('.ct-list'))

    def test_dashboard_payment_check_opens_beside_its_row(self):
        data = self.dashboard_sample('tasks-other-floor')
        self.responses['/api/committee-tasks/detail'] = self.dashboard_sample('detail-other-floor')
        paid = data['tasks']['followup'][0]
        others = [dict(paid, topic_id=str(600+n), title='Row '+str(n)) for n in range(9)]
        data['tasks']['followup'] = others[:2]+[paid]+others[2:]
        self.dashboard(data)
        p = self.p
        for size in ((1366, 768), (390, 844)):
            p.set_viewport_size(dict(width=size[0], height=size[1]))
            action = p.locator('.ct-line').nth(2).get_by_role('button')
            action.scroll_into_view_if_needed()
            action.click()
            p.locator('.ct-payment').wait_for()
            seen = p.evaluate("""()=>{
                const slot=document.querySelector('.ct-payment'), row=document.querySelectorAll('.ct-line')[2];
                return [slot.previousElementSibling===row, row.getBoundingClientRect().bottom>0];
            }""")
            self.assertEqual(seen, [True, True], size)
            p.get_by_role('button', name='收起').click()
            self.assertTrue(p.evaluate("document.activeElement.closest('.ct-line')===document.querySelectorAll('.ct-line')[2]"), size)

    def test_dashboard_selecting_an_excerpt_does_not_navigate(self):
        self.responses['/api/committee-tasks/detail'] = self.dashboard_sample('detail-acceptance')
        self.dashboard(self.dashboard_sample('tasks-acceptance'))
        self.urls.clear()
        self.p.evaluate("""()=>{
            const text=document.querySelector('.ct-excerpt');
            getSelection().selectAllChildren(text);
            return document.querySelector('.ct-line').onclick({target:text});
        }""")
        self.assertEqual(self.urls, [])
        # The action button still works while text is selected.
        self.p.locator('.ct-action').first.click()
        self.p.locator('.ct-payment').wait_for()
        self.assertEqual(self.urls, ['/api/committee-tasks/detail'])

    def test_dashboard_shows_the_whole_excerpt_with_its_amount(self):
        data = self.dashboard_sample('tasks-acceptance')
        data['tasks']['followup'][0]['focus']['excerpt'] = '…'+'交付内容说明'*28+'，合计申请 2,000 USD'
        self.dashboard(data)
        for width in (1366, 390):
            self.p.set_viewport_size(dict(width=width, height=844))
            self.assertTrue(self.p.evaluate("""()=>{
                const el=document.querySelector('.ct-excerpt');
                return el.scrollHeight<=el.clientHeight+1;
            }"""), width)

    def test_dashboard_brand_stays_clear_of_the_title(self):
        self.dashboard(self.dashboard_sample('tasks-member'))
        for width in (621, 768, 1000, 1001, 1366):
            self.p.set_viewport_size(dict(width=width, height=900))
            self.assertLessEqual(self.p.evaluate("""()=>{
                const edge=(el,side)=>{const r=document.createRange();r.selectNodeContents(el);return r.getBoundingClientRect()[side]};
                const brand=document.querySelector('.brand strong');
                return brand.offsetParent?edge(brand,'right')-edge(document.querySelector('#sectionTitle'),'left'):0;
            }"""), 0, width)
