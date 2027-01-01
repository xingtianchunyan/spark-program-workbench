"""Run the isolated demo as shipped, including its real Chromium meeting path."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:18765"


def request(path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = Request(BASE + "/api/" + path, data, {"Content-Type": "application/json", **(headers or {})})
    with urlopen(req, timeout=4) as res:
        return json.load(res)


class MeetingRehearsal(unittest.TestCase):
    def setUp(self):
        with socket.socket() as sock:
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", 18765))
            except OSError:
                self.skipTest("Local practice service already running")
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        test_dir = Path(scratch.name)
        self.data = test_dir / "user-data"
        self.data.mkdir()
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "Launch-Meeting-Demo.pyw"), "--no-browser"],
            cwd=scratch.name, env=dict(os.environ, SPARK_DATA_DIR=str(self.data),
                                       NOTION_TOKEN="unavailable", SPARK_WALLET_ONLY_LOGIN="1"),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(self.stop)
        for _ in range(100):
            if self.proc.poll() is not None:
                self.fail(self.proc.stdout.read().decode(errors="replace"))
            try:
                self.assertEqual(request("health"), dict(demo=True))
                return
            except OSError:
                time.sleep(.05)
        self.fail("Demo launch timed out")

    def stop(self):
        try:
            if self.proc.poll() is None:
                session = request("workbench")["session"]
                request("demo-stop", {}, {"X-CSRF-Token": session["csrf_token"]})
                self.assertEqual(self.proc.wait(timeout=5), 0)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
        self.assertEqual(list(self.data.iterdir()), [])

    def test_panel_and_sandbox(self):
        site = request("workbench")
        session = site["session"]
        self.assertFalse(site["config"]["notion_configured"])
        self.assertEqual(session["auth_method"], "demo")
        calendar = request("meeting-calendar")
        self.assertTrue(calendar["can_reconcile"])
        self.assertEqual(request("review-reconcile")["week"], calendar["week"])
        extension = {"Origin": "chrome-extension://" + "a"*32, "X-Spark-Demo": "1"}
        panel = request("review-panel", headers=extension)
        self.assertTrue(panel["demo"])
        self.assertEqual(panel["member"], session["username"])
        self.assertEqual(panel["csrf_token"], session["csrf_token"])
        self.assertCountEqual([item["execution"]["scene"] for item in panel["projects"]],
                              ["progress", "milestone", "final", "final"])
        self.assertEqual(request("committee-tasks")["tasks"], panel["tasks"])
        focus = request("committee-tasks/detail?topic_id=" + str(panel["projects"][0]["topic_id"]))["focus"]
        self.assertTrue(focus["items"])
        web = request("committee-tasks?contract=v1")
        self.assertEqual(web["contract"], "v1")
        self.assertEqual(web, request("review-panel?contract=v1", headers=extension))
        self.assertEqual(request("committee-tasks/drafts?contract=v1")["drafts"], [])
        topic = str(panel["projects"][0]["topic_id"])
        location = "meeting-items/focus?topic_id=" + topic + "&week=" + panel["week"]
        self.assertEqual(panel["focus_schema"], "spark.review.focus.v1")
        self.assertEqual(request(location), request(location, headers=extension))
        self.assertEqual(request(location)["topic_id"], topic)
        self.assertEqual(request("review-panel/detail?topic_id=" + topic, headers=extension)["focus"], focus)
        self.assertEqual(request("review-panel/detail?contract=v1&topic_id=" + topic, headers=extension),
                         request("committee-tasks/detail?contract=v1&topic_id=" + topic))
        self.assertEqual(len(request("drafts?status=pending")["drafts"]), 0)
        for route, data, extra in (
            ("committee-tasks", None, extension),
            ("committee-tasks/drafts?contract=v1", None, extension),
            ("workbench", None, {"Origin": "https://example.invalid"}),
            ("workbench", None, {"Host": "localhost:18765"}),
            ("review-panel", None, {"Origin": extension["Origin"]}),
            ("drafts/publication", {}, {}), ("notion/overview", None, {}),
            ("demo-role", {"member": "hanssen"}, extension),
            ("review-reconcile", None, extension), ("meeting-calendar", {}, extension),
            ("ai/draft", {}, {"X-CSRF-Token": "invalid"}),
        ):
            with self.subTest(route=route), self.assertRaises(HTTPError) as error:
                request(route, data, {"X-CSRF-Token": session["csrf_token"], **extra})
            self.assertEqual(error.exception.code, 403)

    def test_committee_vote_host_confirm_minutes_and_four_drafts(self):
        try:
            from playwright.sync_api import sync_playwright, expect
        except ImportError:
            self.skipTest("Playwright required")
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        chromium = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(chromium).is_file():
            self.skipTest("Chromium required")
        browser = pw.chromium.launch(executable_path=chromium, headless=True)
        self.addCleanup(browser.close)
        page = browser.new_page()
        page.set_default_timeout(5000)
        failures = []
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.on("response", lambda res: failures.append(res.url) if res.status >= 400 else None)
        page.on("request", lambda req: failures.append(req.url) if not req.url.startswith(BASE + "/") else None)
        page.goto(BASE + "/")
        find = page.locator
        expect(find(".mi-item")).to_have_count(4)

        # Demo references should be legible without linking to real forum topics.
        find("#nav [data-section=desk]").click()
        expect(find(".ct-line .ct-id").first).to_be_visible()
        expect(find(".ct-line .ct-evidence").first).to_contain_text("#")
        expect(find(".ct-line .ct-evidence").first).to_be_visible()
        expect(find(".ct-line a[href]")).to_have_count(0)

        def switch(member):
            with page.expect_navigation():
                find("#demo-role").select_option(member)
            expect(find(".mi-item")).to_have_count(4)
            self.assertEqual(request("review-panel")["member"], member)

        switch("yixiu.ckbfans.bit")
        find(".mi-item").filter(has_text="Aurora").click()
        find(".mi-opinion-buttons").get_by_text("通过并结项", exact=True).click()
        find(".mi-own-opinion").fill("恢复演示与操作文档均已核验。")
        find(".mi-save-opinion").click()
        expect(find(".mi-tally")).to_contain_text("通过并结项 3 票")
        switch("xingtianchunyan")
        find("#liveEnter").click()

        def confirm(choice, note, budget=""):
            find("[data-live-action=next]:visible").click()
            form = find(".live-dialog:visible")
            form.locator("[name=decision]").select_option(label=choice)
            if choice != "提醒更新":
                form.locator("[name=checklist]").fill(note)
            if choice == "通过评审":
                form.locator("[name=milestone_id]").fill("M2")
                form.locator("[name=funding_action]").select_option("approve")
            if budget:
                form.locator("[name=budget]").fill(budget)
            form.locator("[name=note]").fill(note)
            form.locator("button[type=submit]").click()
            expect(form).to_have_count(0)

        confirm("提醒更新", "请更新进度。")
        confirm("通过并结项", "已核验恢复演示、操作文档。")
        confirm("部分通过并结项", "已核验导出，缺少批量导入。", "20%")
        confirm("通过评审", "M2 测试工具已核验。", "40%")
        find(".nav-item[data-view=meetings]").click()
        expect(find(".wm-select:enabled")).to_have_count(4)
        find("#weeklyAll").click()
        find("#weeklyGenerate").click()
        expect(find("#weeklyMessage")).to_contain_text("已进入审阅队列 4 项 · 失败 0 项", timeout=12000)
        pending = request("drafts?status=pending")["drafts"]
        self.assertEqual(len(pending), 4)
        for name, payout in (("Aurora", "400,000 CKB"), ("Birch", "100,000 CKB")):
            short, = [request("drafts/item?id=" + str(d["id"]))["draft_content"]
                      for d in pending if name in d["title"]]
            self.assertIn(payout, short)
            self.assertNotIn("Completion Report", short)
            self.assertNotIn("Budget Utilization", short)
        find("#weeklyReview").click()
        expect(find("#view-review")).to_be_visible()
        self.assertEqual(failures, [])
