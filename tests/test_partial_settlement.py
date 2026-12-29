"""MeterNet regression. Original amounts are USD at the locked grant rate."""
import unittest

from spark_web import execution_decisions, execution_funds, execution_replies, meeting_agenda
import test_execution_scene_ui as scene
import test_live_meeting_frontend as live

PARTIAL = '部分通过并结项'
TERMS = dict(grant_usd='680', grant_ckb='580700', paid_ckb='348420', reserved_ckb='0',
             grant_source='https://talk.nervos.org/t/11041/4')
ROW = dict(review_scene='final', decision=PARTIAL, phase='in_progress', budget='192',
           note='验证不足，仅认可技术部分', settlement_basis='total', settlement_input='600',
           settlement_status='approved', settlement_condition='none', **TERMS)


class Calculation(unittest.TestCase):
    def test_modes_agree_and_receipt_is_separate(self):
        for mode, raw in [('total', '600'), ('cut', '80.00'), ('add', '192')]:
            row = execution_decisions.check_record(dict(ROW, settlement_basis=mode, settlement_input=raw))
            self.assertEqual(row['payout_ckb'], '163962.35294117')
            self.assertEqual(row['budget'], '192')
            public = execution_replies.settlement_balance(row)
            self.assertIn('512,382.35294117 CKB', public)
            self.assertIn('68,317.64705883 CKB', public)
            self.assertNotIn('has been disbursed', public)
            reply = execution_replies.fixed_decision(row, row, 'en')
            self.assertIn('192 USD', reply)
            self.assertNotIn('600 USD', reply)

    def test_reject_transposed_amount_double_count_and_completion_before_conditions(self):
        for change in [dict(budget='600'), dict(budget='190'), dict(reserved_ckb='20000'),
                       dict(settlement_condition='before'), dict(settlement_condition='after'),
                       dict(settlement_input='60%'), dict(settlement_basis='unknown'),
                       dict(settlement_input='680', budget='272'), dict(settlement_input='407'),
                       dict(settlement_status='paid')]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                execution_decisions.check_record(dict(ROW, **change))
        corrected = execution_decisions.check_record(dict(ROW, settlement_condition='after', follow_up='修正 H3 记录'))
        reply = execution_replies.fixed_decision(corrected, corrected, 'en')
        self.assertIn('report corrections', reply)
        self.assertNotIn('No further work', reply)

    def test_reserve_and_rounding(self):
        row = execution_decisions.check_record(dict(ROW, reserved_ckb='58070', budget='124'))
        self.assertEqual(row['payout_ckb'], '105892.35294117')
        row = execution_decisions.check_record(dict(ROW, paid_ckb='348420.00000001'))
        self.assertEqual(row['payout_ckb'], '163962.35294117')
        legacy = {k:v for k,v in ROW.items() if not k.startswith('settlement_')}
        self.assertEqual(execution_decisions.check_record(legacy)['payout_ckb'], row['payout_ckb'])

    def test_legacy_suggestion_and_cumulative_are_not_the_same(self):
        opinions = [dict(username=name, budget='600', decision=PARTIAL, review_scene='final')
                    for name in ('hanssen', 'zz_tovarishch')]
        self.assertEqual(meeting_agenda.ballot_summary(opinions)['suggested_budget_basis'], 'legacy')
        opinions[0]['budget_basis'] = 'total'
        self.assertTrue(meeting_agenda.ballot_summary(opinions)['budget_conflict'])


class Editor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        self.ui = live.MeetingUI()
        self.addCleanup(self.ui.doCleanups)
        self.ui.setUp()
        self.addCleanup(self.ui.tearDown)
        self.p = self.ui.page
        self.p.add_script_tag(path=live.STATIC / 'partial_settlement.js')
        self.info = dict(scene.review('final'), **TERMS, partial_settlement=True)

    def edit(self, **kwargs):
        row = dict(key='11041-4', topic_id='11041', phase='in_progress', project='MeterNet',
                   source='manual', execution=self.info)
        row.update(kwargs)
        self.p.evaluate("""row=>{
          window.saved=null;
          MinutesTable.editResolution(row,{context:{items:[]},onSave: async data=>window.saved=data});
        }""", row)
        return self.p.locator('.wm-dialog')

    def test_three_input_modes_precision_and_reopen(self):
        self.p.set_viewport_size({'width':360,'height':740})
        d = self.edit()
        d.locator('.wm-decision').select_option(PARTIAL)
        d.locator('.wm-budget').fill('600')
        self.assertIn('163,962.35294117 CKB', d.locator('.partial-box').inner_text())
        for mode, amount in [('add', '192'), ('cut', '80'), ('total', '600')]:
            d.locator('.partial-mode').select_option(mode)
            self.assertEqual(d.locator('.wm-budget').input_value(), amount)
        self.assertTrue(d.locator('.wm-paid-ckb').is_hidden())
        d.locator('.partial-proof summary').click()
        self.assertFalse(d.locator('.wm-paid-ckb').is_editable())
        self.assertTrue(d.locator('.wm-dialog-body').evaluate('el=>el.scrollWidth<=el.clientWidth+1'))
        d.locator('.wm-note').fill(ROW['note'])
        d.locator('.wm-save').click()
        # The close event removes the previous editor asynchronously.
        d.wait_for(state='detached')
        saved = self.p.evaluate('window.saved')
        self.assertEqual((saved['budget'],saved['settlement_basis'],saved['settlement_input']), ('192','total','600'))
        checked = execution_decisions.check_record(dict(saved, phase='in_progress'))
        self.assertEqual(checked['payout_ckb'], '163962.35294117')
        d = self.edit(**saved)
        self.assertEqual(d.locator('.wm-budget').input_value(), '600')
        self.assertEqual(d.locator('.partial-mode').input_value(), 'total')

    def test_legacy_budget_uses_incremental_and_can_correct_without_autosave(self):
        d = self.edit(**{k:v for k,v in ROW.items() if not k.startswith('settlement_')})
        self.assertEqual(d.locator('.partial-mode').input_value(), 'add')
        self.assertIn('旧决议未单独记录补正时间', d.inner_text())
        d.locator('.wm-budget').fill('600')
        self.assertIn('272',d.locator('.partial-error').first.inner_text())
        d.locator('.partial-fix').click()
        self.assertEqual(d.locator('.partial-mode').input_value(),'total')
        d.locator('.partial-timing').select_option('before')
        d.locator('.wm-save').click()
        self.assertIsNone(self.p.evaluate('window.saved'))
        d.locator('.partial-timing').select_option('after')
        self.assertIn('报告补正不作为付款条件', d.inner_text())
        self.assertTrue(d.locator('.wm-follow-up').evaluate('e => e.required'))
        d.locator('.wm-follow-up').fill('请修正 H3 并补充资金使用明细')
        d.locator('.wm-save').click()
        saved = self.p.evaluate('window.saved')
        self.assertEqual((saved['budget'],saved['settlement_condition']), ('192','after'))

    def test_proposal_typed_at_origin(self):
        u,p = self.ui,self.p
        u.queue[0]['execution'] = self.info
        u.room.update(member='hanssen', majority='', busy=[], missing=[])
        captures = []
        def capture(route):
            if route.request.method!='POST':
                return route.fallback()
            post=route.request.post_data_json
            captures.append(post)
            route.fulfill(json=dict(**u.queue[0], week=live.WEEK, username='hanssen',
                        items=[dict(username='hanssen', note='', decision=PARTIAL, review_scene='final',
                                    budget='600',budget_basis='total')],votes={},can_vote=True))
        p.route('**/api/meeting-items/opinions*', capture)
        u.start()
        u.show()
        p.locator('#liveEnter').click()
        p.locator('.mi-opinion-buttons button').get_by_text(PARTIAL).click()
        p.locator('.mi-vote-budget').fill('600')
        self.assertIn('163,962.35294117',p.locator('.mi-opinions .partial-box').inner_text())
        p.locator('.mi-save-opinion').click()
        p.get_by_text('已提交',exact=True).wait_for()
        self.assertEqual((captures[0]['budget'],captures[0]['budget_basis']),('600','total'))
