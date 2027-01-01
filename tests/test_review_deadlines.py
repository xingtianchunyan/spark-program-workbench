"""Exercise period closure with the server's real records, isolated SQLite and no clients."""
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase
from unittest.mock import patch

import test_review_calendar as cases
from spark_web import review_calendar as cal, review_window, server, storage

A, B, URL = cases.A, cases.B, cases.URL
TOPIC = "11041"
VOTE = "/api/meeting-items/opinions"
MIDNIGHT = "2026-12-22T16:00:00Z"


class Deadlines(TestCase):
    def setUp(self):
        self.f = cases.Calendar()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.store = self.f.app.store
        self.enterContext(patch.object(storage, "utcnow", side_effect=lambda: self.f.when))

    def event(self, week=A):
        with self.store.read_snapshot() as c:
            return cal.get(c, cal.EVENT + week)

    def automatic(self):
        return self.store.query("SELECT * FROM audit_events WHERE action='meeting_calendar_auto_finish'")

    def test_cancel_no_window_boundary_concurrent_restart_and_new_period(self):
        self.store.save_meeting_opinion(TOPIC, A, "zz_tovarishch", "通过", "旧意见")
        self.f.change("cancel")
        self.f.when = "2026-12-22T15:59:59.999999Z"
        self.assertEqual(server._close_due_reviews(), [])
        self.assertEqual(self.event()["status"], "cancelled")
        before = self.store.meeting_opinions(TOPIC, A)
        self.f.when = MIDNIGHT
        # Two workers may both observe a due row. Only one may finish and audit it.
        with ThreadPoolExecutor(max_workers=2) as workers:
            actions = list(workers.map(lambda _: server._close_due_reviews(), range(2)))
        self.assertEqual(sorted(actions), [[], [A]])
        self.assertEqual(self.event()["finished_at"], B + "T00:00:00+08:00")
        self.assertEqual(self.event()["keep"], [TOPIC])
        self.assertEqual(len(self.automatic()), 1)
        self.assertFalse(self.store.query("SELECT * FROM review_drafts"))
        self.assertEqual(self.store.meeting_opinions(TOPIC, A), before)
        self.f.call(VOTE, dict(week=A, topic_id=TOPIC, number=1, note="过期补评"), code=409)
        for _ in range(2):
            card, = self.f.sync()["items"]["in_progress"]
            self.assertNotIn("review_week", card)
            self.assertEqual(card.get("previous_week"), A)
        self.f.call(VOTE, dict(week=B, topic_id=TOPIC, number=2, note="在新期继续"))
        self.assertEqual(self.store.meeting_opinions(TOPIC, A), before)
        self.assertEqual(len(self.store.meeting_opinions(TOPIC, B)), 1)
        self.assertEqual(len(self.automatic()), 1)

    def test_supplement_minute_inclusive_and_no_client_catchup(self):
        # The actual cancelled 12/23–29 week overlaps the 12/30–1/5 material week.
        self.f.when = "2026-12-29T06:00:00Z"
        self.f.sync()
        cancelled = self.f.change("cancel")["periods"][0]
        self.assertEqual(cancelled["auto_finish_at"], "2026-12-30T00:00:00+08:00")
        req = dict(action="preview_window", week=B, revision=cancelled["revision"],
                   start="2026-12-30T00:00", end="2026-12-31T23:59")
        plan = self.f.call(URL, req)
        self.f.call(URL, dict(req, action="window", fingerprint=plan["fingerprint"]))
        self.f.when = "2026-12-31T15:59:59.999Z"
        self.assertEqual(server._close_due_reviews(), [])
        self.assertTrue(review_window.contains(self.event(B)["window"], self.f.when))
        with self.store.read_snapshot() as conn:
            with self.assertRaises(storage.ReviewConflict):
                cal.assert_open(conn, B, "2026-12-31T16:00:00Z")
        # No page or heartbeat, missed multiple weeks. Do not rewrite old untagged events.
        old = dict(status="cancelled", cancelled_at="2026-11-03T03:00:00Z")
        with self.store.transaction() as c:
            cal.put(c, cal.EVENT + "2026-10-28", old)
        self.f.when = "2027-01-14T09:15:00Z"
        self.assertEqual(server._close_due_reviews(), [B])
        self.assertEqual(self.event(B)["finished_at"], "2027-01-01T00:00:00+08:00")
        self.assertEqual(self.event("2026-10-28"), old)
        self.assertEqual(server._close_due_reviews(), [])
        self.assertEqual(len(self.automatic()), 1)

    def test_early_finish_previews_and_protects_new_independent_opinions(self):
        self.f.change("cancel")
        period = self.f.call(URL)["periods"][0]
        key = "review_matters:" + A + ":" + TOPIC
        with self.store.transaction() as c:
            cal.put(c, key, {"subjects": {"23/payment": {"revisions": []}}})
        self.f.call(URL, dict(action="finish", week=A, revision=period["revision"],
                              work_version=period["work_version"]), code=409)
        self.assertEqual(self.f.call(URL)["periods"][0]["keep"], [TOPIC])
        self.f.change("finish")
        self.f.call(VOTE, dict(week=A, topic_id=TOPIC, number=1, note="已结束"), code=409)
        self.assertEqual(self.event()["keep"], [TOPIC])
        self.assertFalse(self.event()["auto_finished"])
        self.f.when = MIDNIGHT
        self.assertEqual(server._close_due_reviews(), [])
        self.assertFalse(self.automatic())

    def test_write_before_timer_seals_expired_period(self):
        self.f.change("cancel")
        self.f.when = MIDNIGHT
        self.f.call(VOTE, dict(week=A, topic_id=TOPIC, number=1, note="跨过截止"), code=409)
        self.assertTrue(self.event()["auto_finished"])
        self.assertFalse(self.store.meeting_opinions(TOPIC, A))
        self.assertFalse(self.store.meeting_opinions(TOPIC, B))

    def test_normal_meeting_is_not_closed_and_failed_preview_rolls_back(self):
        self.assertEqual(cal.close_due(self.store, MIDNIGHT, server._records), [])
        self.f.change("cancel")
        self.f.when = MIDNIGHT
        with patch.object(server, "_records", side_effect=RuntimeError("failure")):
            with self.assertRaises(RuntimeError):
                server._close_due_reviews()
        self.assertFalse(self.automatic())
        self.assertEqual(self.event()["status"], "cancelled")
        self.assertEqual(server._close_due_reviews(), [A])

    def test_new_observation_before_close_does_not_revive_unverified_tally(self):
        from spark_web import review_materials
        self.f.change("cancel")
        with self.store.transaction() as conn:
            cal.put(conn, "forum_intake:" + TOPIC, dict(observed_at=self.f.when,
                    review=dict(latest=24, materials={"1": "original", "24": "revision"})))
            self.assertTrue(review_materials.suspended(conn, TOPIC, A))
        self.f.when = MIDNIGHT
        server._close_due_reviews()
        self.assertEqual(self.event()["suspended"], [TOPIC])
        self.f.sync()
        with self.store.read_snapshot() as conn:
            self.assertTrue(review_materials.suspended(conn, TOPIC, A))

    def test_live_deferral_only_carries_topics_held_by_the_host(self):
        with self.store.transaction() as conn:
            cal.start(conn, A, self.f.when)
            # Another subject must be carried to the new period, but it was
            # not among the topics deferred by the host in this meeting.
            cal.put(conn, "review_matters:" + A + ":987", {"subjects": {"1/payment": {"revisions": []}}})
            cal.finish(conn, A, self.f.when, [TOPIC])
            event = cal.get(conn, cal.EVENT + A)
            self.assertEqual(event["keep"], sorted([TOPIC, "987"]))
            self.assertFalse(cal.closed_for(event, TOPIC))
            self.assertTrue(cal.closed_for(event, "987"))
            self.assertTrue(cal.closed_for(event, "111111"))
            cal.assert_open(conn, A, self.f.when, topic=TOPIC)
            with self.assertRaises(storage.ReviewConflict):
                cal.assert_open(conn, A, self.f.when, topic="987")
