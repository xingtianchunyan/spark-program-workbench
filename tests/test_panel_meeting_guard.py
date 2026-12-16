"""Exercise the sidebar's guarded writes through real HTTP and temporary SQLite."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen
from zipfile import ZipFile

import test_meeting_draft_api as fixture
from spark_web import live_meeting, server


class PanelMeetingTests(unittest.TestCase):
    def setUp(self):
        self.app = fixture.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.store = self.app.store
        self.week = server._meeting_week(None)
        self.token = 'ckb-wallet.panel.fixture'
        with self.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
            conn.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                         (server._team_token_hash(self.token), 'operator', self.app.csrf,
                          '9999-01-01T00:00:00+00:00', server.utcnow()))
        self.enterContext(patch.object(server, 'WALLET_BINDINGS', {'panel': 'hanssen'}))
        self.cached = dict(updated_at=server.utcnow(), items={
            'in_progress': [dict(post_id=900), dict(post_id=800)],
            'pending': [dict(post_id=500)], 'submitted': [dict(post_id=999)],
            'pre_review': [dict(post_id=600), dict(post_id=400), dict(post_id=300)]})
        self.enterContext(patch.object(server.legacy, 'meeting_items_get', return_value=self.cached))
        self.enterContext(patch.object(server.legacy, 'load_cache', return_value={}))

    def panel(self):
        status, data = self.app.call('/api/review-panel', token=self.token)
        self.assertEqual(status, 200, data)
        return data

    def start(self):
        status, data = self.app.call('/api/live-meeting', dict(action='start', topics=self.panel()['meeting_topics']),
                                     token=self.token)
        self.assertEqual(status, 200, data)
        return data

    def vote(self, room, **overrides):
        ballot = dict(week=self.week, topic_id='900', number=1, decision='通过', note='确认',
                      meeting=dict(session_id=room['session_id'], revision=room['revision']))
        return self.app.call('/api/meeting-items/opinions', {**ballot, **overrides}, token=self.token)

    def test_panel_can_start_before_web_sync_preserving_display_order_and_visible_topics(self):
        decisions = [dict(topic_id=t, week=self.week, outcome=outcome, created_at=at) for t, outcome, at in [
            ('600', '直接拒绝', '2026-12-13'), ('400', '直接上会', '2026-12-11'),
            ('300', '直接上会', '2026-12-12')]]
        self.enterContext(patch.object(server, '_pre_review_decisions', return_value=decisions))
        self.enterContext(patch.object(server, '_current_forum_weekly', return_value=dict(
            period=self.week, agenda_week=self.week)))
        rows = [dict(topic_id=t, bucket='pending', title=t, entries=[dict(summary=t)]) for t in ['500', '123']]
        rows.append(dict(topic_id='345', title='Importing', bucket='pre_review', new_main=True, entries=[]))
        self.cached['items']['pre_review'].append(dict(post_id=345))
        self.enterContext(patch.object(server, '_forum_weekly_payload', return_value=dict(agenda=rows)))
        # A signal from an already-answered thread is not itself an invitation.
        self.cached['applicant_updates'] = {'111': dict(bucket='pending', title='Recent reply')}
        expected = ['900', '800', '500', '123', '300', '400', '600']
        initial = self.panel()
        self.assertEqual(initial['build_version'], server.BUILD_VERSION)
        self.assertEqual(initial['meeting_topics'], expected)
        self.assertFalse(initial['projects'])
        self.assertEqual(self.store.query('SELECT * FROM agenda_rounds'), [])
        room = self.start()
        self.assertEqual([c['topic_id'] for c in room['queue']], expected)
        self.assertEqual([c['topic_id'] for c in self.panel()['projects']], expected)
        live_meeting.action(self.store, 'hanssen', self.week, dict(
            action='end', session_id=room['session_id'], revision=room['revision'], force=True))
        self.cached.clear()  # server restart
        self.assertEqual(self.panel()['meeting_topics'], expected)
        with patch.object(server, '_meeting_week', return_value='2099-01-07'):
            self.assertFalse(self.panel()['meeting_topics'])

    def test_bound_meeting_only_accepts_active_project_and_live_round(self):
        room = self.start()
        self.assertEqual(self.vote(room, meeting=None)[0], 400)
        self.assertEqual(self.vote(room, number=True)[0], 400)
        self.assertEqual(self.vote(room, meeting=dict(session_id=room['session_id'], revision=True))[0], 400)
        self.assertEqual(self.vote(room, meeting=dict(session_id='other', revision=room['revision']))[0], 409)
        self.assertEqual(self.vote(room, topic_id='800')[0], 409)
        self.assertEqual(self.vote(room, week='2000-01-05')[0], 409)
        self.assertEqual(self.vote(room, decision='待定 · 需补证')[0], 400)
        self.assertEqual(self.vote(room)[0], 200)
        self.store.restart_agenda('900', self.week, self.store.agenda_context('900', self.week)['token'], 'hanssen')
        self.assertEqual(self.vote(room, number=2)[0], 409)
        self.assertFalse(self.store.agenda_context('900', self.week)['items'])

    def test_host_advances_between_request_and_transaction(self):
        room = self.start()
        save = self.store.save_meeting_opinion

        def advance_then_write(*args, **kwargs):
            live_meeting.action(self.store, 'hanssen', self.week, dict(
                action='next', session_id=room['session_id'], revision=room['revision'],
                token=room['token'], force=True, defer=True))
            return save(*args, **kwargs)

        with patch.object(self.store, 'save_meeting_opinion', side_effect=advance_then_write):
            self.assertEqual(self.vote(room)[0], 409)
        self.assertFalse(self.store.query('SELECT * FROM meeting_opinions'))
        self.assertFalse(self.store.query("SELECT * FROM audit_events WHERE action='meeting_opinion_saved'"))
        new_room = live_meeting.state(self.store, 'hanssen', self.week)
        self.assertEqual(self.vote(new_room)[0], 409)
        self.assertEqual(self.vote(new_room, topic_id='800')[0], 200)
        live_meeting.action(self.store, 'hanssen', self.week, dict(
            action='end', session_id=new_room['session_id'], revision=new_room['revision'], force=True))
        self.assertEqual(self.vote(new_room, topic_id='800')[0], 409)
        # Compatibility with ordinary asynchronous ballots remains intentional.
        self.assertEqual(self.app.call('/api/meeting-items/opinions', dict(
            week=self.week, topic_id='500', number=1, decision='待定'), token=self.token)[0], 200)

    def test_live_topic_remains_available_after_refresh_but_published_opinions_are_locked(self):
        room = self.start()
        self.cached['items'] = {}
        self.assertIn('900', [p['topic_id'] for p in self.panel()['projects']])
        draft = self.store.save_review_draft('900', 'Project', '', 'reply', 'Body', reply_week=self.week)
        accepted = self.store.mark_review_draft(draft, 'local-admin')
        self.store.set_draft_publication(draft, accepted['revision'], 'local-admin', dict(
            id=12345, post_number=2, url='https://talk.nervos.org/t/900/2', created_at=self.week))
        self.assertEqual(self.vote(room)[0], 409)
        self.assertFalse(self.store.query('SELECT * FROM meeting_opinions'))

    def test_two_tabs_cannot_overwrite_one_anothers_opinion(self):
        room = self.start()
        guard = dict(session_id=room['session_id'], revision=room['revision'], expected_own=None)
        code, result = self.vote(room, meeting=guard, decision='待定 · 偏拒绝')
        self.assertEqual(code, 200)
        self.assertEqual(self.vote(room, meeting=guard)[0], 409)
        first = result['items'][0]
        guard['expected_own'] = {key: first.get(key) or ''
                                 for key in ('decision', 'note', 'origin_week', 'updated_at')}
        self.store.save_meeting_opinion('900', self.week, 'zz_tovarishch', '拒绝', '不同委员')
        with ThreadPoolExecutor(2) as pool:
            updates = list(pool.map(lambda note: self.vote(room, meeting=guard, note=note),
                                    ['侧栏修改', '另一窗口的修改']))
        self.assertEqual(sorted(code for code, _ in updates), [200, 409])
        winner = next(data for code, data in updates if code == 200)
        self.assertEqual(next(i for i in winner['items'] if i['username'] == 'hanssen')['note'],
                         self.store.agenda_context('900', self.week)['items'][0]['note'])
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='meeting_opinion_saved'")), 2)

    def test_packaged_panel_is_wallet_only_and_does_not_leak_other_files(self):
        path = '/api/review-panel.zip'
        self.assertEqual(self.app.call(path, authenticated=False)[0], 401)
        self.assertEqual(self.app.call(path)[0], 401)
        self.assertEqual(self.app.call(path, token='ckb-guest.fake')[0], 401)
        with patch.object(server, 'ROOT', Path(self.app.tmp.name)):
            self.assertEqual(self.app.call(path, token=self.token)[0], 503)
        req = Request(self.app.base + path, headers={'Cookie': 'spark_session=' + self.token})
        with urlopen(req, timeout=5) as result:
            self.assertEqual(result.headers.get_content_type(), 'application/zip')
            self.assertEqual(result.headers.get_filename(), 'spark-review-panel.zip')
            data = result.read()
        root = server.ROOT / 'browser-extension' / 'spark-review-panel'
        with ZipFile(BytesIO(data)) as zip_file:
            self.assertEqual(set(zip_file.namelist()), set(server.REVIEW_PANEL_FILES))
            self.assertNotIn('README.md', zip_file.namelist())
            for name in zip_file.namelist():
                self.assertEqual(zip_file.read(name), (root / name).read_bytes())
