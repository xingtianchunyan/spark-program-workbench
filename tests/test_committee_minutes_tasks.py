"""Real loopback and SQLite. The five-project early end is replayed on both sides of Wednesday."""
import unittest
from unittest.mock import patch

from spark_web import execution_signals, mcp_tools, server, storage, weekly_minutes
import test_review_calendar as calendar
from test_committee_tasks import A, B, C, HOST

TASKS = "/api/committee-tasks?contract=v1"
TOPICS = ("501", "502", "503", "504", "505")
VOTES = (("通过",) * 3, ("通过",) * 2, ("通过", "拒绝"), ("待定",), ())


def ballots(tasks, topic):
    return [(key, item) for key, items in tasks.items() for item in items
            if item["topic_id"] == topic and item["kind"] == "vote"]


class MinutesTasks(unittest.TestCase):
    def setUp(self):
        f = self.f = calendar.Calendar()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.db = f.app.store
        self.enterContext(patch.object(storage, "utcnow", side_effect=lambda: f.when))
        self.enterContext(patch.object(mcp_tools, "utcnow", side_effect=lambda: f.when))
        self.tools = {}
        mcp_tools.register_tools(lambda func: self.tools.setdefault(func.__name__, func))
        self.enterContext(patch.object(server, "WALLET_ONLY_LOGIN", False))
        self.enterContext(patch.object(server.legacy, "applicant_snapshot", return_value={}))
        self.enterContext(patch.object(server.legacy, "fetch_topic_posts", side_effect=AssertionError("offline")))
        self.enterContext(patch.object(server.legacy, "fetch_topic", side_effect=AssertionError("offline")))
        self.enterContext(patch.object(server, "WALLET_BINDINGS", {"host": HOST}))
        self.wallet = "ckb-wallet.host.demo"
        with self.db.transaction() as conn:
            for name, user, token in (("operator", HOST, self.wallet), ("a", A, "a"), ("b", B, "b"), ("c", C, "c")):
                if name != "operator":
                    conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)", (name, "", "viewer", user, 1, f.when))
                conn.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                             (server._team_token_hash(token), name, f.app.csrf, "9999-01-01T00:00:00Z", f.when))
        f.snapshot["items"] = {"pre_review": [
            dict(post_id=t, title="New " + t, body_hash="original " + t) for t in TOPICS]}
        server.legacy.load_cache.return_value = {"classified": {"spark_program": {"pre_review": [
            dict(id=int(t), title="New " + t) for t in TOPICS]}}}
        f.sync()
        for topic, votes in zip(TOPICS, VOTES):
            for name, vote in zip((A, B, C), votes):
                self.db.save_meeting_opinion(topic, calendar.A, name, vote, "")

    def early_end(self):
        room = self.f.call("/api/live-meeting", dict(action="start"))
        self.assertTrue(set(TOPICS).issubset({r["topic_id"] for r in room["queue"]}))
        self.f.call("/api/live-meeting", dict(action="end", session_id=room["session_id"],
                                             revision=room["revision"], force=True))

    def wednesday(self):
        self.f.when = calendar.WED
        self.f.snapshot["items"]["pre_review"] = []
        server.legacy.load_cache.return_value = {}
        self.f.sync()

    def read(self, token=None):
        return self.f.call(TASKS, token=token, csrf=False)["tasks"]

    def pending(self, owner, member):
        with self.db.read_snapshot() as conn:
            return self.tools["my_pending"](conn, dict(owner=owner, member=member, prepare=False))

    def assert_five(self):
        with self.db.read_snapshot() as conn:
            before = list(conn.iterdump())
        tasks = self.read()
        self.assertFalse(self.pending("operator", HOST)["followups"]["items"])
        _, rows, _ = server._weekly_rows(dict(week=calendar.A))
        self.assertEqual([row["topic_id"] for row in tasks["followup"]], list(TOPICS[:4]))
        self.assertEqual([row["topic_id"] for row in tasks["waiting"]], [TOPICS[-1]])
        for topic, missing in zip(TOPICS, ([], [C], [C], [B, C], [A, B, C])):
            (key, item), = ballots(tasks, topic)
            self.assertEqual((item["missing"], item["week"], item["round_number"]), (missing, calendar.A, 1))
            self.assertFalse(item["followup_deferred"])
            if topic == TOPICS[-1]:
                self.assertEqual(key, "waiting")
                self.assertFalse(item.get("meeting_deferred"))
                continue
            self.assertEqual((key, item["followup_kind"]), ("followup", "minutes"))
            self.assertTrue(item["meeting_deferred"])
            self.assertEqual(item["status"], "已暂缓")
            self.assertNotIn("催票", item["next"])
            target = item["target"]
            self.assertEqual(target, dict(type="minutes", week=calendar.A, topic_id=topic,
                                          round_number=1, key=target["key"]))
            entry = rows[target["key"]]
            self.assertEqual((entry["topic_id"], entry["round"]), (topic, "1"))
            self.assertEqual(item["minutes_reason"], entry["reason"])
        self.assertEqual(self.db.query("SELECT id FROM review_drafts"), [])
        for token, member in zip(("a", "b", "c"), (A, B, C)):
            personal = self.read(token)
            for topic in TOPICS[:4]:
                self.assertEqual(ballots(personal, topic), [])
            (group, item), = ballots(personal, TOPICS[-1])
            self.assertEqual((group, item["week"], item["vote_state"]), ("vote", calendar.A, "none"))
            detail = self.f.call("/api/committee-tasks/detail?contract=v1&topic_id=505", token=token)
            for field in ("topic_id", "week", "round_number", "material_week"):
                self.assertEqual(item[field], detail[field])
            # The existing MCP surface reports missing votes even on a deferred project.
            projects = self.pending(token, member)["projects"]["items"]
            legacy = self.f.call("/api/committee-tasks", token=token)["tasks"]["vote"]
            self.assertEqual({row["topic_id"] for row in projects}, {row["topic_id"] for row in legacy})
            for project in projects:
                self.assertEqual((project["week"], project["number"]), (calendar.A, 1))
                self.assertEqual(project.get("material_week", project["week"]), item["material_week"])
        with self.db.read_snapshot() as conn:
            self.assertEqual(before, list(conn.iterdump()))

    def test_ballot_change_invalidates_the_matching_deferral_only(self):
        self.early_end()
        self.db.save_meeting_opinion("504", calendar.A, A, "通过", "")
        tasks = self.read("b")
        self.assertEqual([row["topic_id"] for row in tasks["vote"]], ["504", "505"])
        self.assertEqual(ballots(tasks, "503"), [])
        (group, item), = ballots(self.read(), "504")
        self.assertEqual(group, "waiting")
        self.assertFalse(item.get("meeting_deferred"))

    def test_deferral_never_deduplicates_different_drafts_of_the_same_project(self):
        self.early_end()
        ids = [self.db.save_review_draft("503", "New 503", "", "reply", "PRIVATE_BODY_" + n,
                                         basis={"standalone": True}, reply_week=calendar.A,
                                         replace_untouched=False) for n in ("1", "2")]
        for token in (None, "c"):
            tasks = self.read(token)
            self.assertEqual([row["draft_id"] for row in tasks["review"]], ids)
            self.assertNotIn("PRIVATE_BODY", str(tasks))
            self.assertEqual([k for k, _ in ballots(tasks, "503")], [] if token else ["followup"])

    def test_early_end_now_and_after_sync_with_no_new_posts(self):
        self.early_end()
        self.assert_five()
        self.wednesday()
        self.assert_five()
        self.assertFalse(self.db.query("SELECT 1 FROM meeting_opinions WHERE week=?", (calendar.B,)))

    def test_complete_split_is_an_internal_task_only_and_other_roles_have_no_private_fields(self):
        self.db.save_meeting_opinion("503", calendar.A, C, "待定", "PRIVATE_NOTE")
        tasks = self.read()
        (group, item), = ballots(tasks, "503")
        self.assertEqual((group, item["followup_kind"], item["missing"]), ("followup", "minutes", []))
        self.assertIn("讨论", item["next"])
        self.assertNotIn("PRIVATE_NOTE", str(tasks))
        old = self.f.call("/api/review-panel", token=self.wallet)["tasks"]
        self.assertEqual(ballots(old, "503"), [])
        self.assertFalse(self.pending("operator", HOST)["followups"]["items"])
        self.assertEqual(old, self.f.call("/api/committee-tasks")["tasks"])
        for token in ("a", "b", "c"):
            personal = self.read(token)
            self.assertFalse(personal["followup"])
            for field in ("missing", "comment_only", "minutes_reason", "minutes_key", "PRIVATE_NOTE"):
                self.assertNotIn(field, str(personal))

    def test_changed_vote_reopens_confirmation_not_an_applicant_reminder(self):
        with self.db.transaction() as conn:
            weekly_minutes.confirm(conn, "501", calendar.A, HOST,
                                   dict(decision="通过", budget="500", note="PRIVATE_NOTE"), self.f.when)
        self.assertEqual(ballots(self.read(), "501"), [])
        self.db.save_meeting_opinion("501", calendar.A, B, "拒绝", "PRIVATE_DISSENT")
        (group, item), = ballots(self.read(), "501")
        self.assertEqual((group, item["followup_kind"]), ("followup", "minutes"))
        self.assertIn("核对", item["minutes_reason"])
        self.assertIn("决议", item["minutes_reason"])
        self.assertNotIn("PRIVATE_", str(item))
        self.assertFalse(item["meeting_deferred"])

    def test_no_ballots_on_overdue_update_uses_existing_minutes_recommendation(self):
        self.f.snapshot["items"]["in_progress"] = [self.f.card]
        server.legacy.load_cache.return_value["classified"]["in_progress"] = [dict(id=11041, title="MeterNet")]
        with patch.object(execution_signals, "describe", return_value=dict(
                scene="progress", reason="逾期未更新", recommendation="提醒更新", needs_reply=False)):
            self.f.sync()
            (group, item), = ballots(self.read(), "11041")
            self.assertEqual((group, item["followup_kind"]), ("followup", "minutes"))
            self.assertIn("提醒更新", item["minutes_reason"])
            self.assertFalse(item["meeting_deferred"])

    def test_both_deferrals_are_preserved_as_one_task_without_a_vote(self):
        self.f.snapshot["items"]["in_progress"] = [self.f.card]
        server.legacy.load_cache.return_value["classified"]["in_progress"] = [dict(id=11041, title="MeterNet")]
        self.f.sync()
        self.db.save_meeting_opinion("11041", calendar.A, A, "", "PRIVATE_COMMITTEE_NOTE")
        self.early_end()
        (group, item), = ballots(self.read(), "11041")
        self.assertEqual((group, item["followup_kind"]), ("followup", "both"))
        self.assertTrue(item["meeting_deferred"] and item["followup_deferred"])
        self.assertEqual(item["comment_only"], [A])
        self.assertNotIn("PRIVATE_", str(item))
