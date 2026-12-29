"""Offline checks of project funding, reminders and the read-only ledger."""
import unittest

import test_committee_tasks_frontend as ui


def snapshot(topic, **fields):
    return dict(topic_id=topic, group=topic, currency='CKB', state='not_imported') | fields


class FundsView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.CommitteeWeb.doClassCleanups)
        ui.CommitteeWeb.setUpClass()

    def setUp(self):
        web = self.web = ui.CommitteeWeb()
        self.addCleanup(web.doCleanups)
        web.setUp()
        self.addCleanup(web.tearDown)
        p = self.page = web.p
        self.requests = []
        self.data = snapshot('900')
        self.status = 200

        def ledger(route):
            self.requests.append((route.request.method, route.request.url.split('?')[-1]))
            route.fulfill(status=self.status, json=self.data)

        p.route('**/api/funds/ledger*', ledger)
        p.add_script_tag(path=ui.ROOT / 'funds_view.js')
        p.evaluate("""() => {
          state.project_tracking={projects:[{topic_id:'900', name:'Moss'}]};
          state.board.classified.pending=[{id:901,title:'New'}];
          switchView('board');
        }""")
        p.click('#nav [data-section="funds"]')
        self.result = p.locator('#view-funds .fv-result')

    def query(self, text):
        field = self.page.locator('#view-funds input')
        field.fill(text)
        field.press('Enter')

    def test_proof_gap_and_project_link(self):
        self.data = snapshot('900', state='needs_review', matched_funding=None, matched_payout='0',
                             matched_refund='300.00000001', review=['source_changed'], sources={'decision': 1},
                             approvals=[dict(week=ui.WEEK, round=1, current=False, grant='400', amount='350',
                                             unmatched_ckb=None, ref='minutes/1')],
                             proofs=[dict(stale=True, amount='9', kind='payout', network='mainnet', output_index=2,
                                          block_number=0, decision_ref='minutes/1', tx_hash='<img src=x>', asset='CKB')],
                             transactions=[], historical_references=[])
        self.query('#900 · Moss')
        self.result.locator('dd').first.wait_for()
        self.assertEqual(self.requests, [('GET', 'topic_id=900')])
        self.assertEqual(self.result.locator('dd').all_text_contents(), ['待核', '0 CKB', '300.00000001 CKB'])
        for text in ['已失效', '未匹配 待核', '纪要决议 1', '<img src=x>']:
            self.assertIn(text, self.result.inner_text())
        self.assertFalse(self.result.locator('img').count())
        self.page.set_viewport_size(dict(width=375, height=768))
        self.assertTrue(self.result.evaluate('el=>el.scrollWidth<=el.clientWidth'))
        self.page.locator('#view-funds').get_by_role('button', name='项目跟踪').click()
        self.assertEqual(self.page.input_value('#trackingSearch'), '#900')
        self.assertTrue(self.page.locator('#timelineTrackingPane').is_visible())
        self.assertFalse(self.result.count())

    def test_invalid_unknown_and_mismatched_topic(self):
        for invalid in ['0', '-9', '1&topic_id=2', '9' * 19]:
            self.query(invalid)
            self.assertIn('正整数', self.result.inner_text())
        self.assertFalse(self.requests)
        self.query('New')
        self.result.get_by_text('未能读取', exact=False).wait_for()
        self.assertEqual(self.requests, [('GET', 'topic_id=901')])
        self.data = snapshot('123456789012345678')
        self.query('#123456789012345678')
        self.result.get_by_text('未导入', exact=True).wait_for()
        self.assertFalse(self.result.locator('dd').count())

    def test_read_failures_clear_previous_details(self):
        self.query('900')
        self.result.get_by_text('未导入', exact=True).wait_for()
        for status, notice in [(403, '权限'), (503, '备份')]:
            self.status = status
            self.data = dict(recovery_required=status == 503)
            self.query('900')
            self.result.get_by_text(notice, exact=False).wait_for()
            self.assertNotIn('Moss', self.result.inner_text())

    def test_access_and_stale_requests(self):
        p = self.page
        p.evaluate("""() => {
          const original=api;
          api=path=>path.includes('topic_id=901')?new Promise(r=>window.finish=r):original(path);
        }""")
        self.query('901')
        self.query('900')
        self.result.get_by_text('未导入', exact=True).wait_for()
        p.evaluate('data=>finish(data)', snapshot('901'))
        self.assertIn('Moss', self.result.inner_text())
        self.query('901')
        p.evaluate("data=>{state.session.username='other';finish(data)}", snapshot('901'))
        self.assertIn('登录状态已变化', p.inner_text('#view-funds'))
        self.assertFalse(self.result.count())
        for change in [dict(committee_member=False), dict(role='viewer'), dict(auth_method='demo')]:
            self.assertFalse(p.evaluate("""patch=>{
              const s=state.session;
              state.session={...s,...patch};
              SparkFunds.refresh();
              state.session=s;
              return document.querySelector('#view-funds').childElementCount;
            }""", change))
        self.assertTrue(p.evaluate("""() => {
          state.config.team_mode=false;
          state.session={username:'local-admin',role:'administrator'};
          return SparkFunds.available();
        }"""))

    def funds_rows(self):
        task = '跟进付款并核对交易'
        self.web.responses['/api/business-records'] = dict(records=[
            dict(topic_id='900', week='2026-12-23', tasks=[task]),
            dict(topic_id='900', week='2026-12-16', tasks=[task]),
            dict(topic_id='554', title='<img src=x>', week='2026-12-09', tasks=[task]),
            dict(topic_id='111', tasks=['起草付款说明']),
            dict(topic_id='555', tasks=[])])
        self.page.evaluate("""() => {
          state.project_tracking.projects=[
            {topic_id:'111',name:'Map',current_status:'Completion',
             funding:{round_id:'123',approved:{display:'9876 USD'},paid:{display:'16.5 CKB + 55 USDT'}}},
            {topic_id:'900',name:'Moss 数据索引器',current_status:'In-Progress',
             funding:{approved:{display:'10,000 USD',manual:true},paid:{display:'120.00 CKB',conflict:true}}},
            {topic_id:'222',name:'Old',current_status:'Closure',funding:{applicable:false,paid:{}}},
            {topic_id:'333',name:'Map 2',current_status:'In-Progress',funding:{approved:{},paid:{}}}
          ];
          switchView('funds');
        }""")
        self.page.get_by_text('2026-12-23 周').wait_for()
        return self.page.locator('#view-funds .fv-projects tbody > tr:not(.fv-detail)')

    def test_tracking_projection_and_unresolved_reminders_are_independent(self):
        rows = self.funds_rows()
        self.assertEqual(rows.count(), 5)
        moss, missing, closed, old, unknown = rows.all()
        for text in ('#900', '10,000 USD', '手填', '120.00 CKB', '待核', '付款待跟进', '2026-12-23', '2026-12-16'):
            self.assertIn(text, moss.inner_text())
        self.assertIn('#554', missing.inner_text())
        self.assertEqual(missing.inner_text().count('待核'), 2)
        self.assertFalse(missing.locator('img').count())
        self.assertIn('16.5 CKB + 55 USDT', closed.inner_text())
        self.assertIn('与 #123 同轮', closed.inner_text())
        self.assertNotIn('9876', closed.inner_text())
        self.assertNotIn('付款待跟进', closed.inner_text())
        self.assertIn('不适用', old.inner_text())
        self.assertEqual(unknown.inner_text().count('待核'), 2)
        self.assertEqual(self.requests, [])
        for width in (320, 390, 761, 900, 1120, 1366):
            self.page.set_viewport_size(dict(width=width, height=800))
            self.assertTrue(self.page.locator('#view-funds .panel').evaluate(
                'el=>el.scrollWidth<=el.clientWidth+1'), width)
        self.query('Moss')
        self.result.get_by_text('未导入', exact=True).wait_for()
        self.assertIn('10,000 USD', moss.inner_text())
        self.query('map')
        self.assertIn('请选择', self.result.inner_text())
        self.assertEqual(self.requests, [('GET', 'topic_id=900')])
        closed.locator('button.fv-topic').click()
        self.assertEqual(self.page.input_value('#trackingSearch'), '#111')

    def test_search_filters_the_list_and_opens_the_ledger_in_its_row(self):
        rows, p = self.funds_rows(), self.page
        visible = p.locator('#view-funds .fv-projects tbody > tr:not(.fv-detail):visible')
        self.query('moss')
        self.result.get_by_text('未导入', exact=True).wait_for()
        self.assertEqual(visible.count(), 1)
        self.assertIn('10,000 USD', visible.inner_text())
        self.assertTrue(self.result.evaluate("el=>el.closest('tr').previousElementSibling.innerText.includes('#900')"))
        self.assertEqual(self.requests, [('GET', 'topic_id=900')])
        p.locator('#view-funds input').press('Enter')  # Asking again must not close it.
        self.assertTrue(self.result.inner_text())
        p.fill('#view-funds input', 'map')
        self.assertEqual(visible.count(), 2)
        self.assertIn('找到 2 个项目', p.inner_text('#view-funds .fv-tools'))
        p.fill('#view-funds input', '')
        self.assertEqual(visible.count(), 3)  # Finished projects stay folded until asked for.
        p.get_by_role('button', name='显示已结项和已关停 · 2').click()
        self.assertEqual(visible.count(), rows.count())
        self.assertIn('未见立项 · 不适用', rows.filter(has_text='#222').inner_text())

    def test_a_detour_keeps_the_text_the_row_and_its_ledger(self):
        rows, p = self.funds_rows(), self.page
        self.data = snapshot('111')
        p.fill('#view-funds input', 'map')
        rows.filter(has_text='#111').locator('button[aria-expanded]').click()
        self.result.get_by_text('未导入', exact=True).wait_for()
        rows.filter(has_text='#111').locator('button.fv-topic').click()
        self.assertTrue(p.locator('#timelineTrackingPane').is_visible())
        p.click('#nav [data-section="funds"]')
        self.result.get_by_text('未导入', exact=True).wait_for()
        self.assertEqual(p.input_value('#view-funds input'), 'map')
        self.assertTrue(self.result.evaluate("el=>el.closest('tr').previousElementSibling.innerText.includes('#111')"))
        p.evaluate("state.session.username='other';SparkFunds.refresh()")
        self.assertEqual(p.input_value('#view-funds input'), '')
        self.assertFalse(self.result.inner_text())

    def test_inline_ledger_survives_rounding_and_hides_internal_source_codes(self):
        rows = self.funds_rows()
        self.data = snapshot('900', state='matched_offline', review=['grant_conflict'],
                             sources={'project': 1, 'review_project': 1, 'review_issue': 2, 'review_projects': 1,
                                      'review_advances': 3, 'review_recipients': 1, 'review_disposition': 2},
                             approvals=[dict(week=ui.WEEK, round=1, current=True, grant='1200000.12345678', amount='350.6',
                                             paid_ckb='351', rounding_delta_ckb='0.4', unmatched_ckb='0', ref='minutes/1')],
                             proofs=[dict(stale=False, amount='351', kind='payout', network='mainnet', output_index=0,
                                          block_number=1, decision_ref='minutes/1', tx_hash='0x1', asset='CKB')], transactions=[], historical_references=[])
        first = rows.first.locator('button[aria-expanded]')
        first.click()
        self.result.locator('dd').first.wait_for()
        self.assertEqual(first.get_attribute('aria-expanded'), 'true')
        self.assertTrue(self.result.evaluate("el=>el.closest('tr').previousElementSibling.innerText.includes('#900')"))
        for text in ('引用立项额 1,200,000.12345678 CKB', '实付 351 CKB', '取整差额 0.4 CKB', '待核事项 2', '历史依据说明 2', '同轮立项金额不一致'):
            self.assertIn(text, self.result.inner_text())
        self.assertIn('项目跟踪 1', self.result.inner_text())
        self.assertIn(ui.WEEK + ' 周第 1 轮决议', self.result.inner_text())
        for raw in ('review_', 'minutes/', '其他来源'):
            self.assertNotIn(raw, self.result.inner_text())
        self.page.set_viewport_size(dict(width=320, height=750))
        self.assertTrue(self.result.evaluate('el=>el.scrollWidth<=el.clientWidth'))
        first.click()
        self.assertEqual(first.get_attribute('aria-expanded'), 'false')
        self.assertEqual(self.result.inner_text(), '')
        self.assertEqual(self.requests, [('GET', 'topic_id=900')])

    def test_source_is_read_only_even_for_an_authorized_editor(self):
        rows, p = self.funds_rows(), self.page
        self.assertTrue(p.evaluate("""() => {
          state.project_tracking.can_review=true;
          const project=state.project_tracking.projects[1];
          Object.assign(project.funding, {editable:true,version:'one'});
          return canEditFunding(project);
        }"""))
        rows.first.get_by_role('button', name='看来源').click()
        dialog = p.locator('#trackingFunding[open]')
        self.assertIn('来源', dialog.inner_text())
        self.assertIn('只读', dialog.inner_text())
        self.assertFalse(dialog.locator('input,select').count())
        self.assertFalse(dialog.locator('#fundingSave').is_visible())
        self.assertFalse(rows.filter(has_text='#554').get_by_role('button', name='看来源').count())
        p.click('#fundingCancel')
        self.assertTrue(p.locator('#view-funds.active').is_visible())
        self.assertNotIn('/api/project-tracking/funding', self.web.urls)
        p.evaluate("openFunding(state.project_tracking.projects[1])")
        self.assertTrue(dialog.locator('#fundingSave').is_visible())

    def test_reminders_follow_other_members_and_do_not_update_the_agenda(self):
        p, web = self.page, self.web
        funds = p.locator('#view-funds')
        payment = dict(tasks=['跟进付款并核对交易'], topic_id='118', title='River', week=ui.WEEK)
        web.responses['/api/business-records'] = dict(records=[payment], agenda={'week':'obsolete'})
        p.evaluate("state.agenda={week:'current'};switchView('overview')")
        web.empty_liaison()
        self.assertIn('付款提醒 1', p.inner_text('.ct-shortcuts'))
        p.click('#nav [data-section=funds]')
        funds.get_by_text('#118').wait_for()
        self.assertEqual(p.evaluate('[state.records, state.agenda.week]'), [[], 'current'])
        web.responses['/api/business-records'] = dict(records=[])
        p.evaluate("switchView('board');switchView('funds')")
        funds.get_by_text('付款提醒读取于').wait_for()
        self.assertNotIn('#118', funds.inner_text())
        # Voters do not request the liaison summary.
        p.evaluate("state.session.forum_username='voter_b'; switchView('board')")
        web.responses['/api/business-records'] = dict(records=[payment])
        p.click('#nav [data-section=funds]')
        funds.get_by_text('#118').wait_for()
        web.responses['/api/business-records'] = dict(records=[])
        p.click('#nav [data-section=funds]')
        funds.get_by_text('付款提醒读取于').wait_for()
        self.assertNotIn('#118', funds.inner_text())

    def test_reminder_failures_are_distinct_from_empty_and_stale_reads_are_ignored(self):
        self.funds_rows()
        p = self.page
        funds = p.locator('#view-funds')
        update = funds.get_by_role('button', name='更新提醒')
        p.route('**/api/business-records', lambda route: route.abort(), times=1)
        p.evaluate("switchView('board');switchView('funds')")
        funds.get_by_text('付款提醒未能更新').wait_for()
        self.assertIn('#554', funds.inner_text())
        self.web.responses['/api/business-records'] = dict(records=[{}])
        update.click()
        funds.get_by_text('付款提醒未能更新').wait_for()
        self.assertIn('#554', funds.inner_text())
        p.evaluate("""() => {
          const original=api;
          api=path=>{
            api=original;
            return new Promise((resolve,reject)=>window.refuse=reject);
          };
        }""")
        update.click()
        self.web.responses['/api/business-records'] = dict(records=[])
        update.click()
        funds.get_by_text('付款提醒读取于').wait_for()
        p.evaluate("window.refuse(Error('offline'))")
        self.assertNotIn('未能更新', funds.inner_text())
        self.assertNotIn('付款待跟进', funds.inner_text())
        self.assertNotIn('#554', funds.inner_text())
        self.assertIn('10,000 USD', funds.inner_text())

    def test_reminder_refresh_keeps_focus_while_typing_and_rejects_an_old_identity(self):
        p = self.page
        self.funds_rows()
        p.evaluate("""() => {
          api=()=>new Promise(resolve=>window.finishRead=resolve);
          switchView('funds');
        }""")
        p.fill('#view-funds input', 'Ma')
        p.evaluate('finishRead({records:[]})')
        p.get_by_text('付款提醒读取于').wait_for()
        p.keyboard.type('p')
        self.assertEqual(p.input_value('#view-funds input'), 'Map')
        p.evaluate("""() => {
          switchView('funds');
          state.session.forum_username='someone_else';
          finishRead({records:[{topic_id:'777', tasks:['跟进付款并核对交易']}]});
        }""")
        self.assertNotIn('#777', p.inner_text('#view-funds'))
        p.evaluate("switchView('funds')")
        self.assertEqual(p.input_value('#view-funds input'), '')

    def test_closing_finished_rows_also_hides_details_and_search_includes_them(self):
        rows, p = self.funds_rows(), self.page
        p.set_viewport_size(dict(width=390, height=785))
        closed = rows.filter(has_text='#111')
        self.assertFalse(closed.is_visible())
        p.get_by_role('button', name='显示已结项和已关停').click()
        self.data = snapshot('111')
        closed.get_by_role('button', name='查台账').click()
        self.result.get_by_text('未导入', exact=True).wait_for()
        p.get_by_role('button', name='收起已结项和已关停').click()
        self.assertFalse(closed.is_visible())
        self.assertFalse(p.locator('.fv-detail').count())
        p.fill('#view-funds input', 'Map')
        self.assertTrue(closed.is_visible())
        self.assertFalse(p.locator('.fv-past').is_visible())
        self.web.responses['/api/business-records'] = dict(records=[
            dict(topic_id='111', week=ui.WEEK, tasks=['跟进付款并核对交易'])])
        p.fill('#view-funds input', '')
        p.get_by_role('button', name='更新提醒').click()
        closed.get_by_text('付款待跟进').wait_for()
        self.assertTrue(closed.is_visible())

    def test_retry_inline_ledger_after_an_error_does_not_clear_the_filter(self):
        self.funds_rows()
        self.status = 503
        self.query('Moss')
        self.result.get_by_text('未能读取', exact=False).wait_for()
        self.status = 200
        self.page.press('#view-funds input', 'Enter')
        self.result.get_by_text('未导入', exact=True).wait_for()
        self.assertEqual(self.page.input_value('#view-funds input'), 'Moss')
        self.assertEqual(len(self.requests), 2)

    def test_only_visible_matches_can_select_a_project_by_name(self):
        rows, p = self.funds_rows(), self.page
        p.evaluate("""()=>{
          state.board.classified.pending.push({id:902,title:'Moss'});
          SparkFunds.refresh();
        }""")
        self.query('Moss')
        self.result.get_by_text('未导入', exact=True).wait_for()
        self.assertEqual(self.requests, [('GET', 'topic_id=900')])
        self.assertIn('项目跟踪', self.result.inner_text())
        self.assertNotIn('金额待核', self.result.inner_text())
        self.assertTrue(rows.filter(has_text='#900').is_visible())

    def test_unreadable_tracking_is_not_an_empty_list(self):
        self.page.evaluate("""() => {
          state.project_tracking={projects:[],import_errors:[{error:'项目跟踪缓存读取失败'}]};
          SparkFunds.refresh();
        }""")
        self.assertIn('项目跟踪记录读取失败', self.page.inner_text('#view-funds'))

    def test_chain_shortcut_only_navigates_when_integration_is_enabled(self):
        p = self.page
        chain = p.locator('#view-funds').get_by_role('button', name='链上交易检索')
        calls = []
        p.on('request', lambda r: calls.append(r.url) if '/api/chain/' in r.url else None)
        p.evaluate('() => {state.config.notion_enabled=false;SparkFunds.refresh()}')
        self.assertFalse(chain.count())
        p.evaluate('() => {state.config.notion_enabled=true;SparkFunds.refresh()}')
        chain.click()
        self.assertTrue(p.locator('#view-notion.active #scanChainMain').is_visible())
        self.assertTrue(p.evaluate('document.activeElement.id==="scanChainMain"'))
        self.assertEqual(calls, [])
