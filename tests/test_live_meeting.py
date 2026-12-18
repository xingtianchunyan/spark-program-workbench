import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from spark_web import agenda_rounds, execution_signals, live_meeting, weekly_minutes
from spark_web.storage import ReviewConflict, Store, utcnow


FIRST, WEEK, NEXT = "2026-12-02", "2026-12-09", "2026-12-16"
HOST, A, B, C = "xingtianchunyan", "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"


class HostedMeeting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "meeting.db")
        self.cards = {"101": "pre_review", "102": "pending", "103": "in_progress",
                      "104": "in_progress", "105": "submitted", "106": "pending"}
        self.sync(WEEK)

    def sync(self, week):
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, week, {t: dict(title="Project " + t, bucket=b)
                                            for t, b in self.cards.items()}, [], utcnow())

    def view(self, who=HOST):
        return live_meeting.state(self.store, who, WEEK)

    def start(self, *topics, who=HOST):
        return live_meeting.action(self.store, who, WEEK, dict(action="start", topics=list(topics)))

    def send(self, view, action, who=HOST, **kwargs):
        data = dict(action=action, session_id=view["session_id"], revision=view["revision"], token=view["token"])
        data.update(kwargs)
        return live_meeting.action(self.store, who, WEEK, data)

    def save(self, member, choice, topic="101", note="", week=WEEK):
        self.store.save_meeting_opinion(topic, week, member, choice, note, agenda_title="Project " + topic)

    def draft(self, topic, week=WEEK):
        return self.store.save_review_draft(topic, "Project", "", "reply", "draft",
                                             replace_untouched=False, reply_week=week)

    def publish(self, draft):
        version = self.store.mark_review_draft(draft, "local-admin")
        self.store.set_draft_publication(draft, version["revision"], "local-admin",
                                         dict(id=1000+draft, post_number=2,
                                              url="https://talk.nervos.org/t/101/2", created_at=WEEK))

    def test_snapshot_keeps_board_order_and_omits_only_resolved_or_closed_projects(self):
        self.save(A, "拒绝", "102")
        self.save(B, "拒绝", "102")
        self.save(A, "通过")
        self.save(B, "通过", note="建议预算 400 美元")
        self.publish(self.draft("106"))
        current = self.start("101", "104", "102", "103", "101", "105", 106, "999")
        self.assertEqual([row["topic_id"] for row in current["queue"]], ["104", "103", "101"])
        self.assertEqual([row["topic_id"] for row in current["skipped"]], ["102", "105", "106", "999"])
        self.assertEqual(current["review_topics"], ["102"])
        self.assertEqual(self.view(C)["queue"], current["queue"])
        self.assertEqual(self.view(A)["current"]["topic_id"], "104")
        self.assertEqual(self.view(B)["host"], HOST)
        with self.assertRaises(ReviewConflict):
            self.start("101", who=A)
        for op in ("next", "end", "draft"):
            with self.assertRaises(PermissionError):
                self.send(current, op, A, force=True)
        with self.assertRaises(ValueError):
            self.send(current, "end")
        self.assertFalse(self.send(current, "end", force=True)["active"])
        self.assertFalse(self.view(A)["active"])

    def test_guard_invalid_inputs_and_membership(self):
        with self.assertRaises(PermissionError):
            self.view("outsider")
        with self.assertRaises(PermissionError):
            self.start("101", who="outsider")
        for topics in ([], ["105"], ["999"], ["invalid"], [None], ["101", {}], [0]):
            with self.assertRaises(ValueError):
                self.start(*topics)
        view = self.start("101")
        with self.assertRaises(ValueError):
            self.send(view, "next", force="true")
        with self.assertRaises(ValueError):
            self.send(view, "heartbeat", busy="yes")
        with self.assertRaises(ReviewConflict):
            self.send(view, "end", force=True, revision=True)
        with self.assertRaises(ReviewConflict):
            self.send(view, "next", session_id="wrong")
        self.assertEqual(view, self.view())

    def test_quiet_and_no_update_projects_wait_for_manual_skip_without_writing_minutes(self):
        with self.store.transaction() as conn:
            execution_signals._save(conn, "execution_history:103", dict(
                week=WEEK, observed=WEEK, events=[], tracking={}, incomplete=False))
        draft = self.draft("103")
        rows = self.store.query("SELECT * FROM agenda_rounds ORDER BY topic_id")
        original = self.store.review_document(draft)
        self.assertFalse(self.view()["can_skip"])
        first = self.start("102", "103")
        self.assertEqual([c["topic_id"] for c in first["queue"]], ["103", "102"])
        self.assertTrue(first["current"]["execution"]["quiet"])
        self.assertTrue(first["can_skip"])
        self.assertFalse(self.view(A)["can_skip"])
        self.assertTrue(first["missing"])
        second = self.send(first, "skip")
        self.assertEqual(second["current"]["topic_id"], "102")
        self.assertEqual(live_meeting.state(Store(self.store.path), B, WEEK)["current"], second["current"])
        self.assertEqual(second["revision"], first["revision"] + 1)
        finished = self.send(second, "skip")
        self.assertFalse(finished["can_skip"])
        self.assertEqual(finished["phase"], "review")
        self.assertEqual(finished["review_topics"], [])
        self.assertTrue(all(c["skipped"] and not c["defer"] and not c["decision"]
                            for c in finished["completed"]))
        with self.assertRaises(ReviewConflict):
            self.send(finished, "skip")
        with self.assertRaises(ValueError):
            self.send(finished, "draft", draft_id=draft)
        self.send(finished, "end")
        self.assertEqual(rows, self.store.query("SELECT * FROM agenda_rounds ORDER BY topic_id"))
        self.assertFalse(self.store.query("SELECT * FROM async_minutes"))
        self.assertFalse(self.store.query("SELECT * FROM meeting_opinions"))
        self.assertEqual(self.store.review_document(draft), original)
        self.assertEqual(len(self.store.query("SELECT * FROM audit_events WHERE action='live_meeting_skip'")), 2)
        self.assertEqual(self.start("103", "102")["queue"], first["queue"])

    def test_skip_requires_host_fresh_view_and_busy_confirmation_but_no_ballots(self):
        first = self.start("102", "106")
        with self.assertRaises(PermissionError):
            self.send(first, "skip", A, force=True)
        for invalid in (dict(token="wrong"), dict(session_id="wrong"), dict(revision=0)):
            with self.assertRaises(ReviewConflict):
                self.send(first, "skip", force=True, **invalid)
        for invalid in (dict(defer=True), dict(decision="拒绝"), dict(force="true")):
            with self.assertRaises(ValueError):
                self.send(first, "skip", **invalid)
        self.send(first, "heartbeat", B, busy=True, client_id="speech")
        with self.assertRaises(ReviewConflict):
            self.send(first, "skip", force=True)
        busy = self.view()
        with self.assertRaisesRegex(ValueError, "录入") as err:
            self.send(busy, "skip")
        self.assertNotIn("尚未表决", str(err.exception))
        after = self.send(busy, "skip", force=True)
        self.assertEqual(after["busy"], [])
        with self.assertRaises(ReviewConflict):
            self.send(busy, "skip", force=True)
        self.assertEqual(self.view()["index"], 1)
        self.send(after, "end", force=True)
        with self.store.read_snapshot() as conn:
            for topic in ("102", "106"):
                self.assertNotIn("deferred_fingerprint", agenda_rounds.read(conn, topic, WEEK))

    def test_skip_keeps_live_majority_unconfirmed_across_refresh_end_and_reopen(self):
        self.start("102", "101")
        for member in (A, B):
            self.save(member, "拒绝", "102", note="不符合要求")
        rows = self.store.query("SELECT * FROM async_minutes ORDER BY id")
        votes = self.store.query("SELECT * FROM meeting_opinions ORDER BY username")
        self.assertTrue(rows)
        second = self.send(self.view(), "skip")
        self.sync(WEEK)
        self.send(second, "end", force=True)
        self.sync(WEEK)
        self.assertEqual(self.store.query("SELECT * FROM async_minutes ORDER BY id"), rows)
        self.assertEqual(self.store.query("SELECT * FROM meeting_opinions ORDER BY username"), votes)
        with self.store.read_snapshot() as conn:
            self.assertFalse(weekly_minutes.resolutions(conn, WEEK))
            self.assertNotIn("deferred_fingerprint", agenda_rounds.read(conn, "102", WEEK))
        reopened = self.start("102")
        self.assertEqual(reopened["current"]["topic_id"], "102")
        confirmed = self.send(reopened, "next", force=True, decision="拒绝")
        self.assertEqual(confirmed["review_topics"], ["102"])
        with self.store.read_snapshot() as conn:
            self.assertEqual(weekly_minutes.resolutions(conn, WEEK)[0]["decision"], "拒绝")
            self.assertNotIn("skipped_ballot", agenda_rounds.read(conn, "102", WEEK))

    def test_skip_does_not_block_new_async_votes(self):
        self.start("102")
        for member in (A, B):
            self.save(member, "拒绝", "102")
        self.send(self.send(self.view(), "skip"), "end")
        self.save(C, "拒绝", "102")
        with self.store.read_snapshot() as conn:
            self.assertEqual(weekly_minutes.resolutions(conn, WEEK)[0]["decision"], "拒绝")

    def test_host_election_atomic_across_connections_and_recoverable(self):
        second = Store(self.store.path)
        def elect(args):
            db, who = args
            try:
                return live_meeting.action(db, who, WEEK, dict(action="start", topics=["101"]))
            except ReviewConflict:
                return None
        with ThreadPoolExecutor(2) as pool:
            starts = list(pool.map(elect, [(self.store, HOST), (second, B)]))
        self.assertEqual(sum(bool(x) for x in starts), 1)
        before = self.view()
        self.assertIn(before["host"], (HOST, B))
        with self.assertRaises(ReviewConflict):
            self.send(before, "takeover", A)
        with patch("spark_web.live_meeting.time.time", return_value=1):
            self.send(before, "heartbeat", before["host"])
        self.assertTrue(self.view(A)["can_takeover"])
        after = self.send(before, "takeover", A)
        self.assertEqual(after["host"], A)
        self.assertEqual(before["queue"], after["queue"])
        self.assertEqual(live_meeting.state(Store(self.store.path), C, WEEK)["host"], A)
        with self.assertRaises(ReviewConflict):
            self.send(before, "end", before["host"], force=True)
        self.assertFalse(self.view(C)["can_takeover"])

    def test_voice_busy_guard_is_client_scoped_timed_and_bound_to_revision(self):
        view = self.start("101", "102")
        self.save(A, "通过", "102")
        self.save(B, "通过", "102")
        self.save(C, "待定", "102")
        voted = self.view()
        self.assertFalse(voted["missing"])
        self.assertEqual(voted["majority"], "通过")
        with self.assertRaises(ReviewConflict):
            self.send(view, "next", force=True, budget="400")
        self.send(voted, "heartbeat", B, busy=True, client_id="microphone")
        busy = self.send(voted, "heartbeat", B, busy=False, client_id="other")
        self.assertEqual(busy["busy"], [B])
        with self.assertRaises(ReviewConflict):
            self.send(voted, "next", budget="400", force=True)
        with self.assertRaisesRegex(ValueError, "录入"):
            self.send(busy, "next", budget="400")
        with patch("spark_web.live_meeting.time.time", return_value=1):
            self.send(busy, "heartbeat", B, busy=True, client_id="microphone")
        self.assertEqual(self.view()["busy"], [])
        advanced = self.send(self.view(), "next", budget="400")
        self.assertEqual(advanced["current"]["topic_id"], "101")
        self.assertFalse(advanced["opinions"])
        with self.assertRaises(ReviewConflict):
            self.send(voted, "heartbeat", B, busy=True, client_id="microphone")
        self.assertFalse(self.view()["busy"])

    def test_missing_ballot_force_is_not_a_vote_and_cannot_invent_quorum(self):
        self.start("101")
        self.save(A, "通过")
        self.save(B, "", note="个人意见")
        self.save(HOST, "", note="主持人备注")
        v = self.view()
        self.assertEqual(v["missing"], [C, B])
        with self.assertRaisesRegex(ValueError, "尚未表决"):
            self.send(v, "next")
        with self.assertRaisesRegex(ValueError, "多数"):
            self.send(v, "next", force=True, budget="400")
        self.save(B, "通过")
        with self.assertRaisesRegex(ValueError, "金额"):
            self.send(self.view(), "next", force=True)
        v = self.view()
        done = self.send(v, "next", force=True, decision="有条件通过", budget="400", note="仅压缩预算")
        self.assertEqual(done["completed"][0]["decision"], "有条件通过")
        self.assertEqual(done["phase"], "review")
        self.assertEqual(done["review_topics"], ["101"])
        with self.assertRaises(ReviewConflict):
            self.send(v, "next", force=True, decision="有条件通过", budget="400")
        with self.store.read_snapshot() as conn:
            res = weekly_minutes.resolutions(conn, WEEK)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["budget"], "400")
        audit = self.store.query("SELECT * FROM audit_events WHERE action='live_meeting_next'")
        self.assertEqual(json.loads(audit[0]["details_json"])["missing"], [C])
        self.assertNotIn("仅压缩预算", audit[0]["details_json"])
        self.assertNotIn("主持人备注", self.store.query("SELECT payload FROM live_meeting")[0]["payload"])

    def test_confirmation_and_cursor_roll_back_together(self):
        self.start("101", "102")
        self.save(A, "通过", "102")
        self.save(B, "通过", "102")
        view = self.view()
        old = self.store.query("SELECT * FROM async_minutes ORDER BY id")
        # Fail after writing the resolution, when assembling the next response.
        with patch.object(weekly_minutes, "suggested_note", side_effect=["", RuntimeError("rollback")]):
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                self.send(view, "next", force=True, budget="400")
        self.assertEqual(self.view(), view)
        self.assertEqual(self.store.query("SELECT * FROM async_minutes ORDER BY id"), old)

    def test_round_changes_require_explicit_deferral(self):
        original = self.start("101", "102")
        self.store.restart_agenda("102", WEEK, self.store.agenda_context("102", WEEK)["token"], HOST)
        current = self.view()
        self.assertTrue(current["stale"])
        self.assertFalse(current["can_skip"])
        with self.assertRaises(ReviewConflict):
            self.send(current, "skip", force=True)
        with self.assertRaises(ReviewConflict):
            self.send(original, "next", force=True, defer=True)
        with self.assertRaises(ReviewConflict):
            self.send(current, "next", force=True)
        nxt = self.send(current, "next", force=True, defer=True)
        self.assertEqual(nxt["current"]["topic_id"], "101")
        self.assertFalse(nxt["review_topics"])
        self.assertFalse(self.store.query("SELECT * FROM async_minutes"))

    def test_draft_follow_requires_persisted_id_week_topic_and_unpublished(self):
        self.save(A, "拒绝")
        self.save(B, "拒绝")
        view = self.start("101")
        self.assertEqual(view["phase"], "review")
        self.assertEqual(view["review_topics"], ["101"])
        self.assertIsNone(view["current"])
        published = self.draft("101")
        self.publish(published)
        draft = self.draft("101")
        for candidate in (True, str(draft), published, self.draft("101", FIRST), self.draft("102")):
            with self.assertRaises(ValueError):
                self.send(view, "draft", draft_id=candidate)
        review = self.send(view, "draft", draft_id=draft)
        self.assertEqual(self.view(C)["draft_id"], draft)
        self.assertFalse(self.send(review, "end")["active"])

    def test_live_agreement_requires_host_confirmation_even_after_deferral_or_early_end(self):
        self.start("101", "102")
        for topic in ("101", "102"):
            for member in (A, B, C):
                self.save(member, "拒绝", topic)
        self.sync(WEEK)
        self.assertFalse((weekly_minutes.meeting(self.store, "async-" + WEEK) or {}).get("resolutions"))
        deferred = self.send(self.view(), "next", defer=True)
        self.assertFalse(deferred["review_topics"])
        self.send(deferred, "end", force=True)
        self.sync(WEEK)
        self.assertFalse((weekly_minutes.meeting(self.store, "async-" + WEEK) or {}).get("resolutions"))
        resumed = self.start("101", "102", who=B)
        self.assertEqual([c["topic_id"] for c in resumed["queue"]], ["102", "101"])
        self.assertFalse(resumed["missing"])
        approved = self.send(resumed, "next", B, decision="拒绝")
        self.assertEqual(approved["review_topics"], ["102"])
        self.assertEqual(weekly_minutes.meeting(self.store, "async-" + WEEK)["resolutions"][0]["decision"], "拒绝")

    def test_against_skipping_dissent_or_unvoted_feedback(self):
        for topic in ("101", "102", "106"):
            for member in (A, B):
                self.save(member, "拒绝", topic, note="超出范围")
        self.save(C, "通过", "101")
        self.save(C, "", "102", note="我支持")
        v = self.start("101", "102", "106")
        self.assertEqual(v["review_topics"], ["106"])
        self.assertEqual([c["topic_id"] for c in v["queue"]], ["102", "101"])
        self.assertEqual(v["missing"], [C])

    def test_inherited_decisions_do_not_count_as_live_ballots(self):
        self.save(A, "通过", week=WEEK)
        self.save(B, "通过", week=WEEK)
        self.sync(NEXT)
        v = live_meeting.action(self.store, HOST, NEXT, dict(action="start", topics=["101"]))
        self.assertEqual(v["majority"], "通过")
        self.assertEqual(set(v["missing"]), {A, B, C})
        self.assertEqual([o["origin_week"] for o in v["opinions"]], [WEEK, WEEK])

    def test_week_boundary_isolates_old_clients(self):
        old = self.start("101")
        self.sync(NEXT)
        self.assertFalse(live_meeting.state(self.store, A, NEXT)["active"])
        new = live_meeting.action(self.store, B, NEXT, dict(action="start", topics=["102"]))
        self.assertNotEqual(old["session_id"], new["session_id"])
        with self.assertRaises(ReviewConflict):
            self.send(old, "end", force=True)
        with self.assertRaises(ReviewConflict):
            self.start("101")
        self.assertEqual(live_meeting.state(self.store, A, NEXT)["host"], B)


if __name__ == "__main__":
    unittest.main()
