"""Local client → private proposal → existing wallet editor, never live data."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_unified_minutes_api as api
import test_unified_minutes_ui as ui
from spark_web import legacy, mcp_access as auth, mcp_tools as tools, server


class WorkflowFixture(unittest.TestCase):
    def setUp(self):
        f = self.app = api.UnifiedMinutesApi()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.bindings = {"wallet1":api.HOST}
        self.session = dict(username="operator", role="operator", auth_method="wallet", forum_username=api.HOST)
        with f.store.transaction() as conn:
            self.cookie = "ckb-wallet.wallet1.testing"
            conn.execute("INSERT INTO sessions SELECT ?,username,csrf_token,expires_at,created_at FROM sessions", (server._team_token_hash(self.cookie),))
        self.enterContext(patch.object(server, "WALLET_BINDINGS", self.bindings))
        self.enterContext(patch.object(auth, "enabled", return_value=True))
        self.enterContext(patch.object(tools, "current", return_value=api.WEEK))
        self.enterContext(patch.object(server, "_meeting_week", return_value=api.WEEK))
        self.enterContext(patch.object(server.Handler, "_password_transport", return_value=True))
        self.enterContext(patch.object(legacy, "save_data", side_effect=lambda d: f.app.data.update(deepcopy(d))))
        self.access = self.web("create", prepare=True)["token"]
        self.funcs = {}
        tools.register_tools(lambda fn: self.funcs.setdefault(fn.__name__, fn))

    def web(self, action, **args):
        return auth.manage(self.app.store, self.session, "wallet1", self.bindings, dict(action=action, **args))

    def read(self, name, token=None, **kwargs):
        with self.app.store.transaction() as conn:
            grant = auth.lookup(conn, token or self.access, "access", self.bindings)[0]
            if not name.startswith("prepare_"):
                conn.execute("PRAGMA query_only=ON")
            return tools.clean(self.funcs[name](conn, grant, **kwargs))

    def pick(self):
        res = self.read("meeting_decisions", week="2026.12.15", topic_id="101")
        self.assertEqual(res["total"], 1)
        return self.read("get_weekly_item", row_id=res["items"][0]["row_id"], week=res["week"])

    def proposal(self, row=None, token=None, note="请补充可复现的演示步骤。"):
        info = row or self.pick()
        return self.read("prepare_minutes_note", token=token, week=info["week"], row_id=info["row_id"],
                         version=info["version"], note=note)["proposal_id"]


class WeeklyFlow(WorkflowFixture):
    def test_example_import_to_brief_and_internal_exclusions(self):
        example = """2026.12.08 委员会决议纪要：
In-progress
1. Corven :
- 发布到 [GitHub](https://github.com/owner/test)
- 补充数据解读
2. Tranfr ：需要单独测试
Pending ：
3. FiberContinuity : Pending
- 建议补充前端验收
3. CellCat : 通过
邀请提案人补发联系方式
预审项目：
5. Test：有条件通过，金额调整为 400 USD
内部备注：仅联络员阅读"""
        entry = dict(legacy.parse_meeting_text(example), id="sample")
        self.assertEqual([r.get("weekly_phase") for r in entry["resolutions"]],
                         ["in_progress", "in_progress", "pending", "pending", "pre_review"])
        self.app.app.data["meetings"].append(entry)
        q = "/api/weekly-minutes/brief?week="
        self.assertEqual(self.app.call(q+"2026-12-02", authenticated=False)[0], 401)
        self.assertEqual(self.app.call(q+"2026-12-08")[0], 400)
        self.assertEqual(self.app.call(q+"2025-12-03")[0], 404)
        status, body = self.app.call(q+"2026-12-02", token=self.cookie)
        self.assertEqual(status, 200, body)
        text = body["markdown"]
        self.assertEqual(self.read("weekly_brief", week="2026.12.08")["markdown"], text)
        for part in ("2026.12.08 委员会决议纪要：", "In-progress", "1. Corven：", "- 发布到 GitHub",
                     "2. Tranfr：需要单独测试", "Pending：", "3. FiberContinuity：Pending", "4. CellCat：通过",
                     "预审项目：", "5. Test：有条件通过"):
            self.assertIn(part, text)
        for part in ("https:", "内部备注", "仅联络员阅读", "Alpha", "Beta"):
            self.assertNotIn(part, text)
        self.assertFalse(self.app.app.ai_calls)

    def test_automatic_review_and_brief_paging_are_read_only(self):
        f = self.app
        f.vote("101", "拒绝", "保留异议\n内部备注：不写进说明")
        self.assertTrue(self.read("my_profile")["can_prepare_minutes"])
        self.assertEqual(self.read("list_meeting_weeks")["items"][0]["week"], api.WEEK)
        self.assertEqual(self.read("check_weekly_minutes")["week"], api.WEEK)
        info = self.pick()
        self.assertEqual(info["decision"], "待定")
        self.assertEqual(len(info["opinions"]), 2)
        self.assertNotIn("不写进说明", str(info))
        self.assertEqual(tools.clean("地址ckb1"+"q"*44), "地址[已隐藏]")
        f.manual["resolutions"][0]["note"] = "你好" * 6800
        first = self.read("weekly_brief")
        parts = dict(offset=first["next_offset"], version=first["version"])
        second = self.read("weekly_brief", **parts)
        self.assertTrue(second["markdown"].endswith("\n"))
        self.assertIsNone(second["next_offset"])
        f.manual["resolutions"][0]["note"] += "变更"
        with self.assertRaises(ValueError):
            self.read("weekly_brief", **parts)
        self.assertEqual(self.web("list")["pending"], [])

    def test_proposal_is_private_versioned_and_requires_real_editor_save(self):
        info = self.pick()
        original_id = key = self.proposal(info)
        self.assertEqual(self.proposal(), key)
        self.assertEqual(self.pick()["note"], "请补充集成记录。")
        with self.assertRaises(ValueError):
            self.web("confirm", id=key)
        with self.assertRaises(PermissionError):
            self.proposal(token=self.web("create", prepare=False)["token"])
        with self.assertRaises(ValueError):
            self.proposal(note="地址ckb1" + "q" * 44)
        self.app.manual["resolutions"][0]["note"] = "他人更新"
        with self.assertRaises(ValueError):
            self.proposal(info)
        row = self.app.rows()["101"]
        payload = dict(week=api.WEEK, ai_suggestion=key, **self.app.ref(row), note="不覆盖")
        route = "/api/weekly-minutes/edit"
        self.assertGreaterEqual(self.app.call(route, payload, token=self.cookie)[0], 400)
        self.assertEqual(self.pick()["note"], "他人更新")
        key = payload["ai_suggestion"] = self.proposal()
        self.assertEqual(self.app.call(route, payload)[0], 403)
        self.web("dismiss", id=key)
        self.assertGreaterEqual(self.app.call(route, payload, token=self.cookie)[0], 400)
        payload.update(ai_suggestion=self.proposal(), note="联络员最终修订")
        self.assertEqual(self.app.call(route, payload, token=self.cookie)[0], 200)
        self.assertEqual(self.pick()["note"], payload["note"])
        self.assertEqual(self.pick()["decision"], "待定")
        self.assertEqual([r["id"] for r in self.web("list")["pending"]], [original_id])
        self.assertEqual(self.app.app.ai_calls, [])


class EditorBrowser(WorkflowFixture):
    # Only the browser case needs Chromium.
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def test_edit_inbox_then_explicit_save(self):
        self.proposal()
        p = ui.WeeklyPage.browser.new_page()
        self.addCleanup(p.close)
        p.set_default_timeout(6000)
        base = self.app.app.base
        p.context.add_cookies([dict(name="spark_session", value=self.cookie, url=base)])
        p.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base + "/") else r.abort())
        p.route("**/api/notion/preview*", lambda r: r.fulfill(json={"tabs":[]}))
        p.goto(base)
        p.locator("#aiInbox", has_text="(1)").click()
        open_edit = p.get_by_role("button", name="核对并编辑纪要")
        open_edit.click()
        p.locator(".wm-dialog .wm-cancel").click()
        self.assertEqual(self.pick()["note"], "请补充集成记录。")
        open_edit.click()
        field = p.locator(".wm-dialog .wm-note")
        self.assertIn("可复现", field.input_value())
        field.fill("确认后再补充演示录屏")
        p.locator(".wm-dialog .wm-save").click()
        p.locator("#aiDialog").wait_for(state="hidden")
        self.assertEqual(self.pick()["note"], "确认后再补充演示录屏")
        self.assertEqual(self.web("list")["pending"], [])
        self.assertFalse(self.app.app.ai_calls)
