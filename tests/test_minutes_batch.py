"""Local checks of the weekly selection -> plan -> draft boundary."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spark_web import agenda_rounds, legacy, live_meeting, meeting_agenda, meeting_drafts, review_basis, weekly_minutes
from spark_web.storage import ReviewConflict, Store, utcnow


WEEK = "2026-12-09"
URL = "https://talk.nervos.org/t/202"


class MinutesBatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "fixture.db")
        self.resolution = dict(project="Alpha", decision="待定", main_post_url=URL, note="请补充演示")
        self.meeting = dict(id="manual", date="2026-12-15", title="会议", resolutions=[
            dict(self.resolution, main_post_url="https://talk.nervos.org/t/101"),
            self.resolution, dict(self.resolution, decision="拒绝")])
        self.basis = dict(meeting_id="manual", resolution=self.resolution,
                          meeting_date=self.meeting["date"], minutes_batch=True)

    def save(self, content="new", **changes):
        return self.store.save_review_draft("202", "Alpha", URL, "demo", content,
            **dict({"reply_week": WEEK, "basis": self.basis}, **changes))

    def test_only_selected_index_is_loaded_and_vote_material_stays_internal(self):
        calls = []
        topic = dict(id=202, title="Alpha", tags=["Pending"])
        snapshot = meeting_agenda.opinion_snapshot(WEEK, [
            dict(username=user, decision="待定", note="INDIVIDUAL_ONLY 请先打款 50%")
            for user in ("hanssen", "zz_tovarishch")])
        tracker = SimpleNamespace(TEMPLATES={"Pending (打回待完善)": dict(template="Decision")})
        with patch.object(legacy, "load_data", return_value=dict(meetings=[self.meeting])), \
             patch.object(legacy, "ai_settings", return_value={"model": "mock", "provider": "kimi"}), \
             patch.object(legacy, "fetch_topic", return_value=topic), \
             patch.object(legacy, "parse_post_from_topic", return_value=dict(title="Alpha", author="alice")), \
             patch.object(legacy, "tracker_module", return_value=tracker), \
             patch.object(legacy.project_tracking, "load", return_value={}):
            result = meeting_drafts.plan_meeting_drafts(
                dict(self.meeting, only_indices=[1], minutes_batch=True),
                topic_loader=lambda t: calls.append(t) or topic, post_matcher=self.fail,
                opinions_by_topic={"202": snapshot}, templates=legacy.merged_templates())
            self.assertEqual(calls, ["202"])
            self.assertEqual(result["total"], 1)
            item = result["items"][0]
            self.assertTrue(item["selected"], item)
            self.assertEqual(item["resolution_index"], 1)
            self.assertEqual(item["resolution_fingerprint"],
                             meeting_drafts.resolution_fingerprint("manual", 1, self.resolution))
            self.assertEqual(snapshot, item["committee_opinions"])
            self.assertNotIn("INDIVIDUAL_ONLY", str(item["draft_situation"]))
            draft = legacy.ai_draft_plan(dict(
                minutes_batch=True, meeting_id="manual", resolution_index=1,
                topic_url=URL, template=item["template"], knowledge_mode="off",
                resolution_fingerprint=item["resolution_fingerprint"]),
                committee_opinions=snapshot, forum_username="xingtianchunyan")
            self.assertEqual(snapshot, draft["draft_basis"]["committee_opinions"])
            self.assertIn("请补充演示", draft["stages"][0]["prompt"])
            self.assertNotIn("INDIVIDUAL_ONLY", str(draft["stages"]))
            self.assertNotIn("INDIVIDUAL_ONLY", str(review_basis.generation_sources(draft)))
        empty = meeting_drafts.plan_meeting_drafts(dict(self.meeting, only_indices=[]),
            topic_loader=self.fail, post_matcher=self.fail, templates={})
        self.assertEqual(empty["total"], 0)

    def test_competing_tabs_create_only_one_draft(self):
        other = Store(self.store.path)
        start = threading.Barrier(2)

        def submit(store):
            start.wait(timeout=5)
            try:
                return store.save_review_draft("202", "Alpha", URL, "demo", "draft",
                                               reply_week=WEEK, basis=self.basis)
            except ReviewConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(submit, [self.store, other]))
        self.assertEqual(sum(i is not None for i in ids), 1)
        self.assertEqual(len(self.store.review_drafts()), 1)

    def test_manual_progress_feedback_uses_current_topic_stage_and_original_fingerprint(self):
        self.resolution.update(decision="反馈", note="请补充本周进展。")
        for tag, ready in [("In-Progress", True), ("Pending", False)]:
            plan = meeting_drafts.plan_meeting_drafts(
                dict(self.meeting, only_indices=[1], minutes_batch=True),
                topic_loader=lambda t: dict(id=202, title="Alpha", tags=[tag]), post_matcher=self.fail,
                templates={meeting_drafts.SIMPLE_TEMPLATE: {}})
            row, = plan["items"]
            self.assertEqual(row["selected"], ready, row)
            if ready:
                self.assertEqual(row["draft_situation"]["conclusion"]["id"], "follow_up")
            self.assertNotIn("weekly_phase", self.resolution)
            self.assertEqual(row["resolution_fingerprint"],
                             meeting_drafts.resolution_fingerprint("manual", 1, self.resolution))

    def test_new_reply_never_replaces_an_untouched_previous_week_or_target(self):
        old_id = self.save("old", basis={}, reply_week="2026-12-02")
        new_id = self.save()
        self.assertNotEqual(new_id, old_id)
        self.assertEqual(self.store.review_document(old_id)["draft_content"], "old")
        draft = self.store.review_document(new_id)
        with self.assertRaises(ReviewConflict):
            self.save("changed", target_id=new_id, target_revision=draft["revision"])
        self.assertEqual(self.store.review_document(new_id)["draft_content"], "new")

    def test_revalidation_uses_write_transaction_and_rolls_back_on_conflict(self):
        def changed(conn):
            self.assertTrue(conn.in_transaction)
            conn.execute("INSERT INTO meta(key,value) VALUES('guard_called','1')")
            raise ReviewConflict("revision mismatch")
        with self.assertRaisesRegex(ReviewConflict, "revision mismatch"):
            self.save(minutes_guard=changed)
        self.assertFalse(self.store.query("SELECT * FROM meta WHERE key='guard_called'"))
        self.assertFalse(self.store.review_drafts())

    def test_published_draft_and_pending_meeting_are_protected(self):
        draft_id = self.save()
        rev = self.store.review_document(draft_id)["revision"]
        reviewed = self.store.mark_review_draft(draft_id, "hanssen", revision=rev)
        self.store.set_draft_publication(draft_id, reviewed["revision"], "hanssen",
            dict(id=91, post_number=3, url=URL + "/3", created_at=WEEK))
        with self.assertRaisesRegex(ReviewConflict, "已有草稿"):
            self.save()
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, {"303": dict(title="Beta", bucket="pending")}, [], utcnow())
        live_meeting.action(self.store, "xingtianchunyan", WEEK, dict(action="start", topics=["303"]))
        with self.assertRaisesRegex(ReviewConflict, "主持人"):
            self.store.save_review_draft("303", "Beta", "", "demo", "pending",
                                         reply_week=WEEK, basis={"minutes_batch": True})
        self.assertEqual(len(self.store.review_drafts()), 1)

    def test_async_resolution_and_votes_must_still_be_current(self):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, {"202": dict(title="Alpha", bucket="pending")}, [], utcnow())
        for user in ("hanssen", "zz_tovarishch"):
            self.store.save_meeting_opinion("202", WEEK, user, "待定", "")
        original = self.store.weekly_meeting_opinions(WEEK)["202"]
        snapshot = weekly_minutes.meeting(self.store, "async-" + WEEK)["resolutions"][0]
        self.store.save_meeting_opinion("202", WEEK, "hanssen", "拒绝", "新信息")
        with self.assertRaisesRegex(ReviewConflict, "决议已更新"):
            self.save(basis=dict(self.basis, meeting_id="async-" + WEEK, resolution=snapshot))
        with self.assertRaisesRegex(ReviewConflict, "意见已更新"):
            self.save(basis=dict(self.basis, committee_opinions=original))
        self.assertFalse(self.store.review_drafts())
