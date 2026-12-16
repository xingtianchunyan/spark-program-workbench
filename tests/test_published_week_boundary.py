"""A late Talk link must also close already-synced, inherited reviews."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import agenda_rounds, business_records, live_meeting, minutes_view
from spark_web.storage import Store, utcnow


FIRST, NEXT, THIRD = "2026-12-02", "2026-12-09", "2026-12-16"
TOPIC, TITLE, URL = "101", "FiberStream Pay", "https://talk.nervos.org/t/101"
HOST = "xingtianchunyan"
A, B, C = "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"
# Wednesday 00:30 in Beijing. The reply belongs to FIRST despite being posted in NEXT.
LATE = "2026-12-08T16:30:00Z"


class PublishedWeekBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(Store, "import_legacy_once"):
            self.store = Store(Path(tmp.name) / "review.db")
        self.sync(FIRST)
        for member, vote, note in [(A, "待定", "请补充使用场景"), (B, "拒绝", "已有相似实现"),
                                   (C, "", "需要明确目标用户")]:
            self.store.save_meeting_opinion(TOPIC, FIRST, member, vote, note)
        self.draft = self.store.save_review_draft(TOPIC, TITLE, URL, "reply", "draft", reply_week=FIRST)
        self.reviewed = self.store.mark_review_draft(self.draft, HOST)

    def sync(self, week):
        with self.store.transaction() as db:
            card = dict(title=TITLE, bucket="pre_review", latest_op_floor=1)
            agenda_rounds.sync(db, week, {TOPIC: card}, [], utcnow())

    def link(self, created_at=LATE):
        post = dict(id=2020, post_number=9, url=URL + "/9", created_at=created_at)
        return self.store.set_draft_publication(self.draft, self.reviewed["revision"], HOST, post)

    def rows(self, meetings=()):
        data = deepcopy(list(meetings))
        records = business_records.project(self.store, data)
        rows = {}
        for group in minutes_view.build(data, records):
            week = group["week"]
            for row in group["rows"]:
                if row["topic_id"] == TOPIC and not row["past_round"]:
                    self.assertNotIn(week, rows)
                    rows[week] = row
        return rows

    def test_late_link_takes_effect_before_sync_and_unlink_restores_frozen_votes(self):
        self.sync(NEXT)
        self.sync(THIRD)
        original = self.store.meeting_opinions(TOPIC, FIRST)
        self.assertEqual(len(original), 3)
        before = self.rows()
        for week in (NEXT, THIRD):
            self.assertEqual(before[week]["source"], "carried")
        linked = self.link()
        current = self.rows()
        self.assertEqual(current[FIRST]["status"], "已发布")
        self.assertEqual(self.store.meeting_opinions(TOPIC, FIRST), original)
        for week in (NEXT, THIRD):
            with self.subTest(week=week):
                self.assertNotIn(week, set(current))
                self.assertFalse(self.store.agenda_context(TOPIC, week)["items"])
                self.assertNotIn(TOPIC, self.store.weekly_meeting_opinions(week))
        self.store.set_draft_publication(self.draft, linked["revision"], HOST, None)
        for week in (NEXT, THIRD):
            self.assertEqual(self.rows()[week]["source"], "carried")
            self.assertEqual(self.store.meeting_opinions(TOPIC, week),
                             [dict(item, origin_week=FIRST) for item in original])

    def test_publication_in_source_week_blocks_even_a_distant_descendant(self):
        self.sync(NEXT)
        self.sync(THIRD)
        self.link("2026-12-08T15:30:00Z")
        self.sync(THIRD)  # NEXT has not been re-synced. The votes originated in FIRST.
        self.assertEqual(set(self.rows()), {FIRST})
        self.assertFalse(self.store.meeting_opinions(TOPIC, THIRD))

    def test_resync_during_publication_week_does_not_reopen_old_votes(self):
        self.sync(NEXT)
        self.link()
        self.sync(NEXT)
        self.assertNotIn(NEXT, set(self.rows()))
        self.assertNotIn(TOPIC, self.store.weekly_meeting_opinions(NEXT))

    def test_an_inherited_automatic_resolution_does_not_create_a_second_history(self):
        for member in (A, B, C):
            self.store.save_meeting_opinion(TOPIC, FIRST, member, "拒绝", "")
        self.sync(NEXT)
        self.assertEqual(self.rows()[NEXT]["decision"], "拒绝")
        self.link()
        rows = self.rows()
        self.assertEqual(set(rows), {FIRST})
        self.assertEqual((rows[FIRST]["decision"], rows[FIRST]["status"]), ("拒绝", "已发布"))

    def test_supplemental_rejection_is_preserved_but_cannot_generate_a_duplicate(self):
        self.sync(NEXT)
        source = dict(id="supplement", date="2026-12-15", supplement_week=NEXT, resolutions=[
            dict(project=TITLE, main_post_url=URL, round="1", weekly_phase="pre_review",
                 decision="拒绝", note="", budget="", talk_url="")])
        before = self.rows([source])[NEXT]
        self.assertTrue(before["selectable"])
        linked = self.link()
        row = self.rows([source])[NEXT]
        self.assertEqual((row["source"], row["meeting_id"], row["decision"]), ("manual", "supplement", "拒绝"))
        self.assertEqual(row["resolution_fingerprint"], before["resolution_fingerprint"])
        self.assertFalse(row["selectable"])
        self.assertFalse(row["confirmable"])
        self.assertNotEqual(row["revision"], before["revision"])
        records = business_records.project(self.store, [deepcopy(source)])
        record = next(r for r in records if r["week"] == NEXT and r["topic_id"] == TOPIC)
        self.assertNotIn("起草正式回复", record["tasks"])
        self.store.set_draft_publication(self.draft, linked["revision"], HOST, None)
        self.assertTrue(self.rows([source])[NEXT]["selectable"])

    def test_a_current_submission_survives_but_inherited_votes_do_not_count(self):
        self.sync(NEXT)
        self.store.save_meeting_opinion(TOPIC, NEXT, A, "拒绝", "本周实际提交")
        self.link()
        items = self.store.meeting_opinions(TOPIC, NEXT)
        self.assertEqual([(i["username"], i["note"]) for i in items], [(A, "本周实际提交")])
        row = self.rows()[NEXT]
        self.assertFalse(row["majority"])
        self.assertFalse(row["selectable"])

    def test_real_new_round_can_reach_a_new_decision(self):
        self.sync(NEXT)
        self.link()
        token = self.store.agenda_context(TOPIC, NEXT)["token"]
        self.store.restart_agenda(TOPIC, NEXT, token, HOST)
        for member in (A, B):
            self.store.save_meeting_opinion(TOPIC, NEXT, member, "待定", "请补充测试结果")
        self.sync(NEXT)
        row = self.rows()[NEXT]
        self.assertEqual((row["source"], row["decision"]), ("async", "待定"))
        self.assertTrue(row["selectable"])
        self.assertEqual(len(self.store.meeting_opinions(TOPIC, NEXT)), 2)

    def test_late_match_removes_only_covered_votes_in_a_mixed_later_week(self):
        self.sync(NEXT)
        self.store.save_meeting_opinion(TOPIC, NEXT, A, "拒绝", "新一周的独立意见")
        self.sync(THIRD)
        self.link()
        self.assertEqual([(i["username"], i["origin_week"]) for i in self.store.meeting_opinions(TOPIC, THIRD)],
                         [(A, NEXT)])
        for week in (NEXT, THIRD):
            row = self.rows()[week]
            self.assertFalse(row["majority"])
            self.assertFalse(row["selectable"])
        self.assertEqual(self.store.meeting_opinion_weeks(), [THIRD, NEXT, FIRST])

    def test_notification_does_not_erase_a_later_round_in_the_same_week(self):
        self.link()
        self.store.restart_agenda(TOPIC, FIRST, self.store.agenda_context(TOPIC, FIRST)["token"], HOST)
        self.store.save_meeting_opinion(TOPIC, FIRST, A, "待定", "重新评审")
        self.sync(NEXT)
        info = self.store.agenda_context(TOPIC, NEXT)
        self.assertIsNone(info["prior_publication"])
        self.assertEqual([(i["note"], i["origin_week"]) for i in info["items"]], [("重新评审", FIRST)])

    def test_memo_and_link_survive_an_older_sync_that_already_cleared_the_copy(self):
        self.sync(NEXT)
        key = self.rows()[NEXT]["key"]
        with self.store.transaction() as db:
            info = agenda_rounds.read(db, TOPIC, NEXT)
            info.update(inherited=[], pre_week="")
            agenda_rounds.write(db, TOPIC, NEXT, info)
        self.link()
        data = []
        records = business_records.project(self.store, data)
        memos = {key: dict(note="人工核对记录", budget="", talk_url="")}
        weeks = minutes_view.build(data, records, memos=memos)
        item, = next(g["rows"] for g in weeks if g["week"] == NEXT)
        self.assertEqual((item["memo"], item["prior_publication"]["floor"]), ("人工核对记录", 9))
        self.assertEqual(item["status"], "此前已发布")
        self.assertFalse(item["selectable"])
        self.assertEqual(self.store.meeting_opinion_weeks(), [FIRST])

    def test_new_applicant_material_or_phase_is_not_an_expired_review(self):
        self.sync(NEXT)
        self.link()
        for phase in ("pre_review", "in_progress"):
            with self.store.transaction() as db:
                agenda_rounds.sync(db, NEXT, {TOPIC: dict(title=TITLE, bucket=phase, latest_op_floor=12)}, [], utcnow())
            item = self.rows()[NEXT]
            self.assertEqual(item["phase"], phase)
            self.assertNotIn("prior_publication", item)
            self.assertFalse(self.store.meeting_opinions(TOPIC, NEXT))

    def test_current_draft_and_independent_import_stay_visible(self):
        self.sync(NEXT)
        self.link()
        original = dict(id="import", date="2026-12-15", resolutions=[
            dict(project=TITLE, main_post_url=URL, decision="待定", note="新的提交")])
        row = self.rows([original])[NEXT]
        self.assertTrue(row["selectable"])
        self.assertNotIn("prior_publication", row)
        self.store.save_review_draft(TOPIC, TITLE, URL, "reply", "independent draft", reply_week=NEXT)
        row = self.rows()[NEXT]
        self.assertEqual(row["status"], "已起草")
        self.assertNotIn("prior_publication", row)

    def test_meeting_skips_published_carry_and_does_not_prepare_a_draft(self):
        self.sync(NEXT)
        self.link()
        with self.store.transaction() as db:
            agenda_rounds.sync(db, NEXT, {"202": dict(title="Fresh", bucket="pending")}, [], utcnow())
        view = live_meeting.action(self.store, HOST, NEXT, dict(action="start", topics=[TOPIC, "202"]))
        self.assertEqual([c["topic_id"] for c in view["queue"]], ["202"])
        self.assertEqual(view["skipped"][0]["reason"], "此前已发布")
        self.assertNotIn(TOPIC, view["review_topics"])

    def test_publication_during_a_meeting_invalidates_the_old_ballots(self):
        self.sync(NEXT)
        view = live_meeting.action(self.store, HOST, NEXT, dict(action="start", topics=[TOPIC]))
        self.assertFalse(view["stale"])
        self.link()
        updated = live_meeting.state(self.store, HOST, NEXT)
        self.assertTrue(updated["stale"])
        self.assertFalse(updated["opinions"])
