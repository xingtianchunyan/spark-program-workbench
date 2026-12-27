"""Offline Chrome API fixtures. Every network request is fulfilled locally or aborted."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"
OLD = "https://spark-workbench-pilot-production.up.railway.app"
NEW = "https://workbench.nervospark.org"
PANEL_URL = "https://panel.invalid/panel.html"

# One storage area shared by several panels, separate JS state per panel.
STUBS = """
window.chrome = window.chrome || {};
const noop = {addListener(){}};
window.events = [];
window.openTabs = [];
chrome.storage = {local:{
  get:async()=>{
    if (sessionStorage.readError) throw Error("storage unavailable");
    return JSON.parse(localStorage.panelOrigin || '{}');
  },
  set:async data=>{
    if (sessionStorage.writeError) throw Error("storage unavailable");
    localStorage.panelOrigin=JSON.stringify(data);
  }
}};
chrome.windows = {getCurrent:async()=>({id:1}),create:async info=>events.push(info.url)};
chrome.tabs = {
  onActivated:noop, onUpdated:noop, query:async info=>info.active?[]:openTabs,
  get:async id=>openTabs.find(t=>t.id===id),
  update:async id=>events.push(id),
  create:async info=>events.push(info.url),
  sendMessage:async(id,msg)=>{events.push([id,msg]);return {accepted:true}}
};
chrome.runtime = {
  id:'panel-fixture', getManifest:()=>({version:'2.11.0'}),
  getURL:path=>'chrome-extension://panel-fixture/'+path,
  onMessage:{addListener:fn=>window.receive=fn}
};
"""


class PanelDomains(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = cls.enterClassContext(sync_playwright())
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=path, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(offline=True, service_workers="block",
                                                viewport={"width": 355, "height": 760})
        self.addCleanup(self.context.close)
        self.calls = []
        self.errors = []
        self.status = 200
        self.context.set_default_timeout(4500)
        self.context.on("page", lambda p: p.on("pageerror", lambda e: self.errors.append(str(e))))
        self.context.add_init_script(STUBS)
        self.context.route("**/*", self.serve)
        self.page = self.context.new_page()
        self.selector = self.page.locator("#workbenchOrigin")

    def tearDown(self):
        self.assertFalse(self.errors)

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        origin = url.scheme + "://" + url.netloc
        if origin == "https://panel.invalid" and url.path[1:] in {file.name for file in PANEL.iterdir()}:
            return route.fulfill(path=PANEL / url.path[1:])
        if url.path == "/test-bridge":
            return route.fulfill(content_type="text/html", body='<meta name="spark-workbench" content="talk-follow-v1">')
        self.calls.append((origin, req.method, url.path))
        if origin not in (NEW, OLD) or req.method != "GET":
            return route.abort()
        member = "new-user" if origin == NEW else "old-user"
        data = {"member": member, "active": False}
        if url.path == "/api/review-panel":
            data.update(csrf_token=member + "-csrf", can_vote=True, projects=[], week="2026-12-23",
                        tasks={"vote": [], "followup": [], "waiting": [],
                               "review": [{"kind": "review", "title": "Draft", "draft_id": 17, "topic_id": "101"}]})
        if self.status != 200:
            data = {"error": "请求来源不匹配" if self.status == 403 else "fixture unavailable"}
        return route.fulfill(status=self.status, json=data, headers={
            "Access-Control-Allow-Credentials": "true", "Access-Control-Allow-Origin": "https://panel.invalid"})

    def ready(self, member):
        self.page.get_by_text(member, exact=True).wait_for()
        self.page.locator("main nav").wait_for()

    def choose(self, origin, confirm=True):
        self.selector.select_option(origin)
        self.page.locator('#confirm button[value="%s"]' % ("yes" if confirm else "cancel")).click()

    def test_default_cancel_switch_restart_and_other_open_panel(self):
        self.page.goto(PANEL_URL)
        self.ready("old-user")
        self.assertEqual(self.selector.input_value(), OLD)
        self.choose(NEW, confirm=False)
        self.assertEqual(self.selector.input_value(), OLD)
        self.assertEqual({c[0] for c in self.calls}, {OLD})
        other = self.context.new_page()
        other.goto(PANEL_URL)
        other.locator("main nav").wait_for()
        self.calls.clear()
        self.choose(NEW)
        self.ready("new-user")
        self.assertEqual(self.selector.input_value(), NEW)
        self.assertEqual({c[0] for c in self.calls}, {NEW})
        self.assertEqual(other.locator("#workbenchOrigin").input_value(), OLD)
        self.assertEqual(other.locator("#who").inner_text(), "old-user")
        self.page.reload()
        self.ready("new-user")
        self.assertEqual({c[0] for c in self.calls}, {NEW})
        self.choose(OLD)
        self.ready("old-user")
        self.assertEqual(self.selector.input_value(), OLD)
        self.assertTrue(all(c[1] == "GET" for c in self.calls))

    def test_unpacked_panel_explains_site_limit_without_automatic_retry(self):
        self.page.goto(PANEL_URL)
        self.ready("old-user")
        self.calls.clear()
        self.status = 403
        self.selector.select_option(NEW)
        self.assertIn("解压试装", self.page.locator("#info").inner_text())
        self.page.locator('#confirm button[value="yes"]').click()
        self.page.get_by_text("试装版请切回 Railway 原站", exact=False).first.wait_for()
        self.assertEqual({c[0] for c in self.calls}, {NEW})

    def test_no_fallback_on_failure_or_sign_out(self):
        self.page.goto(PANEL_URL)
        self.ready("old-user")
        self.calls.clear()
        self.status = 503
        self.choose(NEW)
        self.page.get_by_text("fixture unavailable").first.wait_for()
        self.status = 401
        self.page.reload()
        self.page.get_by_role("button", name="打开钱包登录").click()
        self.assertEqual(self.page.evaluate("events"), [NEW + "/"])
        self.assertEqual({c[0] for c in self.calls}, {NEW})

    def test_invalid_or_unreadable_preference_cannot_select_account(self):
        self.page.goto(PANEL_URL)
        self.ready("old-user")
        self.calls.clear()
        self.page.evaluate("bad=>localStorage.panelOrigin=JSON.stringify({workbenchOrigin:bad})", NEW + ".invalid")
        self.page.reload()
        self.page.locator("#workbenchOrigin:enabled").wait_for()
        self.assertEqual(self.selector.input_value(), "")
        self.page.evaluate("sessionStorage.readError='1'")
        self.page.reload()
        self.page.locator("#workbenchOrigin:enabled").wait_for()
        self.assertEqual(self.selector.input_value(), "")
        self.assertEqual(self.calls, [])

    def test_draft_reuses_selected_host_only(self):
        self.page.goto(PANEL_URL)
        self.ready("old-user")
        self.choose(NEW)
        self.ready("new-user")
        self.page.evaluate("""([old,alias])=>window.openTabs=[
          {id:1,windowId:1,url:old+'/',active:true},
          {id:2,windowId:1,url:alias+'/',pendingUrl:old+'/'},
          {id:3,windowId:1,url:alias+'/'}
        ]""", [OLD, NEW])
        self.page.get_by_text("Draft", exact=True).click()
        self.page.wait_for_function("events.length===2")
        self.assertEqual(self.page.evaluate("events"), [
            [3, {"type": "open-pending-draft", "draftId": 17, "workbenchOrigin": NEW}], 3])

    def test_bridge_checks_origin_sender_and_unsaved_edits(self):
        for origin in (NEW, OLD, "http://127.0.0.1:8765", NEW + ".invalid"):
            with self.subTest(origin=origin):
                self.page.goto(origin + "/test-bridge")
                self.page.add_script_tag(path=PANEL / "bridge.js")
                if origin.endswith(".invalid"):
                    self.assertEqual(self.page.evaluate("typeof window.receive"), "undefined")
                    continue
                result = self.page.evaluate("""other=>{
                  const sender={id:chrome.runtime.id,url:chrome.runtime.getURL('panel.html')};
                  const check=(type,workbenchOrigin,from=sender)=>{
                    const msg={type,workbenchOrigin,draftId:17,csrf:'fixture'};
                    receive(msg,from,v=>events.push(v));
                  };
                  document.documentElement.dataset.sparkUnsaved='1';
                  for(const type of ['check-logout','wallet-logout','open-pending-draft']){
                    check(type,other);
                    check(type,undefined);
                    check(type,location.origin,{...sender,id:'foreign'});
                    check(type,location.origin,{...sender,url:location.href});
                  }
                  check('open-pending-draft',location.origin);
                  check('check-logout',location.origin);
                  return events;
                }""", NEW if origin == OLD else OLD)
                self.assertEqual(result, [{"blocked": True}, {"ok": True}] if origin in (NEW, OLD) else [])
        self.assertFalse(self.calls)
