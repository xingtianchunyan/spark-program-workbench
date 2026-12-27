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
ALIAS = "https://workbench.nervospark.org"


class ReviewPanelTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_worker(self):
        manifest = json.loads((PANEL / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["permissions"]), {"storage", "sidePanel"})
        self.assertEqual(set(manifest["host_permissions"]), {BASE + "/*", ALIAS + "/*", "https://talk.nervos.org/*"})
        bridges = [rule for rule in manifest["content_scripts"] if "bridge.js" in rule["js"]]
        self.assertEqual(len(bridges), 1)
        self.assertEqual(set(bridges[0]["matches"]), {
            BASE + "/*", ALIAS + "/*", "http://127.0.0.1/*", "http://localhost/*"})
        csp = manifest["content_security_policy"]["extension_pages"]
        connect = [rule.split()[1:] for rule in csp.split(";") if rule.strip().startswith("connect-src ")]
        self.assertEqual(len(connect), 1)
        self.assertEqual(set(connect[0]), {BASE, ALIAS})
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
chrome.runtime.id = "fixture";
const [base, alias] = process.argv.slice(1);
for (const origin of [base, alias, "http://127.0.0.1:8765", "http://localhost:8765"]) {
  const sender = {id:"fixture",frameId:0,origin,tab:{url:origin+"/"}};
  assert.equal(ctx.fromWorkbench(sender),true);
  assert.equal(ctx.fromWorkbench({...sender,frameId:1}),false);
  assert.equal(ctx.fromWorkbench({...sender,id:"foreign"}),false);
  assert.equal(ctx.fromWorkbench({...sender,tab:{...sender.tab,pendingUrl:(origin===base?alias:base)+"/"}}),false);
}
for (const origin of [alias+".invalid", alias+":4321", "http://workbench.nervospark.org", "https://talk.nervos.org"]) {
  assert.equal(ctx.fromWorkbench({id:"fixture",frameId:0,origin,tab:{url:origin+"/"}}),false);
}
assert.equal(ctx.parseTalkLocation("https://talk.nervos.org/t/name/101/8").floor,"8");
assert.equal(ctx.parseTalkLocation("https://talk.nervos.org/t/202#post_7").topicId,"202");
assert.equal(ctx.parseTalkLocation("https://example.org/t/101/8"),null);
""", BASE, ALIAS], cwd=PANEL, check=True, timeout=10)

    def test_panel(self):
        self.panel(False)

    def test_meeting(self):
        self.panel(True)

    def test_alias_panel(self):
        self.panel(False, ALIAS)

    def test_alias_meeting(self):
        self.panel(True, ALIAS)

    def panel(self, meeting, origin=BASE):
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
            cached = {"updated_at": server.utcnow(), "items": {"pending": [dict(
                post_id=101, title="Cell Atlas", latest_op_content="Update")],
                "pre_review": [dict(post_id=202, title="Block Notes")]}}
            self.enterContext(patch.object(server, "WALLET_BINDINGS", {"fixture": "hanssen"}))
            self.enterContext(patch.object(server.legacy, "meeting_items_get", return_value=cached))
            browser = pw.chromium.launch(executable_path=path, headless=True)
            context = browser.new_context(offline=True, service_workers="block", viewport={"width":355,"height":760})
            writes = []
            # Paired workbenches no longer distribute the extension ZIP.
            # Always serve browser assets from the extension checkout under test.
            panel_assets = {p.name for p in PANEL.iterdir() if p.is_file() and p.suffix != ".md"}

            def serve(route):
                req = route.request
                url = urlsplit(req.url)
                if url.hostname == "panel.invalid" and url.path[1:] in panel_assets:
                    return route.fulfill(path=PANEL / url.path[1:])
                if not req.url.startswith(origin + "/api/"):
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
                code, reply = case.call(req.url[len(origin):], body, token=token)
                return route.fulfill(status=code, json=reply, headers=headers)

            context.route("**/*", serve)
            context.add_init_script("window.expectedOrigin=" + json.dumps(origin) + ";"+ """
window.chrome = window.chrome || {};
window.chrome.storage = {local:{get:async()=>({workbenchOrigin:window.expectedOrigin})}};
let activeURL = 'https://talk.nervos.org/t/name/101/9', handler;
window.chrome.tabs = {query:async()=>[{url:activeURL}],onUpdated:{addListener(){}},
  onActivated:{addListener:f=>{handler=f}}};
let logoutURL, tabCount=0;
window.createdTabs=[];
window.reusedTabs=[];
window.chrome.windows={getCurrent:async()=>({id:7})};
Object.assign(window.chrome.tabs,{
  create:async info=>{createdTabs.push(info.url); logoutURL=info.url;return {id:100+(tabCount++)}},
  update:async(id,info)=>{reusedTabs.push(info.url); logoutURL=info.url;return {id}},
  get:async id=>({windowId:7,url:logoutURL,status:'complete',active:false}),
  remove:async id=>{logoutURL=null},
  sendMessage:async(id,msg)=>{
    if(msg.workbenchOrigin !== expectedOrigin || logoutURL!==expectedOrigin+'/') throw Error('Wrong logout origin');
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
            if meeting:
                self.check_meeting(page, click, see, store, week, errors, origin)
                browser.close()
                return
            click("待定")
            page.locator("#preview input").check()
            see("本票计为拒绝")
            page.locator("textarea").fill("需要验证独立使用场景。")
            self.assert_switch_blocked(page, origin)
            self.assertEqual(page.locator("textarea").input_value(), "需要验证独立使用场景。")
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
            page.wait_for_function("createdTabs.length===1")
            self.assertEqual(page.evaluate("createdTabs"), [origin + "/#review-draft-1"])
            self.assertEqual(len(writes), 2)
            self.assertFalse(page.locator("#copy").count())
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

    def assert_switch_blocked(self, page, origin):
        selector = page.locator("#workbenchOrigin")
        self.assertEqual(selector.input_value(), origin)
        if selector.is_enabled() and selector.is_visible():
            selector.select_option(ALIAS if origin == BASE else BASE)
        self.assertFalse(page.locator("#confirm").is_visible())
        self.assertEqual(selector.input_value(), origin)

    def check_meeting(self, page, click, see, store, week, errors, origin):
        server = fixture.server
        host = "xingtianchunyan"
        room = server.live_meeting.action(store, host, week, dict(action="start", topics=["101","202"]))
        click("重载")
        click("加入会议")
        see("退出跟随")
        self.assert_switch_blocked(page, origin)
        page.wait_for_function("createdTabs.length===1")
        self.assertEqual(page.evaluate("createdTabs"), ["https://talk.nervos.org/t/101"])
        click("通过")
        page.locator("main>textarea").fill("  这是项目 101 的意见  ")
        page.evaluate("moveToTalk('202')")
        see("Cell Atlas")
        click("提交第 1 轮评审")
        see("已提交 · 可继续修改")
        self.assertEqual(page.locator("main>textarea").input_value(), "这是项目 101 的意见")
        self.assertFalse(page.evaluate("state.dirty"))
        self.assertEqual(store.meeting_opinions("101",week)[0]["decision"],"通过")
        page.locator("main>textarea").fill("留在 101，不能给 202")
        click("重载")
        page.get_by_text("录入中",exact=False).first.wait_for()
        # Host intentionally overrides the outstanding input alert.
        def advance():
            s=server.live_meeting.state(store,host,week)
            return server.live_meeting.action(store,host,week,dict(action="next",
                      session_id=s["session_id"],revision=s["revision"],token=s["token"],force=True,defer=True))
        advance()
        page.get_by_role("heading", name="Block Notes", exact=True).wait_for(timeout=8500)
        self.assertEqual(page.locator("main>textarea").input_value(), "")
        page.locator("#saved summary").click()
        self.assertIn("留在 101",page.locator("#previous").inner_text())
        self.assertFalse(store.meeting_opinions("202",week))
        page.wait_for_function("reusedTabs.length===1")
        self.assertEqual(page.evaluate("reusedTabs"),["https://talk.nervos.org/t/202"])
        advance()
        click("重载")
        see("决议阶段已完成")
        self.assertEqual(len(page.evaluate("createdTabs")),1)
        click("到工作台审阅草稿 ↗")
        self.assertEqual(page.evaluate("createdTabs.at(-1)"),origin+"/#meeting-review")
        server.live_meeting.action(store,host,week,dict(action="end",
              session_id=room["session_id"], revision=3))
        click("重载")
        see("举手主持")
        click("举手主持")
        click("确认")
        see("确认评审完毕")
        click("确认评审完毕")
        page.locator(".host-dialog input[name=force]").check()
        click("暂缓并继续")
        page.get_by_role("heading", name="Block Notes",exact=True).wait_for()
        with store.transaction() as db:
            db.execute("DELETE FROM sessions")
        click("重载")
        see("打开钱包登录")
        self.assertEqual(page.locator("#previous").inner_text(),"")
        self.assertFalse(page.locator("#room").is_visible())
        self.assertFalse(errors)
