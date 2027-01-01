"""Pilot-specific HTTP compatibility. Actual Talk material, simulated people and decisions."""
import unittest

import test_ballot_provenance as ballots
import test_cellcat_replay as cell
from spark_web import review_calendar as calendar


class ReviewPilot(unittest.TestCase):
    def setUp(self):
        self.run_votes = votes = ballots.BallotProvenance()
        self.addCleanup(votes.doCleanups)
        votes.setUp()

    def test_unmodified_web_and_panel_requests_cannot_silently_confirm(self):
        f = self.run_votes
        prior = f.carried(22)
        for actor in ballots.VOTERS:
            view = f.view(actor)
            self.assertTrue(view["carried_confirmation_required"])
            # Old clients send the default selected choice with a changed note.
            for choice in ("拒绝", "通过", ""):
                f.submit(actor, "只是补留言", decision=choice, code=409)
            self.assertEqual(view["items"], f.view(actor)["items"])
        self.assertEqual(f.resolutions(), [])
        self.assertEqual(f.view(week=ballots.FIRST)["items"], prior)
        self.assertFalse(f.f.store.query("SELECT * FROM sync_jobs"))

    def test_confirmation_requires_exact_intent_and_fresh_material(self):
        f = self.run_votes
        f.carried(23)
        a = cell.HANS
        for flag in (1, "true", None, False):
            f.submit(a, "留言", decision="拒绝", confirm_carried=flag, code=400)
        f.submit(a, "无表态", confirm_carried=True, code=400)
        stale = f.view(a)
        f.submit(a, "新留言")
        f.submit(a, "旧页", decision="拒绝", confirm_carried=True, code=409, opened=stale)
        f.pending(ballots.VOTERS)
        result = f.submit(a, "核对新材料", decision="拒绝", confirm_carried=True)
        self.assertFalse(result.get("carried_confirmation_required"))
        f.pending([cell.ZZ, cell.YIXIU])
        self.assertEqual(f.resolutions(), [])

    def test_cancelled_meeting_is_not_timed_out_by_deployment(self):
        f = self.run_votes.f
        with f.store.transaction() as conn:
            day = cell.WEEK
            value = dict(status="cancelled", cancelled_at="2026-12-28T03:00:00+00:00",
                         window=dict(start="2026-12-30T00:00", end="2026-12-31T23:59"))
            calendar.put(conn, calendar.EVENT + day, value)
            self.assertFalse(calendar.event(conn, day)["auto_finish_at"])
            self.assertNotIn(day, dict(calendar._due(conn, "2027-01-02T08:00:00+00:00")))
            calendar.assert_open(conn, day, "2027-01-02T08:00:00+00:00", topic=cell.TOPIC)
            self.assertEqual(calendar.get(conn, calendar.EVENT + day), value)
            calendar.finish(conn, day, "2027-01-02T08:01:00+00:00", keep=[cell.TOPIC])
            with self.assertRaises(calendar.ReviewConflict):
                calendar.assert_open(conn, day, topic=cell.TOPIC)
