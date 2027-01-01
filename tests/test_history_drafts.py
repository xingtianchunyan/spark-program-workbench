"""Former CellCat #20 context, #23 delivery. Only the identities and opinions are simulated."""
import copy
import json
import re
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import test_cellcat_replay as cell
import test_live_meeting_frontend as live
from spark_web import agenda_rounds, legacy, notice_scope, review_reconcile, server, storage

HOST, ZZ, WEEK, TOPIC = cell.HOST, cell.ZZ, cell.WEEK, cell.TOPIC
LATER = "2026-12-30"
PATH = "/api/weekly-minutes/history-draft"
NOTE = ("模拟意见，见第 23 楼。\n\n1. 请提供合约集成测试结果。\n\n2. 请补充独立赎回演示。"
        "\n\n我的意见是待补充。\n\n内部备注：不要公开这一段。")


class HistoryDraft(unittest.TestCase):
    def setUp(self):
        f = self.f = cell.CellCatReplay()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.store = f.store
        self.enterContext(patch.object(legacy, "save_data", side_effect=f.app.data.update))
        self.enterContext(patch.object(legacy, "ai_credentials", return_value=("kimi", "test", "test")))
        self.model = self.enterContext(patch.object(server, "_call_ai",
                                                   return_value=(None, "个人 AI 服务认证失败（401）")))
        f.when = "2026-12-29T06:22:56+00:00"
        f.vote(ZZ, f.view(ZZ), "提醒更新", NOTE)
        f.when = "2026-12-29T07:45:32+00:00"
        host = f.view(HOST)
        f.call(HOST, "/api/meeting-items/scene", dict(**cell.SUBJECT, number=4,
               token=host["scene_edit"]["token"], review_scene="final"))
        self.assertEqual(f.view(HOST)["number"], 5)
        # Simulate a late capture routed to the original period. Replay the
        # same archive operation used by the cross-week reconciliation endpoint.
        with self.store.read_snapshot() as conn:
            original = agenda_rounds.read(conn, TOPIC, WEEK)
        f.when = "2026-12-29T09:10:00+00:00"
        f.call(HOST, cell.REFRESH, cell.SUBJECT)
        with self.store.transaction() as conn:
            new = agenda_rounds.read(conn, TOPIC, WEEK)
            self.assertEqual(new["floor"], 23)
            agenda_rounds.write(conn, TOPIC, LATER, dict(new, past=[]))
            agenda_rounds.write(conn, TOPIC, WEEK, original)
            review_reconcile._open_late_round(conn, TOPIC, dict(owner=WEEK, later=LATER, material_at="2026-12-29T04:55:31Z"), f.when)
        self.resolution = dict(project="CellCat", round="6", decision="提醒更新", reminder_level="first",
                               note="", budget="", request_floor="23", review_scene="progress",
                               weekly_phase="in_progress", main_post_url="https://talk.nervos.org/t/11308")
        f.app.data["meetings"].append(dict(id="cell-manual", date="2026-12-29", title="CellCat",
                                           resolutions=[self.resolution]))
        self.call = f.call

    def row(self, past=False):
        _, rows, _ = server._weekly_rows({"week": WEEK})
        return next(r for r in rows.values() if r["topic_id"] == TOPIC and r["past_round"] == past)

    def request(self):
        row = self.row()
        return dict(**cell.SUBJECT, key=row["key"], revision=row["revision"], action="list")

    def choose(self):
        data = self.request()
        options = self.call(HOST, PATH, data)
        source, = options["sources"]
        ref = source["ref"]
        self.assertEqual((ref["floor"], ref["author"], ref["round"]), (20, ZZ, "4"))
        self.assertNotIn("不要公开", json.dumps(options, ensure_ascii=False))
        self.assertNotIn("我的意见", source["points"])
        return dict(data, action="save", content=source["points"], checked=True,
                    source_id=ref["id"], link=options["can_link"])

    def snapshot(self):
        with self.store.read_snapshot() as conn:
            return ([tuple(r) for r in conn.execute("SELECT * FROM meeting_opinions")],
                    [tuple(r) for r in conn.execute("SELECT * FROM agenda_rounds")],
                    agenda_rounds.effective(conn, TOPIC, WEEK), copy.deepcopy(self.f.app.data["meetings"]))

    def test_reuse_does_not_promote_vote_or_consume_decision(self):
        before = self.snapshot()
        current, old = self.row(), self.row(True)
        self.assertEqual((current["round"], old["round"]), ("6", "4"))
        self.assertFalse(old["selectable"])
        self.assertTrue(current.get("reminder_conflict"), (current["status"], current.get("execution", {}).get("suggested_scene")))
        self.assertFalse(current["selectable"])
        with self.assertRaisesRegex(storage.ReviewConflict, "验收申请"):
            server._draft_opinions(dict(meeting_id="cell-manual", topic_url=self.resolution["main_post_url"]))
        data = self.choose()
        self.assertFalse(data["link"])
        self.call(HOST, PATH, dict(data, link=True), 409)
        result = self.call(HOST, PATH, data)
        self.assertFalse(result["linked"])
        self.call(HOST, PATH, data, 409)
        stored, = self.store.query("SELECT * FROM review_drafts")
        basis = json.loads(stored["basis_json"])
        self.assertTrue(notice_scope.standalone(basis))
        self.assertNotIn("committee_opinions", basis)
        self.assertEqual(basis["history_reference"]["target_round"], "6")
        self.assertEqual(stored["reply_week"], WEEK)
        self.assertFalse(stored["published_post_id"])
        self.assertIn("独立赎回", stored["draft_content"])
        self.assertEqual(before, self.snapshot())
        with self.store.read_snapshot() as c:
            self.assertFalse(list(agenda_rounds.decision_drafts(c, WEEK, TOPIC)))
        for name in self.f.sessions:
            view = self.f.view(name)
            self.assertFalse(view["votes"])
            self.assertEqual(view["period_reviews"][0]["items"][0]["note"], NOTE)
        self.assertFalse(self.store.query("SELECT * FROM sync_jobs"))
        self.model.assert_not_called()

    def test_guard_actor_source_version_and_separate_ai(self):
        data = self.choose()
        for voter in (ZZ, cell.HANS, cell.YIXIU):
            self.call(voter, PATH, self.request(), 403)
            self.call(voter, PATH, data, 403)
        self.call(HOST, PATH, dict(data, topic_id="11421"), 409)
        self.call(HOST, PATH, dict(data, week=LATER), 409)
        self.call(HOST, PATH, dict(data, source_id="other"), 409)
        self.call(HOST, PATH, dict(data, checked=False), 400)
        self.call(HOST, PATH, dict(data, content="内部备注：不能发送"), 400)
        self.call(HOST, PATH, dict(data, decision="通过并结项"), 400)
        self.model.assert_not_called()
        polish = dict(data, action="polish")
        polish.pop("link")
        self.assertIn("401", self.call(HOST, PATH, polish, 400)["error"])
        prompt = self.model.call_args.args[3]
        self.assertIn(data["content"], prompt)
        self.assertNotIn(ZZ, prompt)
        self.assertNotIn("我的意见", prompt)
        self.assertNotIn("不要公开", prompt)
        with self.store.transaction() as conn:
            info = agenda_rounds.read(conn, TOPIC, WEEK)
            info["past"][0]["items"][0]["note"] = "模拟更正"
            agenda_rounds.write(conn, TOPIC, WEEK, info)
        self.call(HOST, PATH, data, 409)
        self.assertFalse(self.store.review_drafts())

    def test_independent_does_not_block_later_authorized_clarification(self):
        standalone = self.choose()
        self.assertFalse(self.call(HOST, PATH, standalone)["linked"])
        self.resolution.pop("reminder_level")
        self.resolution.update(review_scene="final", decision="待补充说明", note="请补充集成测试和赎回说明")
        before = self.snapshot()
        data = self.choose()
        self.assertTrue(data["link"])
        self.assertTrue(self.call(HOST, PATH, data)["linked"])
        self.assertEqual(len(self.store.review_drafts()), 2)
        with self.store.read_snapshot() as conn:
            self.assertEqual(len(list(agenda_rounds.decision_drafts(conn, WEEK, TOPIC))), 1)
        self.assertEqual(before, self.snapshot())

    def test_explicit_link_only_to_current_clarification(self):
        self.resolution.pop("reminder_level")
        self.resolution.update(review_scene="final", decision="待补充说明", note="请补充集成测试和赎回说明")
        before = self.snapshot()
        data = self.choose()
        self.assertTrue(data["link"], self.row()["reason"])
        self.assertTrue(self.call(HOST, PATH, data)["linked"])
        stored, = self.store.query("SELECT * FROM review_drafts")
        basis = json.loads(stored["basis_json"])
        self.assertEqual(basis["resolution"]["decision"], "待补充说明")
        self.assertEqual(basis["resolution"]["round"], "6")
        self.assertNotIn("committee_opinions", basis)
        self.assertEqual(before, self.snapshot())
        self.call(HOST, PATH, data, 409)

    def test_browser_choose_cancel_keep_after_401_and_queue(self):
        self.addCleanup(live.MeetingUI.doClassCleanups)
        live.MeetingUI.setUpClass()
        base = self.f.app.base
        self.assertEqual(urlsplit(base).hostname, "127.0.0.1")

        def serve(route):
            url = route.request.url
            if not url.startswith(base + "/"):
                return route.abort()
            path = urlsplit(url).path
            if path == "/":
                html = (live.STATIC / "index.html").read_text("utf-8")
                return route.fulfill(body=re.sub(r"<script.*?</script>", "", html), content_type="text/html")
            if path.startswith("/static/") or path in (PATH, "/api/business-records", "/api/drafts"):
                return route.continue_()
            return route.abort()

        before = self.snapshot()
        page = live.MeetingUI.browser.new_page(viewport={"width": 1280, "height": 720})
        self.addCleanup(page.close)
        page.set_default_timeout(6500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        session = self.f.sessions[HOST]
        page.context.add_cookies([dict(url=base, name="spark_session", value=session["token"])])
        page.route("**/*", serve)
        page.goto(base + "/")
        page.add_script_tag(path=live.STATIC / "talk_brief.js")
        js = (live.STATIC / "app.js").read_text("utf-8")
        page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        for name in ("partial_settlement", "minutes_table", "weekly_minutes"):
            page.add_script_tag(path=live.STATIC / (name + ".js"))
        page.evaluate("""async ([member, token, week])=>{
          csrf=token;
          const data=await api('/api/business-records');
          state={...data,session:{username:member,forum_username:member,role:'operator'}};
          $('#view-overview').classList.remove('active');
          $('#view-meetings').classList.add('active');
          SparkMinutes.render(false,week);
        }""", [HOST, session["csrf"], WEEK])
        self.assertFalse(errors)
        dialog = page.locator(".wm-history-draft")
        page.get_by_role("button", name="历史意见起草", exact=True).click()
        picker = dialog.locator("select")
        self.assertEqual(picker.input_value(), "")
        picker.select_option(index=1)
        dialog.get_by_role("button", name="取消").click()
        dialog.wait_for(state="detached")
        self.assertFalse(self.store.review_drafts())
        page.get_by_role("button", name="选用意见", exact=True).click()
        content = dialog.locator("textarea")
        proposed = content.input_value()
        self.assertIn(ZZ, picker.locator("option:checked").inner_text())
        self.assertIn("独立赎回", proposed)
        self.assertNotIn("我的意见", proposed)
        self.assertNotIn("不要公开", proposed)
        self.model.assert_not_called()
        save = dialog.get_by_role("button", name="保存并入队")
        self.assertTrue(save.is_disabled())
        dialog.locator(".wm-footer input").check()
        page.once("dialog", lambda confirmation: confirmation.accept())
        dialog.get_by_role("button", name="AI 润色正文").click()
        dialog.get_by_role("status").filter(has_text="401").wait_for()
        self.assertEqual(content.input_value(), proposed)
        with page.expect_response(base + "/api/drafts?status=pending") as queued:
            with page.expect_response(base + PATH) as submitted:
                save.click()
        self.assertEqual(queued.value.status, 200)
        self.assertIn(submitted.value.json()["id"], [item["id"] for item in queued.value.json()["drafts"]])
        self.assertEqual(submitted.value.status, 200, submitted.value.json().get("error"))
        dialog.wait_for(state="detached")
        self.assertEqual(self.store.query("SELECT draft_content FROM review_drafts")[0]["draft_content"], proposed)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(errors)
