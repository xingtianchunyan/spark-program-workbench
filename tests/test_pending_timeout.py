"""Calendar deadlines, isolated minutes and checked queue drafts. No live forum or model."""
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import test_unified_minutes_api as api
from spark_web import business_records, legacy, live_meeting, mcp_weekly, pending_timeout as timeout


def post(floor, username, text, day):
    return dict(post_number=floor, username=username, cooked=text, created_at=day + "T16:30:00Z")


POSTS = [post(1, "alice", "Application", "2023-12-01"),
         post(2, api.HOST, "Please revise and resubmit your proposal.", "2023-12-30"),
         post(3, "visitor", "My comment", "2024-01-05"),
         post(4, api.B, "请补充使用场景。", "2024-01-10")]


class TimeoutClock(unittest.TestCase):
    def state(self, rows, **kwargs):
        return timeout.observe(rows, legacy.COMMITTEE_MEMBERS, **kwargs)

    def test_leap_month_and_beijing_wall_time(self):
        due = datetime.fromisoformat("2024-02-29T00:30:00+08:00")
        before = self.state(reversed(POSTS), now=due)
        self.assertEqual(before["state"], "waiting")
        self.assertEqual(before["request_floor"], 2)
        self.assertEqual(before["due_at"], due.isoformat())
        after = self.state(POSTS, now=due + timedelta(seconds=1))
        self.assertEqual(after["state"], "overdue")
        self.assertEqual(before["key"], after["key"])
        self.assertEqual(self.state(POSTS[:2])["key"], after["key"])

    def test_applicant_resets_and_uncertainty_does_not_trigger(self):
        rows = POSTS + [post(5, "Alice", "Thanks!", "2024-01-15")]
        self.assertEqual(self.state(rows)["state"], "none")
        self.assertEqual(self.state(rows + [post(6, api.A, "请回复。", "2024-01-17")])["request_floor"], 6)
        for username, text in [(api.A, "<aside>Please confirm details.</aside>Thank you."),
                               (api.A, "@bob please revise and resubmit."),
                               (api.A, "无需回复"), ("visitor", "请修改")]:
            self.assertEqual(self.state(rows + [post(6, username, text, "2024-01-17")])["state"], "none")
        self.assertEqual(self.state(POSTS + [post(5, api.A, "No response needed", "2024-01-17")])["state"], "none")
        self.assertEqual(self.state(POSTS, incomplete=True)["state"], "unknown")
        self.assertEqual(self.state(POSTS[1:])["state"], "unknown")


class TimeoutMinutes(unittest.TestCase):
    def setUp(self):
        f = self.f = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(api.server, "_meeting_week", return_value=api.WEEK))
        self.enterContext(patch.object(legacy, "save_data", side_effect=f.app.data.update))
        self.enterContext(patch.object(legacy, "ai_credentials", return_value=("kimi", "", "")))
        self.topic = dict(id=303, title="Beta", tags=["Pending"], post_stream=dict(posts=list(POSTS)))
        self.enterContext(patch.object(legacy, "fetch_topic", return_value=self.topic))
        self.capture()

    def capture(self, **kwargs):
        self.data = timeout.observe(self.topic["post_stream"]["posts"], legacy.COMMITTEE_MEMBERS, **kwargs)
        with self.f.store.transaction() as conn:
            timeout.capture(conn, {"pending_observations": {"303": self.data}})

    def row(self):
        return self.f.rows()["303"]

    def record(self):
        return next(r for r in self.f.get()["records"] if r["topic_id"] == "303")

    def send(self, path=api.CONFIRM, expected=200, **fields):
        status, body = self.f.call(path, dict(self.f.ref(self.row()), week=api.WEEK,
                                               decision=timeout.DECISION, **fields))
        self.assertEqual(status, expected, body)

    def test_quiet_pending_can_close_without_votes_and_send_only_to_queue(self):
        self.assertIn(timeout.ALERT, self.record()["tasks"])
        self.assertIn("#2", self.row()["timeout_hint"])
        self.assertTrue(self.row()["can_close_timeout"])
        self.send(expected=400, budget="500")
        self.send()
        row = self.row()
        self.assertEqual(row["decision"], timeout.DECISION)
        self.assertTrue(row["selectable"], row)
        self.assertFalse(self.record().get("opinions"))
        self.assertNotIn(timeout.ALERT, self.record()["tasks"])
        result, draft = self.f.call(api.DRAFT, self.f.plan(row))
        self.assertEqual(result, 200, draft)
        self.assertRegex(draft["content"], "关闭本次申请|close this application")
        self.assertNotRegex(draft["content"], "重新提交|拒绝|资助|rejection|resubmit|grant")
        self.assertFalse(self.f.app.ai_calls)
        self.assertEqual(self.row()["status"], "已起草")
        basis = self.f.store.review_document(draft["draft_id"])["basis"]
        self.assertEqual(basis["resolution"]["timeout_basis"], self.data["key"])
        self.topic["post_stream"]["posts"].append(post(5, "Alice", "Update", "2024-03-01"))
        self.capture()
        with self.f.store.transaction() as conn:
            self.assertTrue(timeout.check_draft(conn, "303", basis["resolution"]))

    def test_full_refresh_quiet_agenda_and_read_only_views(self):
        board = dict(classified=dict(pending=[dict(id=303, title="Beta", url="https://talk.nervos.org/t/303")]))
        self.enterContext(patch.object(legacy, "load_cache", return_value=board))
        self.enterContext(patch.object(legacy, "_MEETING_ITEMS", {}))
        self.enterContext(patch.object(legacy, "_EXECUTION_SNAPSHOT", (None, {})))
        self.enterContext(patch.object(legacy, "_APPLICANT_SNAPSHOT", {}))
        with patch.object(legacy, "fetch_topic_posts", return_value=POSTS):
            refreshed = legacy.meeting_items_refresh()
        refreshed["updated_at"] = api.WEEK
        agenda = api.server._sync_agenda(refreshed)
        self.assertEqual(agenda["items"]["pending"][0]["agenda_label"], timeout.ALERT)
        record = self.record()
        followup = business_records.liaison_followup(record)
        self.assertEqual(followup["followup_kind"], "pending_timeout")
        self.assertEqual(followup["followup_floor"], 2)
        summary = mcp_weekly._item(api.WEEK, self.row(), record)
        self.assertEqual(summary["pending_timeout"]["request_floor"], 2)
        self.assertNotIn("key", summary["pending_timeout"])
        with patch.object(legacy, "fetch_topic_posts", side_effect=RuntimeError("offline")):
            refreshed = legacy.meeting_items_refresh()
        refreshed["updated_at"] = api.WEEK
        api.server._sync_agenda(refreshed)
        self.assertNotIn(timeout.ALERT, self.record()["tasks"])

    def test_live_host_requires_the_same_outstanding_request(self):
        live_meeting.action(self.f.store, api.HOST, api.WEEK, dict(action="start", topics=["303"]))
        room = live_meeting.state(self.f.store, api.HOST, api.WEEK)
        self.assertIn("#2", room["current"]["timeout_hint"])
        self.topic["post_stream"]["posts"].append(post(5, "Alice", "Update", "2024-03-01"))
        self.capture()
        fresh = live_meeting.state(self.f.store, api.HOST, api.WEEK)
        self.assertNotEqual(fresh["token"], room["token"])
        self.assertNotIn("timeout_hint", fresh["current"])

    def test_manual_decision_revalidated_on_fresh_posts_before_drafting(self):
        self.send(path="/api/weekly-minutes/edit")
        row = self.row()
        self.assertEqual(row["source"], "manual")
        payload = self.f.plan(row)
        self.topic["post_stream"]["posts"].append(post(5, "alice", "Update", "2024-03-01"))
        self.assertIn(self.f.call(api.DRAFT, payload)[0], (400, 409))
        self.assertFalse(self.f.app.ai_calls)
        self.capture()
        self.assertFalse(self.row()["selectable"])
        self.assertNotIn("起草正式回复", self.record()["tasks"])

    def test_non_pending_and_conflicting_tags_block_even_with_a_matched_wait(self):
        resolution = dict(timeout_basis=self.data["key"])
        for tags in [["In-Progress"], ["Pending", "Closure"], []]:
            with self.assertRaises(ValueError):
                timeout.verify_topic(dict(self.topic, tags=tags), resolution)
        with self.f.store.transaction() as conn:
            timeout.capture(conn, {"pending_observations": {}})
            self.assertTrue(timeout.check_draft(conn, "303", resolution))
        self.assertNotIn(timeout.ALERT, self.record()["tasks"])

    def test_no_closure_on_incomplete_refresh_or_clear_majority(self):
        self.capture(incomplete=True)
        self.assertNotIn(timeout.ALERT, self.record()["tasks"])
        self.send(expected=409)
        self.capture()
        self.f.vote("303", "拒绝")
        self.send(expected=400)
        self.assertEqual(self.row()["decision"], "拒绝")

    def test_prior_manual_decision_kept_for_review(self):
        self.f.manual["resolutions"].append(dict(project="Beta", decision="拒绝", budget="",
                note="原始拒绝理由", main_post_url="https://talk.nervos.org/t/303"))
        self.assertIn("已有决议", self.record()["agenda_label"])
        self.assertEqual(self.row()["decision"], "拒绝")
        self.assertFalse(self.row().get("can_close_timeout"))
        self.send(expected=409)
        # No replacement in the new period. The operator can explicitly correct
        # this original unpublished record after checking the request.
        self.enterContext(patch.object(api.server, "_meeting_week", return_value="2026-12-16"))
        self.assertIn("#2", self.row()["timeout_hint"])
        self.send(path="/api/weekly-minutes/edit", note=timeout.NOTE)
        self.assertEqual(self.row()["decision"], timeout.DECISION)
