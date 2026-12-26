"""Use the real forum projection and week router without network I/O."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from spark_web import agenda_rounds, execution_signals, legacy, review_calendar, server
from spark_web.forum import TopicPosts
from spark_web.storage import Store

A, B = "2026-12-09", "2026-12-16"


def post(floor, text, day=A, user="owner"):
    return dict(post_number=floor, username=user, cooked=text, created_at=day+"T10:00:00Z")


class Materials(TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.db = Store(Path(root) / "state.db")
        self.board = {"classified": {}}
        self.posts = []
        self.enterContext(patch.multiple(legacy, _MEETING_ITEMS={}, _APPLICANT_SNAPSHOT={},
                                         _EXECUTION_SNAPSHOT=(None, {}), load_cache=lambda:self.board,
                                         load_data=lambda:{}, fetch_topic_posts=lambda topic:self.posts))
        self.enterContext(patch.object(legacy.project_tracking, "load", return_value={}))
        self.enterContext(patch.object(server, "STORE", self.db))

    def sync(self, conn, stage, week):
        rows = [dict(id=123, title="Example", author="last-reply", url="https://example.invalid/123")]
        self.board["classified"] = {"spark_program": {stage:rows}} if stage == "pre_review" else {stage: rows}
        refreshed = legacy.meeting_items_refresh()
        cards = {k:dict(v) for k,v in refreshed["applicant_updates"].items()}
        execution_signals.capture(conn, week, refreshed, cards=cards)
        agenda_rounds.sync(conn, week, cards, [], week+"T11:00:00Z")
        review_calendar.capture(conn, week, refreshed)
        return agenda_rounds.read(conn, "123", week)

    def check_courtesy(self, stage):
        self.posts = [post(1, "Original proposal"), post(2, 'Please review <a href="https://example.org/v1">M2</a>.')]
        with self.db.transaction() as conn:
            old = self.sync(conn, stage, A)
            conn.execute("INSERT INTO meeting_opinions VALUES('123', ?, 'hanssen','通过','同意',?)", (A,A+'T11:30:00Z'))
            self.posts.extend([post(3,"Thank you!",B), post(4,"收到，谢谢！",B)])
            current = self.sync(conn, stage, B)
            self.assertEqual(current["floor"], 4)
            self.assertTrue(review_calendar.same_evidence(old, current))
            self.assertEqual(review_calendar.routes(conn, B)["123"]["week"], A)
            self.assertEqual(len(agenda_rounds.effective(conn,"123",A)), 1)
            self.assertFalse(conn.execute("SELECT 1 FROM meeting_opinions WHERE week=?", (B,)).fetchone())
            self.posts[1]["cooked"] = 'Please review <a href="https://example.org/v2">M2</a>.'
            revised = self.sync(conn, stage, B)
            self.assertFalse(review_calendar.same_evidence(old, revised))
            self.assertTrue(review_calendar.routes(conn, B)["123"]["separate"])
            self.assertEqual(len(agenda_rounds.effective(conn,"123",A)), 1)

    def test_in_progress(self):
        self.check_courtesy("in_progress")

    def test_pending(self):
        self.check_courtesy("pending")

    def test_pre_review(self):
        self.check_courtesy("pre_review")

    def test_thanks_following_committee_reply_is_not_another_request(self):
        self.posts = [post(1,"Proposal"),post(2,"Please submit a demo",A,"xingtianchunyan"),
                      post(3,"谢谢委员会！", B)]
        with self.db.transaction() as conn:
            self.sync(conn,"pending",B)
            self.assertTrue(legacy.meeting_items_get()["items"]["pending"][0]["quiet"])
            self.posts.append(post(4,'谢谢，已补件 <a href="https://example.org/release">下载</a>',B))
            self.sync(conn,"pending",B)
            self.assertFalse(legacy.meeting_items_get()["items"]["pending"][0]["quiet"])

    def test_no_merge_with_partial_or_missing_material(self):
        old = dict(bucket="in_progress", floor=1, body="B")
        changed = dict(old, floor=2)
        self.assertFalse(review_calendar.same_evidence(old, changed))
        old["execution_materials"] = {"1":"abc"}
        self.assertFalse(review_calendar.same_evidence(old, changed))
        self.assertFalse(review_calendar.same_evidence(old, dict(old, bucket="pending")))

    def test_upgrade_does_not_duplicate_unchanged_pending_work(self):
        prior = dict(bucket="pending", floor=2, body="main", latest_hash="update")
        now = dict(prior, applicant_materials={"1":"main", "2":"update"})
        self.assertTrue(review_calendar.same_evidence(prior, now))
        self.assertFalse(review_calendar.same_evidence(prior, dict(now, floor=3)))
        self.assertFalse(review_calendar.same_evidence(prior, dict(now, latest_hash="edited")))

    def test_partial_keeps_old_card_only_for_same_week_and_stage(self):
        self.posts = [post(1, "Proposal"), post(2, "Please review M1")]
        with self.db.transaction() as conn:
            self.sync(conn, "in_progress", A)
            full = legacy.meeting_items_get()["items"]["in_progress"][0]
            self.assertEqual(full["author"], "owner")
            self.posts = TopicPosts({"_fetch_incomplete": True, "post_stream":{"posts":self.posts[:1]}})
            self.sync(conn, "in_progress", A)
            previous = legacy.meeting_items_get()["items"]["in_progress"][0]
            self.assertTrue(previous["stale"])
            self.assertFalse(previous["overdue_7d"])
            self.assertEqual(previous["latest_op_content"], "Please review M1")
            legacy._MEETING_ITEMS['updated_at'] = '2001-01-01T00:00:00Z'
            self.sync(conn, "in_progress", B)
            self.assertFalse(legacy.meeting_items_get()["items"]["in_progress"][0].get("latest_op_content"))
            self.posts = [post(1, "Proposal"), post(2, "New material")]
            self.sync(conn, "in_progress", B)
            latest = legacy.meeting_items_get()["items"]["in_progress"][0]
            self.assertFalse(latest.get("stale"))
            self.assertEqual(latest["latest_op_content"],"New material")

    def test_list_joins_original_poster_id_without_guessing_from_last_replier(self):
        tracker = legacy.tracker_module()
        topic = dict(id=123, posters=[dict(user_id=6,description="Original Poster")],
                     last_poster_username="other")
        self.assertEqual(tracker._board_post(topic)["author"], "")
        page = dict(users=[dict(id=5,username="other"),dict(id=6,username="owner")],
                    topic_list=dict(topics=[topic]))
        with patch.object(tracker, "_talk_json", return_value=page):
            row, = tracker._talk_topics("/tag/fixture.json")
        card = tracker._board_post(row)
        self.assertEqual((card["author"],card["last_poster_username"]), ("owner","other"))
        self.board["all_posts"] = {"Pending":[card]}
        state = server.enrich_jobs_state({"jobs":[dict(topic_id="123",workflow="weekly")]})
        self.assertEqual(state["jobs"][0]["applicant"],"owner")
