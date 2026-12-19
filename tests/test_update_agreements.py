"""Agreement decisions stay isolated from legacy dates, ballots and snapshots."""
import copy
import json
import unittest
from unittest.mock import patch

import test_mcp_weekly as fixture
from spark_web import legacy, project_tracking, server, update_agreements as agreements


def claim(floor=4, kind="schedule", **fields):
    return dict(post_number=floor, kind=kind, summary="public evidence", **fields)


def project(*claims, **attributes):
    return dict(topic_id="41", current_status="In-Progress", proposal_date="2026-12-01",
                date_evidence={"signals": list(claims)}, **attributes)


def views(*signals, **fields):
    view = agreements.presentation(project(*signals, **fields), can_review=True)
    return view["update_agreement"], view["agreement_review"]["values"]


class AgreementSources(unittest.TestCase):
    def test_no_composite_schedule_from_independent_partial_evidence(self):
        clock = claim(weekday="周三", time="21:00")
        zone = claim(5, weekday="周三", timezone="UTC")
        for signals in ((clock, zone), (zone, clock), (clock, claim(6, weekday="周五")),
                        (clock, claim(7, weekday="周三", time="21:00", timing="around"))):
            public, values = views(*signals)
            self.assertEqual(public["status"], "conflict")
            self.assertFalse(public["original"] or public["beijing"] or values["post_numbers"])
            self.assertEqual(len(public["evidence"]), 2)
        full = claim(8, weekday="周三", time="21:00", timezone="UTC")
        public, values = views(clock, zone, full)
        self.assertEqual(public["original"], "每周三 21:00 UTC")
        self.assertEqual(public["beijing"], "每周四 05:00")
        self.assertEqual(values["post_numbers"], [4, 5, 8])

    def test_equivalent_zones_and_conditional_claims(self):
        public, values = views(claim(weekday="周一", timezone="WAT", time="22:00", conditional=True),
                               claim(6, weekday="周一", timezone="Africa/Lagos", time="22:00"))
        self.assertEqual((public["status"], values["timezone"]), ("proposed", "WAT"))
        self.assertIn("备选", public["notice"])
        self.assertEqual(public["beijing"], "每周二 05:00")
        self.assertFalse(public["simulation"]["due"])

    def test_first_only_never_inherits_legacy_weekday_or_zone(self):
        first = claim(kind="first_due", value="2026-12-24", weekday="周四")
        public, values = views(first, manual_update_weekdays={"0": "周四"})
        self.assertEqual((values["first_due"], values["weekday"], values["timezone"]), ("2026-12-24", "", ""))
        self.assertIn("旧记录", public["notice"])
        self.assertIn("时区未注明", public["notice"])
        self.assertFalse(public["beijing"])
        public, values = views(dict(first, value="Dec 24"))
        self.assertEqual(public["first_due"], "Dec 24")
        self.assertFalse(values["first_due"])

    def test_legacy_and_one_off_do_not_become_recurring_promises(self):
        old = {"manual_update_weekdays": {"0": "周四"}}
        public, values = views(**old)
        self.assertEqual((public["status"], public["beijing"]), ("legacy", "每周四"))
        self.assertFalse(public["simulation"]["remind_at"])
        once = claim(9, kind="one_off", weekday="周日", value="2026-12-20")
        public, values = views(once, **old)
        self.assertFalse(public["original"] or public["first_due"] or values["post_numbers"])
        public, values = views(claim(weekday="周三"), once, **old)
        self.assertEqual((public["original"], values["post_numbers"]), ("每周三", [4]))
        self.assertFalse(public["beijing"])

    def test_different_first_and_weekly_terms_need_review(self):
        first = claim(kind="first_due", value="2026-12-19", timezone="WAT", time="22:00")
        public, _ = views(first)
        self.assertIn("北京 2026-12-20 05:00", public["first_due"])
        for slot in [claim(5, weekday="周一", timezone="WAT", time="22:00"),
                     claim(5, weekday="周六", timezone="WAT", time="20:00"),
                     claim(5, weekday="周六", timezone="UTC", time="22:00")]:
            public, values = views(slot, first)
            self.assertEqual(public["status"], "conflict")
            self.assertFalse(public["beijing"] or values["first_due"] or values["weekday"])

    def test_confirmation_survives_unrelated_edit_but_not_changed_cycle(self):
        row = project(claim(weekday="周一", time="22:00", timezone="Africa/Lagos"))
        review = agreements.presentation(row, can_review=True)["agreement_review"]
        row["agreement_state"] = dict(status="confirmed", id="s1", values=review["values"],
                                      basis=agreements._basis(row, agreements._claims(row)))
        row["start_date"] = "2026-12-02"
        row["date_evidence"]["signals"].append(claim(5, "payment"))
        view = agreements.presentation(row)["update_agreement"]
        self.assertEqual(view["status"], "confirmed")
        self.assertTrue(view["evidence"][0]["selected"])
        row["stages"] = [dict(status="In-Progress", post_number=8, date="2026-12-18")]
        view = agreements.presentation(row)["update_agreement"]
        self.assertEqual(view["status"], "conflict")
        self.assertIn("周一", view["original"])
        self.assertFalse(view["evidence"][0]["selected"] or view["simulation"]["due"])


class CommitteeReadModel(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.WeeklyTools()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(server, "STORE", f.store))
        self.enterContext(patch.object(server, "_meeting_week", return_value=fixture.WEEK))
        self.enterContext(patch.object(server, "_current_forum_weekly", return_value=None))
        self.enterContext(patch.object(legacy, "meeting_items_get", return_value={}))
        f.classified.update(in_progress=[dict(id=41, title="Example")])
        f.sync("41", "in_progress", floor=5)
        self.user = dict(role="approver", forum_username=fixture.A, username=fixture.A, csrf_token="test")
        self.row = row = project(claim(weekday="周六", time="22:00", timezone="WAT", timing="by"))
        self.snapshot = dict(projects=[row])
        project_tracking.load.return_value = self.snapshot
        values = agreements.presentation(row, can_review=True)["agreement_review"]["values"]
        values["first_due"] = "2026-12-12"
        row["agreement_state"] = dict(status="confirmed", id="secret-id", values=values,
                                      basis=agreements._basis(row, agreements._claims(row)))
        row["agreement_log"] = [dict(at="2026-12-10", reason="secret-proof")]
        self.observation = dict(week=fixture.WEEK, observed="2026-12-10", tracking={},
                                events=[dict(floor=2, date=fixture.WEEK, approval=True, applicant=False)])
        f.store.set_meta("execution_history:41", json.dumps(self.observation))

    def test_identical_public_snapshot_in_five_views_no_private_data_or_mutation(self):
        before = copy.deepcopy(self.snapshot)
        tracking = server._tracking_view(self.snapshot, self.user)["projects"][0]["update_agreement"]
        self.assertEqual(tracking["simulation"]["due"], "2026-12-13 05:00")
        self.assertEqual(tracking["simulation"]["remind_at"], "2026-12-20 05:00")
        current = dict(topic_id="41", bucket="in_progress")
        cards = [server._meeting_opinion_payload("41", fixture.WEEK, self.user),
                 server._review_panel(self.user)["projects"][0],
                 server._proposal_detail(self.user, "41"),
                 server._live_view(dict(week=fixture.WEEK, current=current))["current"]]
        for card in cards:
            self.assertEqual(card["execution"]["update_agreement"], tracking)
            for private in ("secret-id", "secret-proof", "agreement_review", "agreement_log", "agreement_state"):
                self.assertNotIn(private, json.dumps(card))
        self.assertEqual(self.snapshot, before)
        self.assertEqual(self.f.store.meeting_opinions("41", fixture.WEEK), [])
        self.assertEqual(self.f.store.audit_events(), [])

    def test_stale_week_snapshot_and_noncurrent_cards(self):
        self.observation["week"] = fixture.OLD
        self.f.store.set_meta("execution_history:41", json.dumps(self.observation))
        view = server._tracking_view(self.snapshot, self.user)["projects"][0]["update_agreement"]
        self.assertTrue(view["simulation"]["note"])
        self.assertFalse(view["simulation"]["due"])
        cards = [dict(topic_id="41", bucket="in_progress", archived=True), dict(topic_id="41", bucket="pending")]
        with self.f.store.read_snapshot() as conn:
            server._display_agreements(conn, cards, fixture.WEEK)
        self.assertFalse(any("execution" in c for c in cards))
        stale = dict(week=fixture.OLD, current=dict(topic_id="41", bucket="in_progress"), stale=True)
        self.assertNotIn("execution", server._live_view(stale)["current"])
