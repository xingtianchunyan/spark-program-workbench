"""Exercise the weekly panel with real handlers and disposable meeting records."""
import unittest
from unittest.mock import patch

import test_unified_minutes_ui as ui
from spark_web import weekly_roster


class ExecutionMinutesPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def setUp(self):
        workbench = ui.WeeklyPage()
        self.addCleanup(workbench.doCleanups)
        workbench.setUp()
        self.addCleanup(workbench.tearDown)
        self.page, self.row, self.fixture = workbench.page, workbench.row, workbench.fixture
        cards = {
            "510": dict(title="Single", bucket="in_progress"),
            "520": dict(title="No update", bucket="in_progress"),
            "530": dict(title="Milestone", bucket="in_progress"),
            "540": dict(title="Quiet pending", bucket="pending"),
            "550": dict(title="Screening", bucket="pre_review"),
        }
        with self.fixture.store.transaction() as conn:
            ui.api.agenda_rounds.sync(conn, ui.api.WEEK, cards, [], ui.api.server.utcnow())
            classified = {phase: [dict(id=topic, title=c["title"]) for topic, c in cards.items()
                                  if c["bucket"] == phase] for phase in ("in_progress", "pending")}
            weekly_roster.capture(conn, ui.api.WEEK, classified=classified, host=["530", "520", "510", "540", "550"])
        self.fixture.vote("510", "通过", "仅一名委员的意见", members=(ui.api.A,))
        self.fixture.vote("530", "通过", "请核对里程碑拨款")
        self.fixture.vote("550", "拒绝", "已覆盖同类功能")
        self.enterContext(patch.object(ui.api.server.legacy, "save_data", side_effect=self.fixture.app.data.update))
        self.page.locator("#weeklyRefresh").click()
        self.row("Milestone").wait_for()

    def save(self):
        self.page.locator(".wm-save").click()
        self.page.locator(".wm-dialog").wait_for(state="detached")

    def test_phase_order_and_counts_match_export_and_quiet_seats_remain_editable(self):
        p = self.page
        headings = p.locator(".wm-phase").all_text_contents()
        self.assertEqual(headings[:3], ["进行中 · In-progress（3）", "待定 · Pending（4）", "预审项目（1）"])
        self.assertEqual(p.locator(".wm-row .wm-toggle").all_text_contents()[:4],
                         ["Milestone", "No update", "Single", "Quiet pending"])
        with p.expect_download() as downloaded:
            p.locator('#exportMeetingMd').click()
        exported = downloaded.value.path().read_text('utf-8')
        order = [exported.index("## " + heading) for heading in headings]
        self.assertEqual(order, sorted(order))
        self.assertLess(exported.index("| Milestone |"), exported.index("| No update |"))
        self.assertIn("仅一名委员的意见", exported)
        self.assertIn("| Single | 待定论 · 需回复 |", exported)
        self.assertIn("| No update | 本周无更新 |", exported)
        for title in ("No update", "Quiet pending"):
            self.assertIn("本周无更新", self.row(title).inner_text())
            self.assertTrue(self.row(title).locator(".wm-select").is_disabled())
            self.assertTrue(self.row(title).locator(".wm-edit").is_enabled())
        self.row("No update").locator(".wm-edit").click()
        self.assertEqual(p.locator(".wm-decision").input_value(), "")
        p.locator(".wm-note").fill("等待交付")
        self.save()
        self.assertIn("等待交付", self.row("No update").inner_text())
        self.assertTrue(self.row("No update").locator(".wm-select").is_disabled())
        self.assertFalse(self.fixture.app.ai_calls)

    def test_one_ballot_interim_then_manual_decision_preserves_original(self):
        p, row = self.page, self.row("Single")
        self.assertIn("待定论 · 需回复", row.inner_text())
        row.locator(".wm-confirm").click()
        self.assertEqual(p.locator(".wm-suggest").count(), 0)
        p.locator(".wm-decision").select_option("待定论")
        self.save()
        self.assertTrue(row.locator(".wm-select").is_enabled())
        row.locator(".wm-edit").click()
        self.assertEqual(p.locator(".wm-decision").input_value(), "待定论")
        p.locator(".wm-decision").select_option("未通过评审")
        p.locator(".wm-note").fill("请补充验收记录")
        self.save()
        self.assertIn("未通过评审", row.inner_text())
        row.locator(".wm-toggle").click()
        self.assertIn("仅一名委员的意见", row.inner_text())
        self.assertFalse(self.fixture.app.ai_calls)

    def test_explicit_combination_round_trip_and_percentage(self):
        p, row = self.page, self.row("Milestone")
        row.locator(".wm-confirm").click()
        p.locator(".wm-decision").select_option("通过评审")
        self.assertFalse(p.locator(".wm-also-pay").is_checked())
        p.locator(".wm-also-pay").check()
        p.locator(".wm-budget").fill("40%")
        self.save()
        self.assertIn("通过评审 + 同意拨款", row.inner_text())
        self.assertEqual(row.locator(".wm-money").inner_text(), "40%")
        self.assertIn("通过评审 + 同意拨款（可起草）", p.evaluate("SparkMinutes.markdown(SparkMinutes.currentWeek())"))
        row.locator(".wm-toggle").click()
        row.locator(".wm-history summary").click()
        self.assertNotIn("40% USD", row.inner_text())
        row.locator(".wm-edit").click()
        self.assertTrue(p.locator(".wm-also-pay").is_checked())
        self.assertEqual(p.locator(".wm-budget").input_value(), "40%")
        p.locator(".wm-also-pay").uncheck()
        self.save()
        item = self.fixture.rows()["530"]
        self.assertEqual((item["decision"], item["budget"]), ("通过评审", ""))
        self.assertFalse(self.fixture.app.ai_calls)

    def test_original_meeting_export_preserves_only_original_resolutions(self):
        p = self.page
        p.evaluate("currentMeeting='m1';SparkMinutes.currentWeek=()=>null")
        with p.expect_download() as downloaded:
            p.locator('#exportMeetingMd').click()
        text = downloaded.value.path().read_text('utf-8')
        self.assertIn("## 决议", text)
        self.assertIn("| Alpha | 待定 |", text)
        self.assertIn("请演示本地流程。", text)
        self.assertNotIn("Milestone", text)
