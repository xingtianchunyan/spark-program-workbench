"""Exercise a real host transaction through the weekly drafting API, offline."""
from unittest.mock import patch
import unittest

from spark_web import (agenda_rounds, execution_decisions, execution_funds, legacy, live_meeting,
                       server, weekly_minutes)
from spark_web.storage import ReviewConflict, utcnow
import test_meeting_draft_api as fixtures

HOST, A, B = "xingtianchunyan", "hanssen", "zz_tovarishch"
WEEK = "2026-12-09"
LOCKED = dict(grant_usd="1000", grant_ckb="500000", grant_source="立项第 5 楼", paid_ckb="300000",
              reserved_ckb="50000")


class ExecutionWorkflow(unittest.TestCase):
    def setUp(self):
        self.api = fixtures.MeetingDraftApiTests()
        self.api.setUp()
        self.addCleanup(self.api.tearDown)
        self.store = self.api.store
        self.api.data["meetings"] = []
        legacy.fetch_topic.side_effect = lambda _: dict(id=101, title="Tranfr", tags=["In-Progress"],
            post_stream=dict(posts=[dict(username="alice", post_number=1, cooked="Recovery"),
                                    dict(username="alice", post_number=30, cooked="Please review the final delivery.")]))
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, WEEK, {"101": dict(title="Tranfr", bucket="in_progress")}, [], utcnow())
        self.view = live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=["101"]))

    def act(self, action, who=HOST, **data):
        self.view = live_meeting.action(self.store, who, WEEK, dict(
            action=action, **{k: self.view[k] for k in ("token", "session_id", "revision")}, **data))

    def vote(self, member, scene, decision, budget=""):
        self.store.save_meeting_opinion("101", WEEK, member, decision, "评审意见",
                                        review_scene=scene, budget=budget,
                                        round_number=self.view["current"]["number"])
        self.view = live_meeting.state(self.store, HOST, WEEK)

    def test_async_answer_keeps_the_reviewed_floor_and_rejects_ambiguous_questions(self):
        request = dict(scene="progress", request_floor="30", request_hash="b"*64,
                       request_summary="Where should we publish the demo?", requests=[{"floor": "30"}])
        with patch.object(server.execution_signals, "describe", return_value=request):
            for member in (A, B):
                self.vote(member, "progress", "回应问题")
        with self.store.read_snapshot() as db:
            info = agenda_rounds.read(db, "101", WEEK)
            ballots = weekly_minutes._snapshot(db, "101", WEEK)
            row = weekly_minutes.automatic("101", info, ballots)
            self.assertEqual(row["request_floor"], "30")
            self.assertEqual(row["request_hash"], request["request_hash"])
            self.assertIsNone(weekly_minutes.automatic("101", dict(info, execution_ambiguous=True), ballots))

    def test_different_review_floors_do_not_create_a_joint_answer(self):
        request = dict(scene="progress", request_floor="44", request_summary="#44 Earlier",
                       primary_summary="Earlier", requests=[{"floor": "44"}])
        with patch.object(server.execution_signals, "describe", return_value=request):
            self.vote(A, "progress", "回应问题")
            request.update(request_floor="45", primary_summary="Later", request_summary="#45 Later",
                           requests=[{"floor": "45"}])
            self.vote(B, "progress", "回应问题")
            self.assertIn("此前意见", self.view["current"]["execution"]["warning"])
        with self.store.read_snapshot() as db:
            info = agenda_rounds.read(db, "101", WEEK)
            self.assertEqual(info["execution_request"]["request_summary"], "Later")
            self.assertTrue(info["execution_ambiguous"])
            self.assertIsNone(weekly_minutes.automatic("101", info, weekly_minutes._snapshot(db, "101", WEEK)))

    def test_host_override_archives_ballots_and_cannot_promote_nonmajority(self):
        self.vote(A, "progress", "提醒更新")
        before = self.view
        with self.assertRaises(PermissionError):
            self.act("scene", A, review_scene="milestone")
        self.act("scene", review_scene="milestone")
        self.assertNotEqual(before["revision"], self.view["revision"])
        self.assertEqual(self.view["missing"], sorted(live_meeting.meeting_agenda.VOTING_MEMBERS))
        self.assertEqual(self.view["current"]["execution"]["scene"], "milestone")
        self.assertEqual(self.store.agenda_context("101", WEEK)["past"][-1]["items"][0]["note"], "评审意见")
        with self.assertRaises(ReviewConflict):
            self.vote(A, "progress", "暂无沟通")
        with self.assertRaises(ValueError):
            self.act("next", decision="通过评审", review_scene="milestone", force=True)
        self.vote(A, "milestone", "通过评审", "20%")
        self.vote(B, "milestone", "通过评审", "30%")
        self.assertTrue(self.view["budget_conflict"])
        self.assertEqual(self.view["suggested_budget"], "")
        with self.assertRaises(ValueError):
            self.act("next", decision="通过评审", review_scene="milestone", force=True,
                     funding_action="approve", **LOCKED)
        self.act("next", decision="通过评审", review_scene="milestone", force=True, milestone_id="M2",
                 funding_action="approve", budget="25%", **LOCKED)
        with self.store.read_snapshot() as conn:
            stored, = weekly_minutes.resolutions(conn, WEEK)
            self.assertEqual(stored["payout_ckb"], "125000")
            self.assertEqual(execution_funds.snapshot(conn, "101")["reserved_ckb"], "175000")
        self.assertEqual(self.view["phase"], "review")

    def test_partial_settlement_vote_basis_and_host_confirmation(self):
        self.act("scene", review_scene="final")
        choice = "部分通过并结项"
        for member, basis, amount in [(A, "total", "600"), (B, "", "")]:
            self.store.save_meeting_opinion("101", WEEK, member, choice, "仅认可技术部分",
                                            review_scene="final", budget=amount, budget_basis=basis,
                                            round_number=self.view["current"]["number"])
        self.view = live_meeting.state(self.store, HOST, WEEK)
        self.assertEqual(self.view["suggested_budget_basis"], "total")
        with self.store.read_snapshot() as conn:
            self.assertFalse(weekly_minutes.resolutions(conn, WEEK))
        data = dict(review_scene="final", decision=choice, force=True, request_floor="30",
                    grant_usd="680", grant_ckb="580700", paid_ckb="348420", reserved_ckb="0",
                    grant_source="立项第 4 楼", funding_action="approve", settlement_status="approved",
                    note="现场测试不足，仅认可技术部分", follow_up="补正 H3",
                    settlement_basis="total", settlement_input="600", settlement_condition="after")
        with self.assertRaises(ValueError):
            self.act("next", **data, budget="600")
        self.act("next", **data, budget="192")
        with self.store.read_snapshot() as conn:
            saved, = weekly_minutes.resolutions(conn, WEEK)
            self.assertEqual((saved["budget"], saved["settlement_input"], saved["payout_ckb"]),
                             ("192", "600", "163962.35294117"))
            with self.assertRaisesRegex(ValueError, "已有结项"):
                execution_funds.validate_snapshot(conn, "101", dict(saved, round="5"), week="2026-12-16")
        status, result = self.api.call("/api/business-records")
        self.assertEqual(status, 200)
        row = next(item for item in result["weeks"] if item["week"] == WEEK)["rows"][0]
        self.assertEqual(row["settlement_basis"], "total")
        self.assertEqual(row["budget"], "192")
        self.assertTrue(row["selectable"], row)

    def test_completion_short_is_independent_of_reports_and_not_duplicated(self):
        self.act("scene", review_scene="final")
        for member in (A, B):
            self.vote(member, "final", "通过并结项")
        self.act("next", review_scene="final", decision="通过并结项", force=True,
                 request_floor="30", checklist="已核验恢复操作", internal_note="PRIVATE_OPINION",
                 funding_action="all", **LOCKED)
        status, data = self.api.call("/api/business-records")
        self.assertEqual(status, 200, data)
        entry = next(x for x in data["weeks"] if x["week"] == WEEK)["rows"][0]
        self.assertTrue(entry["selectable"], entry)
        selected = dict(week=WEEK, meeting_id="async-"+WEEK, minutes_selection=[
            dict(key=entry["key"], revision=entry["revision"])])
        status, preview = self.api.call("/api/ai/meeting-drafts/plan", selected)
        self.assertEqual(status, 200, preview)
        item = preview["items"][0]
        self.assertTrue(item["selected"], item)
        payload = {**self.api.draft_payload(item), **selected,
                   "opinion_fingerprint": entry["opinion_fingerprint"], "knowledge_mode": "off"}
        with patch.object(server, "_call_ai", side_effect=AssertionError("Unexpected AI call")) as model:
            status, drafted = self.api.call("/api/ai/draft", payload)
            self.assertEqual(status, 200, drafted)
            model.assert_not_called()
        self.assertNotIn("companion_id", drafted)
        short = self.store.review_document(drafted["draft_id"])
        self.assertEqual(short["basis"]["notice_format"], "short")
        self.assertIn("150,000 CKB", short["draft_content"])
        self.assertNotRegex(short["draft_content"], "Completion Report|PRIVATE_OPINION|已核验恢复操作")
        with self.assertRaises(ValueError):
            self.store.edit_review_draft(short["id"], short["revision"],
                                         short["draft_content"].replace("150,000", "350,000"))
        self.assertEqual(self.api.call("/api/ai/draft", payload)[0], 409)
        self.assertEqual(len(self.store.review_drafts()), 1)

        # An explicit request can later add a separate report for this exact decision.
        self.api.data["core_templates"] = {"结项报告模板": {"fields": {"format": "报告语言：英文"}}}
        report_payload = dict(payload, template="结项报告模板")
        del report_payload["minutes_selection"]
        with patch.object(server, "_call_ai", return_value=("Recovery demo verified.\n[[basis:V1]]", None)) as model:
            status, drafted = self.api.call("/api/ai/draft", report_payload)
            self.assertEqual(status, 200, drafted)
            self.assertEqual(model.call_count, 1)
            self.assertNotIn("PRIVATE_OPINION", str(model.call_args))
        report = self.store.review_document(drafted["draft_id"])
        self.assertEqual(report["basis"]["notice_format"], "report")
        self.assertIn("Completion Report", report["draft_content"])
        self.assertIn("Recovery demo verified", report["draft_content"])
        self.store.edit_review_draft(report["id"], report["revision"],
                                     report["draft_content"].replace("Recovery demo", "Recovery walkthrough"))
        self.assertEqual(short["revision"], self.store.review_document(short["id"])["revision"])
        self.assertEqual(len(self.store.review_drafts()), 2)

    def test_scene_constraints_and_settings(self):
        self.assertEqual(self.api.call("/api/execution-settings", {"first_days": 0})[0], 400)
        self.assertEqual(self.api.call("/api/execution-settings", {"first_days": 8})[0], 200)
        self.assertEqual(self.api.call("/api/execution-settings", {"topic_id": "101", "first_days": 5})[0], 200)
        self.assertEqual(self.api.call("/api/execution-settings?topic_id=101")[1]["settings"]["first_days"], 5)
        self.assertEqual(self.api.call("/api/execution-settings")[1]["settings"]["first_days"], 8)
        for row in [dict(review_scene="milestone", decision="通过并结项", **LOCKED),
                    dict(review_scene="final", decision="待补充说明", note=""),
                    dict(review_scene="progress", decision="提醒更新", funding_action="approve", budget="20%"),
                    dict(weekly_phase="pending", review_scene="progress", decision="暂无沟通")]:
            with self.assertRaises(ValueError):
                execution_decisions.check_record(row)
