"""Synthetic Wednesday boundary, real HTTP handlers and isolated SQLite."""
from unittest import TestCase
from unittest.mock import patch

import test_meeting_draft_api as fixtures
from spark_web import legacy, mcp_tools, review_calendar as cal, server


TUE = '2026-12-22T06:43:00+00:00'
WED = '2026-12-23T03:02:00+00:00'
A, B = '2026-12-16', '2026-12-23'
URL = '/api/meeting-calendar'


class Calendar(TestCase):
    def setUp(self):
        self.app = fixtures.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.app.data['meetings'] = []
        self.when = TUE
        self.card = dict(post_id='11041', title='MeterNet', latest_op_floor=23, latest_hash='same', body_hash='a')
        self.snapshot = dict(items={'in_progress': [self.card]})
        self.enterContext(patch.object(server, 'utcnow', side_effect=lambda: self.when))
        self.enterContext(patch.object(mcp_tools, 'current', side_effect=lambda: server._meeting_week(None)))
        self.enterContext(patch.object(legacy, 'load_cache', return_value={'classified': {
            'in_progress': [dict(id=11041, title='MeterNet')]}}))
        self.enterContext(patch.object(legacy, 'meeting_items_get', return_value=self.snapshot))
        self.enterContext(patch.object(server, '_current_forum_weekly', return_value=None))
        self.enterContext(patch.object(server, '_pre_review_decisions', return_value=[]))
        self.enterContext(patch.object(server.project_tracking, 'load', return_value={}))
        self.enterContext(patch.object(server.mcp_access, 'enabled', return_value=False))
        self.sync()

    def sync(self):
        self.snapshot['updated_at'] = self.when
        return server._sync_agenda(self.snapshot)

    def call(self, path, data=None, code=200, **opts):
        status, result = self.app.call(path, data, **opts)
        self.assertEqual(status, code, (path, result))
        return result

    def change(self, action, index=0, **values):
        event = self.call(URL)['periods'][index]
        return self.call(URL, dict(week=event['week'], action=action, revision=event['revision'],
                                   work_version=event['work_version'], **values))

    def test_defaults_timezones_overdue_and_concurrency(self):
        day = self.call(URL)['periods'][0]
        self.assertEqual((day['planned'], day['status']), ('2026-12-22T15:00', 'soon'))
        self.when = '2026-12-22T07:01:00Z'
        self.assertEqual(self.call(URL)['periods'][0]['status'], 'overdue')
        invalid = dict(action='settings', week=A, revision=day['revision'], weekday=2, clock='24:15', lead=30)
        self.call(URL, invalid, code=400)
        self.call(URL, invalid, csrf=False, code=403)
        self.change('settings', weekday=1, clock='16:15', lead=60)
        self.call(URL, invalid, code=409)
        self.assertEqual(self.call(URL)['periods'][0]['planned'], '2026-12-21T16:15')
        self.assertEqual(self.change('reschedule', planned='2026-12-23T17:00')['periods'][0]['status'], 'scheduled')
        self.when = WED
        value = self.call(URL)
        self.assertEqual(value['periods'][0]['planned'], '2026-12-28T16:15')
        self.assertEqual(value['meeting_week'], A)
        self.assertEqual(self.change('restore', 1)['meeting_week'], B)

    def test_cancel_keeps_original_owner_and_rejects_wrong_target(self):
        self.enterContext(patch.object(mcp_tools, 'utcnow', side_effect=lambda: self.when))
        period = self.change('cancel')['periods'][0]
        request = dict(week=A, action='preview_window', revision=period['revision'],
                       start=B+'T00:00', end=B+'T23:59')
        self.call(URL, dict(request, action='window', fingerprint=self.call(URL, request)['fingerprint']))
        self.call('/api/live-meeting', dict(action='start'), code=409)
        self.app.store.save_meeting_opinion('11041', A, 'zz_tovarishch', '通过', '周二')
        self.when = WED
        for _ in range(2):
            item = self.sync()['items']['in_progress'][0]
            self.assertEqual(item['review_week'], A)
        panel = server._review_panel(dict(forum_username='xingtianchunyan',csrf_token='test'))
        self.assertEqual((panel['week'],panel['projects'][0]['review_week']), (B,A))
        self.assertEqual(panel['calendar']['periods'][0]['planned'], '2026-12-29T15:00')
        with self.app.store.read_snapshot() as c:
            obj = mcp_tools.context(c, '11041', B, mcp_tools.board(c))
            self.assertEqual((obj['week'],obj['material_week'],len(obj['opinions'])), (A,B,1))
        ballot = dict(week=A, topic_id='11041', decision='', note='周三补充', number=1)
        self.call('/api/meeting-items/opinions', {**ballot, 'week':B, 'number':2}, code=409)
        self.call('/api/meeting-items/opinions', ballot)
        self.assertEqual(len(self.app.store.meeting_opinions('11041', A)), 2)
        self.assertFalse(self.app.store.meeting_opinions('11041', B))
        weekly = self.call('/api/business-records')['weeks']
        row = next(w for w in weekly if w['week']==B)['rows'][0]
        self.assertEqual(row['status'],'上期续评')
        self.assertFalse(row['confirmable'] or row['selectable'])
        self.assertEqual(self.change('finish', 1)['periods'][1]['status'], 'finished')

    def test_new_evidence_never_attaches_to_stale_round(self):
        self.app.store.save_meeting_opinion('11041', A, 'hanssen', '通过', '原意见')
        self.when = WED
        self.assertEqual(self.sync()['items']['in_progress'][0]['review_week'], A)
        self.card['latest_hash']='revised'
        latest = self.sync()['items']['in_progress'][0]
        self.assertNotIn('review_week', latest)
        self.assertIn('材料',latest['review_change'])
        self.call('/api/meeting-items/opinions', dict(week=A, topic_id='11041', decision='', note='误投', number=1), code=409)
        self.assertEqual(self.app.store.meeting_opinions('11041', A)[0]['note'],'原意见')

    def test_postponed_live_meeting_uses_original_week(self):
        self.change('reschedule', planned='2026-12-23T20:00')
        self.when = WED
        self.sync()
        room = self.call('/api/live-meeting',dict(action='start'))
        self.assertEqual(room['week'], A)
        self.assertEqual(self.call('/api/live-meeting')['session_id'],room['session_id'])
        self.assertEqual(self.call(URL)['periods'][1]['status'],'live')
        self.call('/api/live-meeting',dict(action='end',session_id=room['session_id'], revision=room['revision'],force=True))
        self.assertEqual(self.call(URL)['periods'][1]['status'],'finished')
        self.assertEqual(self.sync()['items']['in_progress'][0]['review_week'],A)

    def test_non_liaison_cannot_edit_schedule(self):
        with self.app.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
        self.assertFalse(self.call(URL)['can_manage'])
        self.call(URL,{'week':A,'action':'cancel'},code=403)

    def test_actual_overlap_is_read_only_and_changed_evidence_is_separate(self):
        db = self.app.store
        db.save_meeting_opinion('11041', A, 'zz_tovarishch', '通过', '原始意见')
        self.when = WED
        self.sync()
        self.assertEqual(self.call(URL)['comparisons'], [])
        db.save_meeting_opinion('11041', B, 'hanssen', '通过', '第二条')
        self.assertEqual(self.sync()['items']['in_progress'][0]['previous_week'], A)
        result = self.call(URL)['comparisons'][0]
        self.assertTrue(result['same_material'])
        self.assertEqual([p["week"] for p in result["periods"]], [A, B])
        self.assertNotIn('原始意见', str(result))
        self.card['latest_op_floor'] = 24
        self.card['latest_hash'] = 'new'
        self.sync()
        self.assertEqual(len(db.meeting_opinions('11041', A)), 1)
        self.assertNotIn('review_week', self.sync()['items']['in_progress'][0])

    def test_long_postponement_and_original_minutes(self):
        self.change('reschedule', planned='2027-01-08T14:00')
        self.when = '2027-01-06T07:00:00Z'
        self.assertEqual(self.call(URL)['meeting_week'], A)
        self.when = TUE
        self.change('cancel')
        weeks = self.call('/api/business-records')['weeks']
        self.assertIn('异步评审', next(w for w in weeks if w["week"] == A)['session_summary'])

    def test_pre_review_stays_available_without_new_weekly_report(self):
        self.snapshot['items']['pre_review'] = [dict(post_id='11500', title="未完成预审", body_hash='x')]
        self.sync()
        self.change('cancel')
        self.when = WED
        self.snapshot['items']['pre_review'] = []
        first = self.sync()['items']['pre_review']
        self.assertEqual((first[0]['post_id'],first[0].get('review_week', B)), ('11500',B))
        self.assertEqual(first[0]['previous_week'], A)

    def test_submit_after_midnight_retains_week_without_an_intervening_page_reload(self):
        with self.app.store.read_snapshot() as conn:
            old = cal.material(server.agenda_rounds.read(conn, '11041', A))
        self.when = '2026-12-22T16:01:00+00:00'
        self.assertTrue(self.call(URL)['rollover_due'])
        self.call('/api/meeting-items/opinions',dict(week=A,number=1,material=old,
                  topic_id='11041',decision='',note='午夜后提交'))
        self.assertFalse(self.call(URL)['rollover_due'])
        self.assertEqual(self.app.store.meeting_opinions('11041', A)[0]['note'], '午夜后提交')
        self.assertFalse(self.app.store.meeting_opinions('11041', B))
        result = server._proposal_detail(dict(forum_username='xingtianchunyan'), '11041')
        self.assertEqual((result['week'],result['material_week'],len(result['opinions'])),(A,B,1))

    def test_continued_note_checks_the_original_period_and_only_its_author(self):
        path = '/api/meeting-items/opinions'
        initial = self.call(path + '?topic_id=11041&week=' + A)
        form = dict(week=A, topic_id='11041', number=initial['number'], material=initial['material'])
        self.app.store.save_meeting_opinion('11041', A, 'zz_tovarishch', '通过', '周二')
        self.when = WED
        saved = self.call(path, dict(form, note='原期补充'))
        self.call(path, dict(form, note='过时留言'), code=409)
        self.assertEqual(self.app.store.meeting_opinions('11041', A), saved['items'])
        self.assertFalse(self.app.store.meeting_opinions('11041', B))

    def test_postponed_meeting_keeps_quiet_seats_without_creating_a_required_ballot(self):
        self.snapshot['items']['pending'] = [dict(post_id='11501', title='Quiet', quiet=True)]
        self.sync()
        self.change('reschedule', planned='2026-12-24T15:00')
        self.when = WED
        seat = self.sync()['items']['pending'][0]
        self.assertEqual((seat['review_week'],seat['review_optional']),(A,True))
        room = self.call('/api/live-meeting',dict(action='start'))
        self.assertEqual(room["week"], A)
        self.call('/api/live-meeting',dict(action='end',session_id=room['session_id'],
                                           revision=room['revision'],force=True))
        self.assertNotIn('review_week', self.sync()['items']['pending'][0])
        self.assertFalse(self.app.store.meeting_opinions('11501', A))

    def test_stale_overnight_submission_rejected_after_real_revision(self):
        with self.app.store.read_snapshot() as c:
            sig = cal.material(server.agenda_rounds.read(c, '11041', A))
        self.when = WED
        self.card['latest_hash'] = 'new-content'
        self.card['latest_op_floor'] = 24
        self.snapshot['updated_at'] = WED
        self.call('/api/meeting-items/opinions', dict(week=A,number=1,material=sig,
                  topic_id='11041',decision='',note='旧材料上的意见'), code=409)
        self.assertFalse(self.app.store.meeting_opinions('11041', A))
        self.assertFalse(self.app.store.meeting_opinions('11041', B))
