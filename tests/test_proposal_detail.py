"""Wallet-only, read-only proposal browsing is independent of the live queue."""
from datetime import datetime
from functools import partial
import json
import unittest
from unittest.mock import patch

from spark_web import server
import test_panel_meeting_guard as meeting


class ProposalDetails(unittest.TestCase):
    def setUp(self):
        fixture = self.f = meeting.PanelMeetingTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.store = fixture.store
        self.cached = fixture.cached
        self.week = fixture.week
        self.get = fixture.app.call
        self.enterContext(patch.object(server.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server.legacy, "fetch_topic_posts", side_effect=AssertionError("offline")))
        self.enterContext(patch.object(server.legacy, "fetch_topic", side_effect=AssertionError("offline")))
        self.enterContext(patch.object(server.legacy, "applicant_snapshot", return_value={}))

    def detail(self, topic):
        return self.get("/api/review-panel/detail?topic_id=" + topic, token=self.f.token)

    def test_enforce_committee_and_exact_topic(self):
        path = "/api/review-panel/detail?topic_id=900"
        self.assertEqual(self.get(path, authenticated=False)[0], 401)
        self.assertEqual(self.get(path)[0], 401)
        with patch.object(server.Handler, "_session",
                          return_value=dict(auth_method="wallet", forum_username="other")):
            self.assertEqual(self.get(path)[0], 403)
        for topic in ("abc", "", "0", "01", "10.5", "900&topic_id=800", "1234567890123456"):
            self.assertEqual(self.detail(topic)[0], 400, topic)
        self.assertEqual(self.detail("987654")[0], 404)
        self.assertEqual(self.store.query("SELECT * FROM agenda_rounds"), [])

    def test_no_meeting_needed_and_no_remote_fetch(self):
        self.cached["items"]["in_progress"][0].update(
            author="alice", title="Alpha", latest_op_floor=42, latest_op_content="preview",
            ai_summary="summary", secret="other private data")
        server.legacy.applicant_snapshot.return_value = {
            "900": [dict(floor=1, text="Original proposal"), dict(floor=42, text="complete text"*80)],
            "800": [dict(floor=1, text="OTHER_POST")]}
        status, res = self.detail("900")
        self.assertEqual(status, 200)
        self.assertEqual(res["title"], "Alpha")
        self.assertEqual(res["author"], "alice")
        self.assertEqual(res["floor"], 42)
        self.assertEqual(res["summary"], "summary")
        self.assertEqual(res["body"], "Original proposal")
        self.assertEqual(res["update"], "complete text"*80)
        self.assertNotIn("csrf_token", res)
        self.assertNotIn("config", res)
        self.assertNotIn("other private data", str(res))
        self.assertNotIn("OTHER_POST", str(res))
        self.assertFalse(res["archived"])
        self.assertFalse(self.store.query("SELECT * FROM agenda_rounds"))
        self.assertFalse(self.store.query("SELECT * FROM live_meeting"))

    def test_restart_uses_only_the_latest_matching_applicant_material(self):
        self.cached["applicant_updates"] = {"900": dict(bucket="in_progress", latest_op_floor=8,
                                                       title="Visible", body_hash="body", latest_hash="update")}
        self.cached["items"]["in_progress"][0].update(latest_op_floor=8, title="Visible",
                                                       body_hash="body", latest_hash="update")
        server.legacy.applicant_snapshot.return_value = {
            "900": [dict(floor=1, text="Main"), dict(floor=5, text="PREVIOUS_POST"),
                    dict(floor=8, text="Newest")]}
        server._sync_agenda(self.cached)
        server.legacy.applicant_snapshot.return_value = {}
        self.cached.clear()
        status, card = self.detail("900")
        self.assertEqual(status, 200)
        self.assertEqual((card["body"],card["update"],card["floor"]), ("Main","Newest",8))
        self.assertIn("上次同步", card["warning"])
        self.assertNotIn("PREVIOUS_POST", self.store.get_meta("panel_posts:900"))
        with self.store.transaction() as conn:
            info = server.agenda_rounds.read(conn, "900", self.week)
            info["latest_hash"] = "changed"
            server.agenda_rounds.write(conn, "900", self.week, info)
        self.assertNotIn("Newest", str(self.detail("900")[1]))

    def test_quiet_directory_does_not_expand_voting_queue(self):
        # next_eligible_at advances with the clock, including on read-only requests.
        refresh = server.forum_refresh
        self.enterContext(patch.object(refresh, "schedule", partial(
            refresh.schedule, now=datetime(2026, 12, 25, 10, tzinfo=refresh.BEIJING))))
        with self.store.transaction() as conn:
            server.agenda_rounds.sync(conn, self.week,
                {"707": dict(bucket="in_progress", title="Quiet"),
                 "706": dict(bucket="pending", title="Waiting")}, [], server.utcnow())
        before = self.f.panel()
        directory = [p["topic_id"] for p in before["detail_projects"]]
        self.assertIn("707", directory)
        self.assertIn("706", directory)
        self.assertEqual(len(directory), len(set(directory)))
        self.assertNotIn("707", before["meeting_topics"])
        self.assertFalse(before["projects"])
        self.assertEqual(self.detail("707")[1]["title"], "Quiet")
        self.assertEqual(before, self.f.panel())

    def test_reading_other_project_preserves_active_voting_target(self):
        room = self.f.start()
        self.assertEqual(room["current"]["topic_id"], "900")
        self.store.save_meeting_opinion("500", self.week, "zz_tovarishch", "待定", "请提供演示。")
        self.store.save_meeting_opinion("500", self.week, "yixiu.ckbfans.bit", "待定", "同意")
        status, card = self.detail("500")
        self.assertEqual(status, 200)
        self.assertEqual(card["votes"], {"待定": 2})
        self.assertEqual(card["majority"], "待定")
        self.assertEqual(len(card["opinions"]), 2)
        self.assertIn("请提供演示。", str(card["history"]))
        self.assertEqual(self.f.vote(room, topic_id="500")[0], 409)
        self.assertEqual(self.f.vote(room)[0], 200)

    def test_archived_formal_record_exact_id_and_title_fallback(self):
        self.f.app.meeting["resolutions"][0].update(internal_note="HIDDEN_FIELD", project="#101")
        server.legacy.load_cache.return_value = dict(classified={
            "completion": [dict(id=101, title="TalkDID", author="alice")]},
            topic_text_cache={"101":dict(value=dict(id=222, content="WRONG_BODY"))})
        status, card = self.detail("101")
        self.assertEqual(status, 200)
        self.assertTrue(card["archived"])
        self.assertEqual(card["title"], "TalkDID")
        self.assertEqual(card["week"], "2026-11-25")
        self.assertIn("ALPHA_ONLY_REASON", str(card["history"]))
        for marker in ("HIDDEN_FIELD", "WRONG_BODY", "BETA_ONLY_REASON"):
            self.assertNotIn(marker, str(card))

    def test_pre_review_and_weekly_are_scoped_to_this_topic(self):
        decision = dict(topic_id="600", week=self.week, title="P", outcome="直接上会", reason="建议",
                        analysis="已核验", prompt="PRIVATE_PROMPT", created_at=self.week)
        entries = [dict(summary="进展", topic_id="600",
                        links=[dict(topic_id="600", floor=5), dict(topic_id="101",floor=4)])]
        with patch.object(server, "_pre_review_decisions", return_value=[decision]), \
             patch.object(server, "_current_forum_weekly", return_value=dict(period=self.week)), \
             patch.object(server.weekly_report, "agenda", return_value=[
                 dict(topic_id="600", bucket="pre_review", entries=entries)]):
            status, card = self.detail("600")
        self.assertEqual(status, 200)
        self.assertEqual(card["pre_review"]["analysis"], "已核验")
        self.assertTrue(card["pre_review"]["archived"])
        self.assertNotIn("PRIVATE_PROMPT", json.dumps(card))
        self.assertEqual(card["weekly"]["entries"], [dict(summary="进展", links=[dict(floor=5)])])
