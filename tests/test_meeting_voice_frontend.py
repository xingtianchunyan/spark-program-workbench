"""Offline tests of card routing and speech capture, with no microphone or cloud requests."""
import os
from pathlib import Path
import re
import unittest
from urllib.parse import parse_qs, urlsplit


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
WEEK = "2026-12-16"
MEMBER = "zz_tovarishch"


class MeetingVoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        chromium = os.environ.get("SPARK_TEST_CHROMIUM", pw.chromium.executable_path)
        if not Path(chromium).is_file():
            raise unittest.SkipTest("Chromium required")
        cls.browser = pw.chromium.launch(executable_path=chromium, headless=True)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = page = self.browser.new_page(offline=True)
        self.addCleanup(page.close)
        self.calls, self.errors = [], []
        self.live = True
        self.saved = None
        page.on("pageerror", lambda err: self.errors.append(str(err)))
        page.set_default_timeout(4000)
        page.route("**/*", self.serve)
        page.goto("https://workbench.invalid/")
        js = (STATIC / "app.js").read_text("utf-8")
        page.add_script_tag(path=STATIC / "talk_brief.js")
        page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        page.evaluate("""([user,week])=>{
          state={session:{username:user,forum_username:user,role:'viewer'},records:[]};
          $('#view-overview').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          setMiFocus('detail');
          window.pick = (id,n=1)=>{
            SparkVoice.session({member:user, session_id:'test',week,active:true,phase:'discussion',
                current:{topic_id:id,number:n}});
            miDetailBody.replaceChildren();
            renderMeetingOpinions(miDetailBody,id,week);
          };
          window.track = {stop(){this.closed=true}};
          navigator.mediaDevices.getUserMedia = async()=>({getTracks:()=>[track],getAudioTracks:()=>[track]});
          window.AudioContext = class {
            constructor(){this.audioWorklet={addModule:async()=>{}}}
            createMediaStreamSource(){return {connect(){}}}
            async resume(){}
            async close(){}
          };
          window.AudioWorkletNode = class {
            constructor(){window.worklet=this; this.port={}}
            connect(){}
            disconnect(){}
          };
          window.pcm = (n, sample=12000)=>{
            for(let i=0;i<n;i++)worklet.port.onmessage({data:new Int16Array(640).fill(sample)});
          };
          window.SpeechRecognition = class {
            start(){window.recognizer=this;this.onstart()}
            stop(){this.onend()}
            say(text,final){
              const row=[{transcript:text}];row.isFinal=final;
              this.onresult({results:[row],resultIndex:0});
            }
          };
        }""", [MEMBER, WEEK])
        page.add_script_tag(path=STATIC / "meeting_voice.js")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if path == "/":
            html = (STATIC / "index.html").read_text("utf-8")
            return route.fulfill(body=re.sub(r"<script.*?</script>", "", html), content_type="text/html")
        if path.startswith("/static/") and path.endswith(".css"):
            return route.fulfill(path=STATIC / Path(path).name)
        if path == "/api/meeting-items/opinions":
            topic = parse_qs(url.query)["topic_id"][0]
            return route.fulfill(json=dict(topic_id=topic, number=1, week=WEEK, username=MEMBER, items=[],
                votes={}, can_vote=True, ballot_rules=dict(primary=["通过", "待定", "拒绝"], options={})))
        if path == "/api/voice/vocabulary":
            return route.fulfill(json=dict(terms=["CKB","Fiber"], corrections={"six k b":"CKB"}))
        if path == "/api/voice/polish":
            return route.fulfill(json=dict(text="建议先补充测试。"))
        if path == "/api/voice":
            if route.request.method == "GET":
                return route.fulfill(json=dict(provider="gemini", key_configured=True, live=self.live))
            data = route.request.post_data_json
            self.calls.append(data)
            action = data["action"]
            if action == "start":
                return route.fulfill(json=dict(stream_id=data["topic_id"]))
            if action == "chunk":
                return route.fulfill(json=dict(finals=[],interim="这个 PR 还没"))
            if action == "finish":
                return route.fulfill(json=dict(closed=True, finals=[dict(id=1,text="这个 PR 还没 merge，先别打款。")]))
        if path == "/api/drafts/comment":
            self.saved = route.request.post_data_json
            return route.fulfill(status=409,json=dict(error="测试中，不保存"))
        return route.fulfill(json=dict(records=[],drafts=[]))

    def select(self, topic):
        self.page.evaluate("id=>pick(id)", topic)
        self.page.locator(".sv-mic:enabled").wait_for()

    def assert_control_contrast(self, controls):
        # Check rendered text against the nearest painted surface, including
        # transparent buttons and the stylesheet copied into the floating card.
        colors = controls.evaluate_all("""els => els.map(el => {
            let surface = el;
            while (getComputedStyle(surface).backgroundColor === 'rgba(0, 0, 0, 0)')
                surface = surface.parentElement;
            const text = getComputedStyle(el, el.matches(':placeholder-shown') ? '::placeholder' : null);
            return [el.placeholder || el.innerText, text.webkitTextFillColor,
                    getComputedStyle(surface).backgroundColor];
        })""")
        self.assertTrue(colors)

        def luminance(rgb):
            self.assertTrue(rgb.startswith("rgb("), rgb)
            channels = (int(v) / 255 for v in re.findall(r"\d+", rgb))
            r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        for label, ink, surface in colors:
            with self.subTest(control=label, text=ink, background=surface):
                low, high = sorted((luminance(ink), luminance(surface)))
                self.assertGreaterEqual((high + 0.05) / (low + 0.05), 4.5)

    def test_key_help_only_when_server_reports_no_key(self):
        p = self.page
        p.route("**/api/voice", lambda route: route.fulfill(json=dict(
            provider="gemini", key_configured=False, live=False, reason="未配置 Gemini 转写密钥")))
        self.select("100")
        p.locator(".sv-toggle").click()
        help_box = p.locator(".sv-key-help")
        help_box.locator("summary").click()
        self.assertEqual(help_box.get_by_role("link", name="Google AI Studio").get_attribute("href"),
                         "https://aistudio.google.com/apikey")
        self.assertIn("SPARK_GEMINI_TRANSCRIBE_KEY", help_box.inner_text())
        self.assertNotIn("录音转写", help_box.inner_text())
        self.assertEqual(help_box.locator("input,textarea").count(), 0)
        self.assertEqual(p.locator('.sv-engine option[value="gemini"]:disabled').count(), 1)
        self.assertNotEqual(p.locator('.sv-engine').input_value(), "gemini")
        self.assertFalse(p.evaluate("!!window.worklet"))
        self.assertEqual(self.calls, [])

    def test_mic_off_by_default_and_late_final_staged_for_original_card(self):
        p = self.page
        self.select("100")
        self.assertTrue(p.locator(".sv-key-help").evaluate("e=>e.hidden"))
        self.assertEqual(self.calls, [])
        p.locator(".sv-mic").click()
        p.locator(".sv-cancel").click()
        self.assertFalse(p.evaluate("!!window.worklet"))
        p.locator(".mi-own-opinion").fill("我先写一句。")
        p.locator(".sv-mic").click()
        p.locator(".sv-begin").click()
        p.wait_for_function("!!window.worklet?.port.onmessage")
        p.evaluate("pcm(20,0)")
        self.assertEqual(self.calls, [])
        p.evaluate("pcm(12)")
        p.locator(".sv-preview").wait_for()
        self.assertTrue(p.evaluate("SparkVoice.busy()"))
        self.select("101")
        p.wait_for_function("!SparkVoice.busy()")
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "")
        p.wait_for_function("document.querySelector('.spark-voice').dataset.state==='on'")
        p.evaluate("pcm(12)")
        p.locator(".sv-preview").wait_for()
        p.locator(".sv-stop").click()
        p.wait_for_function("!SparkVoice.busy()")
        self.assertTrue(p.evaluate("track.closed"))
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "这个 PR 还没 merge，先别打款。")
        self.select("100")
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "我先写一句。\n这个 PR 还没 merge，先别打款。")
        self.assertEqual([c["topic_id"] for c in self.calls if c["action"]=="start"], ["100","101"])

    def test_interim_correction_protects_manual_edits_and_polish_is_opt_in(self):
        self.live = False
        p = self.page
        self.select("101")
        p.locator(".sv-mic").click()
        p.locator(".sv-begin").click()
        p.wait_for_function("document.querySelector('.sv-count').textContent.includes('2')")
        p.evaluate("recognizer.say('six k b',false)")
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "")
        p.locator(".mi-own-opinion").fill("人工意见")
        p.evaluate("recognizer.say('six k b 先等 integration test。',true)")
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "人工意见\nCKB 先等 integration test。")
        p.locator(".sv-stop").click()
        p.locator(".sv-history").click()
        self.assertIn("six k b",p.locator(".sv-original").inner_text())
        p.locator(".sv-polish").click()
        p.locator(".sv-begin").click()
        p.locator(".sv-accept").wait_for()
        p.locator(".mi-own-opinion").fill("我改口了。")
        p.locator(".sv-accept").click()
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "我改口了。")
        p.locator(".sv-polish").click()
        p.locator(".sv-begin").click()
        p.locator(".sv-accept").click()
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "建议先补充测试。")
        self.assertEqual(self.calls, [])

    def test_draft_comment_range_and_explicit_submit(self):
        self.live = False
        p = self.page
        text = "Hi 🌱,\n\nPlease send a demo.\n\nThanks."
        draft = dict(id=123, topic_id="123", title="Demo", revision="r1", viewer_status="pending",
                     draft_content=text, reply_week=WEEK, round_number=1, history=[], reviewers=[],
                     other_reviews=[], approvals=[], comments=[])
        p.evaluate("""d=>{
          $('#view-meeting-items').classList.remove('active');
          $('#view-review').classList.add('active');
          reviewList=[d];
          applyReviewDocument(d);
        }""", draft)
        p.locator(".sv-paragraph").nth(1).click()
        self.assert_control_contrast(p.locator("#reviewCommentDialog button:visible"))
        p.locator(".sv-begin").click()
        p.wait_for_function("!!window.recognizer")
        p.evaluate("recognizer.say('删除这段。',true)")
        self.assertEqual(p.locator('#reviewCommentQuote').text_content(),"Please send a demo.")
        self.assertEqual(p.locator('#reviewCommentText').input_value(),"删除这段。")
        self.assertIsNone(self.saved)
        p.locator("#reviewCommentForm [type=submit]").click()
        p.wait_for_function("document.querySelector('#reviewCommentError').textContent.length>0")
        note = self.saved
        self.assertEqual(text[note["start"]:note["end"]], "Please send a demo.")
        self.assertEqual(note["kind"], "rewrite")
        p.once("dialog", lambda dialog: dialog.accept())
        p.locator("#reviewCommentCancel").click()
        p.locator("#sv-review").click()
        self.assertEqual(p.locator('#reviewCommentQuote').text_content(),text)
        p.locator("#reviewCommentCancel").click()
        p.locator("#reviewEditMode").click()
        p.locator("#reviewDraft").evaluate("""el=>{
          const i=el.value.indexOf('demo');el.setSelectionRange(i,i+4);
        }""")
        p.locator("#sv-review").click()
        self.assertEqual(p.locator('#reviewCommentQuote').text_content(),"demo")

    def test_minutes_do_not_mount_voice_or_require_audio_upload_controls(self):
        p = self.page
        p.evaluate("""()=>{
          $('#view-meeting-items').classList.remove('active');
          $('#view-meetings').classList.add('active');
          renderMeetings();
        }""")
        minutes = p.locator("#view-meetings")
        self.assertTrue(minutes.is_visible())
        self.assertEqual(minutes.locator(".asr-panel, #sv-file, .spark-voice, input[accept*='audio']").count(), 0)
        self.assertFalse(p.evaluate("!!window.worklet || !!window.recognizer || SparkVoice.busy()"))
        self.assertEqual(self.calls, [])

    def test_configured_key_with_unavailable_live_transport_does_not_prompt_for_key(self):
        p = self.page
        p.route("**/api/voice", lambda route: route.fulfill(json=dict(
            provider="gemini", key_configured=True, live=False, reason="缺少 websockets 依赖")))
        self.select("100")
        p.locator(".sv-toggle").click()
        self.assertTrue(p.locator(".sv-key-help").is_hidden())
        self.assertIn("缺少 websockets", p.locator(".sv-reason").inner_text())
        self.assertEqual(p.locator(".sv-engine").input_value(), "browser")

    def test_docked_floating_card_and_manual_windows_fallback(self):
        self.live = False
        p = self.page
        # Simulate unsupported browsers before the controller initializes.
        p.reload()
        js = (STATIC / "app.js").read_text("utf-8")
        p.add_script_tag(path=STATIC / "talk_brief.js")
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        p.evaluate("""()=>{
          window.SpeechRecognition=window.webkitSpeechRecognition=undefined;
          state={session:{username:'zz_tovarishch',role:'viewer'},records:[]};
          document.querySelector('#view-meeting-items').classList.add('active');
          setMiFocus('detail');
        }""")
        p.add_script_tag(path=STATIC / "meeting_voice.js")
        p.evaluate("()=>renderMeetingOpinions(miDetailBody,'100','2026-12-16')")
        with p.expect_popup() as window:
            p.evaluate("""async()=>{miPreferPictureInPicture=false;await openMiDetailWindow()}""")
        floating = window.value
        floating.set_viewport_size({"width":340,"height":600})
        floating.locator(".sv-mic:enabled").click()
        self.assertTrue(floating.locator(".mi-own-opinion").evaluate("el=>el === document.activeElement"))
        self.assertIn("Win + H", floating.locator(".sv-status").inner_text())
        self.assertTrue(floating.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.assertEqual(self.calls, [])
        floating.close()

    def test_detached_capture_and_pause_without_losing_final(self):
        p = self.page
        self.select("100")
        with p.expect_popup() as window:
            p.evaluate("""async()=>{miPreferPictureInPicture=false;await openMiDetailWindow()}""")
        floating = window.value
        floating.set_viewport_size({"width":350,"height":570})
        floating.locator(".sv-mic").click()
        floating.locator(".sv-begin").click()
        p.wait_for_function("!!window.worklet?.port.onmessage")
        p.evaluate("pcm(12)")
        floating.locator(".sv-preview").wait_for()
        self.assert_control_contrast(floating.locator(".spark-voice button:visible, .sv-status:visible"))
        floating.locator(".sv-mic").click()
        p.wait_for_function("!SparkVoice.busy()")
        self.assertTrue(p.evaluate("track.closed"))
        self.assertEqual(floating.locator(".mi-own-opinion").input_value(), "这个 PR 还没 merge，先别打款。")
        self.assertTrue(floating.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        floating.close()

    def test_voice_confirmations_and_polish_preview_contrast_in_card_and_popup(self):
        self.select("100")
        card = self.page
        for detached in (False, True):
            if detached:
                with self.page.expect_popup() as window:
                    self.page.evaluate("async()=>{miPreferPictureInPicture=false;await openMiDetailWindow()}")
                card = window.value
                card.set_viewport_size(dict(width=440, height=680))
            else:
                card.locator(".sv-toggle").click()
                card.locator(".sv-count").click()
                self.assert_control_contrast(card.locator(".sv-settings input:placeholder-shown"))
            controls = card.locator("#miDetail button:visible, #miDetail [role=status]:visible")
            card.locator(".sv-mic").click()
            card.locator(".sv-begin").wait_for()
            self.assert_control_contrast(controls)
            card.locator(".sv-cancel").click()
            card.locator(".mi-own-opinion").fill("同意，请先提供测试。")
            card.locator(".sv-polish").click()
            self.assert_control_contrast(controls)
            card.locator(".sv-begin").click()
            card.locator(".sv-accept").hover()
            self.assert_control_contrast(controls)
            card.locator(".sv-dismiss").click()
        card.close()

    def test_quota_failure_does_not_upload_to_another_engine(self):
        p = self.page
        self.select("100")
        def reject(route):
            route.fulfill(status=400, json={"error":"Gemini 转写额度不足"})
        p.route("**/api/voice",reject)
        p.locator(".sv-mic").click()
        p.locator(".sv-begin").click()
        p.wait_for_function("!!window.worklet?.port.onmessage")
        p.evaluate("pcm(12)")
        p.wait_for_function("!SparkVoice.busy()")
        self.assertTrue(p.evaluate("track.closed"))
        self.assertFalse(p.evaluate("!!window.recognizer"))
        self.assertIn("额度不足",p.locator(".sv-status").inner_text())
        self.assertEqual(p.locator(".mi-own-opinion").input_value(),"")
