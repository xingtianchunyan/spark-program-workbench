"""Offline checks for the isolated browser exercise. No external requests."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit
from zipfile import ZipFile

from tools import package_local_review_panel as demo


class LocalPanelTests(unittest.TestCase):
    def test_reproducible_local_package_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            built = Path(directory) / "local.zip"
            demo.build(built)
            self.assertEqual(built.read_bytes(), demo.TARGET.read_bytes())
        with ZipFile(demo.TARGET) as package:
            self.assertIsNone(package.testzip())
            manifest = json.loads(package.read("manifest.json"))
            self.assertIn("本地演示", manifest["name"])
            self.assertEqual(manifest["permissions"], ["sidePanel"])
            self.assertEqual(manifest["host_permissions"], ["http://127.0.0.1/*"])
            self.assertNotIn("content_scripts", manifest)
            self.assertIn("connect-src " + demo.BASE + ";", manifest["content_security_policy"]["extension_pages"])
            self.assertEqual({name for name in package.namelist() if name.endswith(".js")},
                             {"background.js","panel.js","meeting.js","host.js","proposal.js"})

    def test_refuse_normal_backend_and_host_on_synthetic_service(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        pw = self.enterContext(sync_playwright())
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(path).is_file():
            self.skipTest("Chromium required")
        browser = pw.chromium.launch(executable_path=path, headless=True)
        self.addCleanup(browser.close)
        archive = self.enterContext(ZipFile(demo.TARGET))
        manifest = json.loads(archive.read("manifest.json"))
        origin = "http://127.0.0.1:18764"
        context = browser.new_context(offline=True, service_workers="block", viewport={"width":320,"height":720})
        context.add_cookies([dict(name="unrelated", value="private", url=demo.BASE)])
        requests, errors, opened = [], [], []
        active, enabled = False, False
        member = "xingtianchunyan"
        project = dict(topic_id="590", number=1, title="Mock", bucket="in_progress",
                       execution=dict(scene="final", choices=["通过并结项","部分通过并结项"]))
        profile = dict(member=member, csrf_token="demo-test", week="2026-12-16",
                       projects=[project], can_vote=False, build_version="local")

        def serve(route):
            nonlocal active
            req = route.request
            url = urlsplit(req.url)
            if req.url.startswith(origin + "/"):
                name = url.path[1:]
                if name not in archive.namelist():
                    return route.abort()
                headers = {"content-security-policy": manifest["content_security_policy"]["extension_pages"]}
                mime = {"html":"text/html", "css":"text/css", "js":"text/javascript"}[name.split(".")[-1]]
                return route.fulfill(body=archive.read(name), content_type=mime,headers=headers)
            if not req.url.startswith(demo.BASE + "/api/"):
                errors.append(req.url)
                return route.abort()
            headers = {"access-control-allow-origin": origin, "access-control-allow-methods": "GET,POST,OPTIONS",
                       "access-control-allow-headers":"content-type,x-csrf-token,x-spark-demo"}
            if req.method == "OPTIONS":
                return route.fulfill(status=204,headers=headers)
            self.assertEqual(req.headers.get("x-spark-demo"), "1")
            self.assertNotIn("cookie", req.all_headers())
            body = req.post_data_json if req.post_data else None
            requests.append((url.path, body))
            if body:
                self.assertTrue(enabled)
                self.assertEqual(req.headers.get("x-csrf-token"), profile["csrf_token"])
            if url.path == "/api/review-panel":
                result = dict(profile, demo=enabled)
            elif url.path == "/api/live-meeting":
                if body and body["action"] == "start":
                    active = True
                result = dict(member=member, active=active, week=profile["week"])
                if active:
                    result.update(current=project, session_id="local", host=member, phase="discussion",
                                  queue=[project], index=0, revision=1,token="token", opinions=[],busy=[])
            elif url.path == "/api/meeting-items/opinions":
                result = dict(project, items=[], username=member, can_vote=False)
            elif url.path == "/api/drafts":
                result = dict(drafts=[])
            else:
                errors.append(url.path)
                return route.abort()
            return route.fulfill(json=result,headers=headers)

        context.route("**/*",serve)
        p = context.new_page()
        p.set_default_timeout(4000)
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.on("popup", lambda popup: opened.append(popup.url))
        p.goto(origin + "/panel.html")
        p.get_by_text("服务未标记为本地演示，已停止连接。").wait_for()
        self.assertEqual(requests, [("/api/review-panel",None)])
        self.assertTrue(p.locator("#room").is_hidden())
        enabled = True
        p.locator("#reload").click()
        p.get_by_role("button",name="主持会议").click()
        p.get_by_text("联络员留言").wait_for()
        self.assertEqual(p.locator(".execution select").input_value(), "final")
        p.locator("#advance").click()
        p.locator("dialog.host-dialog").wait_for()
        p.get_by_role("button", name="返回讨论").click()
        self.assertIn("本地演示",p.locator("aside").inner_text())
        self.assertFalse(opened)
        self.assertFalse(errors)
        self.assertEqual([body["action"] for _,body in requests if body and body["action"]!="heartbeat"], ["start"])

    @unittest.skipUnless(os.environ.get("SPARK_MEETING_DEMO"), "Set SPARK_MEETING_DEMO to tools/meeting_demo.py")
    def test_packaged_views_against_disposable_demo(self):
        import subprocess
        import sys
        from urllib.request import Request, urlopen
        from playwright.sync_api import sync_playwright

        server = subprocess.Popen([sys.executable,"-B",os.environ["SPARK_MEETING_DEMO"],"--no-browser"],
                                  stdout=subprocess.PIPE)
        def close():
            server.terminate()
            server.wait(timeout=5)
            server.stdout.close()
        self.addCleanup(close)
        self.assertIn(demo.BASE.encode(),server.stdout.readline())
        headers = {"Origin":"chrome-extension://"+"c"*32, "X-Spark-Demo":"1"}
        with urlopen(Request(demo.BASE+"/api/review-panel",headers=headers),timeout=5) as response:
            profile=json.load(response)
            self.assertIs(profile.get("demo"),True)
            self.assertIn("99100004",[p["topic_id"] for p in profile["detail_projects"]])
        pw = self.enterContext(sync_playwright())
        path = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        browser = pw.chromium.launch(executable_path=path, headless=True)
        self.addCleanup(browser.close)
        archive = self.enterContext(ZipFile(demo.TARGET))
        manifest = json.loads(archive.read("manifest.json"))
        origin = "http://127.0.0.1:18764"
        context = browser.new_context(offline=True,service_workers="block",viewport={"width":315,"height":660})
        errors, writes = [], []

        def serve(route):
            req = route.request
            url = urlsplit(req.url)
            if req.url.startswith(origin + "/"):
                name=url.path[1:]
                if name not in archive.namelist():
                    return route.abort()
                mime={"html":"text/html","js":"text/javascript","css":"text/css"}[name.split(".")[-1]]
                return route.fulfill(body=archive.read(name),content_type=mime,headers={
                    "content-security-policy":manifest["content_security_policy"]["extension_pages"]})
            if not req.url.startswith(demo.BASE + "/api/"):
                errors.append(req.url)
                return route.abort()
            cors = {"access-control-allow-origin":origin,"access-control-allow-methods":"GET,POST,OPTIONS",
                    "access-control-allow-headers":"content-type,x-spark-demo,x-csrf-token"}
            if req.method=="OPTIONS":
                return route.fulfill(status=204,headers=cors)
            self.assertEqual(req.headers.get("x-spark-demo"),"1")
            self.assertNotIn("cookie",req.all_headers())
            if req.method=="POST" and req.post_data_json["action"]!="heartbeat":
                writes.append(req.post_data_json["action"])
            h={**headers,"Content-Type":"application/json","X-CSRF-Token":req.headers.get("x-csrf-token","")}
            with urlopen(Request(req.url,headers=h,data=req.post_data_buffer),timeout=5) as response:
                self.assertEqual(response.headers.get("Access-Control-Allow-Origin"),headers["Origin"])
                return route.fulfill(body=response.read(),content_type="application/json",headers=cors)

        context.route("**/*",serve)
        p=context.new_page()
        p.set_default_timeout(4000)
        p.on("pageerror",lambda err:errors.append(str(err)))
        p.goto(origin+"/panel.html")
        p.locator("#proposalTab").click()
        p.locator("#proposalPicker").select_option("99100004")
        p.locator("#proposalBody h1").filter(has_text="Dawn").wait_for()
        self.assertEqual(writes,[])
        p.locator("#reviewTab").click()
        p.get_by_role("button",name="主持会议").click()
        first, second = profile["meeting_topics"][:2]
        titles = {p["topic_id"]:p["title"] for p in profile["detail_projects"]}
        p.locator("main h1").filter(has_text=titles[first]).wait_for()
        p.locator("#proposalTab").click()
        p.locator("#proposalBody h1").filter(has_text=titles[first]).wait_for()
        p.locator("#personalProposal").click()
        p.locator("#proposalPicker").select_option(second)
        p.locator("#proposalBody h1").filter(has_text=titles[second]).wait_for()
        self.assertIn("会议评审仍为 #"+first, p.locator("#proposalEditing").inner_text())
        self.assertTrue(p.locator("#proposalBody").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.locator("#reviewTab").click()
        p.locator("#advance").click()
        decision = {"99100001":"通过并结项", "99100002":"部分通过并结项",
                    "99100003":"通过评审", "99100004":"提醒更新"}[first]
        p.locator("select[name=decision]").select_option(decision)
        if first == "99100001":
            self.assertIn("400000 CKB",p.locator(".host-fields .accent").inner_text())
        if first == "99100002":
            p.locator(".host-fields [name=budget]").fill("20%")
        p.get_by_role("button",name="写入纪要并继续").click()
        p.locator("main h1").filter(has_text=titles[second]).wait_for()
        self.assertEqual(writes,["start","next"])
        self.assertFalse(errors)
