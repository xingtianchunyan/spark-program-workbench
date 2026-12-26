"""Offline regression checks for keeping a voice separate from the session signer."""
from pathlib import Path
import os
import re
import tempfile
import unittest

from spark_web import drafting_characters
from spark_web.storage import Store


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"


class DraftChoices(unittest.TestCase):
    def test_choices_only_expose_signing_metadata_for_signed_replies(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "review.db")
            week = "2026-12-16"
            signer = drafting_characters.identity("hanssen")
            for kind in ("reply", "report"):
                context = dict(kind=kind, signer=signer, style_character="zz_tovarishch",
                               materials={"supplement": "PRIVATE_NOTE"})
                store.save_review_draft("101", "Alpha", "", kind, "Original",
                                        basis={"draft_context": context}, reply_week=week)
            reply, report = store.draft_generation_choices("101", week, "other")
            self.assertEqual(reply["signer"], {"account": "hanssen", "name": "Hanssen"})
            self.assertNotIn("PRIVATE_NOTE", str(reply))
            self.assertNotIn("signer", report)


class RewriteFrontend(unittest.TestCase):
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
        p = self.p = self.browser.new_page(offline=True)
        self.addCleanup(p.close)
        p.set_default_timeout(3000)
        html = (STATIC / "index.html").read_text("utf-8")
        p.route("**/*", lambda route: route.fulfill(json={}))
        p.route("https://workbench.invalid/", lambda route: route.fulfill(
            body=re.sub(r"<script.*?</script>", "", html), content_type="text/html"))
        p.goto("https://workbench.invalid/")
        p.add_script_tag(path=STATIC / "talk_brief.js")
        js = (STATIC / "app.js").read_text("utf-8")
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        p.evaluate("""() => {
          state={session:{draft_identity:{name:'Hanssen',account:'hanssen',character_id:'Hanssen'}},
                 characters:[{id:'Hanssen',enabled:true},{id:'zz_tovarishch',enabled:true}]};
          const context={signer:{account:'xingtianchunyan',name:'xingtian',character_id:'xingtianchunyan'},
              style_character:'zz_tovarishch',style_manual:true,
              writing:{role:'zz_tovarishch',mode:'edit',manual:true,base:'hanssen',candidates:['hanssen'],
                invitation_source:'决议备注未授权',outcome:'拒绝',votes:{},warnings:[],reference:[],excluded:[]}};
          reviewQueueMode='pending';
          reviewDocument={id:8,reply_number:2,revision:'v3',topic_id:'101',reply_week:'2026-12-16',
              draft_content:'Original',template:'立项 · 拒绝',basis:{draft_context:context}};
          reviewEditor().value='Original';
          window.accept=true; window.calls=[]; window.prompts=[];
          window.confirm=message=>{prompts.push(message);return accept};
          requestReplyDraft=async data=>{calls.push(data);return null};
          reviewControls=()=>{};
          window.panel=writingDetails(reviewDocument,context);
          window.runRewrite=()=>panel.querySelector('button').onclick();
        }""")

    def test_original_minutes_clear_permission_when_round_topic_or_decision_changes(self):
        p = self.p
        p.add_script_tag(path=STATIC / "minutes_table.js")
        p.evaluate("""() => {
          window.draw=policy=>renderResolutionRows({resolutions:[{decision:'拒绝',weekly_phase:'pre_review',
            main_post_url:'https://talk.nervos.org/t/101',round:'1',...policy}]});
          window.readPolicy=()=>readResolution(document.querySelector('.res-row')).resubmission;
          draw({});
        }""")
        self.assertIsNone(p.evaluate("readPolicy()"))
        for field, value in (("round", "2"), ("main", "https://talk.nervos.org/t/102"), ("decision", "通过")):
            with self.subTest(field=field):
                p.evaluate("draw({resubmission:'allow'})")
                self.assertEqual(p.evaluate("readPolicy()"), "allow")
                control = p.locator(".res-" + field)
                previous = control.input_value()
                for changed in (value, previous):
                    if field == "decision":
                        control.select_option(changed)
                    else:
                        control.fill(changed)
                        control.blur()
                self.assertEqual(p.evaluate("readPolicy()"), "unspecified")

    def test_rewrite_preserves_explicit_voice_and_confirms_signer_change(self):
        p = self.p
        p.evaluate("accept=false; runRewrite()")
        self.assertEqual(p.evaluate("calls"), [])
        p.evaluate("accept=true; runRewrite()")
        data = p.evaluate("calls[0]")
        self.assertEqual(data["character"], "zz_tovarishch")
        self.assertEqual((data["writing_base"], data["target_id"], data["target_revision"]), ("hanssen", 8, "v3"))
        self.assertNotIn("forum_username", data)
        for name in ("xingtian", "Hanssen", "zz_tovarishch", "归档"):
            self.assertIn(name, p.evaluate("prompts[0]"))
        self.assertIn("决议备注未授权", p.evaluate("panel.textContent"))
        p.evaluate("reviewDocument.published_post_id=19; runRewrite()")
        self.assertEqual(len(p.evaluate("calls")), 1)

    def test_independent_review_rewrite_retains_target_without_opinion_matching(self):
        p = self.p
        p.evaluate("""()=>{
          reviewDocument.basis.standalone=true;
          reviewDocument.basis.draft_context.draft_situation={
            request:{source:'委员指定',ids:['progress']},conclusion:{source:'委员指定',id:'respond'}};
          return runRewrite();
        }""")
        data, = p.evaluate("calls")
        self.assertTrue(data["standalone"])
        self.assertEqual((data["target_id"],data["target_revision"]), (8,"v3"))
        self.assertEqual((data["draft_matter"],data["draft_outcome"]), ("progress","respond"))
        for key in ("opinion_week","opinion_fingerprint","manual_destination","replace_body_only"):
            self.assertNotIn(key, data)

    def test_legacy_voice_and_explicit_fallback(self):
        p = self.p
        p.evaluate("delete reviewDocument.basis.draft_context.style_manual; runRewrite()")
        self.assertEqual(p.evaluate("calls[0].character"), "zz_tovarishch")
        p.evaluate("state.characters[1].enabled=false; runRewrite()")
        self.assertEqual(p.evaluate("calls[1].character"), "")
        self.assertIn("停用", p.evaluate("prompts[1]"))
        p.evaluate("state.characters[1].enabled=true; reviewDocument.basis.draft_context.style_manual=false; runRewrite()")
        self.assertEqual(p.evaluate("calls[2].character"), "")

    def test_cross_signer_choice_can_be_cancelled_or_replaced(self):
        p = self.p
        p.evaluate("""() => {
          api=async()=>({week:'2026-12-16',drafts:[{id:8,reply_number:2,revision:'v3',
            signer:{name:'xingtian',account:'xingtianchunyan'}}]});
          accept=false;
          window.choice=chooseDraftGeneration({character:'zz_tovarishch'});
        }""")
        box = p.locator("dialog[open]")
        self.assertIn("xingtian", box.locator("option[value='8']").text_content())
        box.locator("[type=submit]").click()
        self.assertTrue(box.is_visible())
        self.assertIn("Hanssen", p.evaluate("prompts[0]"))
        p.evaluate("accept=true")
        box.locator("[type=submit]").click()
        self.assertEqual(p.evaluate("choice"), {"target_id": 8, "target_revision": "v3"})

    def test_session_renewal_checks_login_and_forum_binding_before_retrying_writes(self):
        p = self.p
        original = dict(username="alice", forum_username="member-a", csrf_token="old")
        for method, path, changes, expected in [
            ("POST", "/api/drafts/edit", {"username": "bob"}, ["old"]),
            ("POST", "/api/drafts/reviewed", {"username": "bob"}, ["old"]),
            ("POST", "/api/drafts/reviewed", {"draft_identity": {"account": "other"}}, ["old"]),
            ("DELETE", "/api/drafts/8", {"forum_username": "member-b"}, ["old"]),
            ("POST", "/api/drafts/approve", {"username": None}, ["old"]),
            ("POST", "/api/drafts/approve", {"csrf_token": ""}, ["old"]),
            ("POST", "/api/drafts/approve", {"csrf_token": "  "}, ["old"]),
            ("POST", "/api/drafts/reviewed", {"forum_username": "@Member-A"}, ["old", "new"]),
        ]:
            with self.subTest(method=method, changes=changes):
                p.evaluate("session => { state.session=session; csrf=session.csrf_token }", original)
                tokens = []

                def submit(route):
                    tokens.append(route.request.headers["x-csrf-token"])
                    if len(tokens) == 1:
                        return route.fulfill(status=403, json={"error": "CSRF"})
                    return route.fulfill(json={"ok": True})

                fresh = {**original, "csrf_token": "new", **changes}
                p.route("**" + path, submit)
                p.route("**/api/workbench", lambda route: route.fulfill(json={"session": fresh}))
                result = p.evaluate("""([path,method]) => api(path,{method,body:'{}'})
                    .then(r => r.ok, error => error.message)""", [path, method])
                self.assertEqual(tokens, expected)
                if len(expected) == 1:
                    self.assertIn("会话" if "csrf_token" in changes else "身份", result)
                    if path == "/api/drafts/edit":
                        self.assertIn("修改仍在编辑器中", result)
                    self.assertEqual(p.evaluate("[state.session, csrf]"), [original, "old"])
                else:
                    self.assertIs(result, True)

    def test_session_renewal_only_retries_draft_for_same_signer(self):
        p = self.p
        p.evaluate("state.session.username='alice'; state.session.forum_username='member-a'")
        for account, count in [("zz_tovarishch", 1), ("hanssen", 2)]:
            requests = []
            def submit(route):
                requests.append(route.request.post_data_json)
                if len(requests) == 1:
                    return route.fulfill(status=403, json={"error": "CSRF"})
                return route.fulfill(json={"ok": True})
            p.route("**/api/ai/draft", submit)
            p.route("**/api/workbench", lambda route: route.fulfill(
                json={"session": {"username": "alice", "forum_username": "member-a",
                                  "csrf_token": "new", "draft_identity": {"account": account}}}))
            result = p.evaluate("""() => api('/api/ai/draft',{method:'POST',body:'{}'})
                          .then(()=>true, e=>e.message)""")
            self.assertEqual(len(requests), count)
            if count == 1:
                self.assertIn("身份", result)
            else:
                self.assertIs(result, True)
