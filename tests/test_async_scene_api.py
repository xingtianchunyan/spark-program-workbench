"""Real authenticated handlers, isolated SQLite and a synthetic Wednesday rollover."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_review_calendar as fixture
from spark_web import agenda_rounds, execution_scenes, legacy, server, storage

PATH = "/api/meeting-items/scene"
VOTES = "/api/meeting-items/opinions"
TOPIC = "11041"
A, B = fixture.A, fixture.B


class AsyncScene(TestCase):
    def setUp(self):
        self.f = fixture.Calendar()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.call = self.f.call
        self.store = self.f.app.store
        self.panel_token = "ckb-wallet.panel.fixture"
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                         (server._team_token_hash(self.panel_token), "operator", self.f.app.csrf,
                          "9999-01-01T00:00:00+00:00", self.f.when))
        self.enterContext(patch.object(server, "WALLET_BINDINGS", {"panel": "xingtianchunyan"}))
        self.enterContext(patch.object(storage, "utcnow", side_effect=lambda: self.f.when))

    def get(self, week=A):
        return self.call(f"{VOTES}?topic_id={TOPIC}&week={week}")

    def request(self, scene="milestone", week=A):
        data = self.get(week)
        return dict(topic_id=TOPIC, week=week, number=data["number"], token=data["scene_edit"]["token"],
                    review_scene=scene)

    def test_before_meeting_all_choices_refresh_across_surfaces_without_a_vote(self):
        first = self.get()
        self.assertFalse(first["can_vote"])
        self.assertFalse(first["scene_edit"]["has_opinions"])
        self.assertEqual(first["execution"]["scene"], "progress")
        for number, scene in enumerate(("milestone", "final", "progress"), 2):
            body = self.request(scene)
            result = self.call(PATH, body)
            self.assertEqual(result["number"], number)
            self.assertEqual(result["execution"]["choices"], execution_scenes.SCENES[scene])
            self.assertEqual(result["execution"]["scene"], scene)
            self.assertTrue(result["execution"]["manual"])
            self.assertFalse(result["can_vote"] or result["items"])
            self.call(PATH, body, code=409)
            self.assertEqual(self.f.sync()["items"]["in_progress"][0]["execution"]["scene"], scene)
            panel = self.call("/api/review-panel", token=self.panel_token)["projects"][0]
            self.assertEqual((panel["execution"]["scene"], panel["number"]), (scene, number))
        self.assertFalse(self.store.query("SELECT * FROM live_meeting"))
        self.assertFalse(self.store.query("SELECT * FROM meeting_opinions"))
        self.assertFalse(self.store.query("SELECT * FROM review_drafts"))
        audit = self.store.query("SELECT * FROM audit_events WHERE action='async_scene_changed'")
        self.assertEqual(len(audit), 3)
        self.assertEqual(json.loads(audit[-1]["details_json"])["review_scene"], "progress")
        self.call(VOTES, dict(topic_id=TOPIC, week=A, number=4, review_scene="progress",
                              decision="肯定与鼓励", note=""), code=403)

    def test_csrf_member_role_and_strict_payload(self):
        body = self.request()
        self.call(PATH, body, code=403, csrf=False)
        for values in (dict(review_scene="closure"), dict(review_scene=[]), dict(budget="600"), dict(meeting={})):
            self.call(PATH, {**body, **values}, code=400)
        for values in (dict(review_scene="progress"), dict(number=True), dict(token="bad"), dict(topic_id="7")):
            self.call(PATH, {**body, **values}, code=409)
        for role, user in (("operator", "hanssen"), ("viewer", "xingtianchunyan")):
            with self.store.transaction() as conn:
                conn.execute("UPDATE users SET role=?, forum_username=?", (role, user))
            self.assertNotIn("scene_edit", self.get())
            self.call(PATH, body, code=403)
        self.assertEqual(self.get()["number"], 1)

    def test_new_ballot_invalidates_token_and_old_budget_is_archived(self):
        first = self.call(PATH, self.request())
        body = self.request("final")
        self.f.when = "2026-12-22T06:44:00+00:00"
        self.store.save_meeting_opinion(TOPIC, A, "hanssen", "通过评审", "M1", review_scene="milestone",
                                        budget="20%", round_number=first["number"])
        self.call(PATH, body, code=409)
        self.assertTrue(self.get()["scene_edit"]["has_opinions"])
        self.f.when = "2026-12-22T06:45:00+00:00"
        result = self.call(PATH, self.request("final"))
        self.assertEqual(result["items"], [])
        self.assertEqual(result["number"], 3)
        info = self.store.agenda_context(TOPIC, A)
        old, = info["past"]
        self.assertEqual((old["number"], old["items"][0]["budget"]), (2, "20%"))
        self.assertNotIn("execution_ballots", info)
        self.assertNotIn("execution_targets", info)
        self.assertIn("联络员",old["reason"])
        self.call(VOTES, dict(topic_id=TOPIC, week=A, number=2, decision="", note="过期"), code=409)

    def test_locked_draft_manual_decision_and_publication(self):
        body = self.request()
        meetings = self.f.app.data["meetings"]
        meetings.append(dict(date="2026-12-22", id="review", resolutions=[
            dict(round="R1", main_post_url="https://talk.nervos.org/t/11041", decision="肯定与鼓励")]))
        self.assertIn("纪要", self.get()["scene_edit"]["blocked"])
        self.call(PATH, body, code=409)
        meetings.clear()
        with self.store.transaction() as c:
            c.execute("INSERT INTO review_drafts(topic_id,reply_week,draft_content,created_at) VALUES(?,?,?,?)",
                      (TOPIC,A,"保留原稿",self.f.when))
        self.assertIn("草稿", self.get()["scene_edit"]["blocked"])
        self.call(PATH, body, code=409)
        with self.store.transaction() as c:
            c.execute("UPDATE review_drafts SET published_post_id=1,published_floor=25")
        self.assertTrue(self.get()["closed"])
        self.call(PATH, body, code=409)
        self.assertEqual(self.get()["number"], 1)

    def test_live_meeting_requires_its_existing_host_path(self):
        body = self.request()
        self.call("/api/live-meeting", dict(action="start"))
        self.assertIn("主持人", self.get()["scene_edit"]["blocked"])
        self.call(PATH, body, code=409)

    def test_async_ballot_protects_amount_and_basis_even_at_the_same_timestamp(self):
        self.call(PATH, self.request("final"))
        with self.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
        opened = self.get()
        form = dict(topic_id=TOPIC, week=A, number=opened["number"], review_scene="final",
                    decision="部分通过并结项", note="核对金额", budget="20", budget_basis="add")
        first = self.call(VOTES, dict(form, material=opened["material"]))
        for change in (dict(budget="30"), dict(budget_basis="cut")):
            old = dict(form, material=first["material"])
            form.update(change)
            latest = self.call(VOTES, dict(form, material=first["material"]))
            self.assertEqual(first["items"][0]["updated_at"], latest["items"][0]["updated_at"])
            self.call(VOTES, old, code=409)
            self.assertEqual(self.get()["items"], latest["items"])
            first = latest

    def test_changed_stage_and_material_never_use_the_old_round(self):
        body = self.request()
        with patch.object(legacy, "load_cache", return_value={"classified":{"completion":[{"id":11041}]}}):
            self.assertIn("阶段", self.get()["scene_edit"]["blocked"])
            self.call(PATH, body, code=409)
        self.f.card["latest_hash"]="new-version"
        self.f.sync()
        self.call(PATH, body, code=409)
        with self.store.transaction() as c:
            info=agenda_rounds.read(c,TOPIC,A)
            info.update(bucket="pending")
            agenda_rounds.write(c,TOPIC,A,info)
        self.assertNotIn("scene_edit", self.get())
        self.call(PATH, body, code=409)

    def test_continuation_switch_keeps_the_original_week_and_new_round(self):
        before = self.request()
        self.f.change("reschedule", planned="2026-12-23T17:00")
        self.f.when = fixture.WED
        card = self.f.sync()["items"]["in_progress"][0]
        self.assertEqual(card["review_week"], A)
        self.call(PATH, before, code=409)
        self.assertIn("blocked", self.get(B)["scene_edit"])
        previous = self.store.agenda_context(TOPIC,B)
        result = self.call(PATH, self.request())
        self.assertEqual(result["number"],2)
        self.assertEqual(self.f.sync()["items"]["in_progress"][0]["review_week"], A)
        self.assertEqual(self.store.agenda_context(TOPIC,B), previous)
        self.assertEqual(self.get()["execution"]["scene"],"milestone")
        self.call(VOTES, dict(topic_id=TOPIC, week=A, number=2, decision="", note="保留原期"))
        self.assertTrue(self.get()["items"])

    def test_prior_week_decision_does_not_lock_new_material(self):
        self.f.app.data["meetings"].append(dict(date="2026-12-22",id="old",resolutions=[
            dict(round="1",main_post_url="https://talk.nervos.org/t/11041",decision="肯定与鼓励")]))
        with self.store.transaction() as c:
            c.execute("INSERT INTO review_drafts(topic_id,reply_week,draft_content,created_at) VALUES(?,?,?,?)",
                      (TOPIC,A,"上期草稿",self.f.when))
        self.f.change("cancel")
        self.f.when=fixture.WED
        self.f.card.update(latest_op_floor=24, latest_hash="new floor")
        self.f.sync()
        before=self.store.agenda_context(TOPIC,A)
        self.assertIn("blocked",self.get(A)["scene_edit"])
        self.assertEqual(self.call(PATH,self.request("final",B))["execution"]["scene"],"final")
        self.assertEqual(before,self.store.agenda_context(TOPIC,A))
        self.assertEqual(self.store.query("SELECT draft_content FROM review_drafts"),[{"draft_content":"上期草稿"}])

    def test_first_installment_does_not_lock_and_old_vote_cannot_follow_new_scene(self):
        from test_first_payment import TX, WALLET
        from spark_web import first_payment
        receipt = first_payment.BODY.format(percent="20", amount="40,000", wallet=WALLET, tx_hash=TX)
        with self.store.transaction() as conn:
            conn.execute("""INSERT INTO review_drafts
                (topic_id,reply_week,draft_content,created_at,published_post_id,published_floor)
                VALUES (?,?,?,?,?,?)""", (TOPIC, A, receipt, self.f.when, 789, 13))
        old = self.get()
        self.assertFalse(old["closed"])
        self.call(PATH, self.request("final"))
        with self.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username='hanssen'")
        vote = dict(topic_id=TOPIC, week=A, decision="肯定与鼓励", review_scene="progress", note="")
        self.call(VOTES, dict(vote, number=1), code=409)
        self.call(VOTES, dict(vote, number=2), code=409)
        accepted = self.call(VOTES, dict(vote, number=2, review_scene="final", decision="待补充说明"))
        self.assertEqual(accepted["items"][0]["review_scene"], "final")

    def test_legacy_opinions_need_explicit_confirmation_even_for_same_scene(self):
        self.store.save_meeting_opinion(TOPIC, A, "hanssen", "通过", "历史记录")
        self.assertTrue(self.get()["execution"]["legacy"])
        self.f.when = "2026-12-22T06:44:00+00:00"
        active = self.call(PATH, self.request("progress"))
        self.assertFalse(active["items"])
        self.assertFalse(active["execution"].get("legacy"))
        self.assertEqual(self.store.agenda_context(TOPIC, A)["past"][0]["items"][0]["note"], "历史记录")

    def test_two_open_editors_can_switch_only_once(self):
        from concurrent.futures import ThreadPoolExecutor
        body = self.request()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda scene: self.f.app.call(PATH, dict(body, review_scene=scene))[0],
                                    ("milestone", "final")))
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(self.get()["number"], 2)
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='async_scene_changed'")), 1)


class WindowBoundary(TestCase):
    def test_expiry_opens_only_new_week_without_disturbing_frozen_votes(self):
        import test_review_window
        window = test_review_window.ReviewWindow()
        self.addCleanup(window.doCleanups)
        window.setUp()
        window.seed()
        window.call(fixture.URL, window.preview()[1])
        get = lambda week: window.call(f"{VOTES}?topic_id={TOPIC}&week={week}")
        self.assertIn("blocked", get(A)["scene_edit"])
        self.assertIn("blocked", get(B)["scene_edit"])
        frozen = get(A)["items"]
        window.f.when = "2026-12-23T03:03:00+00:00"
        active = get(B)
        changed = window.call(PATH, dict(topic_id=TOPIC, week=B, number=active["number"],
                                         token=active["scene_edit"]["token"], review_scene="progress"))
        self.assertEqual(changed["execution"]["scene"], "progress")
        self.assertEqual(changed["items"], [])
        self.assertEqual(get(A)["items"], frozen)
        self.assertEqual(len(frozen), 2)
