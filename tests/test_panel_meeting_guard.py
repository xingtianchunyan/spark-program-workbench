"""Exercise the sidebar's guarded writes through real HTTP and temporary SQLite."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

import test_meeting_draft_api as fixture
from spark_web import agenda_rounds, live_meeting, server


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
        expected = ['900', '800', '500', '123', '600', '400', '300', '345']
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
        self.assertEqual(self.vote(room)[0], 409)  # Also reject a legacy edit without expected_own.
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

    def test_async_edit_checks_only_this_member_even_on_simultaneous_requests(self):
        path = '/api/meeting-items/opinions'
        form = dict(week=self.week, topic_id='500', number=1)
        server._sync_agenda(self.cached)
        def read():
            code, data = self.app.call(f"{path}?topic_id=500&week={self.week}", token=self.token)
            self.assertEqual(code, 200)
            return data
        def submit(snapshot, decision, note):
            body = dict(form, material=snapshot['material'], decision=decision, note=note)
            return self.app.call(path, body, token=self.token)
        first = read()
        code, original = submit(first, '待定', '初稿')
        self.assertEqual(code, 200)
        self.assertEqual(submit(first, '通过', '另一页重复首投')[0], 409)
        self.store.save_meeting_opinion('500', self.week, 'zz_tovarishch', '拒绝', '另一委员')
        self.assertEqual(read()['material'], original['material'])
        code, changed = submit(original, '通过', '侧栏修改')
        self.assertEqual(code, 200)
        self.assertEqual(submit(original, '待定', '网页只补留言')[0], 409)
        self.assertEqual(read()['votes'], {'通过': 1, '拒绝': 1})
        for old in (None, '', [], server.review_calendar.material(self.store.agenda_context('500', self.week))):
            self.assertEqual(submit({'material':old}, '待定', '旧端无本人版本')[0], 409)
        self.assertEqual(self.app.call(path,dict(form, note='旧端'),token=self.token)[0],409)
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda note: submit(changed, '通过', note), ('侧栏修订', '网页修订')))
        self.assertEqual(sorted(code for code, _ in responses), [200, 409])
        winner = next(data for code, data in responses if code == 200)
        self.assertEqual(read()['items'], winner['items'])
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='meeting_opinion_saved'")), 3)

    def test_missing_choice_patches_note_but_explicit_empty_withdraws(self):
        path = '/api/meeting-items/opinions'
        server._sync_agenda(self.cached)
        for topic, room in [('500', None), ('900', self.start())]:
            with self.subTest(topic=topic):
                def submit(page, **fields):
                    body = dict(topic_id=topic, week=self.week, number=1, **fields)
                    if room:
                        body['meeting'] = dict(session_id=room['session_id'], revision=room['revision'],
                            expected_own=server.meeting_agenda.own_opinion(page['items'], page['username']))
                    else:
                        body['material'] = page['material']
                    return self.app.call(path, body, token=self.token)
                _, page = self.app.call(f"{path}?topic_id={topic}&week={self.week}", token=self.token)
                status, first = submit(page, note='第一次只留言')
                self.assertEqual((status, first['votes']), (200, {}))
                status, current = submit(first, decision='通过', note='新票')
                self.assertEqual(status, 200)
                self.assertEqual(submit(first, note='旧页改留言')[0], 409)
                self.assertEqual(submit(current, decision=None, note='无效选项')[0], 400)
                status, kept = submit(current, note='只补理由')
                self.assertEqual((status, kept['votes']), (200, {'通过': 1}))
                rows = self.store.query('SELECT decision,note FROM meeting_opinions WHERE topic_id=?', (topic,))
                self.assertEqual(rows, [{'decision':'通过','note':'只补理由'}])
                status, withdrawn = submit(kept, decision='', note='主动撤票')
                self.assertEqual((status, withdrawn['votes']), (200, {}))

    def test_note_only_does_not_recalculate_execution_terms(self):
        path, topic = '/api/meeting-items/opinions', '900'
        server._sync_agenda(self.cached)
        with self.store.transaction() as conn:
            info = server.agenda_rounds.read(conn, topic, self.week)
            info['execution_override'] = 'final'
            server.agenda_rounds.write(conn, topic, self.week, info)
        form = dict(week=self.week, topic_id=topic, number=1, note='意见')
        ballot = dict(review_scene='final', decision='部分通过并结项', budget='200', budget_basis='add')
        code, current = self.app.call(path, dict(form, **ballot), token=self.token)
        self.assertEqual(code, 200)
        patch_note = dict(form, material=current['material'], note='补充依据')
        self.assertEqual(self.app.call(path, dict(patch_note, budget='400'), token=self.token)[0], 400)
        status, saved = self.app.call(path, patch_note, token=self.token)
        self.assertEqual(status, 200)
        row = next(r for r in saved['items'] if r['username'] == 'hanssen')
        self.assertEqual({k:row[k] for k in ballot}, ballot)
        self.assertEqual(row['note'], '补充依据')

    def test_async_compatibility_and_same_timestamp_budget_basis_changes(self):
        path = '/api/meeting-items/opinions'
        server._sync_agenda(self.cached)
        topic='900'
        with self.store.transaction() as conn:
            info = server.agenda_rounds.read(conn, topic, self.week)
            info['execution_override'] = 'final'
            server.agenda_rounds.write(conn, topic, self.week, info)
        old = server.review_calendar.material(info)
        form = dict(week=self.week, topic_id=topic, number=1, review_scene='final',
                    decision='部分通过并结项', note='验收', budget='200')
        def submit(material, basis):
            return self.app.call(path, dict(form, material=material, budget_basis=basis), token=self.token)
        with patch('spark_web.storage.utcnow', return_value=server.utcnow()):
            code, first = submit(old, 'total')
            self.assertEqual(code, 200)
            code, latest = submit(first['material'], 'add')
            self.assertEqual(code, 200)
            self.assertNotEqual(first['material'], latest['material'])
            self.assertEqual(submit(first['material'], 'cut')[0], 409)
        self.assertEqual(self.store.agenda_context(topic,self.week)['items'][0]['budget_basis'], 'add')

    def test_async_note_from_an_old_tab_cannot_clear_a_new_vote(self):
        path = '/api/meeting-items/opinions'
        address = dict(week=self.week, topic_id='500', number=1)
        status, opened = self.app.call(path + '?topic_id=500&week=' + self.week, token=self.token)
        self.assertEqual(status, 200)
        form = dict(address, material=opened['material'])
        status, saved = self.app.call(path, dict(form, decision='拒绝', note='新意见'), token=self.token)
        self.assertEqual(status, 200, saved)
        for stale in (form, address, dict(address, material=server.review_calendar.material({}))):
            with self.subTest(stale=stale):
                status, error = self.app.call(path, dict(stale, note='旧页面留言'), token=self.token)
                self.assertEqual(status, 409, error)
                self.assertIn('意见', error['error'])
        self.assertEqual(self.store.meeting_opinions('500', self.week), saved['items'])
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='meeting_opinion_saved'")), 1)
        # A note-only edit leaves the ballot intact. Only an explicit withdrawal clears it.
        status, saved = self.app.call(path, dict(address, material=saved['material'], note='补充'), token=self.token)
        self.assertEqual((status, saved['votes'], saved['items'][0]['note']), (200, {'拒绝': 1}, '补充'))
        status, result = self.app.call(path, dict(address, material=saved['material'], decision='', note='仅留言'), token=self.token)
        self.assertEqual((status, result['votes'], result['items'][0]['note']), (200, {}, '仅留言'))

    def test_changed_material_blocks_current_and_legacy_versions_in_the_same_round(self):
        path = '/api/meeting-items/opinions'
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, self.week, {'500': dict(title='Example', bucket='pending',
                               latest_op_floor=2, latest_hash='a')}, [], server.utcnow())
        _, opened = self.app.call(path + '?topic_id=500&week=' + self.week, token=self.token)
        plain = server.review_calendar.material(self.store.agenda_context('500', self.week))
        with self.store.transaction() as conn:
            info = agenda_rounds.read(conn, '500', self.week)
            agenda_rounds.write(conn, '500', self.week, dict(info, latest_hash='b'))
        for version in (opened['material'], plain):
            with self.subTest(version=version):
                form = dict(week=self.week, topic_id='500', number=opened['number'], material=version, note='旧意见')
                self.assertEqual(self.app.call(path, form, token=self.token)[0], 409)
        self.assertFalse(self.store.meeting_opinions('500', self.week))

    def test_unversioned_sidebar_can_submit_once_then_gets_upgrade_instructions(self):
        path = '/api/meeting-items/opinions'
        form = dict(week=self.week, topic_id='500', number=1)
        self.assertEqual(self.app.call(path, dict(form, note='首次提交'), token=self.token)[0], 200)
        status, error = self.app.call(path, dict(form, note='再次修改'), token=self.token)
        self.assertEqual(status, 409)
        self.assertIn('更新侧栏', error['error'])
        self.assertEqual(self.store.meeting_opinions('500', self.week)[0]['note'], '首次提交')

    def test_async_edits_only_conflict_with_the_same_members_writes(self):
        path = '/api/meeting-items/opinions'
        self.store.save_meeting_opinion('500', self.week, 'hanssen', '通过', '初稿')
        _, opened = self.app.call(path + '?topic_id=500&week=' + self.week, token=self.token)
        form = dict(week=self.week, topic_id='500', number=1, material=opened['material'], decision='通过')
        self.store.save_meeting_opinion('500', self.week, 'zz_tovarishch', '待定', '同事意见')
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda note: self.app.call(path, dict(form, note=note), token=self.token),
                                    ['窗口一', '窗口二']))
        self.assertEqual(sorted(code for code, _ in results), [200, 409])
        winner = next(data for code, data in results if code == 200)
        self.assertEqual(winner['votes'], {'通过': 1, '待定': 1})
        self.assertEqual(self.store.meeting_opinions('500', self.week), winner['items'])
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='meeting_opinion_saved'")), 1)

    def test_panel_data_is_still_wallet_only_after_store_migration(self):
        path = '/api/review-panel'
        self.assertEqual(self.app.call(path, authenticated=False)[0], 401)
        self.assertEqual(self.app.call(path)[0], 401)
        self.assertEqual(self.app.call(path, token='ckb-guest.fake')[0], 401)
        self.assertIn('projects', self.panel())

    def test_retired_installer_links_never_serve_archives(self):
        for name in ('talk-follow', 'review-panel'):
            for token in (None, self.token):
                with self.subTest(name=name, wallet=bool(token)):
                    status, data = self.app.call('/api/' + name + '.zip',
                                                 token=token, authenticated=bool(token))
                    self.assertEqual(status, 410)
                    self.assertEqual(data['store_url'],
                                     'https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca')
