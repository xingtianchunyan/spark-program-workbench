"""Four disposable sessions on public CellCat and Tranfr material.

All actions are fictional. Optional SPARK_TRANFR_TOPIC is the merged Talk
capture through #30, not an assertion about historical edits or current status.
"""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
from spark_web import execution_signals, forum_intake, legacy, server, weekly_minutes


HOST, A, B, C = cell.HOST, cell.HANS, cell.YIXIU, cell.ZZ
PATH = "/api/meeting-items/matters"
CALENDAR = "/api/meeting-calendar"
NEXT = "2026-12-30"
TRANFR = "10644"


def tranfr_posts():
    path = os.getenv("SPARK_TRANFR_TOPIC")
    if path:
        topic = json.loads(Path(path).read_text(encoding="utf-8"))
        posts = topic["post_stream"]["posts"]
        if (topic["id"] != int(TRANFR) or [p["post_number"] for p in posts] != list(range(1, 31))
                or [p["id"] for p in posts] != topic["post_stream"]["stream"]
                or posts[-1]["id"] != 27306 or "requesting remaining milestone payment" not in posts[-1]["cooked"]):
            raise ValueError("Expected Tranfr #10644 through floor 30")
        return posts
    # Minimal excerpts from https://talk.nervos.org/t/10644/30. Withhold unrelated bodies.
    ids = (25806, 25812, 25817, 25819, 25821, 25824, 25889, 25896, 25956, 25968, 26020, 26041, 26043,
           26084, 26303, 26369, 26454, 26628, 26763, 26961, 27058, 27105, 27107, 27114, 27122, 27123,
           27129, 27132, 27305, 27306)
    posts = [dict(id=i, topic_id=int(TRANFR), post_number=n, hidden=True) for n, i in enumerate(ids, 1)]
    posts[0].update(hidden=False, username="SalmanDev", created_at="2026-08-18T14:04:43.586Z",
                    cooked="A programmable safety net for CKB self-custody")
    posts[21].update(hidden=False, username="SalmanDev", created_at="2026-11-02T17:53:32.990Z",
                     cooked="Thanks, a fork of the cheque lock sounds right.")
    posts[24].update(hidden=False, username="SalmanDev", created_at="2026-11-03T09:52:59.040Z",
                     cooked='<p>Thank you, I appreciate it. <img src="https://talk.nervos.org/images/emoji/apple/'
                            'folded_hands.png?v=15" title=":folded_hands:" class="emoji" alt=":folded_hands:" '
                            'loading="lazy" width="20" height="20"></p>')
    posts[-1].update(hidden=False, username="SalmanDev", created_at="2026-11-09T12:38:42.472Z",
                     updated_at="2026-11-09T12:39:30.585Z", cooked="Tranfr: Project Completion Report\n"
                     "@xingtianchunyan requesting remaining milestone payment. Thank you.")
    return posts


def subject(view, kind, floor=23):
    matching = [m for m in view["matters"]["items"] if m["kind"] == kind and int(m["floor"]) == floor]
    if len(matching) != 1:
        raise AssertionError((kind, floor, [(m["kind"], m["floor"]) for m in view["matters"]["items"]]))
    return matching[0]


class MatterReplay(unittest.TestCase):
    def setUp(self):
        self.f = cell.CellCatReplay()
        self.f.start_at = "2026-12-29T00:45:00+00:00"
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.topic = cell.TOPIC

    def view(self, who, week=cell.WEEK):
        return self.f.call(who, f"{cell.OPINIONS}?topic_id={self.topic}&week={week}")

    def act(self, who, action, state, code=200, **changes):
        payload = dict(topic_id=self.topic, week=cell.WEEK, action=action, version=state["version"], **changes)
        return self.f.call(who, PATH, payload, code)

    def ballot(self, who, item, decision, note, code=200):
        return self.act(who, "vote", item, code, id=item["id"], decision=decision, note=note)

    def no_formal_decision(self, week=cell.WEEK):
        with self.f.store.read_snapshot() as conn:
            last = weekly_minutes.latest(conn, self.topic, week)
            if last:
                self.assertFalse(json.loads(last["opinions"]).get("resolution"))
                self.assertFalse(last["outcome"])
        self.assertFalse(self.f.store.review_drafts())
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def test_morning_reminders_and_evening_final_are_not_two_against_one(self):
        self.f.when = "2026-12-29T01:00:00+00:00"
        first, second = self.view(A), self.view(B)
        self.f.vote(A, first, "提醒更新", "")
        self.f.when = "2026-12-29T02:00:00+00:00"
        self.f.vote(B, second, "提醒更新", "")
        stale = self.view(C)
        self.assertEqual(stale["votes"], {"提醒更新": 2})
        # The actual applicant wrote #23 at 12:55 Beijing. The simulated team
        # discovers it at 15:00, after the other two members had already voted.
        self.f.when = "2026-12-29T07:00:00+00:00"
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        self.f.when = "2026-12-29T11:00:00+00:00"
        self.f.vote(C, stale, "提醒更新", "旧标签页", 409)
        self.f.vote(C, self.view(C), "通过并结项", "模拟评审：第 23 楼")
        for who in self.f.sessions:
            view = self.view(who)
            self.assertEqual(view["period_reviewers"], 3)
            self.assertCountEqual(view["pending_reviewers"], [A, B])
            self.assertEqual((view["votes"], view["majority"]), ({"通过并结项": 1}, ""))
            self.assertEqual(view["items"][0]["username"], C)
            self.assertTrue(subject(view, "final")["primary"])
            previous, = view["period_reviews"]
            self.assertEqual(previous["floor"], 20)
            self.assertCountEqual([row["username"] for row in previous["items"]], [A, B])
            for row in previous["items"]:
                self.assertTrue(row["needs_review"])
                self.assertEqual(row["decision"], "提醒更新")
        self.no_formal_decision()

    def test_voter_discovers_and_reports_missing_application_without_changing_others(self):
        self.f.when = "2026-12-29T01:00:00+00:00"
        original = self.f.vote(A, self.view(A), "提醒更新", "模拟评审：第 20 楼")
        self.f.when = "2026-12-29T07:00:00+00:00"
        before = self.view(C)["matters"]
        self.assertTrue(before["can_propose"])
        self.assertFalse(before["can_merge"])
        discovered = self.act(C, "discover", before)
        self.f.fetch.assert_called_once_with(cell.TOPIC)
        self.assertIn(23, discovered["matters"]["floors"])
        self.assertNotIn(22, discovered["matters"]["floors"])  # committee reply
        self.assertEqual(discovered["items"], original["items"])
        self.act(C, "propose", before, 409, kind="final", floor=23)
        self.act(C, "propose", discovered["matters"], 400, kind="final", floor=22)
        created = self.act(C, "propose", discovered["matters"], kind="final", floor=23)
        final = subject(created, "final")
        self.assertFalse(final["primary"])
        self.f.when = "2026-12-29T11:00:00+00:00"
        self.ballot(B, final, "通过并结项", "误用其他会话的表单", 409)
        self.ballot(C, final, "通过并结项", "模拟第 23 楼")
        self.ballot(C, final, "待补充说明", "过时表单", 409)
        for who in self.f.sessions:
            view = self.view(who)
            self.assertEqual(view["items"], original["items"])
            row, = subject(view, "final")["items"]
            self.assertEqual((row["username"], row["decision"]), (C, "通过并结项"))
            self.assertFalse(row["needs_review"])
        self.no_formal_decision()
        # Adoption changes the primary subject. Keep the advisory ballot visible
        # without silently counting it as a vote for the newly adopted subject.
        self.f.when = "2026-12-29T11:15:00+00:00"
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        adopted = self.view(C)
        self.assertFalse(adopted["votes"])
        row, = subject(adopted, "final")["merged_reviews"]
        self.assertEqual((row["username"], row["needs_review"]), (C, True))
        self.f.when = "2026-12-29T11:30:00+00:00"
        self.f.vote(C, adopted, "通过并结项", "本人确认")
        confirmed = self.view(HOST)
        self.assertEqual(confirmed["votes"], {"通过并结项": 1})
        self.assertFalse(subject(confirmed, "final")["merged_reviews"][0]["needs_review"])
        self.no_formal_decision()

    def test_voter_discovery_suspends_automatic_reminder_before_liaison_adopts_delivery(self):
        self.f.when = "2026-12-29T01:00:00+00:00"
        self.f.vote(A, self.view(A), "提醒更新", "")
        self.f.when = "2026-12-29T02:00:00+00:00"
        prior = self.f.vote(B, self.view(B), "提醒更新", "")
        self.assertEqual(prior["majority"], "提醒更新")
        with self.f.store.read_snapshot() as conn:
            self.assertTrue(weekly_minutes.settled(conn, cell.TOPIC, cell.WEEK))
            self.assertTrue(weekly_minutes.resolutions(conn, cell.WEEK))
        self.f.when = "2026-12-29T07:00:00+00:00"
        new = self.act(C, "discover", self.view(C)["matters"])
        self.assertTrue(new["materials"]["pending"])
        offered = self.act(C, "propose", new["matters"], kind="final", floor=23)
        self.f.when = "2026-12-29T11:00:00+00:00"
        self.ballot(C, subject(offered, "final"), "通过并结项", "模拟结项意见")
        for who in self.f.sessions:
            view = self.view(who)
            self.assertEqual(view["items"], prior["items"])
            self.assertCountEqual(view["pending_reviewers"], [A, B])
            self.assertEqual((view["votes"], view["majority"]), ({}, ""))
            self.assertEqual(subject(view, "final")["votes"], {"通过并结项": 1})
        for who in (A, B):
            tasks = self.f.call(who, "/api/committee-tasks?contract=v1")["tasks"]["vote"]
            self.assertEqual([r["status"] for r in tasks if r["topic_id"] == cell.TOPIC], ["事项待核对"])
        with self.f.store.read_snapshot() as conn:
            self.assertFalse(weekly_minutes.settled(conn, cell.TOPIC, cell.WEEK))
            self.assertFalse(weekly_minutes.resolutions(conn, cell.WEEK))
        self.assertFalse(self.f.store.review_drafts())

    def test_same_floor_disagreement_requires_liaison_and_never_transfers_votes(self):
        self.f.when = "2026-12-29T07:00:00+00:00"
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        added = self.act(A, "propose", self.view(A)["matters"], kind="milestone", floor=23)
        other = subject(added, "milestone")
        self.assertTrue(other["disputed"])
        source, target = other["id"], subject(added, "final")["id"]
        prior = self.view(HOST)["matters"]
        self.assertTrue(prior["can_merge"])
        self.ballot(A, other, "通过评审", "模拟阶段意见")
        self.act(B, "merge", self.view(B)["matters"], 403, id=source, target=target)
        self.act(HOST, "merge", prior, 409, id=source, target=target)
        merged = self.act(HOST, "merge", self.view(HOST)["matters"], id=source, target=target)
        self.assertFalse(merged["votes"])
        self.assertFalse(merged["items"])
        self.assertNotIn(source, [r["id"] for r in merged["matters"]["items"]])
        for who in self.f.sessions:
            primary = subject(self.view(who), "final")
            self.assertFalse(primary["disputed"])
            row, = primary["merged_reviews"]
            self.assertEqual((row["note"], row["username"], row["needs_review"]), ("模拟阶段意见", A, True))
        self.f.when = "2026-12-29T08:00:00+00:00"
        self.f.vote(A, self.view(A), "待补充说明", "模拟本人复核")
        current = self.view(C)
        prior, = subject(current, "final")["merged_reviews"]
        self.assertEqual((prior["decision"], prior["needs_review"]), ("通过评审", False))
        self.assertEqual(current["votes"], {"待补充说明": 1})
        self.no_formal_decision()

    def load_tranfr(self, posts=None):
        """Replay only the public material available in the selected floor range."""
        self.topic = TRANFR
        posts = tranfr_posts() if posts is None else posts
        card = dict(id=int(TRANFR), title="Tranfr", author="SalmanDev", url="https://talk.nervos.org/t/10644",
                    posts_count=len(posts), highest_post_number=len(posts))
        board = dict(classified=dict(in_progress=[card], spark_program={}))
        self.enterContext(patch.object(legacy, "load_cache", return_value=board))
        source = dict(id=int(TRANFR), post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        self.f.fetch.return_value = source
        forum_intake.capture(self.f.store, card, source, self.f.when)
        refreshed, snapshots, observations, history = legacy.collect_known_posts(
            board["classified"], lambda _: posts, self.f.when, {})
        updates = refreshed["applicant_updates"]
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS=refreshed, _APPLICANT_SNAPSHOT=snapshots,
                                         _TOPIC_SNAPSHOT=(updates, history), _EXECUTION_SNAPSHOT=(updates, observations)))
        server._sync_agenda(refreshed)

    def test_real_tranfr_thanks_with_forum_emoji_keeps_existing_review(self):
        posts = tranfr_posts()
        thanks = posts[24]["cooked"]
        for body in (thanks.replace("talk.nervos.org", "example.invalid"),
                     thanks.replace("/images/emoji/", "/uploads/"),
                     thanks + '<img src="/evidence.png">',
                     thanks + '<a href="https://example.invalid">demo</a>',
                     thanks + " Please review M4."):
            post = dict(cooked=body)
            self.assertFalse(execution_signals.is_courtesy(execution_signals.applicant_text(post), post))
        self.load_tranfr(posts[:24])
        opened = self.view(A)
        self.assertEqual(opened["floor"], 22)
        choice = "肯定与鼓励" if opened["execution"]["scene"] == "progress" else "待补充说明"
        saved = self.f.call(A, cell.OPINIONS, dict(topic_id=TRANFR, week=cell.WEEK, number=opened["number"],
            material=opened["material"], review_scene=opened["execution"]["scene"], decision=choice,
            note="模拟对第 22 楼的意见"))
        self.f.when = "2026-12-29T03:00:00+00:00"
        self.f.fetch.return_value = dict(id=int(TRANFR),
            post_stream=dict(posts=posts[:25], stream=[p["id"] for p in posts[:25]]))
        updated = self.f.call(HOST, cell.REFRESH, dict(topic_id=TRANFR, week=cell.WEEK))
        self.assertEqual(updated["materials"]["latest_floor"], 25)
        self.assertEqual(updated["number"], saved["number"])
        self.assertEqual(updated["items"], saved["items"])
        self.assertEqual(updated["votes"], {choice: 1})
        self.assertEqual(self.view(B)["pending_reviewers"], [])
        self.no_formal_decision()

    def test_tranfr_payment_and_delivery_remain_separate(self):
        self.load_tranfr()
        current = self.view(A)
        payment = subject(current, "payment", 30)
        self.assertFalse(payment["primary"])
        self.ballot(HOST, subject(self.view(HOST), "payment", 30), "同意拨款", "联络员无表决权", 403)
        second = subject(self.view(B), "payment", 30)
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(self.ballot, A, payment, "同意拨款", "模拟请款意见")
            two = pool.submit(self.ballot, B, second, "同意拨款", "独立付款意见")
            one.result()
            two.result()
        current = self.view(C)
        if not any(m["kind"] == "final" and int(m["floor"]) == 30 for m in current["matters"]["items"]):
            current = self.act(C, "propose", current["matters"], kind="final", floor=30)
        final = subject(current, "final", 30)
        if final["primary"]:
            self.f.call(C, cell.OPINIONS, dict(topic_id=TRANFR, week=cell.WEEK, number=current["number"],
                material=current["material"], review_scene="final", decision="通过并结项", note="模拟交付评审"))
        else:
            self.ballot(C, final, "通过并结项", "模拟交付评审")
        self.act(HOST, "merge", self.view(HOST)["matters"], 409, id=payment["id"], target=final["id"])
        for who in self.f.sessions:
            view = self.view(who)
            self.assertCountEqual([row["username"] for row in subject(view, "payment", 30)["items"]], [A, B])
            self.assertEqual(subject(view, "payment", 30)["votes"], {"同意拨款": 2})
            self.assertEqual(subject(view, "final", 30)["items"][0]["username"], C)
            self.assertFalse(view["majority"])
        self.no_formal_decision()

    def test_delivery_first_keeps_zero_vote_payment_on_each_homepage(self):
        self.load_tranfr()

        def tasks(who):
            groups = self.f.call(who, "/api/committee-tasks?contract=v1")["tasks"]
            rows = [(group, r) for group in ("vote", "waiting", "followup") for r in groups[group]
                    if r.get("topic_id") == TRANFR and r.get("kind") == "vote"]
            self.assertLessEqual(len(rows), 1)
            return rows[0] if rows else (None, {})

        for who in (A, B, C):
            state = self.view(who)
            self.f.call(who, cell.OPINIONS, dict(topic_id=TRANFR, week=cell.WEEK, number=state["number"],
                material=state["material"], review_scene=state["execution"]["scene"],
                decision="通过评审", note="模拟只验收交付"))
            self.assertEqual(tasks(who)[0], "vote")
        self.assertEqual(self.view(A)["votes"], {"通过评审": 3})
        self.assertEqual(subject(self.view(C), "payment", 30)["votes"], {})
        self.ballot(A, subject(self.view(A), "payment", 30), "", "留言不算表态")
        for n, who in enumerate((A, B, C)):
            for member in (A, B, C)[n:]:
                group, row = tasks(member)
                self.assertEqual(group, "vote")
                self.assertIn(f"拨款申请 {n}/3", row["next"])
            self.assertCountEqual(tasks(HOST)[1]["missing"], (A, B, C)[n:])
            self.ballot(who, subject(self.view(who), "payment", 30), "同意拨款", "独立意见")
            if n < 2:
                self.assertEqual(tasks(who)[0], "waiting")
        for who in (A, B, C):
            self.assertIsNone(tasks(who)[0])
        self.assertEqual(tasks(HOST)[1].get("missing", []), [])
        self.assertEqual(subject(self.view(A), "payment", 30)["votes"], {"同意拨款": 3})
        self.assertFalse(self.f.store.review_drafts())
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def test_only_open_ballots_count_even_on_the_same_floor(self):
        from spark_web import review_matters as matters, review_calendar
        self.load_tranfr()
        self.ballot(A, subject(self.view(A), "payment", 30), "同意拨款", "模拟")
        with self.f.store.transaction() as conn:
            info = self.f.store.agenda_context(TRANFR, cell.WEEK, connection=conn)
            payment = dict(floor="30", scene="milestone", status="open",
                           matters=dict(review="handled", payment="open"))
            execution = dict(scene="milestone", request_floor="30", review_items=[
                payment, dict(floor="22", status="open", matters=dict(question="open")),
                dict(floor="10", status="reference")])

            def due():
                return matters.pending_members(conn, TRANFR, cell.WEEK, info, execution)

            self.assertEqual(due(), {B, C})
            for status in ("waiting", "handled"):
                payment["matters"]["payment"] = status
                self.assertEqual(due(), set())
            payment["matters"]["payment"] = "open"
            review_calendar.put(conn, review_calendar.EVENT + cell.WEEK, dict(status="finished"))
            self.assertEqual(due(), set())

    def test_amount_only_edit_reopens_payment_without_invalidating_delivery(self):
        # Synthetic edit of the public payment sentence. Neither test amount
        # is represented as an actual claim, a grant or a blockchain payment.
        posts = tranfr_posts()
        last = posts[-1]
        last["cooked"] = last["cooked"].replace("requesting remaining milestone payment.",
                                                "requesting remaining milestone payment of 20,000 CKB.")
        self.assertIn("payment of 20,000 CKB", last["cooked"])
        self.load_tranfr(posts)
        self.ballot(A, subject(self.view(A), "payment", 30), "同意拨款", "依据模拟旧金额")
        current = self.view(B)
        if not any(m["kind"] == "final" and int(m["floor"]) == 30 for m in current["matters"]["items"]):
            current = self.act(B, "propose", current["matters"], kind="final", floor=30)
        self.ballot(B, subject(current, "final", 30), "通过并结项", "仅核对交付")
        stale = subject(self.view(A), "payment", 30)
        self.f.when = "2026-12-29T07:00:00+00:00"
        last["updated_at"] = "2026-12-29T06:30:00+00:00"
        last["cooked"] = last["cooked"].replace("20,000 CKB", "30,000 CKB")
        self.act(C, "discover", self.view(C)["matters"])
        self.ballot(A, stale, "同意拨款", "模拟旧页面再次提交", 409)
        changed = self.view(HOST)
        payment = subject(changed, "payment", 30)
        self.assertTrue(payment["items"][0]["needs_review"])
        self.assertFalse(payment["votes"])
        delivery = subject(changed, "final", 30)
        self.assertFalse(delivery["items"][0]["needs_review"])
        self.assertEqual(delivery["votes"], {"通过并结项": 1})
        self.ballot(A, subject(self.view(A), "payment", 30), "暂缓拨款", "模拟复核后意见")
        self.assertEqual(subject(self.view(A), "payment", 30)["votes"], {"暂缓拨款": 1})
        self.no_formal_decision()

    def refresh_week(self):
        # Only replace the public transport and the historical clock. The POST
        # must run the normal roster, calendar, evidence and routing logic.
        with patch.object(server, "fetch_topic", return_value=self.f.topic) as fetch:
            result = self.f.call(HOST, "/api/meeting-items/refresh", {})
            fetch.assert_called_once_with(cell.TOPIC, ingest=False)
            self.assertEqual(result["checks"][cell.TOPIC]["outcome"], "updated", result["checks"])

    def open_overlap(self):
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE sessions SET expires_at='2027-01-02T00:00:00+00:00'")
        self.f.when = "2026-12-29T06:00:00+00:00"
        self.f.call(HOST, cell.REFRESH, cell.SUBJECT)
        first = self.f.call(HOST, CALENDAR)["periods"][0]
        cancel = dict(action="cancel", week=cell.WEEK, revision=first["revision"])
        self.f.call(A, CALENDAR, cancel, 403)
        cancelled = self.f.call(HOST, CALENDAR, cancel)["periods"][0]
        self.assertEqual(cancelled["status"], "cancelled")
        req = dict(action="preview_window", week=cell.WEEK, revision=cancelled["revision"],
                   start=NEXT + "T00:00", end="2026-12-31T23:59")
        preview = self.f.call(HOST, CALENDAR, req)
        self.f.call(HOST, CALENDAR, dict(req, action="window", fingerprint=preview["fingerprint"]))
        # A simulated member reads #23 as a milestone rather than a final.
        self.act(A, "propose", self.view(A)["matters"], kind="milestone", floor=23)
        self.f.when = "2026-12-30T02:00:00+00:00"
        self.refresh_week()
        fresh, prior = self.f.call(HOST, CALENDAR)["periods"][:2]
        self.assertEqual((fresh["week"], fresh["status"]), (NEXT, "scheduled"))
        self.assertEqual((prior["week"], prior["status"]), (cell.WEEK, "cancelled"))
        self.assertFalse(prior.get("auto_finish_at"))
        self.assertEqual(prior["keep"], [cell.TOPIC])
        self.assertTrue(self.view(B)["matters"]["can_vote"])
        self.assertFalse(self.view(B, NEXT)["matters"]["can_vote"])
        return prior

    def check_handoff(self):
        for _ in range(2):
            self.refresh_week()
            fresh, prior = self.f.call(HOST, CALENDAR)["periods"][:2]
            self.assertEqual(prior["status"], "finished")
            self.assertFalse(prior.get("auto_finished"))
            self.assertEqual(fresh["keep"], [cell.TOPIC])
            for who in self.f.sessions:
                current = self.view(who, NEXT)
                self.assertEqual(current["period_reviewers"], 0)
                item = subject(current, "milestone")
                self.assertEqual((item["items"], item["votes"]), ([], {}))
                entry, = item["history"]
                self.assertEqual((entry["origin_week"], entry["username"], entry["decision"]),
                                 (cell.WEEK, B, "通过评审"))
        old = subject(self.view(B), "milestone")
        self.assertTrue(old["read_only"])
        self.ballot(B, old, "待补充说明", "旧评审期不可写", 409)
        renewed = subject(self.view(C, NEXT), "milestone")
        self.f.call(C, PATH, dict(action="vote", topic_id=cell.TOPIC, week=NEXT, id=renewed["id"],
                                  version=renewed["version"], decision="待补充说明", note="模拟新一期意见"))
        current = subject(self.view(A, NEXT), "milestone")
        self.assertEqual(current["votes"], {"待补充说明": 1})
        self.assertEqual(len(current["history"]), 1)
        self.assertEqual(subject(self.view(A), "milestone")["votes"], {"通过评审": 1})
        # Later edits of the same floor only affect the new period.
        post = self.f.topic["post_stream"]["posts"][-1]
        post["cooked"] += "<p>模拟变更 M4 验收范围，增加新的交付要求。</p>"
        # Batch refresh now archives the complete source. Different versions
        # at the same capture instant must conflict, then a later edit can proceed.
        post["updated_at"] = self.f.when
        self.f.call(C, PATH, dict(action="discover", topic_id=cell.TOPIC, week=NEXT,
                                  version=self.view(C, NEXT)["matters"]["version"]), 409)
        self.f.when = (dt.datetime.fromisoformat(self.f.when) + dt.timedelta(seconds=1)).isoformat()
        self.f.call(C, PATH, dict(action="discover", topic_id=cell.TOPIC, week=NEXT,
                                  version=self.view(C, NEXT)["matters"]["version"]))
        self.assertFalse(subject(self.view(A, NEXT), "milestone")["votes"])
        self.assertEqual(subject(self.view(A), "milestone")["votes"], {"通过评审": 1})
        self.no_formal_decision()
        self.no_formal_decision(NEXT)

    def test_supplement_deadline_waits_for_manual_handoff_without_copying_vote(self):
        self.open_overlap()
        self.f.when = "2026-12-31T15:59:59+00:00"
        self.ballot(B, subject(self.view(B), "milestone"), "通过评审", "模拟补评末分钟")
        self.f.when = "2026-12-31T16:00:00+00:00"
        # A pilot supplement expiring is not a request to finish this period.
        # The later seat cannot replace material for a still-merged subject.
        with patch.object(server, "fetch_topic", return_value=self.f.topic) as fetch:
            batch = self.f.call(HOST, "/api/meeting-items/refresh", {})
            fetch.assert_not_called()
        self.assertEqual(batch["checks"][cell.TOPIC]["outcome"], "failed")
        self.assertIn(cell.WEEK, batch["checks"][cell.TOPIC]["message"])
        preview = self.f.call(HOST, CALENDAR)["periods"][1]
        self.assertEqual((preview["week"], preview["status"]), (cell.WEEK, "cancelled"))
        self.assertEqual(subject(self.view(B), "milestone")["votes"], {"通过评审": 1})
        finish = dict(action="finish", week=cell.WEEK, revision=preview["revision"],
                      work_version=preview["work_version"])
        self.f.call(A, CALENDAR, finish, 403)
        self.f.call(HOST, CALENDAR, finish)
        self.check_handoff()

    def test_early_finish_requires_new_preview_after_supplement(self):
        before = self.open_overlap()
        finish = dict(action="finish", week=cell.WEEK, revision=before["revision"],
                      work_version=before["work_version"])
        self.ballot(B, subject(self.view(B), "milestone"), "通过评审", "模拟补评")
        self.f.call(HOST, CALENDAR, finish, 409)
        preview = self.f.call(HOST, CALENDAR)["periods"][1]
        self.assertEqual(preview["keep"], [cell.TOPIC])
        self.assertNotEqual(preview["work_version"], before["work_version"])
        self.f.call(HOST, CALENDAR, dict(finish, revision=preview["revision"], work_version=preview["work_version"]))
        self.check_handoff()
