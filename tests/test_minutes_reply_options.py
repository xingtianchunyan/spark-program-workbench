"""Reply options belong to an existing resolution; they cannot create a new vote."""
import json
import unittest
from unittest.mock import patch

import test_unified_minutes_api as api
from spark_web import business_records, execution_decisions as decisions, minutes_view

EDIT = "/api/weekly-minutes/edit"


class ReplyOptions(unittest.TestCase):
    def test_resubmission_requires_rejection_and_preserves_legacy_absence(self):
        old = dict(decision="拒绝", note="欢迎重提", weekly_phase="pending")
        self.assertEqual(decisions.recorded_options(old), {})
        self.assertEqual(decisions.recorded_options(dict(old, resubmission=" ")), {"resubmission": "unspecified"})
        keys = {business_records.decision_fields(old)}
        for value in ("allow", "deny", "unspecified"):
            row = dict(old, resubmission=value)
            self.assertEqual(decisions.recorded_options(row), {"resubmission": value})
            keys.add(business_records.decision_fields(row))
        self.assertEqual(len(keys), 4)
        for changes in (dict(decision="待定"), dict(decision="通过"), dict(weekly_phase="in_progress"),
                        dict(resubmission=True), dict(resubmission="yes"), dict(closure_scope="project")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                decisions.recorded_options({**old, "resubmission": "allow", **changes})

    def test_defaults_do_not_modify_legacy_decisions(self):
        for decision, options in [
            ("通过评审", dict(reply_matter="milestone")),
            ("未通过评审", dict(reply_matter="milestone")),
            ("同意拨款", dict(reply_matter="funding", funding_action="approve")),
            (decisions.COMBINED, dict(reply_matter="milestone", funding_action="approve")),
            ("提醒更新", dict(reminder_level="gentle")),
            ("完成", dict(reply_matter="completion", notice_format="short")),
            ("关闭", dict(notice_format="short")),
            ("暂无沟通", {}), ("待定论", {}), ("通过", {}), ("反馈", {}),
        ]:
            with self.subTest(decision=decision):
                record = dict(decision=decision, note="此前的最终通知和完整结项报告")
                self.assertEqual(decisions.reply_options(record), options)
                self.assertEqual(decisions.recorded_options(record), {})
                self.assertEqual(business_records.decision_fields(record), (decision, "", "", record["note"]))
                self.assertEqual(business_records.decision_fields(record),
                                 business_records.decision_fields(dict(record, **options)))

    def test_only_applicable_choices_are_accepted(self):
        for decision, choices in [
            ("待定论", dict(reply_matter="progress")), ("通过", dict(funding_action="approve")),
            ("未通过评审", dict(reply_matter="funding")), ("未通过评审", dict(funding_action="approve")),
            ("通过评审", dict(funding_action="approve")), (decisions.COMBINED, dict(funding_action="defer")),
            ("同意拨款", dict(milestone_id="M3")), ("完成", dict(reply_matter="funding")),
            ("通过评审", dict(milestone_id="M2 or M3")), ("通过评审", dict(milestone_id="M0")),
            ("关闭", dict(closure_scope="both")), ("完成", dict(closure_scope="project")),
            ("完成", dict(notice_format="approved")), ("提醒更新", dict(reminder_level="unknown")),
            ("提醒更新", dict(reply_matter="progress", reminder_level="final")),
            ("通过评审", dict(funding_action="defer", note="仅供内部：未补证")),
            ("未通过评审", dict(reply_matter="funding", funding_action="decline", note="")),
            ("未通过评审", dict(reply_matter="completion", milestone_id="M2")),
            ("关闭", dict(closure_scope=True)), ("通过评审", dict(milestone_id=["M1"])),
            ("通过评审", dict(reply_matter="milestone", weekly_phase="pending")),
        ]:
            with self.subTest(decision=decision, choices=choices), self.assertRaises(ValueError):
                decisions.reply_options({"decision": decision, "note": "待补证", **choices})

    def test_same_notes_but_different_options_are_conflicting_decisions(self):
        base = dict(project="Demo", main_post_url="101", decision="提醒更新", weekly_phase="in_progress")
        changed = dict(base, reminder_level="final")
        meeting = dict(id="m", date=api.WEEK, resolutions=[base, changed])
        row, = minutes_view.build([meeting], [])[0]["rows"]
        self.assertEqual(row["status"], "待核对")
        self.assertFalse(row["selectable"])
        self.assertNotEqual(business_records.decision_fields(base), business_records.decision_fields(changed))
        changed.update(reminder_level="gentle")
        self.assertTrue(minutes_view.build([meeting], [])[0]["rows"][0]["selectable"])


class ReplyOptionsApi(unittest.TestCase):
    def setUp(self):
        f = self.f = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(api.server.legacy, "save_data", side_effect=f.app.data.update))
        with f.store.transaction() as conn:
            api.agenda_rounds.sync(conn, api.WEEK, {"601": dict(title="Demo", bucket="in_progress")},
                                   [], api.server.utcnow())
        f.vote("601", "通过", "本周评审")

    def row(self):
        return self.f.rows()["601"]

    def test_rejection_permission_round_trip_and_revocation(self):
        f = self.f
        f.vote("303", "拒绝", "欢迎重提。")
        def submit(path, expected=200, **changes):
            payload = dict(f.ref(f.rows()["303"]), week=api.WEEK, **changes)
            code, result = f.call(path, payload)
            self.assertEqual(code, expected, result)
            return f.rows()["303"]

        self.assertEqual(f.rows()["303"]["resubmission"], "unspecified")
        submit(api.CONFIRM, 400, decision="拒绝", resubmission="true")
        allowed = submit(api.CONFIRM, decision="拒绝", note="需要验证需求", resubmission="allow")
        self.assertEqual((allowed["resubmission"], allowed["source"]), ("allow", "host"))
        retained = submit(EDIT, note="需要更多需求证据")
        self.assertEqual((retained["resubmission"], retained["source"]), ("allow", "manual"))
        denied = submit(EDIT, resubmission="deny")
        self.assertEqual(denied["resubmission"], "deny")
        self.assertNotEqual(denied["resolution_fingerprint"], retained["resolution_fingerprint"])
        self.assertEqual(f.call(api.PLAN, f.selection(retained))[0], 409)
        self.assertEqual(submit(EDIT, resubmission="")["resubmission"], "unspecified")
        submit(EDIT, decision="待定", resubmission="allow", expected=400)
        self.assertNotIn("resubmission", submit(EDIT, decision="待定"))
        self.assertEqual(submit(EDIT, decision="拒绝")["resubmission"], "unspecified")

    def test_weekly_batch_uses_saved_permission_not_draft_client_input(self):
        f = self.f
        body = "Demand remains unproven.\n[[basis:N1]]\n\nYou may resubmit your proposal."
        with patch.object(f.app.tracker, "call_ai_api", return_value=(body, None)):
            for topic, policy in (("101", "allow"), ("303", "deny"), ("404", "unspecified")):
                if topic != "101":
                    f.vote(topic, "拒绝", "缺少真实用户。")
                edit = dict(f.ref(f.rows()[topic]), week=api.WEEK, decision="拒绝", note="缺少真实用户。",
                            resubmission=policy)
                self.assertEqual(f.call(EDIT, edit)[0], 200)
                payload = dict(f.plan(f.rows()[topic]), resubmission="deny" if policy == "allow" else "allow")
                code, draft = f.call(api.DRAFT, payload)
                self.assertEqual(code, 200, draft)
                self.assertIn("Demand remains unproven", draft["content"])
                self.assertEqual("may resubmit" in draft["content"], policy == "allow")

    def submit(self, path, expected=200, **changes):
        code, body = self.f.call(path, dict(self.f.ref(self.row()), week=api.WEEK, **changes))
        self.assertEqual(code, expected, body)
        return body

    def test_confirmation_and_manual_edits_preserve_evidence_and_invalidate_stale_selections(self):
        f = self.f
        before = f.store.meeting_opinions("601", api.WEEK)
        self.submit(api.CONFIRM, 400, decision="通过评审", funding_action="approve", budget="40%")
        self.submit(api.CONFIRM, 400, decision="未通过评审", reply_matter="funding",
                    funding_action="decline", note="不批准")
        payload = dict(decision="通过评审", reply_matter="milestone", milestone_id="m2", funding_action="defer",
                       note="仍需提交说明。\n仅供内部：上次同意拨款")
        confirmed = self.submit(api.CONFIRM, **payload)["resolution"]
        self.assertEqual(confirmed["milestone_id"], "M2")
        self.assertEqual(confirmed["note"], "仍需提交说明。")
        self.assertEqual(confirmed["funding_action"], "defer")
        first = self.row()
        self.assertEqual(first["funding_action"], "defer")
        self.assertEqual(first["source"], "host")
        snapshots = f.store.query("SELECT * FROM async_minutes")
        self.submit(api.CONFIRM, **payload)
        self.assertEqual(snapshots, f.store.query("SELECT * FROM async_minutes"))
        self.submit(EDIT, funding_action="decline")
        after = self.row()
        self.assertEqual(after["source"], "manual")
        self.assertEqual((after["funding_action"], after["milestone_id"]), ("decline", "M2"))
        self.assertEqual(f.call(api.PLAN, f.selection(first))[0], 409)
        self.assertEqual(before, f.store.meeting_opinions("601", api.WEEK))
        self.assertEqual(snapshots, f.store.query("SELECT * FROM async_minutes"))
        self.submit(EDIT, note="原计划安排拨款，仍需提交证据。")
        retained = self.row()
        self.assertEqual(retained["funding_action"], "decline")
        record = next(r for r in f.get()["records"] if r["topic_id"] == "601")
        self.assertNotIn("跟进付款并核对交易", record["tasks"])
        self.assertEqual(record["formal"][0]["funding_action"], "decline")
        self.assertEqual(record["history"][-1]["funding_action"], "defer")
        self.submit(EDIT, funding_action="", milestone_id="")
        self.assertNotIn("funding_action", self.row())
        self.assertNotIn("milestone_id", self.row())

    def test_option_only_edits_change_revision_and_clear_incompatible_fields(self):
        self.submit(EDIT, decision="提醒更新", reminder_level="final")
        old = self.row()
        self.submit(EDIT, reply_matter="progress")
        row = self.row()
        self.assertNotIn("reminder_level", row)
        self.assertEqual(row["reply_matter"], "progress")
        for key in ("revision", "resolution_fingerprint"):
            self.assertNotEqual(row[key], old[key])
        self.assertEqual(self.f.call(api.PLAN, self.f.selection(old))[0], 409)
        self.submit(EDIT, decision="关闭", closure_scope="funding", notice_format="short")
        self.assertNotIn("reply_matter", self.row())
        self.submit(EDIT, decision="完成", notice_format="report")
        self.assertNotIn("closure_scope", self.row())
        self.assertEqual(self.row()["notice_format"], "report")
        self.submit(EDIT, decision="未通过评审", reply_matter="completion", note="还需结项报告")
        self.assertEqual(self.row()["reply_matter"], "completion")
        self.assertNotIn("notice_format", self.row())

    def test_new_funding_choice_invalidates_existing_draft_without_rewriting_it(self):
        self.submit(EDIT, decision="通过评审", milestone_id="M2", note="仍需填写收款信息。")
        row = self.row()
        meeting = next(m for m in self.f.app.data["meetings"] if m["id"] == row["meeting_id"])
        basis = dict(meeting_id=meeting["id"], resolution_index=row["resolution_index"],
                     resolution=meeting["resolutions"][row["resolution_index"]])
        self.f.store.save_review_draft("601", "Demo", "", "reply", "Original", basis=basis, reply_week=api.WEEK)

        def draft():
            record = next(r for r in self.f.get()["records"] if r["topic_id"] == "601")
            return record["drafts"][0]

        original = self.f.store.query("SELECT * FROM review_drafts")
        self.assertEqual(draft()["reasons"], [])
        self.submit(EDIT, funding_action="defer")
        self.assertIn("会议决议已变化", draft()["reasons"])
        self.assertEqual(self.f.store.query("SELECT * FROM review_drafts"), original)
        self.assertFalse(self.row()["selectable"])

    def test_raw_meeting_and_json_import_require_valid_options_and_preserve_legacy_entries(self):
        invalid = dict(decision="未通过评审", reply_matter="funding", funding_action="approve", note="需补证")
        raw = dict(id="m2", date="2026-12-15", resolutions=[invalid])
        for path, body in [("/api/meetings", raw), ("/api/meetings/m1/update", raw),
                           ("/api/legacy/section", dict(section="meetings", value=[raw]))]:
            with self.subTest(path=path):
                self.assertEqual(self.f.call(path, body)[0], 400)
        raw["resolutions"][0]["funding_action"] = "defer"
        raw["resolutions"].append(dict(decision="历史结论", extra="保留"))
        imported = dict(raw, minutes_batch=True, minutes_phases="in_progress", only_indices=[1])
        payload = dict(section="meetings", value=[imported], revision=self.f.get()["meetings_revision"])
        self.assertEqual(self.f.call("/api/legacy/section", payload)[0], 200)
        self.assertEqual(self.f.app.data["meetings"], [raw])

    def test_model_cannot_select_a_final_notice_or_manufacture_payment_options(self):
        raw = dict(decision="提醒更新", phase="in_progress", **{key: "final" for key in decisions.REPLY_FIELDS})
        answer = json.dumps(dict(resolutions=[raw]))
        with patch.object(api.server, "_call_ai", return_value=(answer, None)):
            code, data = self.f.call("/api/meetings/parse", dict(mode="ai", text="请问进展"))
        self.assertEqual(code, 200, data)
        self.assertEqual(data["parsed"]["resolutions"], [dict(decision="提醒更新")])

    def test_server_uses_only_the_checked_agenda_phase(self):
        row = self.f.rows()["101"]
        request = dict(self.f.selection(row), minutes_phase="in_progress")
        with patch.object(api.server.meeting_drafts, "plan_meeting_drafts",
                          wraps=api.server.meeting_drafts.plan_meeting_drafts) as planner:
            code, data = self.f.call(api.PLAN, request)
        self.assertEqual(code, 200, data)
        self.assertEqual(planner.call_args.args[0]["minutes_phases"], {row["resolution_index"]: "pending"})
        payload = dict(self.f.plan(row), minutes_phase="in_progress")
        with patch.object(api.server.legacy, "ai_draft_plan", wraps=api.server.legacy.ai_draft_plan) as planner:
            code, data = self.f.call(api.DRAFT, payload)
        self.assertEqual(code, 200, data)
        self.assertEqual(planner.call_args.args[0]["minutes_phase"], "pending")

    def test_changing_an_imported_decision_binds_it_to_the_verified_phase(self):
        row = self.f.rows()["101"]
        self.assertNotIn("weekly_phase", self.f.manual["resolutions"][0])
        code, reply = self.f.call(EDIT, dict(self.f.ref(row), week=api.WEEK, decision="拒绝",
                                            weekly_phase="in_progress", note="里程碑验收标准不清楚"))
        self.assertEqual(code, 200, reply)
        new = self.f.app.data["meetings"][0]["resolutions"][0]
        self.assertEqual(new["weekly_phase"], "pending")
        self.assertEqual(self.f.plan(self.f.rows()["101"])["template"], "立项 · 拒绝")
