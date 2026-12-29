"""Scene-aware weekly records share one copy, ballot history and MCP projection."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

import test_committee_mcp as agent
import test_mcp_weekly as fixture
import test_unified_minutes_api as http
from spark_web import (agenda_rounds, config, business_records, execution_context, legacy, mcp_weekly,
                       minutes_brief, minutes_edit, weekly_roster)


WEEK = fixture.WEEK
TOPIC = "601"
GRANT = dict(grant_usd="1000", grant_ckb="8000", paid_ckb="4800", reserved_ckb="800",
             grant_source="https://talk.nervos.org/t/601/6")
PAID = dict(review_scene="milestone", decision="通过评审", funding_action="approve",
            budget="20%", milestone_id="m2", request_floor="10",
            note="已核验交付。", follow_up="下一阶段请提供讲解视频。", **GRANT)


class ExecutionMinutes(TestCase):
    def setUp(self):
        f = self.f = fixture.WeeklyTools()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.sync(TOPIC, "in_progress")
        self.enterContext(patch.object(legacy, "save_data", side_effect=self.save))

    def save(self, data):
        self.f.meetings[:] = deepcopy(data["meetings"])

    def row(self):
        group, = self.f.read(mcp_weekly.snapshot)["weeks"]
        return group["rows"][0]

    def edit(self, **fields):
        row = self.row()
        with self.f.store.transaction() as db:
            minutes_edit.save(db, WEEK, row, fields)

    def test_manual_approval_and_reedit_reprice_against_locked_total(self):
        self.edit(**PAID)
        saved = self.row()
        self.assertEqual((saved["payout_ckb"], saved["milestone_id"]), ("1600", "M2"))
        self.assertEqual((saved["status"], saved["source"]), ("可起草", "manual"))
        self.assertEqual(saved["execution"]["scene"], "milestone")
        self.edit(note="核对了集成测试。")
        self.assertEqual(self.row()["payout_ckb"], "1600")
        self.edit(budget="10%")
        self.assertEqual(self.row()["payout_ckb"], "800")
        old = self.row()
        for changes in (dict(grant_usd="1100"), dict(budget="40%"), dict(review_scene="final")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.edit(**changes)
        self.assertEqual(old, self.row())
        self.edit(funding_action="none", budget="")
        self.assertNotIn("payout_ckb", self.row())
        self.assertNotIn("跟进付款并核对交易", self.f.read(mcp_weekly.rows)["items"][0]["followups"])

    def test_export_and_mcp_hide_private_notes_but_include_terms_and_followups(self):
        sentinel = "NEVER-PUBLISH"
        self.edit(**PAID, internal_note=sentinel, checklist="验收项目 1", request_summary="申请 M2 评审")
        snapshot = self.f.read(mcp_weekly.snapshot)
        group, = snapshot["weeks"]
        self.assertEqual(group["rows"][0]["internal_note"], sentinel)
        brief = minutes_brief.markdown(group)
        self.assertIn("立项总额的 20%", brief)
        self.assertIn("1600 CKB", brief)
        self.assertIn(PAID["follow_up"], brief)
        self.assertNotIn(sentinel, brief)
        self.assertNotIn("https", brief)
        item, = self.f.read(mcp_weekly.rows)["items"]
        detail = self.f.read(mcp_weekly.detail, item["row_id"])
        self.assertEqual(detail["payout_ckb"], "1600")
        self.assertEqual(detail["checklist"], "验收项目 1")
        self.assertNotIn("grant_source", detail)
        self.assertIn("跟进付款并核对交易", detail["followups"])
        self.assertNotIn(sentinel, str([detail, item, self.f.read(mcp_weekly.check)]))
        before = self.row()
        self.edit(internal_note="已核对")
        after = self.row()
        self.assertNotEqual(before["revision"], after["revision"])
        self.assertEqual(business_records.decision_fields(before), business_records.decision_fields(after))

    def test_completion_and_termination_same_amount_have_distinct_followups(self):
        self.edit(**dict(PAID, review_scene="final", decision="部分通过并结项", milestone_id=""))
        item, = self.f.read(mcp_weekly.rows)["items"]
        self.assertIn("核对结项记录及 Notion" if config.NOTION_ENABLED else "核对结项记录", item["followups"])
        self.assertEqual(item["payout_ckb"], "1600")
        self.edit(**dict(PAID, decision="关停并部分拨款", note="交付不满足验收约定。"))
        changed, = self.f.read(mcp_weekly.rows)["items"]
        self.assertIn("核对关停记录及 Notion" if config.NOTION_ENABLED else "核对关停记录", changed["followups"])
        self.assertNotIn("核对结项记录及 Notion" if config.NOTION_ENABLED else "核对结项记录", changed["followups"])
        self.assertEqual(changed["payout_ckb"], item["payout_ckb"])

    def test_signal_overrides_legacy_floor_until_real_supplement(self):
        with self.f.store.transaction() as db:
            weekly_roster.capture(db, WEEK, refreshed=dict(items=dict(in_progress=[
                dict(post_id=TOPIC, latest_op_floor=10)])))
        for evidence, status in [
                (dict(quiet=True, waiting=True, request_floor="9"), "等待补充材料"),
                (dict(quiet=True, waiting=True), "等待更新"),
                (dict(quiet=True, request_floor="10"), "无需回复"),
                (dict(quiet=False, needs_reply=True, request_floor="11"), "待定论 · 需回复")]:
            with self.subTest(status=status), patch.object(execution_context, "describe",
                    return_value=dict(scene="milestone", has_evidence=True, **evidence)):
                self.assertEqual(self.row()["status"], status)
                self.assertFalse(self.row()["selectable"])
                check = self.f.read(mcp_weekly.check)
                self.assertEqual(check["counts"]["missing_decision"], int(status == "待定论 · 需回复"))

    def test_two_documents_only_published_after_both_posted(self):
        self.edit(review_scene="final", decision="通过并结项", **GRANT)
        saved = self.row()
        self.assertEqual(saved["payout_ckb"], "2400")
        mid, = self.f.meetings
        source, = mid["resolutions"]
        for key in ("short", "report"):
            draft = self.f.store.save_review_draft(TOPIC, "One", "", key, "Body",
                reply_week=WEEK, replace_untouched=False,
                basis=dict(resolution=source, notice_format=key, meeting_id=mid["id"], resolution_index=0))
            doc = self.f.store.mark_review_draft(draft, fixture.HOST)
            if key == "report":
                self.assertEqual(self.row()["status"], "已起草")
                self.assertIn("公开报告", self.row()["reason"])
                self.assertFalse(self.row()["selectable"])
            floor = 11 if key == "short" else 12
            self.f.store.set_draft_publication(draft, doc["revision"], fixture.HOST,
                dict(id=900+floor, post_number=floor, url=f"https://talk.nervos.org/t/601/{floor}",
                     created_at="2026-12-11T01:00:00Z"))
        item, = self.f.read(mcp_weekly.rows)["items"]
        self.assertEqual(item["status"], "已发布")
        self.assertEqual([d["notice_format"] for d in item["drafts"]], ["short", "report"])

    def test_structured_import_and_invalid_amount(self):
        source = dict(PAID)
        legacy._validate_execution_rows([source])
        self.assertEqual(source["weekly_phase"], "in_progress")
        self.assertEqual(source["payout_ckb"], "1600")
        for bad in [dict(source, payout_ckb="3200"), dict(source, budget="40%"),
                    dict(source, weekly_phase="pre_review")]:
            with self.assertRaises(ValueError):
                legacy._validate_execution_rows([bad], options_only=True)

    def test_new_ballots_and_budget_suggestions_do_not_approve_payout(self):
        with self.f.store.transaction() as db:
            state = agenda_rounds.read(db, TOPIC, WEEK)
            execution_context.set_scene(db, TOPIC, WEEK, state, "final", fixture.HOST, http.server.utcnow())
        for member, budget in ((fixture.A, "20%"), (fixture.B, "10%")):
            self.f.store.save_meeting_opinion(TOPIC, WEEK, member, "部分通过并结项", "核心交付可验收",
                                              review_scene="final", budget=budget)
        item, = self.f.read(mcp_weekly.rows)["items"]
        self.assertFalse(item["selectable"] or item["decision"] or item["budget"])
        self.assertEqual(item["majority"], "部分通过并结项")
        detail = self.f.read(mcp_weekly.detail, item["row_id"])
        self.assertCountEqual([o["budget"] for o in detail["opinions"]], ["20%", "10%"])
        self.assertTrue(detail["execution"]["budget_conflict"])
        self.assertIn("拨款建议不一致", detail["reason"])
        self.assertNotIn("payout_ckb", detail)

    def test_unpublished_request_is_not_drafted_twice_while_a_new_floor_can_be_reviewed(self):
        old = dict(review_scene="milestone", decision="待补充说明", request_floor="9",
                   request_hash="a"*64, note="请补录测试步骤。")
        self.f.store.save_review_draft(TOPIC, "One", "", "Reply", "Body",
                                       reply_week=fixture.OLD, basis=dict(resolution=old))
        item = fixture.resolution(TOPIC, **old, weekly_phase="in_progress", round="1")
        self.f.meetings.append(dict(id="m", date=WEEK, resolutions=[item]))
        before, = self.f.read(mcp_weekly.rows)["items"]
        self.assertEqual(before["status"], "已起草")
        self.assertIn(fixture.OLD, before["reason"])
        self.assertFalse(before["selectable"])
        for floor, digest in (("10", "a"*64), ("9", "b"*64)):
            item.update(request_floor=floor, request_hash=digest)
            self.assertTrue(self.f.read(mcp_weekly.rows)["items"][0]["selectable"])

    def test_published_payment_cannot_be_removed_or_transferred(self):
        self.edit(**PAID)
        source = self.f.meetings[0]["resolutions"][0]
        draft = self.f.store.save_review_draft(TOPIC, "One", "", "Reply", "Body", reply_week=WEEK,
                                               basis=dict(resolution=source))
        doc = self.f.store.mark_review_draft(draft, fixture.HOST)
        self.f.store.set_draft_publication(draft, doc["revision"], fixture.HOST,
                dict(id=987, post_number=15, url="https://talk.nervos.org/t/601/15",
                     created_at="2026-12-11T01:00:00Z"))
        for edits in (dict(funding_action="none", budget=""),
                      dict(main_post_url="https://talk.nervos.org/t/602")):
            with self.assertRaises(ValueError):
                self.edit(**edits)
        self.edit(internal_note="会后核对。")
        self.assertEqual(self.row()["status"], "已发布")


class ExecutionMCP(TestCase):
    def test_suggest_vote_requires_owner_confirmation_and_exact_scene(self):
        f = agent.CommitteeTest()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.store.transaction() as db:
            agenda_rounds.sync(db, f.week, {TOPIC: dict(title="MeterNet", bucket="in_progress")},
                               [], http.server.utcnow())
            db.execute("INSERT INTO meta VALUES ('mcp_board',?)",
                       (json.dumps(dict(visible=[TOPIC], at=f.week)),))
            state = agenda_rounds.read(db, TOPIC, f.week)
            execution_context.set_scene(db, TOPIC, f.week, state, "milestone",
                                        fixture.HOST, http.server.utcnow())
        project = f.call("get_project", topic_id=TOPIC)
        self.assertIn("待补充说明", project["execution"]["choices"])
        with self.assertRaises(ValueError):
            f.call("prepare_vote", topic_id=TOPIC, version=project["version"], decision="通过并结项", note="说明")
        key = f.call("prepare_vote", topic_id=TOPIC, version=project["version"],
                     decision="待补充说明", note="缺少完整测试。")["proposal_id"]
        self.assertFalse(f.store.meeting_opinions(TOPIC, f.week))
        f.web("confirm", id=key)
        project = f.call("get_project", topic_id=TOPIC)
        self.assertEqual(project["opinions"][0]["review_scene"], "milestone")
        self.assertFalse(project["majority"])
        self.assertNotIn("payout_ckb", project)


class ExecutionEditHTTP(TestCase):
    def test_authorized_manual_update_conflicting_balance_is_rejected(self):
        f = http.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(legacy, "save_data", side_effect=f.app.data.update))
        with f.store.transaction() as db:
            http.agenda_rounds.sync(db, WEEK, {TOPIC:dict(title="MeterNet", bucket="in_progress")},
                                    [], http.server.utcnow())
        endpoint = "/api/weekly-minutes/edit"
        payload = dict(f.ref(f.rows()[TOPIC]), week=WEEK, **PAID)
        self.assertEqual(f.submit_offline(endpoint, payload)[0], 200)
        row = f.rows()[TOPIC]
        self.assertEqual(row["payout_ckb"], "1600")
        self.assertEqual(f.call(endpoint, payload)[0], 409)
        self.assertEqual(f.call(endpoint, dict(f.ref(row), week=WEEK, grant_ckb="9000"))[0], 400)
        self.assertFalse(f.store.meeting_opinions(TOPIC, WEEK))
