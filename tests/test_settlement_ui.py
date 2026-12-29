"""Exercise the same final-payment controls in the weekly editor and host dialog."""
import unittest

import test_execution_scene_ui as scene
import test_live_meeting_frontend as live

TX = '0x' + '8f99' * 16
LINK = 'https://explorer.nervos.org/en/transaction/' + TX


class FinalPaymentUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        self.ui = u = live.MeetingUI()
        self.addCleanup(u.doCleanups)
        u.setUp()
        self.addCleanup(u.tearDown)
        self.page = u.page
        self.row = dict(key='10644-1', topic_id='10644', phase='in_progress', project='Tranfr',
                        review_scene='final', decision='通过并结项', funding_action='all',
                        source='manual', grant_usd='1000', grant_ckb='697634',
                        paid_ckb='139527', reserved_ckb='0', payout_ckb='558107',
                        grant_source='立项决议', execution=scene.review('final'))

    def edit(self, **fields):
        self.page.evaluate("""row=>{
          window.saved=null;
          MinutesTable.editResolution(row,{context:{items:[]},onSave:async data=>window.saved=data});
        }""", {**self.row, **fields})
        return self.page.locator('.wm-dialog')

    def test_legacy_receipt_display_and_roundtrip_without_converting_it_to_manual_data(self):
        p = self.page
        note = '成功结项，80%的剩余资助已拨付，金额 558,107 CKB，交易链接 ' + LINK
        receipt = dict(amount='558107', tx_hash=TX, currency='CKB', percent='80%')
        p.evaluate("""row=>{
            const table=document.createElement('div');
            document.body.prepend(table);
            MinutesTable.render(table, {rows:[row]}, [], {results:new Map(),selected:new Set()});
        }""", dict(self.row, note=note, settlement_receipt=receipt))
        cell = p.locator('.wm-row .wm-choice')
        self.assertIn('尾款已付 · 558107 CKB', cell.inner_text())
        self.assertNotIn('全部未批余额', cell.inner_text())
        self.assertEqual(cell.locator('a').get_attribute('href'), LINK.replace('/en/', '/'))
        d = self.edit(note=note, settlement_receipt=receipt)
        self.assertEqual(d.locator('.wm-settlement-status').input_value(), '')
        self.assertTrue(d.locator('.wm-settlement-tx').is_hidden())
        self.assertNotIn('新增批准', d.locator('.execution-preview').inner_text())
        d.locator('.wm-save').click()
        saved = p.evaluate('window.saved')
        self.assertEqual(saved['note'], note)
        self.assertFalse(any(k.startswith('settlement_') for k in saved))

    def test_explicit_settlement_checks_amount_and_receipt_before_save(self):
        p = self.page
        p.set_viewport_size({'width':360, 'height':740})
        d = self.edit()
        d.locator('.wm-settlement-status').select_option('paid')
        amount = d.locator('.wm-settlement-ckb')
        tx = d.locator('.wm-settlement-tx')
        save = d.locator('.wm-save')
        error = d.locator('.wm-footer [role=alert]')
        self.assertIn('尾款前已发放', d.inner_text())
        self.assertIn('不会转账', d.inner_text())
        for invalid in ('', '0', '55,8107', '558107.00000001', '558106'):
            amount.fill(invalid)
            save.click()
            self.assertIn('实付', error.inner_text())
        amount.fill('558,107')
        for invalid in ('', TX[:-1], LINK.replace('explorer.nervos.org','example.org')):
            tx.fill(invalid)
            save.click()
            self.assertIn('交易', error.inner_text())
        self.assertIsNone(p.evaluate('window.saved'))
        tx.fill(LINK)
        self.assertTrue(d.locator('.wm-dialog-body').evaluate('d=>d.scrollWidth<=d.clientWidth+1'))
        save.click()
        result = p.evaluate('window.saved')
        self.assertEqual((result['settlement_status'],result['settlement_ckb'],result['settlement_tx']),
                         ('paid','558,107',LINK))
        self.assertEqual(result['paid_ckb'], '139527')

    def test_change_payment_or_review_clears_previous_transaction(self):
        p = self.page
        paid = dict(settlement_status='paid', settlement_ckb='558107', settlement_tx=TX)
        d = self.edit(**paid)
        self.assertEqual(d.locator('.wm-settlement-tx').input_value(), TX)
        d.locator('.wm-settlement-status').select_option('approved')
        self.assertTrue(d.locator('.wm-settlement-tx').is_hidden())
        d.locator('.wm-save').click()
        result = p.evaluate('window.saved')
        self.assertEqual([result[k] for k in paid], ['approved','',''])
        d = self.edit(**paid)
        d.locator('.wm-decision').select_option('部分通过并结项')
        self.assertEqual(d.locator('.wm-settlement-status').input_value(), '')
        d.locator('.wm-settlement-status').select_option('paid')
        self.assertEqual(d.locator('.wm-settlement-tx').input_value(), '')
        d.locator('.wm-review-scene').select_option('milestone')
        d.locator('.wm-decision').select_option('通过评审')
        self.assertTrue(d.locator('.wm-settlement-status').is_hidden())
        d.locator('.wm-save').click()
        result = p.evaluate('window.saved')
        self.assertFalse(any(result.get(k) for k in paid))

    def test_host_partial_settlement_keeps_original_grant_as_its_base(self):
        p, u = self.page, self.ui
        u.room.update(majority='部分通过并结项', busy=[], missing=[])
        u.queue[0]['execution'] = scene.review('final')
        u.show()
        p.locator('#liveEnter').click()
        u.step('next')
        d = p.locator('.live-dialog')
        d.locator('[name=decision]').select_option('部分通过并结项')
        d.locator('[name=budget]').fill('20%')
        d.locator('[name=note]').fill('已完成文档，暂未交付演示。')
        d.locator('[name=settlement_status]').select_option('paid')
        d.locator('[name=settlement_ckb]').fill('100000.00')
        d.locator('[name=settlement_tx]').fill(TX)
        d.locator('[name=settlement_tx]').press('Enter')
        self.assertFalse(any(x['action']=='next' for x in u.calls))
        d.locator('[type=submit]').click()
        p.wait_for_function("fixture.session.current.topic_id==='11'")
        body = next(x for x in u.calls if x['action']=='next')
        self.assertEqual((body['funding_action'],body['budget'],body['paid_ckb']), ('approve','20%','300000'))
        self.assertEqual((body['settlement_status'],body['settlement_ckb'],body['settlement_tx']),
                         ('paid','100000.00',TX))


class FinalPaymentHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_unified_minutes_ui as weekly
        cls.addClassCleanup(weekly.WeeklyPage.doClassCleanups)
        weekly.WeeklyPage.setUpClass()

    def test_payment_edit_roundtrip_against_weekly_endpoint(self):
        from unittest.mock import patch
        import test_unified_minutes_ui as weekly
        from spark_web import weekly_roster
        ui = weekly.WeeklyPage()
        self.addCleanup(ui.doCleanups)
        ui.setUp()
        self.addCleanup(ui.tearDown)
        fixture, p, api = ui.fixture, ui.page, weekly.api
        self.enterContext(patch.object(api.server.legacy, 'save_data', side_effect=fixture.app.data.update))
        with fixture.store.transaction() as conn:
            api.agenda_rounds.sync(conn, api.WEEK, {'530':dict(title='Tranfr', bucket='in_progress')},
                                   [], api.server.utcnow())
            weekly_roster.capture(conn, api.WEEK, classified={'in_progress':[dict(id='530', title='Tranfr')]})
        p.locator('#weeklyRefresh').click()
        row = ui.row('Tranfr')
        row.locator('.wm-edit').click()
        if p.locator('.execution-upgrade').count():
            p.locator('.execution-upgrade').click()
        p.locator('.wm-review-scene').select_option('final')
        p.locator('.wm-decision').select_option('通过并结项')
        p.locator('.wm-settlement-status').select_option('paid')
        for key, value in {'grant-usd':'1000', 'grant-ckb':'697634', 'paid-ckb':'139527',
                           'reserved-ckb':'0', 'grant-source':'立项第 3 楼', 'checklist':'已通过验收',
                           'settlement-tx':LINK, 'settlement-ckb':'558,107'}.items():
            p.locator('.wm-' + key).fill(value)
        p.locator('.wm-save').click()
        ui.confirm_offline_payment('558107')
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertIn('尾款已付', row.inner_text())
        self.assertEqual(fixture.rows()['530']['settlement_receipt']['tx_hash'], TX)
        row.locator('.wm-edit').click()
        self.assertEqual(p.locator('.wm-settlement-ckb').input_value(), '558107')
        self.assertEqual(p.locator('.wm-settlement-tx').input_value(), TX)
        p.locator('.wm-settlement-status').select_option('approved')
        p.locator('.wm-save').click()
        p.locator('.wm-dialog').wait_for(state='detached')
        self.assertIn('批准全部尾款', row.inner_text())
        stored = fixture.rows()['530']
        self.assertEqual(stored['settlement_status'], 'approved')
        for key in ('settlement_receipt', 'settlement_tx', 'settlement_ckb'):
            self.assertFalse(stored.get(key))
