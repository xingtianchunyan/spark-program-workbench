"""Offline end-to-end checks of the sidebar host dialog and meeting transaction."""
import os
from pathlib import Path
import tempfile
import unittest

from spark_web import agenda_rounds, live_meeting, weekly_minutes
from spark_web.storage import Store, utcnow


PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"
HOST, A, B, C = "xingtianchunyan", "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"
WEEK = "2026-12-16"


class PanelHostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=path, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "meeting.db")
        with self.store.transaction() as db:
            cards = {"101": dict(title="Test <em>Title</em>", bucket="pending"),
                     "102": dict(title="Cell Atlas", bucket="in_progress")}
            agenda_rounds.sync(db, WEEK, cards, [], utcnow())
        p = self.page = self.browser.new_page(offline=True, viewport={"width": 310, "height": 570})
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        self.errors = []
        p.on("pageerror", lambda err: self.errors.append(str(err)))
        p.set_content('<!doctype html><html lang="zh"><body></body></html>')
        for style in ("panel.css", "host.css"):
            p.add_style_tag(path=PANEL / style)
        p.add_script_tag(path=PANEL / "host.js")
        p.evaluate("""()=>{
          window.calls=[];
          window.api = (path,body) => new Promise(resolve=>{
            calls.push({path,body}); window.respond=resolve;
          });
        }""")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def start(self, topic="101", votes=("通过", "通过", "")):
        live_meeting.action(self.store, HOST, WEEK, dict(action="start", topics=[topic]))
        for voter, choice in zip((A, B, C), votes):
            if choice:
                self.store.save_meeting_opinion(topic, WEEK, voter, choice, "核对 <b>条件</b>", agenda_title="Test")
        return live_meeting.state(self.store, HOST, WEEK)

    def show(self, room):
        self.page.evaluate("s=>{window.result=PanelHost.confirm(s)}", room)
        self.assertTrue(self.page.evaluate("PanelHost.open()"))

    def click(self, label):
        self.page.get_by_role("button", name=label, exact=True).click()

    def test_sidebar_matches_workbench_decision_choices_in_each_phase(self):
        room = self.start()
        self.page.add_script_tag(path=PANEL.parents[1] / "spark_web" / "static" / "minutes_table.js")
        snapshots = self.page.evaluate("""async room => {
          const rows = [];
          for (const bucket of ['in_progress', 'pending', 'pre_review']) {
            for (const majority of ['通过', '待定', '拒绝', '']) {
              const response = PanelHost.confirm({...room, majority, current:{...room.current, bucket, majority}});
              const panel = [...document.querySelectorAll('.host-dialog option')]
                .map(o => o.value).filter(v => v && v !== 'defer');
              rows.push({bucket, majority, panel, web:MinutesTable.confirmOptions(bucket, majority)});
              PanelHost.sync(null);
              await response;
            }
          }
          return rows;
        }""", room)
        for item in snapshots:
            with self.subTest(bucket=item["bucket"], majority=item["majority"]):
                self.assertEqual(item["panel"], item["web"])
                if item["bucket"] == "pre_review":
                    self.assertNotIn("暂无沟通", item["panel"])

    def test_grant_amount_and_busy_ack_bound_to_snapshot(self):
        s = self.start()
        live_meeting.action(self.store, A, WEEK, dict(action="heartbeat", session_id=s["session_id"],
                            revision=s["revision"], client_id="voice", busy=True))
        s = live_meeting.state(self.store, HOST, WEEK)
        self.show(s)
        p = self.page
        dialog = p.locator(".host-dialog")
        self.assertIn(A, dialog.locator("> p.warn").inner_text())
        self.assertIn(C, dialog.locator("> p.warn").inner_text())
        self.assertTrue(dialog.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertEqual(dialog.locator("b,em").count(), 0)
        p.locator("select").select_option("有条件通过")
        for value in ("", "0", "-3", "2.333", "400 USD", "1000000000"):
            p.locator("input[name=budget]").fill(value)
            self.click("写入纪要并继续")
            self.assertIn("美元", p.get_by_role("alert").inner_text())
        p.locator("input[name=budget]").fill("400.00")
        p.locator("input[name=budget]").press("Enter")
        p.locator("textarea").fill("  缩减预算  ")
        self.click("写入纪要并继续")
        self.assertIn("未完成", p.get_by_role("alert").inner_text())
        p.locator("input[name=force]").check()
        self.click("写入纪要并继续")
        data = p.evaluate("result")
        self.assertEqual(data, dict(action="next", session_id=s["session_id"], revision=s["revision"],
                                     token=s["token"], force=True, decision="有条件通过", defer=False,
                                     budget="400.00", note="缩减预算"))
        self.assertEqual(live_meeting.action(self.store, HOST, WEEK, data)["phase"], "review")
        with self.store.read_snapshot() as conn:
            self.assertEqual(weekly_minutes.resolutions(conn, WEEK)[0]["budget"], "400.00")

    def test_pending_no_majority_can_record_silence_and_stale_round_can_only_defer(self):
        room = self.start(votes=("通过", "待定", "拒绝"))
        p = self.page
        for snapshot in (dict(room, stale=True, majority="通过"), room):
            self.show(snapshot)
            choices = [] if snapshot.get("stale") else ["暂无沟通"]
            self.assertEqual(p.locator("option").all_text_contents(), choices + ["暂缓本项，不起草"])
            self.assertEqual(p.locator("select").input_value(), "defer")
            self.assertFalse(p.locator("textarea").is_visible())
            self.assertFalse(p.locator("input[name=budget]").is_visible())
            self.click("暂缓并继续")
            data = p.evaluate("result")
            self.assertTrue(data["defer"])
            self.assertFalse(data["force"])
            self.assertEqual((data["decision"], data["note"], data["budget"]), ("", "", ""))
        self.assertEqual(live_meeting.action(self.store, HOST, WEEK, data)["phase"], "review")
        with self.store.read_snapshot() as conn:
            self.assertEqual(weekly_minutes.resolutions(conn, WEEK), [])

    def test_failed_review_requires_public_reason_and_ai_is_preview_only(self):
        room = self.start("102", ("拒绝", "待定 · 偏拒绝", "通过"))
        self.show(room)
        p = self.page
        self.assertEqual(p.locator("option").all_text_contents(),
                         ["请选择本次处理方式", "未通过评审", "关闭", "提醒更新", "暂无沟通", "暂缓本项，不起草"])
        p.locator("select").select_option("未通过评审")
        p.locator("textarea").fill("   ")
        self.click("写入纪要并继续")
        self.assertIn("纪要", p.get_by_role("alert").inner_text())
        self.click("AI 整理意见")
        self.assertFalse(p.evaluate("calls"))
        self.click("确认并整理")
        self.assertEqual(p.evaluate("calls"), [dict(path="live-meeting/suggest",
                         body=dict(session_id=room["session_id"], token=room["token"]))])
        p.locator("textarea").fill("已填写")
        p.evaluate("respond({text:'<img src=x>已停止维护'})")
        self.assertEqual(p.locator("textarea").input_value(), "已填写")
        self.assertEqual(p.locator("img").count(), 0)
        self.click("用作纪要说明")
        self.assertEqual(p.locator("textarea").input_value(), "<img src=x>已停止维护")
        p.locator("textarea").fill("已停止维护")
        self.click("写入纪要并继续")
        data = p.evaluate("result")
        self.assertEqual((data["decision"], data["budget"]), ("未通过评审", ""))
        self.assertEqual(live_meeting.action(self.store, HOST, WEEK, data)["phase"], "review")

    def test_combined_payment_is_explicit_and_cleared_when_changing_choice(self):
        room = self.start("102", ("通过", "通过", "拒绝"))
        self.show(room)
        p = self.page
        choice = p.locator("select")
        self.assertEqual(choice.input_value(), "")
        self.assertEqual(p.locator("option").all_text_contents(),
                         ["请选择本次处理方式", "通过评审", "同意拨款", "完成", "提醒更新", "暂无沟通", "暂缓本项，不起草"])
        self.click("写入纪要并继续")
        self.assertIn("请选择", p.get_by_role("alert").inner_text())
        choice.select_option("通过评审")
        check = p.locator("input[name=payout]")
        amount = p.locator("input[name=budget]")
        self.assertFalse(check.is_checked())
        self.assertTrue(amount.is_hidden())
        check.check()
        self.assertTrue(p.locator(".host-dialog").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        amount.fill("400 USD")
        choice.select_option("同意拨款")
        self.assertFalse(check.is_checked())
        self.assertTrue(check.is_hidden())
        self.assertEqual(amount.input_value(), "")
        choice.select_option("通过评审")
        self.assertTrue(amount.is_hidden())
        check.check()
        for invalid in ("", "0%", "100.01%", "30.333%", "300 CKB", "-4", "400 或 200"):
            amount.fill(invalid)
            self.click("写入纪要并继续")
            self.assertIn("100%", p.get_by_role("alert").inner_text())
        amount.fill("40%")
        self.click("写入纪要并继续")
        data = p.evaluate("result")
        self.assertEqual((data["decision"], data["budget"]), ("通过评审 + 同意拨款", "40%"))
        self.assertEqual(live_meeting.action(self.store, HOST, WEEK, data)["phase"], "review")
        with self.store.read_snapshot() as conn:
            resolution = weekly_minutes.resolutions(conn, WEEK)[0]
            self.assertEqual((resolution["decision"], resolution["budget"]), ("通过评审 + 同意拨款", "40%"))

    def test_payment_alone_accepts_usd_and_never_adds_milestone_approval(self):
        self.show(self.start("102", ("通过", "通过", "通过")))
        p = self.page
        p.locator("select").select_option("同意拨款")
        self.assertTrue(p.locator("input[name=payout]").is_hidden())
        p.locator("input[name=budget]").fill("400 USD")
        self.click("写入纪要并继续")
        data = p.evaluate("result")
        self.assertEqual((data["decision"], data["budget"]), ("同意拨款", "400 USD"))
        self.assertEqual(live_meeting.action(self.store, HOST, WEEK, data)["phase"], "review")

    def test_no_votes_allow_neutral_reply_only_after_missing_voter_check(self):
        self.show(self.start("102", ("", "", "")))
        p = self.page
        self.assertEqual(p.locator("option").all_text_contents(),
                         ["请选择本次处理方式", "待定论 · 需回复", "提醒更新", "暂无沟通", "暂缓本项，不起草"])
        p.locator("select").select_option("待定论")
        self.assertTrue(p.locator("input[name=budget]").is_hidden())
        self.assertTrue(p.locator("textarea").is_hidden())
        self.click("写入纪要并继续")
        self.assertIn("未完成", p.get_by_role("alert").inner_text())
        p.locator("input[name=force]").check()
        self.click("写入纪要并继续")
        data = p.evaluate("result")
        self.assertEqual((data["decision"], data["budget"], data["note"], data["force"]), ("待定论", "", "", True))
        self.assertEqual(live_meeting.action(self.store, HOST, WEEK, data)["phase"], "review")

    def test_invalidate_stale_decision_and_cancel_on_session_change(self):
        s = self.start()
        p = self.page
        self.assertIsNone(p.evaluate("s=>PanelHost.confirm(s)", dict(s, member=B)))
        self.show(s)
        self.assertIsNone(p.evaluate("s=>PanelHost.confirm(s)", s))
        self.click("AI 整理意见")
        self.click("确认并整理")
        p.locator("textarea").fill("保留这段")
        self.store.save_meeting_opinion("101", WEEK, C, "待定", "", agenda_title="Test")
        p.evaluate("s=>PanelHost.sync(s)", live_meeting.state(self.store, HOST, WEEK))
        p.evaluate("respond({text:'不应自动写入'})")
        self.assertTrue(p.locator("button[type=submit]").is_disabled())
        self.assertIn("已变化", p.get_by_role("alert").inner_text())
        self.assertEqual(p.locator("textarea").input_value(), "保留这段")
        self.click("返回讨论")
        self.assertIsNone(p.evaluate("result"))
        for change in (dict(s, host=A), None):
            self.show(s)
            p.evaluate("s=>PanelHost.sync(s)", change)
            self.assertIsNone(p.evaluate("result"))
            self.assertFalse(p.evaluate("PanelHost.open()"))
        self.show(s)
        p.keyboard.press("Escape")
        self.assertIsNone(p.evaluate("result"))
