"""Upgrade two saved material periods. Exercise local HTTP, SQLite and the MCP projection."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import test_review_calendar as calendar
from spark_web import agenda_rounds, legacy, mcp_tools, mcp_weekly, review_calendar, server, storage

A, B = calendar.A, calendar.B
TOPIC = '11041'
PARTIAL = '部分通过并结项'
URL = '/api/review-reconcile'
PREVIEW = URL + '?week=' + B
TUE = '2026-12-22T02:43:26+00:00'
WED = '2026-12-23T03:01:57+00:00'


class Reconciliation(TestCase):
    def setUp(self):
        f = self.fixture = calendar.Calendar()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.call, self.store = f.call, f.app.store
        self.manual = f.app.data['meetings']
        self.enterContext(patch.object(legacy, 'save_data', side_effect=f.app.data.update))
        self.enterContext(patch.object(storage, 'utcnow', side_effect=lambda: f.when))
        self.signals = {w: dict(scene='final', request_floor='19', request_hash='a'*64,
                                request_summary='Final installment', needs_reply=True) for w in (A, B)}
        self.enterContext(patch.object(server.execution_signals, 'describe',
                                       side_effect=lambda c, topic, week, **kw: self.signals.get(week, {})))

    def _vote(self, week, username, note, choice=PARTIAL, amount='', basis=''):
        self.store.save_meeting_opinion(TOPIC, week, username, choice, note, review_scene='final',
                                        budget=amount, budget_basis=basis)

    def _seed(self, *, manual=False, second='hanssen', choice=PARTIAL, revised=False):
        """Simulate the old version which had no shared calendar or routing keys."""
        f = self.fixture
        f.when = TUE
        self._vote(A, 'zz_tovarishch', '认可技术交付部分', amount='600')
        if manual:
            resolution = dict(
                project='MeterNet', round='1', weekly_phase='in_progress', review_scene='final',
                main_post_url='https://talk.nervos.org/t/11041', request_floor='19', request_hash='a'*64,
                decision=PARTIAL, budget='192', note='核定 600 美元，已付 408 美元，本次补发 192 美元。',
                grant_usd='680', grant_ckb='580700', paid_ckb='348420', reserved_ckb='0',
                grant_source='https://talk.nervos.org/t/11041/4', funding_action='approve',
                settlement_status='approved', notice_format='short', payout_ckb='163962.35294117')
            self.manual.append(dict(id='original', date='2026-12-22', title='原期决议', resolutions=[resolution]))
        with self.store.transaction() as c:
            c.execute('DELETE FROM meta WHERE key=?', (review_calendar.EVENT+A,))
        f.when = WED
        if revised:
            f.card['latest_hash'] = 'edited-last-post'
        f.sync()
        if second:
            self._vote(B, second, '周三新增意见', choice)
        with self.store.transaction() as c:
            c.execute('DELETE FROM meta WHERE key IN (?,?)', (review_calendar.EVENT+B, review_calendar.LINKS+B))

    def raw(self):
        with self.store.read_snapshot() as c:
            return [tuple(r) for r in c.execute('SELECT * FROM meeting_opinions ORDER BY week,username')]

    def item(self, value=None):
        result = self.call(PREVIEW) if value is None else value
        self.assertEqual((result['previous'], result['week']), (A, B))
        return next(r for r in result['items'] if r['topic_id'] == TOPIC)

    @staticmethod
    def command(item, action='merge'):
        return dict(week=B, topic_id=TOPIC, action=action, revision=item['revision'])

    def change(self, item, action='merge'):
        self.assertTrue(item['can_'+action], item.get('reason'))
        return self.item(self.call(URL, self.command(item, action)))

    def row(self, week):
        group = next(w for w in self.call('/api/business-records')['weeks'] if w['week'] == week)
        row, = [r for r in group['rows'] if r['topic_id'] == TOPIC and not r['past_round']]
        return row

    def test_two_actual_submissions_preserve_original_rows_and_count_once_across_surfaces(self):
        self._seed()
        before = self.raw()
        item = self.item()
        self.assertEqual([p['week'] for p in item['periods']], [A, B])
        self.assertEqual([p['opinions'][0]['updated_at'] for p in item['periods']], [TUE, WED])
        self.assertEqual(self.item()['revision'], item['revision'])
        self.assertEqual(before, self.raw())
        self.change(item)
        self.call(URL, self.command(item), code=409)
        for _ in range(2):
            self.assertEqual(self.fixture.sync()['items']['in_progress'][0]['review_week'], A)
        self.assertEqual(before, self.raw())
        with self.store.read_snapshot() as c:
            self.assertEqual(review_calendar.routes(c, B)[TOPIC]['week'], A)
            self.assertFalse(agenda_rounds.effective(c, TOPIC, B))
            actual = agenda_rounds.effective(c, TOPIC, A)
            self.assertEqual(sorted(v['updated_at'] for v in actual), [TUE, WED])
            obj = mcp_tools.context(c, TOPIC, B, mcp_tools.board(c))
            self.assertEqual((obj['week'], obj['material_week'], len(obj['opinions'])), (A, B, 2))
            self.assertEqual(obj['votes'], {PARTIAL: 2})
            first, = mcp_weekly.rows(c, A, TOPIC)['items']
            second, = mcp_weekly.rows(c, B, TOPIC)['items']
            self.assertEqual((first['opinion_count'], second['opinion_count']), (2, 0))
            self.assertEqual(second['continuation_week'], A)
        session = dict(forum_username='xingtianchunyan', csrf_token='test')
        panel = server._review_panel(session)
        self.assertEqual(panel['projects'][0]['review_week'], A)
        detail = server._proposal_detail(session, TOPIC)
        self.assertEqual((detail['week'], len(detail['opinions'])), (A, 2))
        later = self.row(B)
        self.assertEqual(later['continuation_week'], A)
        self.assertFalse(later['selectable'] or later['confirmable'] or later['needs_reply'])
        self.call('/api/meeting-items/opinions',
                  dict(week=B, topic_id=TOPIC, number=2, decision='', note='旧页面'), code=409)
        self.change(self.item(), 'undo')
        self.assertEqual(before, self.raw())
        with self.store.read_snapshot() as c:
            self.assertFalse(review_calendar.routes(c, B).get(TOPIC, {}).get('week'))
            for week, at in [(A, TUE), (B, WED)]:
                opinion, = agenda_rounds.effective(c, TOPIC, week)
                self.assertEqual(opinion['updated_at'], at)

    def test_original_manual_amount_is_neither_replaced_nor_approved_twice(self):
        self._seed(manual=True)
        self.assertTrue(self.row(A)['selectable'])
        original = deepcopy(self.manual)
        item = self.item()
        self.assertEqual(item['periods'][0]['budget'], '192')
        self.assertEqual(item['periods'][0]['opinions'][0]['budget'], '600')
        merged = self.change(item)
        self.assertTrue(merged['review_required'])
        row = self.row(A)
        self.assertFalse(row['selectable'] or row['confirmable'])
        self.assertEqual((row['decision'], row['budget'], row['payout_ckb']), (PARTIAL, '192', '163962.35294117'))
        self.assertFalse(self.row(B)['selectable'])
        checked = self.change(merged, 'review')
        self.assertFalse(checked['review_required'])
        self.assertTrue(self.row(A)['selectable'])
        self.assertEqual(self.row(A)['budget'], '192')
        self.assertFalse(self.row(B)['selectable'])
        self.change(checked, 'undo')
        self.assertEqual(self.manual, original)
        self.assertEqual(self.row(A)['budget'], '192')
        self.assertFalse(self.store.query('SELECT id FROM review_drafts'))
        history = self.store.query("SELECT action FROM audit_events WHERE target=? "
                                   "AND action GLOB 'review_reconcile_*' ORDER BY id", (TOPIC,))
        self.assertEqual([r['action'] for r in history], ['review_reconcile_merge',
                                                         'review_reconcile_review', 'review_reconcile_undo'])

    def test_draft_created_after_recheck_prevents_undo(self):
        self._seed(manual=True)
        merged = self.change(self.item())

        def draft(week):
            return self.store.save_review_draft(TOPIC, 'MeterNet', '', '结项回复', '核对后补发', reply_week=week)

        for week in (A, B):
            with self.assertRaises(storage.ReviewConflict):
                draft(week)
        reviewed = self.change(merged, 'review')
        draft_id = draft(A)
        self.call(URL, self.command(reviewed, 'undo'), code=409)
        self.assertFalse(self.item()['can_undo'])
        self.assertEqual(self.store.review_draft(draft_id)['reply_week'], A)

    def test_meeting_started_after_preview_invalidates_the_merge(self):
        self._seed()
        before = self.item()
        self.assertTrue(before['can_merge'])
        self.call('/api/live-meeting', dict(action='start'))
        self.call(URL, self.command(before), code=409)
        self.assertFalse(self.item()['can_merge'])

    def test_reopening_owner_meeting_cannot_archive_the_merged_ballots(self):
        self._seed()
        self.change(self.item())
        self.call('/api/meeting-items/restart', dict(week=B, topic_id=TOPIC,
                  token=self.store.agenda_context(TOPIC, B)['token']), code=409)
        path = '/api/live-meeting'
        room = self.call(path, dict(action='start', review_week=A))
        self.call(path, dict(action='scene', session_id=room['session_id'], token=room['token'],
                             revision=room['revision'], review_scene='progress'), code=409)
        with self.store.read_snapshot() as c:
            self.assertEqual(review_calendar.routes(c, B)[TOPIC]['week'], A)
            self.assertEqual(len(agenda_rounds.effective(c, TOPIC, A)), 2)

    def test_relinking_an_unrelated_resolution_cannot_bypass_review(self):
        self._seed(manual=True)
        self.change(self.item())
        self.call('/api/legacy/section', dict(section='meetings', value=[]), code=409)
        original = self.row(A)
        self.call('/api/weekly-minutes/edit', dict(week=A, key=original['key'], revision=original['revision'],
                                                   budget='600'), code=409)
        for week, number in ((A, '1'), (B, '2')):
            source = 'https://talk.nervos.org/t/11999'
            self.manual.append(dict(id='other-'+week, date=week, title='其他提案', resolutions=[
                dict(project='另一项目', round=number, decision='拒绝', main_post_url=source)]))
            group = next(w for w in self.call('/api/business-records')['weeks'] if w['week'] == week)
            row = next(r for r in group['rows'] if r['topic_id'] == '11999')
            self.call('/api/weekly-minutes/edit', dict(week=week, key=row['key'], revision=row['revision'],
                                                       main_post_url='https://talk.nervos.org/t/'+TOPIC), code=409)
            self.assertEqual(self.manual[-1]['resolutions'][0]['main_post_url'], source)

    def test_same_voter_uses_latest_position_without_creating_a_majority(self):
        self._seed(second='zz_tovarishch', choice='待补充说明')
        before = self.raw()
        self.change(self.item())
        with self.store.read_snapshot() as c:
            vote, = agenda_rounds.effective(c, TOPIC, A)
            self.assertEqual((vote['decision'], vote['updated_at']), ('待补充说明', WED))
            self.assertFalse(vote.get('budget'))
            self.assertFalse(agenda_rounds.effective(c, TOPIC, B))
        self.assertFalse(self.row(A)['majority'])
        self.assertEqual(before, self.raw())

    def test_later_note_is_not_an_implicit_retraction(self):
        self._seed(second='zz_tovarishch', choice='')
        self.assertFalse(self.item()['can_merge'])

    def test_simultaneous_conflicting_ballots_need_human_review(self):
        self._seed(second='zz_tovarishch', choice='待补充说明')
        self._vote(A, 'zz_tovarishch', '同一时刻的原期意见', amount='600', basis='total')
        self.assertFalse(self.item()['can_merge'])

    def test_new_material_after_merge_starts_an_independent_round(self):
        self._seed(manual=True)
        merged = self.change(self.item())
        self.fixture.when = '2026-12-23T04:01:57+00:00'
        self.fixture.card.update(latest_op_floor=24, latest_hash='new-material')
        self.assertNotIn('review_week', self.fixture.sync()['items']['in_progress'][0])
        with self.store.read_snapshot() as c:
            self.assertEqual(len(agenda_rounds.effective(c, TOPIC, A)), 2)
            self.assertFalse(agenda_rounds.effective(c, TOPIC, B))
        self.call(URL, self.command(merged, 'review'), code=409)
        visible = self.item()
        self.assertFalse(visible['can_undo'])
        self.assertTrue(visible['review_required'])
        supplement = visible['periods'][1]
        self.assertEqual((supplement['floor'], supplement['opinions'][0]['updated_at']), (23, WED))
        self.assertFalse(self.change(visible, 'review')['review_required'])
        self.assertEqual(self.row(A)['budget'], '192')
        self.assertNotIn('continuation_week', self.row(B))

    def test_pre_review_inherited_ballot_and_new_floor_after_merge(self):
        topic = '11055'
        card = dict(post_id=topic, title='预审项目', latest_op_floor=1, body_hash='body', latest_hash='old')
        self.fixture.snapshot['items']['pre_review'] = [card]
        self.fixture.sync()
        self.store.save_meeting_opinion(topic, A, 'hanssen', '通过', '同意')
        self._seed()

        def proposal():
            return next(i for i in self.call(PREVIEW)['items'] if i['topic_id'] == topic)

        inherited = proposal()
        self.assertEqual(inherited['periods'][1]['opinions'][0]['origin_week'], A)
        self.assertFalse(inherited['can_merge'])
        self.store.save_meeting_opinion(topic, B, 'zz_tovarishch', '拒绝', '不同意')
        self.call(URL, dict(week=B, topic_id=topic, action='merge', revision=proposal()['revision']))
        self.fixture.when = '2026-12-23T04:01:57+00:00'
        card.update(latest_op_floor=2, latest_hash='new-material')
        current = self.fixture.sync()['items']['pre_review'][0]
        self.assertNotIn('review_week', current)
        with self.store.read_snapshot() as c:
            self.assertEqual(len(agenda_rounds.effective(c, topic, A)), 2)
            self.assertFalse(agenda_rounds.effective(c, topic, B))

    def test_same_floor_without_evidence_cannot_be_merged(self):
        self._seed()
        with self.store.transaction() as c:
            for week in (A, B):
                info = agenda_rounds.read(c, TOPIC, week)
                for key in ('latest_hash', 'execution_materials', 'body'):
                    info.pop(key, None)
                agenda_rounds.write(c, TOPIC, week, info)
        self.assertFalse(self.item()['can_merge'])

    def test_revised_same_floor_is_a_distinct_review(self):
        self._seed(revised=True)
        item = self.item()
        self.assertFalse(item['can_merge'])
        self.assertEqual(item['periods'][0]['floor'], item['periods'][1]['floor'])
        self.call(URL, self.command(item), code=409)

    def test_matching_latest_floor_does_not_prove_earlier_request_is_unchanged(self):
        self._seed()
        for week in (A, B):
            self.signals[week].pop("request_hash")
        self.assertEqual(self.item()["state"], "依据不足")
        with self.store.transaction() as c:
            for week in (A, B):
                info = agenda_rounds.read(c, TOPIC, week)
                info["execution_materials"] = {"19": "original", "23": "latest"}
                agenda_rounds.write(c, TOPIC, week, info)
        self.assertTrue(self.item()["can_merge"])
        with self.store.transaction() as c:
            info = agenda_rounds.read(c, TOPIC, B)
            info["execution_materials"]["19"] = "edited"
            agenda_rounds.write(c, TOPIC, B, info)
        self.assertFalse(self.item()["can_merge"])

    def test_different_request_floor_blocked_even_when_latest_update_matches(self):
        self.signals[B].update(request_floor='22', request_hash='b'*64)
        self._seed()
        self.assertFalse(self.item()['can_merge'])

    def _seed_late_material(self, *, posted='2026-12-22T08:33:12.135Z', manual=False):
        """Applicant posted #20 at 16:33 Beijing. The workbench first saw it on Wednesday."""
        self._seed(second=None, manual=manual)
        previous_hash = self.signals[A]['request_hash'] if manual else 'same'
        self.signals[A]['request_hash'] = previous_hash
        self.signals[B].update(request_floor='20', request_hash='fresh')
        materials = {'19': previous_hash, '20': 'fresh'}
        self.fixture.card.update(latest_op_floor=20, latest_hash='fresh', execution_materials=materials)
        with self.store.transaction() as c:
            owner = agenda_rounds.read(c, TOPIC, A)
            owner.update(floor=19, latest_hash=previous_hash, execution_materials={'19': previous_hash})
            agenda_rounds.write(c, TOPIC, A, owner)
            later = agenda_rounds.read(c, TOPIC, B)
            later.update(floor=20, latest_hash='fresh', execution_materials=materials)
            agenda_rounds.write(c, TOPIC, B, later)
            events = [dict(floor=19, applicant=True, date='2026-12-21T06:00:00Z', digest=previous_hash),
                      dict(floor=20, applicant=True, date=posted, digest='fresh')]
            review_calendar.put(c, 'execution_history:'+TOPIC, dict(week=B, incomplete=False, events=events))

    def test_late_round_archives_older_ballots_and_undo_restores_both_periods(self):
        self._seed_late_material()
        before = self.raw()
        with self.store.read_snapshot() as c:
            originals = [agenda_rounds.read(c, TOPIC, w) for w in (A, B)]
            vote, = agenda_rounds.effective(c, TOPIC, A)
        pending = self.item()
        self.assertTrue(pending['can_merge'], pending['reason'])
        self.assertEqual(pending['mode'], 'late_round')
        self.assertEqual(pending['material_at'], '2026-12-22T08:33:12.135Z')
        self.change(pending)
        self.assertEqual(self.fixture.sync()['items']['in_progress'][0]['review_week'], A)
        self.assertEqual(self.row(B)['continuation_week'], A)
        with self.store.read_snapshot() as c:
            owner = agenda_rounds.read(c, TOPIC, A)
            self.assertEqual((owner['floor'], owner['number']), (20, originals[0]['number']+1))
            self.assertEqual(owner['execution_materials'], originals[1]['execution_materials'])
            self.assertEqual(owner['past'][-1]['floor'], 19)
            self.assertEqual(owner['past'][-1]['items'], [vote])
            self.assertFalse(agenda_rounds.effective(c, TOPIC, A))
            self.assertFalse(agenda_rounds.effective(c, TOPIC, B))
        self.assertEqual(self.raw(), before)
        self.change(self.item(), 'undo')
        with self.store.read_snapshot() as c:
            self.assertEqual([agenda_rounds.read(c, TOPIC, w) for w in (A, B)], originals)
            self.assertEqual(agenda_rounds.effective(c, TOPIC, A), [vote])
            self.assertFalse(review_calendar.routes(c, B).get(TOPIC, {}).get('week'))
        self.assertEqual(self.raw(), before)
        with self.store.transaction() as c:
            later = agenda_rounds.read(c, TOPIC, B)
            later['execution_materials']['19'] = 'changed-original'
            agenda_rounds.write(c, TOPIC, B, later)
        self.assertFalse(self.item()['can_merge'])

    def test_late_round_rejects_material_posted_at_beijing_wednesday_midnight(self):
        self._seed_late_material(posted='2026-12-22T16:00:00Z')
        item = self.item()
        self.assertFalse(item['can_merge'])
        self.call(URL, self.command(item), code=409)

    def test_late_round_source_edit_cannot_be_accepted_from_an_old_preview(self):
        self._seed_late_material()
        before = self.item()
        self.assertTrue(before["can_merge"])
        with self.store.transaction() as c:
            key = "execution_history:" + TOPIC
            history = review_calendar.get(c, key)
            history["events"][-1]["updated"] = "2026-12-22T16:00:01Z"
            review_calendar.put(c, key, history)
        self.assertFalse(self.item()["can_merge"])
        self.call(URL, self.command(before), code=409)

    def test_late_round_cannot_replace_an_existing_decision(self):
        self._seed_late_material(manual=True)
        item = self.item()
        self.assertFalse(item['can_merge'])
        self.call(URL, self.command(item), code=409)
        self.assertEqual(self.row(A)['budget'], '192')

    def test_access_control_and_forged_actions(self):
        self._seed()
        command = self.command(self.item())
        before = self.raw()
        self.call(PREVIEW, authenticated=False, code=401)
        self.call(URL + '?week=2026-12-24', code=400)
        self.call(URL + '?week=2026-12-30', code=400)
        self.call(URL, command, csrf=False, code=403)
        self.call(URL, dict(command, action='delete'), code=400)
        with self.store.transaction() as c:
            c.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
        self.call(PREVIEW, code=403)
        self.call(URL, command, code=403)
        self.assertEqual(self.raw(), before)

    def test_edited_vote_invalidates_preview_and_later_changes_protect_against_undo(self):
        self._seed()
        first = self.item()
        self._vote(B, 'hanssen', '已编辑的意见')
        self.call(URL, self.command(first), code=409)
        linked = self.change(self.item())
        self._vote(A, 'yixiu.ckbfans.bit', '归并后追加的意见')
        before = self.raw()
        self.call(URL, self.command(linked, 'undo'), code=409)
        self.assertFalse(self.item()['can_undo'])
        self.assertEqual(self.raw(), before)
