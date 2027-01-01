"""Run the shared calendar controls in offline Chromium against a temporary calendar."""
import os
from pathlib import Path
import re
import tempfile
import unittest
from urllib.parse import urlsplit

from spark_web import review_calendar
from spark_web.storage import Store

STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
WEEK = "2026-12-23"
PREVIOUS = "2026-12-16"
NOW = "2026-12-23T02:00:00Z"


class CalendarUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        chromium = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(chromium).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=chromium, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "calendar.db")
        self.calls, self.errors = [], []
        self.manage, self.conflict = True, False
        self.page = self.browser.new_page(offline=True, timezone_id="America/Los_Angeles")
        self.addCleanup(self.page.close)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.set_default_timeout(7000)
        self.page.route("**/*", self.serve)

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/":
            html = (STATIC / "index.html").read_text("utf-8")
            controls = re.findall(r'<section [^>]*id="cycle(?:Bar|Settings)"[^>]*></section>', html)
            return route.fulfill(body="<!doctype html><meta charset=utf-8>" + "".join(controls),
                                 content_type="text/html")
        if path != "/api/meeting-calendar":
            return route.abort()
        if route.request.method == "POST":
            data = route.request.post_data_json
            self.calls.append(data)
            if self.conflict:
                return route.fulfill(status=409, json={"error": "议项已变化，请刷新"})
            with self.store.transaction() as conn:
                review_calendar.change(conn, WEEK, data, NOW, keep=["101"])
        with self.store.read_snapshot() as conn:
            model = review_calendar.view(conn, WEEK, NOW)
        model["can_manage"] = self.manage
        for item in model["periods"]:
            item.update(total=4, settled=2, waiting=1, keep=["101"], work_version="v-" + item["week"])
        self.periods = {item["week"]: item for item in model["periods"]}
        route.fulfill(json=model)

    def load(self):
        self.page.goto("https://workbench.invalid/")
        for name in ("style.css", "live_meeting.css"):
            self.page.add_style_tag(path=str(STATIC / name))
        self.page.evaluate("""() => {
          window.state = {session: {}}; window.isGuest = () => false;
          window.notices = []; window.toast = t => notices.push(t);
          window.updates = []; window.refreshRecords = tab => updates.push(tab);
          window.api = async (url, options) => {
            const res = await fetch(url, options), data = await res.json();
            if (!res.ok) throw new Error(data.error);
            return data;
          };
        }""")
        self.page.add_script_tag(path=str(STATIC / "review_calendar.js"))
        self.bar = self.page.locator("#cycleBar")
        self.settings = self.page.locator("#cycleSettings")
        self.picker = self.page.get_by_label("会议所属评审期")
        self.picker.wait_for()

    def open_action(self, name, title=None):
        self.page.get_by_role("button", name=name, exact=True).click()
        dialog = self.page.get_by_role("dialog", name=title or name, exact=True)
        dialog.wait_for()
        return dialog

    def submit(self, dialog, label, action, week=PREVIOUS, **fields):
        expected = dict(action=action, week=week, revision=self.periods[week]["revision"], **fields)
        dialog.get_by_role("button", name=label, exact=True).click()
        dialog.wait_for(state="hidden")
        self.assertEqual(self.calls[-1], expected)
        self.assertEqual(self.page.evaluate("SparkCalendar.selected()"), week)
        self.assertEqual(self.errors, [])

    def test_shared_settings_reschedule_cancel_restore_and_finish_old_period(self):
        self.load()
        self.assertIn("每周二 15:00 北京时间", self.settings.inner_text())
        self.assertIn("2026-12-29 15:00", self.bar.inner_text())
        dialog = self.open_action("修改例会设置", "委员会例会设置")
        self.assertEqual(dialog.locator("select").input_value(), "2")
        self.assertEqual(dialog.locator("input[type=time]").input_value(), "15:00")
        dialog.locator("select").select_option("1")
        dialog.locator("input[type=time]").fill("16:45")
        dialog.locator("input[type=number]").fill("0")
        self.submit(dialog, "保存", "settings", WEEK, weekday=1, clock="16:45", lead=0)
        self.assertIn("每周一 16:45 北京时间 · 不提醒", self.settings.inner_text())
        self.picker.select_option(PREVIOUS)
        dialog = self.open_action("调整会议时间", "调整本次会议")
        when = dialog.locator("input[type=datetime-local]")
        self.assertEqual(when.input_value(), "2026-12-21T16:45")
        self.assertEqual(when.get_attribute("min"), PREVIOUS + "T00:00")
        when.fill("2026-12-24T11:30")
        self.submit(dialog, "确认调整", "reschedule", planned="2026-12-24T11:30")
        self.assertIn("2026-12-24 11:30 北京时间", self.bar.inner_text())
        dialog = self.open_action("临时取消会议")
        self.assertIn("仍可继续提交本期意见", dialog.inner_text())
        self.submit(dialog, "确认取消会议", "cancel")
        self.assertIn("会议临时取消 · 异步评审继续", self.bar.inner_text())
        self.assertIn("自动结束时间", self.bar.inner_text())
        self.assertIn("重新安排", self.bar.inner_text())
        self.submit(self.open_action("恢复例会时间"), "确认恢复", "restore")
        self.assertIn("2026-12-21 16:45 北京时间", self.bar.inner_text())
        dialog = self.open_action("结束本期评审")
        self.assertIn("保留 1 项未决事项", dialog.inner_text())
        self.assertIn("不会自动发帖", dialog.inner_text())
        self.submit(dialog, "确认结束本期", "finish", work_version="v-" + PREVIOUS)
        self.assertIn("本期评审已结束", self.bar.inner_text())
        self.assertIn("10:00:00 北京时间", self.bar.inner_text())
        self.assertEqual(self.bar.locator("button").count(), 0)
        self.picker.select_option(WEEK)
        self.assertIn("2026-12-28 16:45 北京时间", self.bar.inner_text())
        self.assertEqual(self.page.evaluate("updates"), ["meeting-items"] * 5)
        self.assertEqual(len(self.calls), 5)

    def test_member_has_read_only_schedule_and_single_beijing_reminder(self):
        self.manage = False
        with self.store.transaction() as conn:
            revision = review_calendar.event(conn, PREVIOUS)["revision"]
            review_calendar.change(conn, WEEK, dict(action="reschedule", week=PREVIOUS,
                                   revision=revision, planned="2026-12-23T10:20"), NOW)
        self.load()
        self.assertEqual(self.picker.input_value(), PREVIOUS)
        self.assertIn("会议即将开始", self.bar.inner_text())
        self.assertEqual(self.settings.locator("button").count(), 0)
        self.assertEqual(self.bar.locator("button").count(), 0)
        self.page.evaluate("SparkCalendar.refresh()")
        self.picker.select_option(WEEK)
        self.assertIn("2026-12-29 15:00", self.bar.inner_text())
        self.assertNotIn("调整会议时间", self.bar.inner_text())
        self.assertNotIn("结束本期评审", self.bar.inner_text())
        self.assertEqual(self.page.evaluate("notices"), ["委员会例会即将开始 · 2026-12-23 10:20 北京时间"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.errors, [])

    def test_cancel_dialog_and_stale_finish_do_not_change_schedule(self):
        self.load()
        dialog = self.open_action("临时取消会议")
        dialog.get_by_role("button", name="返回").click()
        dialog.wait_for(state="hidden")
        self.assertEqual(self.calls, [])
        self.conflict = True
        dialog = self.open_action("结束本期评审")
        dialog.get_by_role("button", name="确认结束本期").click()
        self.assertIn("议项已变化", dialog.get_by_role("alert").inner_text())
        self.assertTrue(dialog.is_visible())
        self.assertEqual(self.page.evaluate("updates"), [])
        self.assertNotIn("本期评审已结束", self.bar.inner_text())
        self.assertEqual(self.errors, [])

    def test_automatic_end_is_distinguishable_from_an_early_finish(self):
        with self.store.transaction() as conn:
            review_calendar.finish(conn, WEEK, "2027-01-01T00:00:00+08:00", ["101"], automatic=True)
        self.load()
        self.assertIn("已按截止时间自动结束", self.bar.inner_text())
        self.assertNotIn("结束本期评审", self.bar.inner_text())
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()
