"""Copy or download all saved minutes for one selected week as Markdown."""
import unittest
from datetime import date, timedelta
from html import unescape

import test_unified_minutes_ui as ui
from spark_web import weekly_roster


class WeeklyExportPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def setUp(self):
        page = self.workbench = ui.WeeklyPage()
        self.addCleanup(page.doCleanups)
        page.setUp()
        self.addCleanup(page.tearDown)
        self.page = page.page
        self.downloads = []
        self.page.on("download", lambda file: self.downloads.append(file))
        self.export = self.page.locator("#exportMeetingMd")
        self.copy = self.page.locator("#copyWeekMd")

    def download(self, week):
        before = len(self.downloads)
        with self.page.expect_download() as downloaded:
            self.export.click()
        file = downloaded.value
        self.assertIn(week, file.suggested_filename)
        self.assertIn((date.fromisoformat(week) + timedelta(days=6)).isoformat(), file.suggested_filename)
        self.assertTrue(file.suggested_filename.endswith(".md"))
        text = file.path().read_text("utf-8-sig")
        self.assertEqual(len(self.downloads), before + 1)
        self.assertFalse(self.workbench.calls)
        self.assertFalse(self.workbench.fixture.app.ai_calls)
        return unescape(text).replace(r"\<", "<").replace(r"\>", ">").replace(r"\&", "&")

    def copy_text(self):
        p = self.page
        p.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.workbench.base)
        p.evaluate("navigator.clipboard.writeText('先前的内容')")
        before = len(self.downloads)
        with p.expect_response("**/api/weekly-minutes/brief?week=*") as refreshed:
            self.copy.click()
        self.assertEqual(refreshed.value.request.method, "GET")
        p.wait_for_function("async () => await navigator.clipboard.readText() !== '先前的内容'")
        p.locator("#toast", has_text="已复制").wait_for()
        self.assertEqual(len(self.downloads), before)
        self.assertFalse(p.locator("#weekCopyDialog").is_visible())
        return p.evaluate("navigator.clipboard.readText()")

    def test_export_includes_unchecked_items_conflicting_originals_and_only_selected_week(self):
        p, f = self.page, self.workbench.fixture
        first = "2026-12-02"
        # Two manual records for the same project and round collapse to one visible row.
        earlier = dict(f.manual["resolutions"][0], note="初次核对 <M1> & M2")
        f.app.data["meetings"].append(dict(id="other", date=ui.api.WEEK, title="周三补充会",
                                            resolutions=[earlier], transcript="周三讨论原文"))
        with f.store.transaction() as db:
            weekly_roster.capture(db, ui.api.WEEK, classified=dict(in_progress=[dict(id=555, title="Quiet")]))
            # Topic 303 also occurs in the selected week. Its old votes must stay here.
            ui.api.agenda_rounds.sync(db, first, {"303": dict(title="Project 303", bucket="pending")},
                                      [], ui.api.server.utcnow())
        for member in (ui.api.A, ui.api.B):
            f.store.save_meeting_opinion("303", first, member, "拒绝", "仅属于上周的意见")
        p.locator("#weeklyRefresh").click()
        self.workbench.row("Quiet").wait_for()
        self.assertEqual(self.workbench.row("Alpha").count(), 1)
        selected = self.workbench.row("Beta").locator(".wm-select")
        for checked in (False, True):
            if checked:
                selected.check()
            self.assertEqual(p.locator(".wm-select:checked").count(), int(checked))
            text = self.download(ui.api.WEEK)
            for part in ("周三补充会", "初次核对 <M1> & M2", "周三讨论原文", "请补充集成记录",
                         "仍需保留委员原话", "请演示本地流程", "请补充演示", "预算应当调整为 500 USD", "Quiet"):
                self.assertIn(part, text)
            self.assertNotIn("仅属于上周的意见", text)
            self.assertEqual(selected.is_checked(), checked)

        # No manual meeting exists in the other week.
        p.locator(f'#meetingList [data-week="{first}"]').click()
        text = self.download(first)
        brief = self.copy_text()
        self.assertIn("2026.12.08 委员会决议纪要：", brief)
        self.assertNotIn("请补充集成记录", brief)
        self.assertNotIn("委员原始意见", brief)
        self.assertIn("仅属于上周的意见", text)
        for part in ("周三补充会", "请补充集成记录", "请补充演示", "Quiet"):
            self.assertNotIn(part, text)
        self.assertEqual(len(self.downloads), 3)

    def test_latest_save_by_another_member_is_exported_without_refreshing_the_editor(self):
        p, f = self.page, self.workbench.fixture
        selected = self.workbench.row("Alpha").locator(".wm-select")
        selected.check()
        self.assertIn("请演示本地流程", self.workbench.row("Beta").inner_text())
        # Simulate another member saving after the operator loaded the panel.
        f.manual["resolutions"][1]["note"] = "会后已收到补充的演示视频"
        with p.expect_response("**/api/business-records") as refreshed:
            text = self.download(ui.api.WEEK)
        self.assertEqual(refreshed.value.request.method, "GET")
        self.assertIn("会后已收到补充的演示视频", text)
        self.assertNotIn("请演示本地流程", text)
        self.assertTrue(selected.is_checked())
        self.assertEqual(p.locator("#meetingList .active").get_attribute("data-week"), ui.api.WEEK)

    def test_unsaved_original_prevents_export_until_discard(self):
        p = self.page
        p.locator("#meetingEditor summary").click()
        p.locator(".res-note").last.fill("不要导出本次编辑")
        self.assertTrue(self.export.is_disabled())
        self.assertTrue(self.copy.is_disabled())
        self.assertFalse(self.downloads)
        p.once("dialog", lambda dialog: dialog.accept())
        p.locator("#discardMeeting").click()
        self.assertTrue(self.copy.is_enabled())
        text = self.download(ui.api.WEEK)
        self.assertNotIn("不要导出本次编辑", text)
        self.assertIn("请演示本地流程", text)

    def test_read_error_prevents_stale_file_and_allows_retry(self):
        p = self.page
        p.route("**/api/business-records", lambda r: r.fulfill(status=503, json={"error": "暂时不可用"}), times=1)
        with p.expect_response("**/api/business-records") as failed:
            self.export.click()
        self.assertEqual(failed.value.status, 503)
        p.locator("#toast", has_text="整周纪要导出失败").wait_for()
        self.assertFalse(self.downloads)
        self.assertTrue(self.export.is_enabled())
        self.assertIn("请补充演示", self.download(ui.api.WEEK))

    def test_copy_fetches_the_whole_week_with_no_internal_appendix_or_side_effects(self):
        p, f = self.page, self.workbench.fixture
        selected = self.workbench.row("Alpha").locator(".wm-select")
        writes = []

        def capture_write(request):
            if request.method != "GET" and "/api/client/" not in request.url:
                writes.append(request.url)

        p.on("request", capture_write)
        for number, checked in enumerate((False, True), 1):
            if checked:
                selected.check()
            # Change an unchecked project on the server without refreshing the page.
            note = f"会后补充 | 复核 {number}"
            f.manual["resolutions"][1]["note"] = note
            copied = self.copy_text()
            self.assertEqual(selected.is_checked(), checked)
            self.assertIn(note, copied)
            self.assertTrue(copied.startswith("2026.12.15 委员会决议纪要："))
            for term in ("仍需保留委员原话", "本周评审历史", "内部备注", "http", "可起草", "委员原始意见", "原始纪要"):
                self.assertNotIn(term, copied)
            for project in ("Alpha", "Beta", "Project 303", "Project 404"):
                self.assertIn(project, copied)
            self.assertTrue(copied.endswith("\n"))
            self.download(ui.api.WEEK)
            self.assertIn("仍需保留委员原话", self.downloads[-1].path().read_text("utf-8"))
        self.assertFalse(writes)

    def test_failed_read_keeps_clipboard_and_allows_copy_retry(self):
        p = self.page
        p.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.workbench.base)
        p.evaluate("navigator.clipboard.writeText('其他内容')")

        def unavailable(route):
            self.assertTrue(self.copy.is_disabled())
            self.assertTrue(self.export.is_disabled())
            route.fulfill(status=503, json={"error": "暂时不可用"})

        p.route("**/api/weekly-minutes/brief?week=*", unavailable, times=1)
        self.copy.click()
        p.locator("#toast", has_text="暂时不可用").wait_for()
        self.assertEqual(p.evaluate("navigator.clipboard.readText()"), "其他内容")
        self.assertFalse(p.locator("#weekCopyDialog").is_visible())
        self.assertTrue(self.copy.is_enabled())
        self.assertTrue(self.export.is_enabled())
        self.assertIn("请补充集成记录", self.copy_text())
        self.assertFalse(self.downloads)

    def test_blocked_clipboard_offers_selected_readonly_markdown_and_restores_focus(self):
        p = self.page
        self.download(ui.api.WEEK)
        expected = self.copy_text()
        self.assertNotIn("仍需保留委员原话", expected)
        p.evaluate("""() => {
            navigator.clipboard.writeText = async () => { throw new DOMException('Blocked', 'NotAllowedError') };
        }""")
        self.copy.click()
        dialog = p.locator("#weekCopyDialog")
        dialog.wait_for()
        area = dialog.locator("#weekCopyText")
        self.assertEqual(area.input_value(), expected)
        selected = """el => el.readOnly && el === document.activeElement &&
            el.selectionStart === 0 && el.selectionEnd === el.value.length"""
        self.assertTrue(area.evaluate(selected))
        # A readonly textarea may ignore arrow keys on macOS.
        area.click(position={"x": 16, "y": 16})
        self.assertTrue(area.evaluate("el => el.readOnly && el === document.activeElement && el.selectionStart === el.selectionEnd"))
        dialog.get_by_role("button", name="全选", exact=True).click()
        self.assertTrue(area.evaluate(selected))
        dialog.get_by_role("button", name="关闭", exact=True).click()
        dialog.wait_for(state="hidden")
        p.wait_for_function("() => !document.querySelector('#weekCopyText').value")
        self.assertTrue(self.copy.is_enabled())
        self.assertTrue(self.copy.evaluate("el => el === document.activeElement"))
        self.assertEqual(len(self.downloads), 1)

    def test_history_memo_and_escaped_table_content_survive_download(self):
        p = self.page

        def add_details(route):
            response = route.fetch()
            data = response.json()
            week = next(w for w in data["weeks"] if w["week"] == ui.api.WEEK)
            row = next(r for r in week["rows"] if r["topic_id"] == "101")
            row.update(project="A | B", note="第一行\n第二行 <tag>", memo="仅供核对", memo_budget="400 USD")
            record = next(r for r in data["records"] if r["week"] == ui.api.WEEK and r["topic_id"] == "101")
            record["history"].append(dict(outcome="拒绝", summary="讨论时的分歧", opinions=[
                dict(username="reviewer", decision="待定", note="已调整的早期意见")]))
            route.fulfill(response=response, json=data)

        p.route("**/api/business-records", add_details, times=1)
        self.download(ui.api.WEEK)
        raw = self.downloads[-1].path().read_text("utf-8-sig")
        for part in (r"| A \| B |", "第一行<br>第二行 &lt;tag&gt;", "仅供核对", "待核预算 400 USD",
                     "本周评审历史", "讨论时的分歧", "已调整的早期意见", "仍需保留委员原话"):
            self.assertIn(part, raw)
