"""Browser regression for the shared agenda, weekly and live resolution controls."""
import unittest

from spark_web.execution_scenes import SCENES
import test_live_meeting_frontend as live


def review(scene, **extra):
    return dict(scene=scene, choices=SCENES[scene], scenes=SCENES, has_evidence=True,
                grant_usd='1000', grant_ckb='500000', paid_ckb='300000', reserved_ckb='0',
                grant_source='立项通知第 3 楼', request_floor='15', request_summary='申请结项 <img src=x>',
                evidence='第 15 楼 · 测试报告', **extra)


class ExecutionUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        self.ui = u = live.MeetingUI()
        self.addCleanup(u.doCleanups)
        u.setUp()
        self.addCleanup(u.tearDown)
        self.p = u.page
        u.room.update(majority='', busy=[], missing=[])
        u.queue[0]['execution'] = review('milestone')

    def test_host_switch_and_short_final_no_repeat_open(self):
        u, p = self.ui, self.p
        u.show()
        p.locator('#liveEnter').click()
        p.locator('.execution-card').wait_for()
        self.assertEqual(p.locator('.execution-card img').count(), 0)
        self.assertEqual(p.locator('.mi-opinion-buttons button').all_text_contents(), SCENES['milestone'])

        def update(route):
            post = route.request.post_data_json if route.request.method == 'POST' else {}
            if post.get('action') != 'scene':
                return route.fallback()
            u.calls.append(post)
            u.queue[0].update(execution=review('final', manual=True), number=3)
            u.room.update(token='new', revision=2, majority='通过并结项')
            return route.fulfill(json=u.room)

        p.route('**/api/live-meeting', update)
        u.step('scene')
        box = p.locator('.live-dialog')
        box.locator('select').select_option('final')
        box.locator('[type=submit]').click()
        p.get_by_text('主持人已指定', exact=True).wait_for()
        self.assertEqual(next(c for c in u.calls if c['action'] == 'scene'), {
            'action': 'scene', 'token': 't1', 'session_id': 'session-123', 'revision': 1, 'review_scene': 'final'})
        self.assertEqual(p.locator('.mi-opinion-buttons button').all_text_contents(), SCENES['final'])
        self.assertEqual(p.evaluate('fixture.talk.length'), 1)
        u.step('next')
        box.locator('[name=decision]').wait_for()
        self.assertEqual(box.locator('[name=decision] option').all_text_contents(),
                         ['请选择本次决议', '通过并结项', '暂缓本项，不起草'])
        box.locator('[name=decision]').select_option('通过并结项')
        self.assertIn('会议纪要只生成结项短回复', box.inner_text())
        self.assertFalse(box.locator('[name=budget]').is_visible())
        box.locator('.execution-check summary').click()
        box.locator('.check-basis').fill('运行测试')
        box.locator('.check-status').select_option('已核验')
        box.locator('.check-add').click()
        self.assertIn('请填写核验依据',box.locator('.execution-check').inner_text())
        box.locator('.check-evidence').fill('测试结果 #15')
        box.locator('.check-add').click()
        box.locator('[type=submit]').click()
        p.wait_for_function("fixture.session.current.topic_id==='11'")
        body = next(x for x in u.calls if x['action']=='next')
        self.assertEqual((body['review_scene'], body['funding_action'], body['grant_ckb'], body['checklist']),
                         ('final', 'all', '500000', '【已核验】运行测试 ｜ 测试结果 #15'))
        self.assertEqual(body['budget'], '')
        self.assertEqual(body['notice_format'], 'short')

    def test_vote_proposal_is_never_carried_over_when_changing_decision(self):
        u, p = self.ui, self.p
        posts = []
        def capture(route):
            if route.request.method == 'POST':
                posts.append(route.request.post_data_json)
                return route.fulfill(json=dict(**u.queue[0],week=live.WEEK,username='hanssen',
                    items=[dict(username='hanssen',note='',decision='关停并部分拨款',budget='10%',
                                review_scene='milestone')], votes={},can_vote=True))
            return route.fallback()
        p.route('**/api/meeting-items/opinions*', capture)
        u.room.update(member='hanssen')
        u.start()
        u.show()
        p.locator('#liveEnter').click()
        self.assertEqual(p.locator('[data-live-action=scene]').count(), 0)
        p.locator('.mi-opinion-buttons button').get_by_text('通过评审').click()
        amount = p.locator('.mi-vote-budget')
        amount.fill('101%')
        p.locator('.mi-save-opinion').click()
        self.assertEqual(posts, [])
        p.locator('.mi-opinion-buttons button').get_by_text('关停并部分拨款').click()
        self.assertEqual(amount.input_value(), '')
        amount.fill('10%')
        p.locator('.mi-save-opinion').click()
        p.get_by_text('已提交', exact=True).wait_for()
        self.assertEqual((posts[0]['budget'], posts[0]['review_scene'], posts[0]['decision']),
                         ('10%', 'milestone', '关停并部分拨款'))

    def test_review_sources_show_the_actual_saved_document_not_the_old_minutes_default(self):
        labels = self.p.evaluate("""() => {
          const resolution = {decision:'部分通过并结项', review_scene:'final', notice_format:'report'};
          const source = notice_format => reviewMeetingSources({resolution,notice_format})[0].text;
          return [MinutesTable.replyLabel(resolution),source('short'),source('report'),
            MinutesTable.replyLabel({decision:'完成',notice_format:'report'}),
            MinutesTable.replyLabel({decision:'关停且不再拨款',review_scene:'final',notice_format:'report'})];
        }""")
        self.assertEqual(labels[0], '结项短回复')
        self.assertIn('结项短回复', labels[1])
        self.assertIn('正式结项报告', labels[2])
        self.assertEqual(labels[3:], ['公开报告', '公开报告'])

    def test_report_generation_cannot_replace_the_only_short_reply(self):
        p = self.p
        drafts = [dict(id=11,reply_number=1,created_at='2026-12-17',revision='v1',notice_format='short')]
        p.route('**/api/ai/drafts/choices', lambda route: route.fulfill(json=dict(week=live.WEEK,drafts=drafts)))
        def open_choices(template):
            p.evaluate("template=>{window.choice=chooseDraftGeneration({template})}", template)
            dialog = p.locator('dialog[open]').filter(has_text='选择起草操作')
            dialog.wait_for()
            return dialog
        box = open_choices('结项报告模板')
        short = box.locator('option[value="11"]')
        self.assertIn('结项短回复', short.inner_text())
        self.assertTrue(short.evaluate('option=>option.disabled'))
        self.assertEqual(box.locator('select').input_value(), '')
        self.assertTrue(box.locator('[type=submit]').is_disabled())
        box.get_by_role('button', name='新建正式结项报告').click()
        self.assertEqual(p.evaluate('window.choice'), {})

        drafts.append(dict(id=12,reply_number=2,created_at='2026-12-17',revision='v2',notice_format='report'))
        box = open_choices('结项 · 部分验收')
        report = box.locator('option[value="12"]')
        self.assertIn('正式结项报告', report.inner_text())
        self.assertTrue(report.evaluate('option=>option.disabled'))
        box.locator('select').select_option('11')
        box.locator('[type=submit]').click()
        self.assertEqual(p.evaluate('window.choice'),dict(target_id=11,target_revision='v1'))

    def test_weekly_edit_changes_scene_without_reusing_payout_or_memo(self):
        p = self.p
        p.set_viewport_size({'width':360, 'height':740})
        p.evaluate("""info=>{
          window.result=null;
          MinutesTable.editResolution({execution:info,phase:'in_progress',source:'pending',
            project:'MeterNet',memo:'内部讨论',status:'待核对'}, {
              context:{items:[]},onSave:async data=>window.result=data})
        }""", review('progress'))
        p.locator('.wm-review-scene').select_option('milestone')
        p.locator('.wm-decision').select_option('通过评审')
        p.locator('.wm-funding-action').select_option('approve')
        p.locator('.wm-budget').fill('40%')
        self.assertEqual(p.locator('.wm-note').input_value(), '')
        p.locator('.wm-review-scene').select_option('final')
        p.locator('.wm-decision').select_option('部分通过并结项')
        self.assertEqual(p.locator('.wm-budget').input_value(), '')
        p.locator('.wm-budget').fill('200 USD')
        p.locator('.wm-save').click()
        self.assertIn('理由', p.locator('.wm-footer [role=alert]').inner_text())
        p.locator('.wm-note').fill('文档已交付，演示未完成。')
        p.locator('.wm-internal-note').fill('内部讨论')
        p.locator('.wm-checklist').fill('手工核对文档')
        p.locator('.execution-check summary').click()
        p.locator('.check-basis').fill('演示')
        p.locator('.check-status').select_option('待说明')
        p.locator('.check-add').click()
        p.locator('.check-line').select_option('1')
        p.locator('.check-status').select_option('部分达标')
        p.locator('.check-evidence').fill('只提供了截图')
        p.locator('.check-add').click()
        self.assertTrue(p.locator('.wm-dialog-body').evaluate('d=>d.scrollWidth<=d.clientWidth+1'))
        p.locator('.wm-save').click()
        saved=p.evaluate('window.result')
        self.assertEqual((saved['review_scene'],saved['decision'],saved['budget']),('final','部分通过并结项','200 USD'))
        self.assertEqual(saved['notice_format'], 'short')
        self.assertEqual(saved['internal_note'],'内部讨论')
        self.assertEqual(saved['checklist'],'手工核对文档\n【部分达标】演示 ｜ 只提供了截图')
        self.assertNotIn('内部讨论', saved['note'])

    def test_update_settings_scope_and_dates_are_explicit(self):
        u, p = self.ui, self.p
        writes=[]
        def settings(route):
            if route.request.method=='POST':
                writes.append(route.request.post_data_json)
            route.fulfill(json={'settings':{'first_days':7, 'agreed_start':'2026-12-01'}})
        p.route('**/api/execution-settings*',settings)
        u.show()
        p.locator('#liveEnter').click()
        p.locator('.execution-settings').click()
        p.locator('input[name=first_days]').fill('6')
        p.locator('input[name=agreed_start]').fill('')
        p.locator('input[name=first_payment_date]').fill('2026-12-03')
        p.locator('.live-dialog [type=submit]').click()
        p.locator('.live-dialog').wait_for(state='detached')
        self.assertEqual(writes,[dict(first_days='6',agreed_start='',first_payment_date='2026-12-03',topic_id='32')])


class ExecutionWeekHTTP(unittest.TestCase):
    """Use the actual weekly endpoints with ephemeral SQLite storage."""
    @classmethod
    def setUpClass(cls):
        import test_unified_minutes_ui as weekly
        cls.addClassCleanup(weekly.WeeklyPage.doClassCleanups)
        weekly.WeeklyPage.setUpClass()

    def test_weekly_settlement_generates_one_short_reply_with_no_report_model(self):
        from unittest.mock import patch
        import test_unified_minutes_ui as weekly
        ui = weekly.WeeklyPage()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.addCleanup(ui.tearDown)
        fixture, p, api = ui.fixture, ui.page, weekly.api
        tx = '0x' + '8f99' * 16
        fixture.manual['resolutions'][1].update(
            weekly_phase='in_progress', review_scene='final', decision='通过并结项',
            funding_action='all', notice_format='report', grant_source='立项通知', round='1',
            grant_usd='1000', grant_ckb='697634', paid_ckb='139527', reserved_ckb='0',
            payout_ckb='558107', note='成功结项，80%的剩余资助已拨付，金额 558,107 CKB，交易链接 ' +
            'https://explorer.nervos.org/en/transaction/' + tx)
        self.enterContext(patch.object(api.server.legacy, 'fetch_topic', return_value={
            'id':202, 'title':'Beta', 'tags':['In-Progress'],
            'post_stream':{'posts':[dict(username='alice',post_number=1,cooked='Recovery')]}}))
        model = self.enterContext(patch.object(api.server, '_call_ai', side_effect=AssertionError('unexpected AI')))
        p.locator('#weeklyRefresh').click()
        row = ui.row('Beta')
        row.get_by_text('尾款已付', exact=False).wait_for()
        self.assertIn('结项短回复',row.inner_text())
        row.locator('.wm-select').check()
        with p.expect_response('**/api/ai/draft') as response:
            p.locator('#weeklyGenerate').click()
        self.assertTrue(response.value.ok, response.value.json().get('error'))
        p.locator('#weeklyMessage', has_text='已进入审阅队列 1 项').wait_for()
        self.assertTrue(row.locator('.wm-select').is_disabled())
        row.locator('.wm-toggle').click()
        row.locator('.wm-history summary').click()
        self.assertIn('结项短回复 #1',row.inner_text())
        self.assertNotIn('正式结项报告',row.inner_text())
        request, = [body for path,body in ui.calls if path==api.DRAFT]
        self.assertEqual(request['notice_format'],'short')
        draft, = fixture.store.query('SELECT id FROM review_drafts')
        saved = fixture.store.review_document(draft['id'])
        self.assertEqual(saved['basis']['notice_format'],'short')
        self.assertIn('558,107 CKB',saved['draft_content'])
        self.assertIn(tx,saved['draft_content'])
        model.assert_not_called()

    def test_manual_final_funding_reopens_and_remains_private(self):
        from unittest.mock import patch
        import test_unified_minutes_ui as weekly
        from spark_web import weekly_roster
        ui=weekly.WeeklyPage()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.addCleanup(ui.tearDown)
        fixture, p = ui.fixture, ui.page
        self.enterContext(patch.object(weekly.api.server.legacy,'save_data',side_effect=fixture.app.data.update))
        with fixture.store.transaction() as conn:
            weekly.api.agenda_rounds.sync(conn, weekly.api.WEEK, {
                '530':dict(title='Milestone',bucket='in_progress')}, [], weekly.api.server.utcnow())
            weekly_roster.capture(conn,weekly.api.WEEK,classified={'in_progress':[dict(id='530',title='Milestone')]})
        p.locator('#weeklyRefresh').click()
        row=ui.row('Milestone')
        row.locator('.wm-edit').click()
        if p.locator('.execution-upgrade').count():
            p.locator('.execution-upgrade').click()
        p.locator('.wm-review-scene').select_option('final')
        p.locator('.wm-decision').select_option('通过并结项')
        for key,value in {'grant-usd':'1000','grant-ckb':'500000','paid-ckb':'300000',
                          'reserved-ckb':'50000','grant-source':'立项第 3 楼',
                          'checklist':'已通过验收','internal-note':'PRIVATE'}.items():
            p.locator('.wm-'+key).fill(value)
        self.assertIn('预计本次新增批准 150000 CKB',p.locator('.execution-preview').inner_text())
        p.locator('.wm-save').click()
        ui.confirm_offline_payment('150000')
        p.locator('.wm-dialog').wait_for(state='detached')
        stored=fixture.rows()['530']
        self.assertEqual((stored['payout_ckb'], stored['internal_note']), ('150000','PRIVATE'))
        self.assertTrue(row.locator('.wm-select').is_enabled())
        self.assertIn('结项短回复',row.inner_text())
        self.assertNotIn('结项报告',row.inner_text())
        self.assertIn('PRIVATE',p.evaluate('SparkMinutes.markdown(SparkMinutes.currentWeek())'))
        row.locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-internal-note').input_value(),'PRIVATE')
        p.locator('.wm-internal-note').fill('')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertNotIn('internal_note', fixture.rows()['530'])
