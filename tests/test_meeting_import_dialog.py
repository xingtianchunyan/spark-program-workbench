"""Import text into the real minutes page, with all writes confined to the fixture."""
import unittest
from unittest.mock import patch

import test_unified_minutes_ui as ui

RAW = """2026.12.14 委员会决议纪要
1. First: 通过，批准 500 USD
2. Second: 待定，请补充演示
- 下一次核对"""
PARSE = "**/api/meetings/parse"


class MeetingImportDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def setUp(self):
        self.workbench = ui.WeeklyPage()
        self.addCleanup(self.workbench.doCleanups)
        self.workbench.setUp()
        self.addCleanup(self.workbench.tearDown)
        self.data = self.workbench.fixture.app.data
        self.store = self.enterContext(patch.object(ui.api.server.legacy, "save_data", side_effect=self.data.update))
        self.page = p = self.workbench.page
        p.locator("#importMeetingText").click()
        p.locator("#importMeetingRaw").fill(RAW)
        p.locator("#parseRegex").click()
        p.locator("#importPreview").wait_for()
        self.save = p.locator("#confirmImportMeeting")
        self.edit = p.locator("#importResolutions button")

    def test_new_meeting_stages_resolutions_without_creating_empty_records_on_cancel(self):
        p = self.page
        p.once('dialog', lambda dialog: dialog.accept())
        p.locator('#cancelImportMeeting').click()
        p.locator('#newMeeting').click()
        self.assertTrue(p.locator('#importMeetingRaw').is_hidden())
        p.locator('#cancelImportMeeting').click()
        self.store.assert_not_called()
        p.locator('#newMeeting').click()
        p.locator('#importDate').fill('2026-12-15')
        p.locator('#importTitle').fill('手动补录')
        p.locator('#stageResolution').click()
        p.locator('.wm-project-input').fill('新条目')
        p.locator('.wm-decision').select_option('待定')
        p.locator('.wm-main').fill('https://talk.nervos.org/t/555')
        p.locator('.wm-save').click()
        self.store.assert_not_called()
        self.save.click()
        self.workbench.row('新条目').locator('.wm-edit').wait_for()
        self.store.assert_called_once()
        self.assertEqual(self.data['meetings'][-1]['title'], '手动补录')
        self.assertEqual(len(self.data['meetings'][-1]['resolutions']), 1)

    def confirm_offline(self):
        prompt = self.page.locator("#offlineMinutes")
        prompt.wait_for()
        self.store.assert_not_called()
        prompt.locator("[name=held_on]").fill("2026-12-15")
        prompt.locator("[name=source]").fill("线下演练记录")
        prompt.locator("[name=reason]").fill("逐项核对后同意所列决议和金额")
        voters = prompt.locator("[name=participants]")
        voters.first.check()
        prompt.locator("[type=submit]").click()
        self.assertTrue(prompt.is_visible())
        self.store.assert_not_called()
        voters.nth(1).check()
        prompt.locator("[type=submit]").click()

    def test_cancel_offline_confirmation_keeps_preview_and_never_writes(self):
        p = self.page
        p.locator("#importDate").fill("2026-12-15")
        p.locator("#importTitle").fill("尚待核对")
        self.save.click()
        p.locator("#offlineMinutes button[type=button]").click()
        p.locator("#offlineMinutes").wait_for(state="detached")
        self.assertTrue(self.save.is_enabled())
        self.assertEqual(p.locator("#importTitle").input_value(), "尚待核对")
        self.assertEqual(self.edit.count(), 2)
        self.store.assert_not_called()

    def test_import_uses_staged_fields_and_preserves_untouched_rows(self):
        p = self.page
        self.assertEqual(self.edit.count(), 2)
        p.locator("#importDate").fill("2026-12-15")
        p.locator("#importTitle").fill("核对后的会议")
        self.edit.last.click()
        self.assertEqual(p.locator(".wm-note").input_value(), "请补充演示\n- 下一次核对")
        p.locator(".wm-note").fill("取消修改")
        p.once("dialog", lambda dialog: dialog.accept())
        p.locator(".wm-cancel").click()
        self.edit.first.click()
        p.locator(".wm-project-input").fill("Edited")
        p.locator(".wm-decision").select_option("有条件通过")
        p.locator(".wm-round").fill("2")
        p.locator(".wm-budget").fill("400")
        p.locator(".wm-note").fill("按里程碑拨付\n" + "保留完整说明 " * 20 + "<script>bad()</script>")
        p.locator(".wm-main").fill("https://talk.nervos.org/t/880")
        p.locator(".wm-talk").fill("https://talk.nervos.org/t/880/7")
        p.locator(".wm-save").click()
        p.locator("#importResolutions strong", has_text="Edited").wait_for()
        self.assertEqual(p.locator("#importResolutions script").count(), 0)
        self.store.assert_not_called()
        self.save.click()
        self.confirm_offline()
        self.workbench.row("Edited").wait_for()
        self.store.assert_called_once()
        saved = self.data["meetings"][-1]
        self.assertEqual((saved["title"], saved["date"]), ("核对后的会议", "2026-12-15"))
        first, second = saved["resolutions"]
        self.assertEqual([first[k] for k in ("project", "decision", "round", "budget", "main_post_url", "talk_url")],
                         ["Edited", "有条件通过", "2", "400", "https://talk.nervos.org/t/880",
                          "https://talk.nervos.org/t/880/7"])
        self.assertIn("保留完整说明 " * 20, first["note"])
        self.assertEqual(second["note"], "请补充演示\n- 下一次核对")
        self.assertFalse(p.locator("#meetingEditor").evaluate("el=>el.open"))

    def test_source_change_reparse_error_and_cancel_discard_stale_rows(self):
        p = self.page
        p.locator("#importMeetingRaw").fill(RAW + "\n3. Third: 拒绝")
        self.assertTrue(self.save.is_disabled())
        p.locator("#parseRegex").click()
        p.locator("#importPreview").wait_for()
        self.assertEqual(self.edit.count(), 3)
        p.route(PARSE, lambda route: route.fulfill(status=502, json={"error": "临时失败"}), times=1)
        p.locator("#parseAi").click()
        p.locator("#importStatus", has_text="临时失败").wait_for()
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(self.edit.count(), 0)
        p.locator("#parseRegex").click()
        p.locator("#importPreview").wait_for()
        p.once("dialog", lambda dialog: dialog.accept())
        p.locator("#cancelImportMeeting").click()
        p.locator("#importMeetingText").click()
        self.assertEqual(p.locator("#importMeetingRaw").input_value(), "")
        self.assertTrue(self.save.is_disabled())
        self.assertEqual(self.edit.count(), 0)
        self.store.assert_not_called()

    def test_staged_reply_settings_round_trip_through_the_original_editor(self):
        p = self.page
        p.locator("#importDate").fill("2026-12-15")
        self.edit.first.click()
        p.locator(".wm-decision").select_option("通过评审")
        p.locator(".wm-milestone-id").fill("m2")
        p.locator(".wm-funding-action").select_option("defer")
        p.locator(".wm-main").fill("https://talk.nervos.org/t/880")
        p.locator(".wm-note").fill("验收完成\n请补充收据")
        p.locator(".wm-save").click()
        self.assertIn("M2 · 暂缓拨款", p.locator("#importResolutions").inner_text())
        self.save.click()
        self.confirm_offline()
        self.workbench.row("First").wait_for()
        p.locator("#meetingEditor summary").click()
        row = p.locator(".res-row").filter(has=p.locator(".res-options", has_text="M2"))
        self.assertIn("暂缓拨款", row.inner_text())
        row.locator(".res-options").click()
        self.assertEqual(p.locator(".wm-note").input_value(), "验收完成\n请补充收据")
        p.locator(".wm-funding-action").select_option("decline")
        p.locator(".wm-save").click()
        p.locator(".wm-dialog").wait_for(state="detached")
        self.assertIn("本期不予拨款", row.inner_text())
        self.assertTrue(p.locator("#copyWeekMd").is_disabled())
        saved = p.evaluate("meetingPayload().resolutions[0]")
        self.assertEqual((saved["milestone_id"], saved["funding_action"]), ("M2", "decline"))
        row.locator(".res-decision").select_option("提醒更新")
        changed = p.evaluate("meetingPayload().resolutions[0]")
        for key in ("milestone_id", "funding_action", "reply_matter"):
            self.assertNotIn(key, changed)
        self.store.assert_called_once()

    def test_late_parse_response_does_not_override_new_text(self):
        p = self.page
        blocked = []
        p.route(PARSE, lambda route: blocked.append(route), times=1)
        with p.expect_request(PARSE):
            p.locator("#parseAi").click()
        p.locator("#importMeetingRaw").fill(RAW + "\n3. Third: 拒绝")
        p.locator("#parseRegex").click()
        p.locator("#importPreview").wait_for()
        with p.expect_response(PARSE):
            blocked[0].fulfill(json={"parsed": {"title": "过期结果", "resolutions": []}})
        self.assertEqual(self.edit.count(), 3)
        self.assertEqual(p.locator("#importTitle").input_value(), "委员会决议纪要")
        self.store.assert_not_called()

    def test_relinked_ai_row_has_no_cached_file_or_phase_and_survives_a_retry(self):
        p = self.page
        parsed = dict(date="2026-12-15", title="AI 解析", resolutions=[
            dict(project="Relink", decision="待定", main_post_url="https://talk.nervos.org/t/700",
                 talk_url="https://talk.nervos.org/t/700/4", talk_file="stale.md", weekly_phase="pending")])
        p.route(PARSE, lambda route: route.fulfill(json={"parsed": parsed}), times=1)
        p.locator("#parseAi").click()
        p.locator("#importResolutions strong", has_text="Relink").wait_for()
        self.edit.first.click()
        p.locator(".wm-main").fill("https://talk.nervos.org/t/800")
        p.locator(".wm-talk").fill("https://talk.nervos.org/t/800/8")
        p.locator(".wm-save").click()
        p.route("**/api/meetings", lambda route: route.fulfill(status=503, json={"error": "请重试"}), times=1)
        self.save.click()
        p.locator("#importStatus", has_text="请重试").wait_for()
        self.store.assert_not_called()
        self.save.click()
        self.workbench.row("Relink").wait_for()
        self.store.assert_called_once()
        row, = self.data["meetings"][-1]["resolutions"]
        self.assertEqual(row["main_post_url"], "https://talk.nervos.org/t/800")
        self.assertEqual(row["talk_url"], "https://talk.nervos.org/t/800/8")
        self.assertNotIn("talk_file", row)
        self.assertNotIn("weekly_phase", row)
