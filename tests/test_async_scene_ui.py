"""Offline checks of the asynchronous scene control on the real workbench card."""
import unittest
from urllib.parse import parse_qs, urlsplit

from spark_web.execution_scenes import SCENES
import test_live_meeting_frontend as live
from test_execution_scene_ui import review


class AsyncSceneUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()

    def setUp(self):
        self.ui = live.MeetingUI()
        self.addCleanup(self.ui.doCleanups)
        self.ui.setUp()
        self.addCleanup(self.ui.tearDown)
        self.page = self.ui.page
        self.posts, self.prompts = [], []
        self.payload = dict(username=live.LIAISON, number=2, bucket='in_progress', can_vote=False,
                            execution=review('progress'), items=[], votes={}, closed=False,
                            scene_edit=dict(token='scene-2', has_opinions=False))
        self.ui.show(popup=True)
        self.page.route('**/api/meeting-items/opinions*', self.opinions)
        self.page.route('**/api/meeting-items/scene', self.change)
        self.page.route('**/api/business-records', lambda route: route.fulfill(json=dict(
            records=[], agenda=dict(week=live.WEEK, items=dict(in_progress=[
                dict(post_id='32', title='MeterNet', execution=self.payload['execution'])])))))

    def opinions(self, route):
        if parse_qs(urlsplit(route.request.url).query).get('topic_id') != ['32']:
            return route.fallback()
        self.assertEqual(route.request.method, 'GET')
        route.fulfill(json=self.payload)

    def change(self, route):
        request = route.request.post_data_json
        self.posts.append(request)
        self.payload.update(number=3, execution=review(request['review_scene'], manual=True),
                            items=[], votes={}, scene_edit=dict(token='scene-3', has_opinions=False))
        route.fulfill(json=self.payload)

    def open(self):
        self.page.locator('#mi-in_progress [data-topic="32"]').click()
        self.page.locator('.execution-card').wait_for()

    def switch(self, scene, *, accept=True, page=None):
        p = page or self.page
        p.locator('.mi-scene-edit select').select_option(scene)

        def respond(dialog):
            self.prompts.append(dialog.message)
            dialog.accept() if accept else dialog.dismiss()

        p.once('dialog', respond)
        p.locator('.mi-scene-edit button').click()

    def test_liaison_switches_for_all_without_submitting_a_ballot(self):
        self.payload.update(items=[dict(username='hanssen', decision='提醒更新', note='每周更新')],
                            scene_edit=dict(token='scene-2', has_opinions=True))
        self.open()
        p = self.page
        self.assertTrue(p.locator('.mi-scene-edit button').is_disabled())
        self.switch('milestone', accept=False)
        self.assertIn('归档', self.prompts[0])
        self.assertEqual(self.posts, [])
        self.assertEqual(p.locator('.mi-scene-edit select').input_value(), 'progress')
        self.switch('milestone')
        p.get_by_text('已切换至「阶段性交付评审」', exact=True).wait_for()
        self.assertEqual(self.posts, [dict(topic_id='32', week=live.WEEK, number=2, token='scene-2',
                                          review_scene='milestone')])
        self.assertEqual(p.locator('.mi-opinion-buttons button').all_text_contents(), SCENES['milestone'])
        self.assertIn('第 3 轮', p.locator('.mi-opinion-week').inner_text())
        self.assertIn('不计票', p.locator('.mi-preview-hint').inner_text())
        self.assertEqual(p.locator('.mi-save-opinion').inner_text(), '提交留言')
        self.assertNotIn('每周更新', p.locator('.mi-opinion-list').inner_text())
        p.locator('#mi-in_progress').get_by_text('阶段性交付评审').wait_for()

    def test_popup_uses_original_week_and_clears_simulated_funding(self):
        self.payload['execution'] = review('milestone')
        p = self.page
        p.evaluate("""()=>{state.agenda.items.in_progress[0].review_week='2026-12-09';renderMeetingItems()}""")
        self.open()
        with p.context.expect_page() as detached:
            p.locator('#miDetailFloat').click()
        popup = detached.value
        self.addCleanup(popup.close)
        popup.set_viewport_size(dict(width=360, height=680))
        popup.locator('.mi-opinion-buttons').get_by_text('通过评审', exact=True).click()
        popup.locator('.mi-vote-budget').fill('40%')
        self.switch('final', page=popup)
        popup.get_by_text('已切换至「最终交付评审」', exact=True).wait_for()
        self.assertIn('模拟', self.prompts[0])
        self.assertEqual(self.posts[0]['week'], '2026-12-09')
        self.assertEqual(popup.locator('.mi-vote-budget').input_value(), '')
        self.assertEqual(popup.locator('.mi-opinion-buttons button').all_text_contents(), SCENES['final'])
        self.assertTrue(popup.locator('.mi-scene-edit').evaluate('e=>e.scrollWidth<=e.clientWidth+1'))

    def test_draft_and_active_voice_prevent_switching(self):
        self.open()
        find = self.page.locator
        find('.mi-own-opinion').fill('保留这段未提交意见')
        find('.mi-scene-edit select').select_option('final')
        find('.mi-scene-edit button').click()
        self.assertIn('未提交', find('.mi-scene-hint').inner_text())
        self.assertEqual(find('.mi-own-opinion').input_value(), '保留这段未提交意见')
        find('.mi-own-opinion').fill('')
        self.page.evaluate('fixture.speech=true')
        find('.mi-scene-edit button').click()
        self.assertIn('语音输入', find('.mi-scene-hint').inner_text())
        self.assertEqual(self.posts, [])

    def test_inflight_change_cannot_overwrite_the_next_card(self):
        p = self.page
        pending = []
        p.route('**/api/meeting-items/scene', lambda route: pending.append(route))
        self.open()
        self.switch('milestone')
        p.get_by_text('正在切换…', exact=True).wait_for()
        self.assertTrue(p.locator('.mi-scene-edit button').is_disabled())
        self.assertTrue(p.locator('.mi-own-opinion').is_disabled())
        p.locator('#mi-pending [data-topic="11"]').click()
        p.locator('.mi-own-opinion').fill('下一个提案的意见')
        self.change(pending.pop())
        p.locator('#mi-in_progress').get_by_text('阶段性交付评审').wait_for()
        self.assertEqual(p.locator('#miDetailBody').get_attribute('data-topic'), '11')
        self.assertEqual(p.locator('.mi-own-opinion').input_value(), '下一个提案的意见')
        self.assertEqual(p.locator('.mi-scene-edit').count(), 0)

    def test_conflict_requires_refresh_and_blocked_cards_show_reason_only(self):
        p = self.page
        p.route('**/api/meeting-items/scene', lambda r: r.fulfill(status=409, json={'error': '意见已变更'}))
        self.open()
        self.switch('final')
        p.get_by_text('意见已变更', exact=False).wait_for()
        self.assertTrue(p.locator('.mi-scene-edit button').is_disabled())
        self.payload['scene_edit'] = dict(blocked='已有决议，请前往会议纪要核对。')
        p.locator('.mi-reload-opinions').click()
        p.get_by_text('已有决议，请前往会议纪要核对。', exact=True).wait_for()
        self.assertEqual(p.locator('.mi-scene-edit').count(), 0)
        self.payload.pop('scene_edit')
        p.locator('.mi-reload-opinions').click()
        p.locator('.mi-scene-hint').wait_for(state='detached')
        self.assertEqual(p.locator('.mi-scene-edit').count(), 0)
        self.assertEqual(p.locator('.mi-opinion-buttons button').all_text_contents(), SCENES['progress'])

    def test_stale_note_survives_conflict_and_requires_an_explicit_choice_after_reload(self):
        page = self.page
        self.payload.update(username='hanssen', can_vote=True, material='first', execution=review('milestone'),
                            items=[dict(username='hanssen', decision='通过评审', review_scene='milestone',
                                        budget='30%', note='原文')])
        def reject(route):
            if route.request.method != 'POST':
                return route.fallback()
            self.posts.append(route.request.post_data_json)
            route.fulfill(status=409, json={'error':'本人意见已变化，刷新意见后核对。'})
        page.route('**/api/meeting-items/opinions*', reject)
        self.open()
        note = page.locator('.mi-own-opinion')
        submit = page.locator('.mi-save-opinion')
        note.fill('本地修改')
        self.payload.update(material='second', items=[
            dict(username='hanssen', decision='待补充说明', review_scene='milestone', note='另一端已改')])
        submit.click()
        page.locator('.mi-opinion-notice').filter(has_text='本人意见已变化').wait_for()
        self.assertEqual(self.posts[0]['material'], 'first')
        self.assertEqual(note.input_value(), '本地修改')
        page.locator('.mi-reload-opinions').click()
        conflict = page.locator('.mi-opinion-conflict')
        conflict.filter(has_text='另一端已改').wait_for()
        self.assertTrue(submit.is_disabled())
        self.assertEqual(note.input_value(), '本地修改')
        self.assertEqual(page.locator('.mi-vote-budget').input_value(), '30%')
        note.fill('本地继续修改')
        page.locator('.mi-reload-opinions').click()
        page.wait_for_function("!document.querySelector('.mi-reload-opinions').disabled")
        self.assertTrue(submit.is_disabled())
        page.once('dialog', lambda dialog:dialog.accept())  # Both pages changed the note.
        page.locator('.mi-keep-local').click()
        self.assertTrue(submit.is_enabled())
        self.assertTrue(page.locator('.mi-vote-budget').is_hidden())
        self.assertEqual(page.locator('.mi-opinion-buttons [aria-pressed=true]').inner_text(), '待补充说明')
        self.assertEqual(len(self.posts), 1)
        submit.click()
        page.locator('.mi-opinion-notice').filter(has_text='本人意见已变化').wait_for()
        self.assertEqual(self.posts[1]['material'], 'second')
        self.payload['material'] = 'third'
        page.locator('.mi-reload-opinions').click()
        page.once('dialog', lambda dialog:dialog.accept())
        page.locator('.mi-use-latest').click()
        self.assertEqual(note.input_value(), '另一端已改')
        self.assertTrue(conflict.is_hidden())
        self.assertTrue(page.locator('.mi-vote-budget').is_hidden())
        self.assertFalse(page.evaluate('meetingOpinionEdits.size'))
        self.assertEqual(len(self.posts), 2)

    def test_previous_opinion_is_visible_but_copy_only_stages_the_note(self):
        # Same sequence as CellCat #20 -> #23, with an isolated member editor.
        member = 'zz_tovarishch'
        note = '模拟留言，等待核实 M4'
        prior = dict(username=member, updated_at='2026-12-29T06:22:56Z',
                     decision='提醒更新', note=note, needs_review=True, basis=dict(floor=20))
        self.payload.update(username=member, can_vote=True, material='second', execution=review('final'),
                            number=5, period_reviewers=1, pending_reviewers=[member],
                            materials=dict(latest_floor=23, basis_floor=23),
                            period_reviews=[dict(number=4, reason='调整事项', items=[prior])])
        self.payload.pop('scene_edit')
        self.open()
        page = self.page
        block = page.locator('.mi-period')
        block.filter(has_text='原依据 #20').wait_for()
        self.assertIn('1 人待复核', block.inner_text())
        self.assertIn(note, block.inner_text())
        self.assertNotIn(note, page.locator('.mi-opinion-list').inner_text())
        block.locator('button').click()
        self.assertEqual(page.locator('.mi-own-opinion').input_value(), note)
        self.assertFalse(page.locator('.mi-opinion-buttons [aria-pressed=true]').count())
        self.assertIn('尚未提交', page.locator('.mi-opinion-status').inner_text())
        self.assertEqual(self.posts, [])
