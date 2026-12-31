"""Cross-check independent observations against open agenda seats offline."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_notion_off_scan as standalone
from spark_web import (agenda_rounds, execution_context, forum_intake, forum_refresh,
                       legacy, review_calendar, review_materials, server, storage)

TOPIC = "11308"
FINAL = "请委员会审阅并确认 M4 结项验收。"


class ReviewTopicRefresh(unittest.TestCase):
    def setUp(self):
        self.env = standalone.IndependentScan()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()
        self.store, self.week = self.env.store, self.env.week
        self.env.add(TOPIC, 20)
        self.env.append(TOPIC, 21, "Comment", False)
        self.env.append(TOPIC, 22, "Second comment", False)
        self.env.agenda_snapshot()
        self.assertFalse(self.env.scan()["errors"])

    def refresh(self, fetch=None):
        return review_materials.refresh(self.store, TOPIC, self.week, "member",
                                        fetch=fetch or self.env.fetch, clock=server.utcnow)

    def status(self):
        with self.store.read_snapshot() as conn:
            return review_materials.status(conn, TOPIC, self.week)

    def info(self):
        return self.store.agenda_context(TOPIC, self.week)

    def vote(self):
        self.store.save_meeting_opinion(TOPIC, self.week, "zz_tovarishch", "提醒更新", "意见",
                                        review_scene="progress")

    def test_voted_round_keeps_basis_and_exposes_changed_applicant_floors(self):
        self.vote()
        self.env.append(TOPIC, 23, FINAL)
        original = self.info()
        self.env.scan()
        self.assertEqual(original, self.info())
        state = self.status()
        self.assertEqual((state["basis_floor"], state["latest_floor"], state["changed_floors"]), (20, 23, [23]))
        with self.store.read_snapshot() as conn, self.assertRaises(storage.ReviewConflict):
            review_materials.guard(conn, TOPIC, self.week)
        adopted = self.refresh()
        self.assertFalse(adopted["pending"])
        self.assertEqual(adopted["basis_floor"], 23)
        with self.store.read_snapshot() as conn:
            review_materials.guard(conn, TOPIC, self.week)
            scene = execution_context.describe(conn, TOPIC, self.week)
        self.assertEqual((scene["scene"], str(scene["request_floor"])), ("final", "23"))
        self.assertEqual(self.info()["past"][0]["items"][0]["note"], "意见")
        self.assertEqual(self.info()["items"], [])
        self.assertEqual(self.refresh()["version"], adopted["version"])
        self.assertEqual(self.info()["number"], original["number"] + 1)

    def test_new_routine_report_without_request_preserves_opinion(self):
        self.vote()
        before = self.info()
        self.env.append(TOPIC, 23, "Weekly report: this week we completed the script.")
        self.assertFalse(self.env.scan()["errors"])
        self.assertFalse(self.status()["pending"])
        self.assertEqual(self.status()["latest_floor"], 23)
        self.refresh()
        self.assertEqual(self.info()["items"], before["items"])
        self.assertEqual(self.info()["number"], before["number"])

    def test_correction_before_late_material_uses_same_empty_round(self):
        self.vote()
        with self.store.transaction() as conn:
            info = agenda_rounds.read(conn, TOPIC, self.week)
            number = execution_context.set_scene(conn, TOPIC, self.week, info, "final",
                                                  "operator", server.utcnow(), asynchronous=True)
        self.env.append(TOPIC, 23, FINAL)
        self.refresh()
        self.assertEqual(self.info()["number"], number)
        self.assertEqual(self.info()["execution_override"], "final")
        self.assertEqual(self.info()["past"][0]["floor"], 20)

    def test_thanks_then_prior_floor_edit_and_changed_hyperlink(self):
        self.vote()
        self.env.append(TOPIC, 23, "收到，谢谢！")
        self.env.scan()
        self.assertFalse(self.status()["pending"])
        self.assertEqual(self.status()["latest_floor"], 23)
        self.refresh()
        self.assertEqual(self.info()["items"][0]["note"], "意见")
        changed = self.env.threads[TOPIC]["post_stream"]["posts"][19]
        for i in (1, 2):
            changed.update(cooked=f'<a href="https://example.org/{i}">验收证明</a>', updated_at=f"2026-01-0{i+1}T00:00:00Z")
            self.env.scan()
            self.assertEqual(self.status()["changed_floors"], [20])
            self.assertFalse(self.refresh()["pending"])

    def test_failure_preserves_votes_and_cache_and_retries_only_requested_topic(self):
        self.vote()
        self.env.append(TOPIC, 23, FINAL)
        original = self.info()
        incomplete = deepcopy(self.env.threads[TOPIC])
        incomplete["post_stream"]["posts"].pop(4)
        with self.assertRaisesRegex(storage.ReviewConflict, "不完整"):
            self.refresh(lambda key: incomplete)
        self.assertFalse(forum_refresh.running())
        self.assertEqual(original, self.info())
        self.assertFalse(self.status()["complete"])
        self.assertTrue(self.status()["pending"])
        with self.store.read_snapshot() as conn:
            self.assertEqual(forum_intake.read(conn, TOPIC)["highest"], 22)
        self.env.fetch.reset_mock()
        self.assertTrue(self.refresh()["complete"])
        self.env.fetch.assert_called_once_with(TOPIC)
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))

    def test_fetch_failure_safe_message_and_retry_via_full_scan(self):
        def fail(topic):
            raise OSError("private upstream body")
        with self.assertRaisesRegex(storage.ReviewConflict, "获取 Talk"):
            self.refresh(fail)
        self.assertNotIn("private", str(self.status()))
        self.assertFalse(self.status()["complete"])
        self.env.scan()
        self.assertFalse(self.status()["pending"])

    def test_concurrent_vote_aborts_refresh_and_protects_draft(self):
        self.env.append(TOPIC, 23, FINAL)
        def fetch(topic):
            self.vote()
            return self.env.threads[topic]
        with self.assertRaisesRegex(storage.ReviewConflict, "读取期间"):
            self.refresh(fetch)
        self.assertEqual(self.info()["items"][0]["decision"], "提醒更新")
        self.store.save_review_draft(TOPIC, "Test", "", "reply", "original", reply_week=self.week)
        self.env.fetch.reset_mock()
        with self.assertRaisesRegex(storage.ReviewConflict, "草稿"):
            self.refresh()
        self.env.fetch.assert_not_called()

    def test_terminal_or_finished_cannot_be_reopened(self):
        with self.store.transaction() as conn:
            review_calendar.finish(conn, self.week, server.utcnow(), [])
        self.env.fetch.reset_mock()
        with self.assertRaisesRegex(storage.ReviewConflict, "已结束"):
            self.refresh()
        self.env.fetch.assert_not_called()

    def test_failed_full_agenda_cannot_make_old_evidence_look_fresh(self):
        self.vote()
        self.env.append(TOPIC, 23, FINAL)
        self.env.scan()
        with self.store.read_snapshot() as conn:
            before = review_calendar.get(conn, "panel_posts:" + TOPIC)
        legacy.meeting_items_refresh(on_ready=server._sync_agenda)
        with self.store.read_snapshot() as conn:
            self.assertEqual(review_calendar.get(conn, "panel_posts:" + TOPIC), before)
        self.assertFalse(self.status()["complete"])
        self.assertTrue(self.status()["pending"])
        self.assertEqual(self.status()["latest_floor"], 23)
        self.assertFalse(self.refresh()["pending"])
        self.assertNotIn(TOPIC, legacy.meeting_items_get(refresh_if_empty=False)["failed_topics"])

    def test_pending_update_keeps_other_timeout_indicators(self):
        from spark_web import pending_timeout
        board = self.env.board()
        board["classified"]["pending"] = board["classified"].pop("in_progress")
        legacy.save_cache(board)
        with patch.object(legacy, "fetch_topic_posts",
                          side_effect=lambda key: deepcopy(self.env.threads[key]["post_stream"]["posts"])):
            legacy.meeting_items_refresh(on_ready=server._sync_agenda)
        with self.store.transaction() as conn:
            pending_timeout.capture(conn, {"pending_observations": {"9999": {"state": "waiting"}}}, partial=True)
        self.env.append(TOPIC, 23, "Here is the requested document.")
        self.assertEqual(self.refresh()["basis_floor"], 23)
        with self.store.read_snapshot() as conn:
            self.assertEqual(pending_timeout.read(conn, "9999"), {"state": "waiting"})

    def test_malformed_thread_and_scan_contention_leave_material_intact(self):
        old = self.info()
        with self.assertRaisesRegex(storage.ReviewConflict, "格式"):
            self.refresh(lambda _: None)
        self.assertEqual(self.info(), old)
        self.assertTrue(forum_refresh.claim("scheduler"))
        try:
            with self.assertRaisesRegex(storage.ReviewConflict, "正在采集"):
                self.refresh()
        finally:
            forum_refresh.release()
        self.assertFalse(self.refresh()["pending"])
