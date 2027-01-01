"""Beijing supplement dates, real HTTP handlers, temporary SQLite, and no forum calls."""
from unittest import TestCase

import test_review_reconcile_api as cases
from spark_web import agenda_rounds, review_calendar as cal, server

A, B, TOPIC = cases.A, cases.B, cases.TOPIC
URL = cases.calendar.URL
START, END = B+'T00:00', B+'T11:01'


class ReviewWindow(TestCase):
    def setUp(self):
        self.r = cases.Reconciliation()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()
        self.f, self.call = self.r.fixture, self.r.call

    def command(self, start=START, end=END):
        period = next(x for x in self.call(URL)['periods'] if x['week']==A)
        return dict(action='preview_window', week=A, revision=period['revision'], start=start, end=end)

    def preview(self, **kw):
        request = self.command(**kw)
        plan = self.call(URL, request)
        return plan, dict(request, action='window', fingerprint=plan['fingerprint'])

    def seed(self, **kw):
        self.r._seed(**kw)
        self.f.change('cancel', index=1)

    def test_window_collects_only_once_preserves_manual_and_requires_review(self):
        self.seed(manual=True)
        before = self.r.raw()
        result, request = self.preview()
        self.assertEqual(result['total'], 1, result)
        self.assertTrue(result['items'][0]['review_required'])
        self.assertEqual(self.r.raw(), before)
        self.assertTrue(self.r.item()['can_merge'])
        res = self.call(URL, request)
        self.assertEqual(res['periods'][1]['window'], {'start':START, 'end':END})
        self.assertEqual(res['applied_window']['total'], 1)
        self.call(URL, request, code=409)
        for _ in range(2):
            self.f.sync()
        self.assertEqual(self.r.raw(), before)
        self.assertEqual(self.preview()[0]['total'], 0)
        self.assertEqual(self.r.row(A)['budget'], '192')
        self.assertEqual(self.r.row(B)['continuation_week'], A)
        self.assertTrue(self.r.item()['can_review'])
        self.assertIn('11:01', self.call('/api/business-records')['weeks'][1]['session_summary'])
        with self.r.store.read_snapshot() as c:
            self.assertEqual(len(agenda_rounds.effective(c, TOPIC, A)), 2)
            self.assertFalse(agenda_rounds.effective(c, TOPIC, B))
        self.r.change(self.r.item(), 'review')
        self.assertFalse(self.r.item()['can_review'])

    def test_same_person_latest_ballot_does_not_manufacture_majority(self):
        self.seed(second='zz_tovarishch')
        self.call(URL, self.preview()[1])
        with self.r.store.read_snapshot() as c:
            only, = agenda_rounds.effective(c, TOPIC, A)
            self.assertEqual(only['updated_at'], cases.WED)
            self.assertFalse(agenda_rounds.effective(c, TOPIC, B))

    def test_no_silent_remerge_after_manual_undo(self):
        self.seed()
        self.call(URL, self.preview()[1])
        self.r.change(self.r.item(), 'undo')
        self.f.sync()
        self.assertEqual(self.preview()[0]['total'], 0)
        self.assertTrue(self.r.item()['can_merge'])
        self.assertNotIn('continuation_week', self.r.row(B))

    def test_inclusive_last_minute_outside_and_mixed(self):
        self.seed()
        self.assertEqual(self.preview(start=END)[0]['total'], 1)
        self.assertEqual(self.preview(end=B+'T11:00')[0]['total'], 0)
        self.f.when='2026-12-23T03:02:00Z'
        self.r._vote(B, 'yixiu.ckbfans.bit', '稍后单独提交')
        plan, req = self.preview()
        self.assertEqual(plan['total'], 0)
        self.assertIn('时段之外', plan['items'][0]['reason'])
        self.call(URL, req)
        self.f.sync()
        self.assertEqual(self.call(URL)['periods'][1]['status'], 'finished')
        self.assertFalse(self.r.item()['can_merge'])
        self.assertNotIn('continuation_week', self.r.row(B))

    def test_no_forced_reassignment_of_different_evidence(self):
        self.seed(revised=True)
        self.assertEqual(self.preview()[0]['total'], 0)
        self.call(URL, self.preview()[1])
        self.assertNotIn('continuation_week', self.r.row(B))

    def test_late_material_separate_original_round_with_zero_votes(self):
        self.r._seed_late_material()
        self.f.change('cancel', index=1)
        plan, req = self.preview()
        self.assertEqual(plan['items'][0]['state'], '原期另开一轮')
        self.call(URL, req)
        self.f.sync()
        with self.r.store.read_snapshot() as c:
            info = agenda_rounds.read(c, TOPIC, A)
            self.assertEqual((info['floor'], info['past'][-1]['floor']), (20,19))
            self.assertFalse(agenda_rounds.effective(c, TOPIC, A))
        self.assertEqual(self.r.row(B)['continuation_week'], A)

    def test_late_evidence_kept_visible_without_replacing_existing_decision(self):
        self.r._seed_late_material(manual=True)
        self.f.change('cancel', index=1)
        plan, req = self.preview()
        self.assertEqual(plan['total'], 0)
        self.assertIn('20 楼属于原期',plan['items'][0]['reason'])
        self.call(URL, req)
        self.assertEqual(self.r.row(A)['budget'], '192')

    def test_scheduled_before_rollover_and_boundary_protects_new_submissions(self):
        self.f.when = cases.TUE
        self.r._vote(A, 'zz_tovarishch', '第一期意见')
        self.f.change('cancel')
        plan, req = self.preview()
        self.assertTrue(plan['future'])
        self.call(URL, req)
        self.f.when = cases.WED
        card = self.f.sync()['items']['in_progress'][0]
        self.assertEqual(card['review_week'], A)
        self.call('/api/meeting-items/opinions', dict(week=A, topic_id=TOPIC, number=1, note='补评'))
        self.f.when = '2026-12-23T03:02:00+00:00'
        self.call('/api/meeting-items/opinions', dict(week=A, topic_id=TOPIC, number=1, note='越界'), code=409)
        card = self.f.sync()['items']['in_progress'][0]
        self.assertNotIn('review_week', card)
        self.call('/api/meeting-items/opinions', dict(week=B, topic_id=TOPIC, number=2, note='本期意见'))
        self.f.sync()
        with self.r.store.read_snapshot() as c:
            self.assertEqual({v['note'] for v in agenda_rounds.effective(c, TOPIC, A)}, {'第一期意见','补评'})
            self.assertEqual([v['note'] for v in agenda_rounds.effective(c, TOPIC, B)], ['本期意见'])
        self.assertNotIn('continuation_week', self.r.row(B))

    def test_stale_preview_rejected_before_writing_anything(self):
        self.seed()
        _, req = self.preview()
        self.r._vote(B, 'hanssen', '周三修改意见')
        self.call(URL, req, code=409)
        self.assertFalse(self.call(URL)['periods'][1]['window'])
        self.assertTrue(self.r.item()['can_merge'])

    def test_reject_invalid_dates_forged_preview_and_wrong_role(self):
        self.r._seed()
        self.call(URL, self.command(), code=409)
        self.f.change('reschedule', index=1, planned=B+'T17:00')
        for value in [None, '2026-12-30T00:00', B+'T24:00', A+'T00:00', B+'T01:55Z', B+'T11:02']:
            self.call(URL, self.command(start=value), code=400)
        _, req = self.preview()
        self.call(URL, dict(req, fingerprint='forged'), code=409)
        self.call(URL, req, csrf=False, code=403)
        with self.r.store.transaction() as c:
            c.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
        self.call(URL, req, code=403)
        self.assertFalse(self.call(URL)['periods'][1]['window'])

    def test_one_confirmation_handles_multiple_topics_without_touching_new_material(self):
        self.r._seed(manual=True)
        with self.r.store.transaction() as c:
            for topic in ['11101','11102','11103','11104']:
                for week in (A,B):
                    info=agenda_rounds.read(c, TOPIC, week)
                    info.pop('execution_ballots', None)
                    info.pop('execution_targets', None)
                    info.update(title='fixture '+topic)
                    if topic == '11104' and week == B:
                        info.update(latest_hash='new-revision')
                    agenda_rounds.write(c, topic, week, info)
                c.execute('INSERT INTO meeting_opinions VALUES(?,?,?,?,?,?)',
                          (topic,A,'zz_tovarishch',cases.PARTIAL,'原期意见',cases.TUE))
            previous=cal.get(c, cal.EVENT+A)
            previous.update(managed=True, due=['11101','11102','11103','11104',TOPIC])
            cal.put(c, cal.EVENT+A, previous)
        self.f.change('cancel', index=1)
        before = sorted(self.r.raw())
        plan,req = self.preview()
        self.assertEqual({item['topic_id'] for item in plan['items'] if item['automatic']},
                         {'11101','11102','11103',TOPIC},plan)
        self.call(URL,req)
        self.assertEqual(sorted(self.r.raw()),before)
        with self.r.store.read_snapshot() as c:
            routes=cal.routes(c,B)
            for topic in ['11101','11102','11103',TOPIC]:
                self.assertEqual(routes[topic]['week'],A)
                self.assertFalse(agenda_rounds.effective(c,topic,B))
            self.assertFalse(routes.get('11104',{}).get('week'))
        self.assertEqual(self.preview()[0]['total'],0)
        self.assertTrue(self.r.item()['can_review'])

    def test_same_member_submits_later_without_replacing_frozen_ballot(self):
        self.seed()
        self.call(URL, self.preview()[1])
        self.f.when = '2026-12-23T03:03:00+00:00'
        with self.r.store.transaction() as c:
            c.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
        self.call('/api/meeting-items/opinions', dict(week=B, topic_id=TOPIC, number=2,
                  decision=cases.PARTIAL,review_scene='final',note='新的独立意见'))
        self.f.sync()
        with self.r.store.read_snapshot() as c:
            votes = {v['username']:v['note'] for v in agenda_rounds.effective(c, TOPIC, A)}
            self.assertEqual(votes['hanssen'],'周三新增意见')
            self.assertEqual([v['note'] for v in agenda_rounds.effective(c, TOPIC, B)], ['新的独立意见'])
        self.call(cases.PREVIEW,code=403)
        with self.r.store.transaction() as c:
            c.execute("UPDATE users SET forum_username='xingtianchunyan' WHERE username='operator'")
        self.assertFalse(self.r.item()['can_undo'])

    def test_restored_schedule_retains_ballots_and_stops_automatic_routing(self):
        self.seed()
        self.call(URL,self.preview()[1])
        self.f.change('restore',index=1)
        self.assertFalse(self.call(URL)['periods'][1]['window'])
        with self.r.store.read_snapshot() as c:
            self.assertEqual(len(agenda_rounds.effective(c, TOPIC, A)),2)
            self.assertFalse(cal.input_routes(c,B,cases.WED)[TOPIC].get('week'))
