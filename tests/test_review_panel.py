"""Offline checks for the independent MV3 panel. Never send test data to Railway."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import test_meeting_draft_api as fixture

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "browser-extension" / "spark-review-panel"
BASE = "https://spark-workbench-pilot-production.up.railway.app"


class ReviewPanelTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_worker(self):
        manifest = json.loads((PANEL / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["permissions"]), {"storage", "sidePanel"})
        self.assertEqual(set(manifest["host_permissions"]), {BASE + "/*", "https://talk.nervos.org/*"})
        self.assertTrue((PANEL / manifest["side_panel"]["default_path"]).exists())
        subprocess.run(["node", "-e", r"""
const vm = require("node:vm"), fs = require("node:fs"), assert = require("node:assert/strict");
const hook = {addListener() {}};
let enabled = false;
const chrome = {
  sidePanel: {setPanelBehavior: async config => {enabled = config.openPanelOnActionClick}},
  runtime: {onMessage:hook}, tabs: {onActivated:hook,onUpdated:hook,onRemoved:hook},
  windows: {onFocusChanged:hook}
};
const ctx = vm.createContext({URL, chrome, console});
ctx.importScripts = file => vm.runInContext(fs.readFileSync(file,"utf8"),ctx);
ctx.importScripts("background.js");
assert.equal(enabled,true);
assert.equal(ctx.parseTalkLocation("https://talk.nervos.org/t/name/101/8").floor,"8");
assert.equal(ctx.parseTalkLocation("https://talk.nervos.org/t/202#post_7").topicId,"202");
assert.equal(ctx.parseTalkLocation("https://example.org/t/101/8"),null);
"""], cwd=PANEL, check=True, timeout=10)

    def test_panel(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        with sync_playwright() as pw:
            path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
            if not Path(path).is_file():
                self.skipTest("Chromium required")
            case = fixture.MeetingDraftApiTests()
            case.setUp()
            self.addCleanup(case.tearDown)
            server, store = fixture.server, case.store
            week = server._meeting_week(None)
            token = "ckb-wallet.fixture.test"
            with store.transaction() as db:
                db.execute("UPDATE users SET forum_username='hanssen' WHERE username='operator'")
                db.execute("UPDATE sessions SET token_hash=? WHERE username='operator'",
                           (server._team_token_hash(token),))
                cards = {"101": dict(title="Cell Atlas", bucket="pending", latest_op_floor=12),
                         "202": dict(title="Block Notes", bucket="pre_review")}
                server.agenda_rounds.sync(db, week, cards, [], server.utcnow())
            for topic in cards:
                store.save_review_draft(topic, "Example " + topic, "", "reply",
                                        "Hello 🌱,\n\nHere are the conditions for approval.", reply_week=week)
            cached = {"items": {"pending": [dict(post_id=101, latest_op_content="Update")]}}
            self.enterContext(patch.object(server, "WALLET_BINDINGS", {"fixture": "hanssen"}))
            self.enterContext(patch.object(server.legacy, "meeting_items_get", return_value=cached))
            browser = pw.chromium.launch(executable_path=path, headless=True)
            context = browser.new_context(offline=True, service_workers="block", viewport={"width":355,"height":760})
            writes = []

            def serve(route):
                req = route.request
                url = urlsplit(req.url)
                if url.hostname == "panel.invalid" and url.path in ("/panel.html","/panel.js","/talk.js","/panel.css"):
                    return route.fulfill(path=PANEL / url.path[1:])
                if not req.url.startswith(BASE + "/api/"):
                    return route.abort()
                headers = {"access-control-allow-credentials": "true",
                           "access-control-allow-origin": "https://panel.invalid",
                           "access-control-allow-headers": "content-type,x-csrf-token",
                           "access-control-allow-methods": "GET,POST,OPTIONS"}
                if req.method == "OPTIONS":
                    return route.fulfill(status=204, headers=headers)
                body = json.loads(req.post_data) if req.post_data else None
                if req.method == "POST":
                    self.assertEqual(req.headers.get("x-csrf-token"), case.csrf)
                    writes.append(body)
                code, reply = case.call(req.url[len(BASE):], body, token=token)
                return route.fulfill(status=code, json=reply, headers=headers)

            context.route("**/*", serve)
            context.add_init_script("""
let activeURL = 'https://talk.nervos.org/t/name/101/9', handler;
window.chrome = window.chrome || {};
window.chrome.tabs = {query:async()=>[{url:activeURL}],onUpdated:{addListener(){}},
  onActivated:{addListener:f=>{handler=f}}};
let logoutURL;
Object.assign(window.chrome.tabs,{
  create:async info=>{logoutURL=info.url;return {id:100}},
  get:async id=>({url:logoutURL,status:'complete',active:false}),
  remove:async id=>{logoutURL=null},
  sendMessage:async(id,msg)=>{
    if(msg.type==='check-logout') return {ok:true};
    if(msg.type!=='wallet-logout') throw Error('Unexpected action');
    const response=await fetch(logoutURL+'api/logout',{method:'POST',credentials:'include',
      headers:{'Content-Type':'application/json','X-CSRF-Token':msg.csrf},body:'{}'});
    return response.json();
  }
});
window.moveToTalk = async topic => {activeURL='https://talk.nervos.org/t/name/'+topic+'/2';await handler()};
""")
            page = context.new_page()
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def click(name):
                page.get_by_role("button", name=name, exact=True).click()

            def see(text):
                page.get_by_text(text, exact=True).first.wait_for()

            page.goto("https://panel.invalid/panel.html")
            see("Cell Atlas")
            see("当前第 9 楼")
            click("待定")
            page.locator("#preview input").check()
            see("本票计为拒绝")
            page.locator("textarea").fill("需要验证独立使用场景。")
            page.evaluate("moveToTalk('202')")
            see("Cell Atlas")
            with store.transaction() as db:
                db.execute("UPDATE agenda_rounds SET data=json_set(data,'$.number',2) WHERE topic_id='101'")
            click("提交第 1 轮评审")
            see("项目周次、状态或评审轮次已变化。请复制未提交意见，再刷新核对。")
            self.assertFalse(writes)
            with store.transaction() as db:
                db.execute("UPDATE agenda_rounds SET data=json_set(data,'$.number',1) WHERE topic_id='101'")
            click("提交第 1 轮评审")
            page.wait_for_selector("nav")
            self.assertEqual(writes[0]["decision"], "待定 · 偏拒绝")
            click("继续当前帖子 →")
            see("Block Notes")
            click("拒绝")
            page.locator("#preview input").check()
            see("本票计为待定")
            click("提交第 1 轮评审")
            page.wait_for_selector("nav")
            self.assertEqual(writes[-1]["decision"], "拒绝 · 偏 Pending")
            page.locator(".card").filter(has_text="Example 101").click()
            page.locator("#actions input").click()
            click("取消")
            self.assertEqual(len(writes), 2)
            page.locator("#actions input").click()
            click("确认")
            see("已同意，仍待完成审阅")
            page.locator("#copy").evaluate("""e=>{e.focus();const i=e.value.indexOf('conditions');
                                                  e.setSelectionRange(i,i+10)}""")
            click("＋ 对选中文字添加批注")
            page.locator("textarea[placeholder]").fill("请确认措辞")
            click("保存批注")
            click("确认")
            see("已保存批注，已撤回同意")
            doc = store.review_document(1, "operator")
            self.assertEqual(doc["comments"][0]["quote"], "conditions")
            self.assertFalse(doc["my_approval"])
            self.assertEqual(doc["viewer_status"], "pending")
            click("对同段另加批注")
            page.locator("textarea[placeholder]").fill("第二条建议")
            click("保存批注")
            see("已保存批注")
            self.assertEqual(len(store.review_document(1, "operator")["comments"]), 2)
            click("完成审阅并继续 →")
            click("确认")
            see("Example 202")
            self.assertEqual(store.review_document(1, "operator")["viewer_status"], "reviewed")
            page.evaluate("moveToTalk('101')")
            see("Example 202")
            with store.transaction() as db:
                db.execute("UPDATE users SET forum_username='xingtianchunyan' WHERE username='operator'")
            server.WALLET_BINDINGS["fixture"] = "xingtianchunyan"
            page.reload()
            see("联络员留言")
            self.assertEqual(page.locator("#preview").count(), 0)
            click("退出")
            click("确认")
            see("打开钱包登录")
            self.assertEqual(case.call("/api/review-panel", token=token)[0], 401)
            self.assertFalse(errors)
            browser.close()
