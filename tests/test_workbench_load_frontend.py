from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class WorkbenchInitialLoadTests(unittest.TestCase):
    def test_transient_failure_retries_and_persistent_failure_stops(self):
        node = shutil.which("node") or shutil.which("node.cmd")
        if node is None:
            self.skipTest("Node.js is required for the frontend load test")
        app_js = Path(__file__).resolve().parents[1] / "spark_web" / "static" / "app.js"
        script = r"""
const fs = require('fs');
const source = fs.readFileSync(process.argv[2], 'utf8');
const start = source.indexOf('async function loadInitialWorkbench(');
const end = source.indexOf('\nloadInitialWorkbench()', start);
if (start < 0 || end < 0) {
  console.error('首次工作台加载缺少自动重试函数');
  process.exit(1);
}
eval(source.slice(start, end));
(async () => {
  let attempts = 0;
  const delays = [], statuses = [];
  await loadInitialWorkbench(async () => {
    attempts++;
    if (attempts < 3) throw new Error('temporary network failure');
  }, async ms => delays.push(ms), text => statuses.push(text));
  if (attempts !== 3) throw new Error(`临时故障后应成功于第 3 次，实际 ${attempts}`);
  if (JSON.stringify(delays) !== '[1000,2000]') throw new Error(`退避间隔错误：${delays}`);
  if (statuses.length !== 2 || !statuses.every(x => x.includes('重试'))) {
    throw new Error(`重试状态提示缺失：${statuses}`);
  }

  attempts = 0;
  let finalError = null;
  try {
    await loadInitialWorkbench(async () => {
      attempts++;
      throw new Error('persistent failure');
    }, async () => {}, text => statuses.push(text));
  } catch (error) { finalError = error; }
  if (!finalError || finalError.message !== 'persistent failure') throw new Error('最终错误未向上传递');
  if (attempts !== 3) throw new Error(`持续故障应停止于第 3 次，实际 ${attempts}`);
  if (!statuses.at(-1).includes('刷新')) throw new Error('持续故障后缺少人工刷新提示');

  attempts = 0;
  try {
    await loadInitialWorkbench(async () => {
      attempts++;
      throw new Error('已取消登录');
    }, async () => { throw new Error('取消登录后不应等待重试'); }, text => statuses.push(text));
  } catch (error) { finalError = error; }
  if (attempts !== 1) throw new Error(`取消登录不应重试，实际调用 ${attempts} 次`);
  attempts = 0;
  try {
    await loadInitialWorkbench(async () => {
      attempts++;
      throw Object.assign(new Error('请从备份恢复'), {recoveryRequired: true});
    }, async () => { throw new Error('数据损坏不应重试'); }, text => statuses.push(text));
  } catch (error) { finalError = error; }
  if (attempts !== 1 || !finalError.recoveryRequired || statuses.at(-1) !== '数据需恢复') {
    throw new Error('数据损坏时应直接显示恢复提示');
  }
  console.log('transient retry and bounded failure: OK');
})().catch(error => { console.error(error.stack || error); process.exit(1); });
"""
        with tempfile.TemporaryDirectory() as tmp:
            runner = Path(tmp) / "workbench-load-test.js"
            runner.write_text(script, encoding="utf-8")
            result = subprocess.run(
                [node, str(runner), str(app_js)],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class WorkbenchSessionTests(unittest.TestCase):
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
        static = Path(__file__).resolve().parents[1] / "spark_web" / "static"
        p = self.p = self.browser.new_page(offline=True)
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        html = (static / "index.html").read_text("utf-8")
        p.route("**/*", lambda route: route.fulfill(json={}))
        p.route("https://workbench.invalid/", lambda route: route.fulfill(
            body=re.sub(r"<script.*?</script>", "", html), content_type="text/html"))
        p.goto("https://workbench.invalid/")
        p.add_script_tag(path=static / "talk_brief.js")
        p.add_script_tag(path=static / "forum_scan.js")
        js = (static / "app.js").read_text("utf-8")
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        p.evaluate("""() => {
          render=loadForumSettings=loadReviewBadge=()=>{};
          state={config:{team_mode:true},session:{username:'alice',forum_username:'member-a'}};
          csrf='old';
        }""")

    def test_local_mode_can_change_the_bound_talk_name(self):
        p = self.p
        p.route("**/api/workbench", lambda route: route.fulfill(json={
            "config": {"team_mode": False}, "session": {"username": "local-admin", "forum_username": "member-b"}}))
        p.evaluate("""() => {
          state.config.team_mode=false;
          state.session.username='local-admin';
          $('#settingTalkUsername').value='member-b';
          return $('#saveForumSettings').onclick();
        }""")
        self.assertEqual(p.evaluate("state.session.forum_username"), "member-b")

    def test_account_switch_shows_an_error_and_keeps_unsaved_edits(self):
        p = self.p
        p.route("**/api/workbench", lambda route: route.fulfill(json={
            "config": {"team_mode": True}, "session": {"username": "bob", "csrf_token": "new"}}))
        p.evaluate("""() => {
          state.can_confirm_week=true;state.session.role='operator';
          currentMeeting='1'; window.confirm=()=>true;
          $('#meetingEditor').sourceRevision='revision-A';
          $('#toneContent').value='Unsaved text';
          $('#resolutionPreview').textContent='Draft preview';
        }""")
        for button, path in [("saveTone", "/api/tone"), ("saveCharacters", "/api/legacy/section"),
                             ("deleteMeeting", "/api/meetings/1"), ("refreshDraftPage", None)]:
            with self.subTest(button=button):
                if path:
                    p.route("**" + path, lambda route: route.fulfill(status=403, json={"error": "CSRF"}))
                p.evaluate("id => { $('#toast').hidden=true; return $('#'+id).onclick() }", button)
                self.assertTrue(p.locator("#toast").is_visible())
                self.assertIn("身份", p.locator("#toast").inner_text())
                self.assertEqual(p.evaluate("[state.session.username,csrf]"), ["alice", "old"])
                self.assertEqual(p.locator("#toneContent").input_value(), "Unsaved text")
                self.assertEqual(p.locator("#resolutionPreview").text_content(), "Draft preview")

    def test_identity_error_on_delete_preserves_the_original_meeting_revision(self):
        p, requests = self.p, []
        p.evaluate("""() => {
          state.can_confirm_week=true;state.session.role='operator';
          currentMeeting='1'; window.confirm=()=>true;
          $('#meetingEditor').sourceRevision='revision-A';
        }""")
        def reject(route):
            requests.append((route.request.method, route.request.headers.get("if-match")))
            route.fulfill(status=403, json={"error": "CSRF"})

        p.route("**/api/meetings/1", reject)
        p.route("**/api/workbench", lambda route: route.fulfill(json={
            "config": {"team_mode": True},
            "session": {"username": "alice", "forum_username": "member-a", "csrf_token": "new",
                        "draft_identity": {"account": "different-signer"}}}))
        p.evaluate("$('#deleteMeeting').onclick()")
        self.assertEqual(requests, [("DELETE", '"revision-A"')])
        self.assertIn("身份", p.locator("#toast").inner_text())
        self.assertEqual(p.evaluate("[currentMeeting,originalMeetingRevision(),csrf]"), ["1", "revision-A", "old"])
        self.assertTrue(p.evaluate("load().then(()=>false,e=>e.sessionChanged)"))
        self.assertEqual(p.evaluate("csrf"), "old")

    def test_pending_refresh_does_not_clear_a_draft_batch_started_in_the_meantime(self):
        self.assertTrue(self.p.evaluate("""async () => {
          meetingDraftPlan={items:[]};
          let finish;
          load=()=>new Promise(resolve=>finish=resolve);
          const refresh=$('#refreshDraftPage').onclick();
          meetingDraftBusy=true;
          finish();
          await refresh;
          return Boolean(meetingDraftPlan);
        }"""))

    def test_saved_toggle_survives_a_failed_refresh(self):
        p = self.p
        p.route("**/api/tasks/1/toggle", lambda route: route.fulfill(json={"ok": True}))
        p.route("**/api/workbench", lambda route: route.fulfill(status=503, json={"error": "busy"}))
        result = p.evaluate("""async () => {
          state.tasks=[{id:1,done:false}];
          const box={dataset:{id:'1'},checked:true};
          await toggleTask(box);
          return [box.checked,state.tasks[0].done];
        }""")
        self.assertEqual(result, [True, True])
        self.assertIn("busy", p.locator("#toast").inner_text())

    def test_refresh_recovers_a_missing_initial_session_before_syncing(self):
        p, tokens = self.p, []

        def sync(route):
            tokens.append(route.request.headers.get("x-csrf-token"))
            if not tokens[-1]:
                return route.fulfill(status=403, json={"error": "CSRF"})
            return route.fulfill(json={"ok": True})

        p.route("**/api/refresh", sync)
        for role in ("operator", "viewer", "guest"):
            with self.subTest(role=role):
                tokens.clear()
                session = {"username": "alice", "role": role, "csrf_token": "new"}
                p.route("**/api/workbench", lambda route: route.fulfill(json={
                    "config": {"team_mode": True}, "session": session}))
                p.evaluate("() => { state=null; csrf=''; return $('#refresh').onclick() }")
                self.assertEqual(p.evaluate("state.session.role"), role)
                self.assertEqual(tokens, ["new"] if role == "operator" else [])
                if role == "operator":
                    self.assertIn("论坛扫描完成", p.locator("#toast").inner_text())

    def test_failed_scan_bootstrap_still_allows_recovery_and_checks_the_loaded_version(self):
        p, scans = self.p, []
        def scan(route):
            scans.append(route.request.url)
            route.fulfill(json={})

        p.route("**/api/refresh", scan)
        p.route("**/api/timeline/refresh", scan)
        p.route("**/api/workbench", lambda route: route.fulfill(
            status=503, json={"error": "fixture", "recovery_required": True}))
        p.evaluate("() => { state=null; csrf=''; return $('#refresh').onclick() }")
        self.assertTrue(p.locator("#refresh").is_enabled())
        self.assertTrue(p.evaluate("load().then(()=>false,e=>e.recoveryRequired)"))
        p.route("**/api/workbench", lambda route: route.fulfill(json={
            "config": {"team_mode": True, "version": "old"},
            "session": {"username": "alice", "role": "operator", "csrf_token": "new"}}))
        p.evaluate("Promise.all([ForumScan.run(false),ForumScan.run(true)])")
        self.assertIn("版本不同", p.locator("#toast").inner_text())
        self.assertEqual(scans, [])


if __name__ == "__main__":
    unittest.main()
