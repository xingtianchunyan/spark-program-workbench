"""Personal tasks are a read-only projection, never a second source of queue state."""
import unittest
from unittest.mock import patch

from spark_web import committee_tasks, meeting_agenda, server
import test_panel_meeting_guard as fixture
import test_review_calendar as calendar

URL = "/api/committee-tasks"
A, B, C = "hanssen", "yixiu.ckbfans.bit", "zz_tovarishch"
HOST = "xingtianchunyan"


def find(rows, topic):
    return next((row for row in rows if row["topic_id"] == topic), None)


class TaskPanel(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.PanelMeetingTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.store, self.week, self.get = f.store, f.week, f.app.call
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server, "WALLET_ONLY_LOGIN", False))
        self.enterContext(patch.object(server.legacy, "fetch_topic_posts", side_effect=AssertionError("offline")))
        self.enterContext(patch.object(server.legacy, "fetch_topic", side_effect=AssertionError("offline")))
        self.enterContext(patch.object(server.legacy, "applicant_snapshot", return_value={}))
        with self.store.transaction() as conn:
            for name, talk in [("editor", " @Yixiu.ckbfans.bit "), ("team3", C), ("host", HOST)]:
                conn.execute("INSERT INTO users VALUES (?,?,?,?,?,?)", (name, "", "viewer", talk, 1, server.utcnow()))
                conn.execute("INSERT INTO sessions VALUES (?,?,?,?,?)",
                             (server._team_token_hash(name), name, "test", "9999-01-01T00:00:00+00:00", server.utcnow()))

    def read(self, token="host"):
        code, result = self.get(URL, token=token)
        self.assertEqual(code, 200, result)
        self.assertEqual(set(result), {"member", "week", "tasks"})
        return result["tasks"]

    def draft(self, week=None):
        return self.store.save_review_draft("500", "Beta", "", "reply", "PRIVATE_BODY",
                                            analysis="PRIVATE_ANALYSIS", basis={"memo": "PRIVATE_MEMO"},
                                            reply_week=week or self.week, replace_untouched=False)

    def test_workbench_requires_a_bound_non_guest_session_and_keeps_wallet_gate(self):
        for path in [URL, URL + "/detail?topic_id=500"]:
            self.assertEqual(self.get(path, authenticated=False)[0], 401)
            with patch.object(server.Handler, "_session", return_value=dict(role="guest", forum_username=A)):
                self.assertEqual(self.get(path)[0], 401)
            with patch.object(server.Handler, "_session", return_value=dict(role="operator", forum_username="outsider")):
                self.assertEqual(self.get(path)[0], 403)
        self.assertEqual(self.get("/api/review-panel")[0], 401)
        self.assertEqual(self.get("/api/review-panel/detail?topic_id=500")[0], 401)
        self.assertEqual(self.get(URL + "/detail?topic_id=01")[0], 400)
        self.assertEqual(self.get(URL + "/detail?topic_id=500&topic_id=600")[0], 400)
        self.assertEqual(self.get(URL + "/detail?topic_id=12345789")[0], 404)
        self.assertTrue(self.get("/api/workbench")[1]["session"]["committee_member"])

    def test_detail_matches_wallet_without_binding_request_identity(self):
        code, result = self.get(URL + "/detail?topic_id=500&member=" + HOST)
        self.assertEqual(code, 200, result)
        self.assertEqual(result["member"], A)
        self.assertEqual(self.get("/api/review-panel/detail?topic_id=500", token=self.f.token)[1], result)

    def test_talk_and_local_identities_shared_but_no_private_fields_or_impersonation(self):
        server._sync_agenda(self.f.cached)
        self.draft()
        self.store.save_meeting_opinion("500", self.week, A, "", "PRIVATE_OPINION")
        before = self.store.query("SELECT * FROM audit_events")
        web = self.get(URL + "?member=" + HOST + "&username=host&week=2001-01-01")[1]
        self.assertEqual(web["member"], A)
        self.assertEqual(web["week"], self.week)
        for marker in ["PRIVATE_", "csrf_token", "missing", "automatic", "operator", "config"]:
            self.assertNotIn(marker, str(web))
        panel = self.f.panel()
        self.assertEqual(panel["tasks"], web["tasks"])
        self.assertEqual(before, self.store.query("SELECT * FROM audit_events"))
        self.assertFalse(self.store.query("SELECT * FROM review_draft_reviews"))
        with self.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username='outsider' WHERE username='operator'")
        self.assertEqual(self.get(URL)[0], 401)
        self.assertEqual(self.get(URL, token=self.f.token)[0], 401)

    def test_comment_is_not_vote_and_missing_names_are_liaison_only(self):
        server._sync_agenda(self.f.cached)
        self.store.save_meeting_opinion("500", self.week, A, "", "建议通过")
        self.store.save_meeting_opinion("500", self.week, C, "待定", "")
        panel = self.f.panel()
        self.assertEqual(find(panel["projects"], "500")["own_status"], "仅留言")
        self.assertEqual(find(panel["tasks"]["vote"], "500")["status"], "仅留言")
        self.assertFalse(find(panel["tasks"]["waiting"], "500"))
        host = self.read()
        self.assertFalse(host["vote"])
        self.assertEqual(find(host["waiting"], "500")["missing"], [A, B])
        self.store.save_meeting_opinion("500", self.week, A, "待定 · 偏拒绝", "已核实")
        panel = self.f.panel()
        self.assertEqual(find(panel["projects"], "500")["own_status"], "已投票")
        self.assertFalse(find(panel["tasks"]["vote"], "500"))
        self.assertEqual(find(panel["tasks"]["waiting"], "500")["status"], "已投票")
        self.assertEqual(find(self.read()["waiting"], "500")["missing"], [B])
        self.store.save_meeting_opinion("500", self.week, B, "拒绝", "证据不足")
        self.assertFalse(find(self.read()["waiting"], "500"))

    def test_multiple_drafts_keep_distinct_targets_and_text_approval_is_not_review(self):
        one, two = self.draft(), self.draft()
        doc = self.store.review_document(one, "operator")
        self.store.set_review_approval(one, "operator", doc["revision"], True, round_token=doc["round_token"])
        rows = self.f.panel()["tasks"]["review"]
        self.assertEqual([d["draft_id"] for d in rows], [one, two])
        self.assertEqual([d["number"] for d in rows], [1, 2])
        self.assertEqual(rows[0]["status"], "待审阅 · 同意措辞")
        self.assertEqual(self.read()["review"][0]["missing"], [A, B, C])
        self.store.mark_review_draft(one, "operator")
        self.store.mark_review_draft(one, "editor")
        mine = self.f.panel()["tasks"]
        self.assertEqual(mine["waiting"][0]["draft_id"], one)
        self.assertEqual(mine["waiting"][0]["status"], "已审阅 · 同意措辞")
        self.assertEqual(self.read()["review"][0]["missing"], [C])
        self.store.mark_review_draft(one, "team3")
        self.assertEqual(self.f.panel()["tasks"]["reviewed"][0]["draft_id"], one)
        self.assertEqual(self.read()["review"][0]["missing"], [])
        # The liaison can personally review, but cannot substitute for a voting member.
        self.store.mark_review_draft(two, "host")
        self.assertEqual(self.read()["waiting"][0]["missing"], [A, B, C])

    def test_expiration_never_approves_and_personal_reopen_has_its_own_clock(self):
        item = self.draft()
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET created_at='2000-01-01',review_started_at=NULL")
        self.assertFalse(self.f.panel()["tasks"]["review"])
        self.assertEqual(self.f.panel()["tasks"]["reviewed"][0]["status"], "超期自动已阅")
        expired = self.read()["reviewed"][0]
        self.assertEqual(expired["automatic"], [A, B, C])
        self.assertEqual(expired["missing"], [])
        doc = self.store.review_document(item, "operator")
        self.store.reopen_review_draft(item, "operator", round_token=doc["round_token"])
        self.assertEqual(self.f.panel()["tasks"]["review"][0]["status"], "待审阅")
        waiting = self.read()["waiting"][0]
        self.assertEqual(waiting["missing"], [A])
        self.assertEqual(waiting["automatic"], [B, C])
        self.assertEqual(self.store.query("SELECT approved_at FROM review_draft_reviews")[0]["approved_at"], None)

    def test_pending_across_weeks_matches_real_queue_and_omits_published_or_closed_history(self):
        older = self.draft("2025-01-01")
        inactive, current = self.draft("2025-02-05"), self.draft()
        with self.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET created_at='2025-02-05',review_started_at=NULL WHERE id=?", (inactive,))
        self.assertEqual([d["draft_id"] for d in self.read()["review"]],
                         [d["id"] for d in self.store.review_drafts("pending", "host")])
        self.assertEqual([d["draft_id"] for d in self.read()["review"]], [older, current])
        accepted = self.store.mark_review_draft(current, "operator")
        self.store.set_draft_publication(current, accepted["revision"], "operator", dict(
            id=12345, post_number=2, url="https://talk.nervos.org/t/500/2", created_at=self.week))
        self.assertEqual([row["draft_id"] for group in self.read().values() for row in group], [older])


class BallotContext(unittest.TestCase):
    def test_continuation_routes_to_original_week_and_shows_missing_once(self):
        f = calendar.Calendar()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.change("reschedule", planned="2026-12-23T17:00")
        f.app.store.save_meeting_opinion("11041", calendar.A, C, "通过", "上周意见")
        f.when = calendar.WED
        f.sync()
        tasks = f.call(URL)["tasks"]
        items = [row for group in tasks.values() for row in group if row["topic_id"] == "11041"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["week"], calendar.A)
        self.assertEqual(items[0]["missing"], [A, B])

    def test_no_spurious_vote_and_single_deferred_task_even_with_missing_ballots(self):
        rows = [dict(topic_id=str(i), title=str(i), **flags) for i, flags in enumerate([
            dict(closed=True, number=0), dict(closed=True, number=2), dict(archived=True),
            dict(review_optional=True), dict(followup_required=True, followup_deferred=True),
            dict(warning="材料变更")])]
        opinions = {"5": [dict(username=A, decision="通过", origin_week=calendar.A),
                          dict(username=B, decision="通过")]}
        for member in (A, HOST):
            tasks = dict(vote=[], waiting=[], followup=[])
            committee_tasks._ballots(tasks, rows, opinions, member, calendar.B)
            self.assertEqual(rows[0]["own_status"], "待同步")
            self.assertEqual(sorted(row["topic_id"] for group in tasks.values() for row in group), ["4", "5"])
            if member == A:
                self.assertIn("重新表决", find(tasks["vote"], "5")["next"])
            else:
                self.assertEqual(tasks["followup"][0]["missing"], sorted(meeting_agenda.VOTING_MEMBERS))
                self.assertIn("暂缓", tasks["followup"][0]["next"])
                self.assertEqual(tasks["waiting"][0]["missing"], [A, C])
