"""T15. Read-only tracking and funding views across a changing Talk board."""
import json
import os
from pathlib import Path
import unittest

import test_committee_tasks_frontend as ui
from spark_web import stage_consistency


def projects():
    # Minimal public labels from 2026-12-29, or the local Talk captures themselves.
    observations = [
        ("11453", "CKB Quantum Exposure Index", "Pending", "In-Progress"),
        ("11041", "MeterNet", "In-Progress", "Completion"),
        ("10789", "DAO Cycle Alerts", "Pending", "Closure"),
        ("10337", "Fiber-checkout", "Completion", "申请人有话说"),
    ]
    checks = stage_consistency.Checks(None, (), {t: b for t, _, _, b in observations})
    rows = []
    for topic, name, tracked, board in observations:
        if root := os.getenv("SPARK_PUBLIC_DIR"):
            saved = json.loads((Path(root) / (topic + ".json")).read_text(encoding="utf-8"))
            assert str(saved["id"]) == topic and name in saved["title"]
            name = saved["title"]
            if board != "申请人有话说":
                assert board in [t["name"] if isinstance(t, dict) else t for t in saved["tags"]]
        row = dict(topic_id=topic, name=name, current_status=tracked)
        row["stage_check"] = checks.check(topic, row)
        if topic == "11041":
            row["funding"] = dict(approved=dict(value="680", unit="USD"),
                                  paid=dict(display="348,420 CKB"))
        rows.append(row)
    return rows


class StageConsistencyUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.CommitteeWeb.doClassCleanups)
        ui.CommitteeWeb.setUpClass()

    def setUp(self):
        web = self.web = ui.CommitteeWeb()
        self.addCleanup(web.doCleanups)
        web.setUp()
        self.addCleanup(web.tearDown)
        p = self.p = web.p
        p.add_script_tag(path=ui.ROOT / "funds_view.js")
        self.rows = projects()
        p.evaluate("""rows=>{
          state.project_tracking={projects:rows,can_review:true};
          // The previous tab still has the older labels and an obsolete outcome.
          state.board.classified.pending=[{id:11453}];
          state.board.classified.in_progress=[{id:11041}];
          state.weeks=[{rows:[
            {topic_id:11453,source:"host",review_scene:"final",decision:"通过并结项"},
            {topic_id:11041,source:"host",review_scene:"regular",decision:"肯定与鼓励"}
          ]}];
          switchView("board");
        }""", self.rows)

    def funds(self, name):
        return self.p.locator("#view-funds .fv-projects tbody tr").filter(has_text=name)

    def detail(self, name, topic, stage):
        self.funds(name).locator(".fv-topic").click()
        self.assertEqual(self.p.input_value("#trackingStatus"), stage)
        self.p.select_option("#trackingDifference", "issues")
        self.p.locator(f'#trackingRows tr[data-topic="{topic}"] .tracking-open').click()
        return self.p.locator("#trackingDetailBody").inner_text()

    def test_unfunded_transition_and_existing_reminder_share_one_row(self):
        self.web.responses["/api/business-records"] = dict(records=[
            dict(topic_id="11453", week=ui.WEEK, tasks=["跟进付款并核对交易"])])
        self.p.click('#nav [data-section="funds"]')
        row = self.funds("Quantum")
        row.get_by_text("付款待跟进").wait_for()
        self.assertEqual(row.count(), 1)
        notice = "阶段待核 · 看板 在研 / 时间线 Pending"
        self.assertIn(notice, row.inner_text())
        self.assertEqual(row.locator(".fv-amount .fv-alert").all_text_contents(), ["待核", "待核"])
        self.assertFalse(row.get_by_text("看来源").count())
        text = self.detail("Quantum", "11453", "In-Progress")
        self.assertIn(notice, text)
        self.assertIn(self.rows[0]["stage_check"]["reasons"][0], text)
        self.assertNotIn("通过并结项", text)
        self.assertEqual(self.p.evaluate("state.project_tracking.projects"), self.rows)

    def test_completed_and_closed_rows_keep_source_notices_and_original_values(self):
        self.p.click('#nav [data-section="funds"]')
        self.p.locator("button.fv-past").click()
        self.assertFalse(self.funds("Fiber-checkout").count())
        self.assertIn("阶段待核 · 看板 已关停 / 时间线 Pending", self.funds("DAO Cycle Alerts").inner_text())
        row = self.funds("MeterNet")
        notice = "阶段待核 · 看板 已结项 / 时间线 在研"
        self.assertIn(notice, row.inner_text())
        self.assertIn("348,420 CKB", row.inner_text())
        text = self.detail("MeterNet", "11041", "Completion")
        self.assertIn(notice, text)
        self.assertIn("肯定与鼓励", text)
        self.assertEqual(self.p.evaluate("state.project_tracking.projects"), self.rows)

    def test_explicit_unknown_differs_from_legacy_and_related_topics_stay_read_only(self):
        self.assertEqual(self.p.evaluate("""()=>{
          const [q,m,,related]=state.project_tracking.projects;
          const {stage_check, ...legacy}=m;
          return [trackingCategory(legacy),
                  trackingCategory({...m,stage_check:{effective:""}}),
                  trackingCategory(related),canReviewTracking(related),
                  trackingDecisionLabel({...q,stage_check:{effective:"Closure",decision:"Closure"}})];
        }"""), ["In-Progress", "Unknown", "申请人有话说", False, "已关停"])
