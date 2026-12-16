"""Offline tests of the panel's microphone switch and session boundaries."""
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import unittest
from urllib.parse import urlsplit


PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"


class PanelVoiceTests(unittest.TestCase):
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
        self.errors = []
        self.p = p = self.browser.new_page(offline=True,viewport={"width":320,"height":780})
        self.addCleanup(p.close)
        p.set_default_timeout(3500)
        p.on("pageerror", lambda e: self.errors.append(str(e)))

        def serve(route):
            name = urlsplit(route.request.url).path[1:]
            if not name:
                return route.fulfill(content_type="text/html", body="""
                    <!doctype html><html lang="zh-CN"><meta charset="utf-8">
                    <link rel="stylesheet" href="panel.css"><link rel="stylesheet" href="voice.css">
                    <script src="voice.js" defer></script><body><main></main></body></html>""")
            if name not in {"panel.css","voice.css","voice.js","voice-worklet.js"}:
                return route.abort()
            return route.fulfill(path=PANEL/name)

        p.route("**/*",serve)
        p.add_init_script("""
          window.calls = []; window.inputs = []; window.flags = []; window.starts = 0;
          window.unwritten = [];
          window.live = true; window.tracks = [];
          window.api = async (path, body) => {
            if (body) calls.push([path,body]);
            if (path.startsWith('voice/vocabulary?topic_id=')) return {corrections:{'six k b':'CKB'}};
            if (path === 'voice/polish') return {text:'整理后的意见。'};
            if (path !== 'voice') throw Error('Unexpected path '+path);
            if (!body) return {live};
            if (body.action === 'start') return {stream_id:body.topic_id};
            if (body.action === 'chunk') {
              if (window.rejectChunk) throw new Error('额度不足');
              return {interim:'初稿'};
            }
            if (body.action === 'finish') {
              if (window.waitFinish) await new Promise(resolve => window.flush = resolve);
              return {closed:true,finals:[{id:1,text:body.stream_id+' 项目 six k b 的 PR'}]};
            }
          };
          window.RealAudio = window.AudioContext;
          window.RealNode = window.AudioWorkletNode;
          window.AudioContext = class {
            constructor(){this.audioWorklet={addModule:async path=>{ window.workletPath=path; }}}
            async resume(){}
            async close(){}
            createMediaStreamSource(){return {connect(){}}}
          };
          window.AudioWorkletNode = class {
            constructor(){window.node=this;this.port={}}
            connect(){}
            disconnect(){}
          };
          navigator.mediaDevices.getUserMedia = async ()=>{
            const track={stop(){this.closed=true}};
            tracks.push(track);
            if (window.delayPermission) await new Promise(resolve=>window.allow=resolve);
            return {getTracks:()=>[track],getAudioTracks:()=>[track]};
          };
          window.SpeechRecognition = class {
            start(){window.starts++;window.rec=this;this.onstart()}
            stop(){this.onend()}
            say(text,final){
              const row=[{transcript:text}];row.isFinal=final;
              this.onresult({results:[row],resultIndex:0});
            }
          };
          window.show = async(topic,sessionId='meeting',member='hanssen')=>{
            const editor=document.createElement('textarea');
            editor.id='opinion';editor.maxLength=4000;
            editor.oninput=()=>inputs.push([topic,editor.value]);
            document.querySelector('main').replaceChildren(editor);
            await PanelVoice.attach({editor,member,topic,number:1,week:'2026-12-16',
              sessionId,onBusy:()=>flags.push(PanelVoice.busy()),
              onUnwritten:text=>unwritten.push([member,topic,text])});
          };
          window.pcm = (v=10000)=>{for(let i=0;i<14;i++) node.port.onmessage({data:new Int16Array(640).fill(v)})};
        """)
        p.goto("https://panel.invalid/")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def start(self, follow=False):
        p = self.p
        p.locator(".pv-mic").click()
        self.assertFalse(p.evaluate("PanelVoice.listening()"))
        if follow:
            p.get_by_role("checkbox").check()
        p.get_by_role("button",name="同意并开启").click()
        p.wait_for_function("document.querySelector('.pv-status').textContent.includes('正在聆听')")

    def test_explicit_follow_drains_previous_utterance_before_switch(self):
        p = self.p
        p.evaluate("show('101')")
        self.assertEqual(p.evaluate("[tracks.length,starts,calls.length]"), [0,0,0])
        self.start(follow=True)
        p.evaluate("pcm(0)")
        self.assertFalse(p.evaluate("PanelVoice.busy()"))
        self.assertEqual(p.evaluate("calls.length"), 0)
        p.evaluate("window.waitFinish=true; pcm()")
        p.locator(".pv-preview").wait_for()
        self.assertTrue(p.evaluate("PanelVoice.busy()"))
        p.evaluate("()=>{window.switching=PanelVoice.detach({follow:true}).then(()=>show('202'))}")
        p.wait_for_function("!!window.flush")
        self.assertTrue(p.evaluate("tracks[0].closed"))
        p.evaluate("window.flush();switching")
        self.assertEqual(p.evaluate("inputs"), [["101","101 项目 CKB 的 PR"]])
        self.assertEqual(p.locator("#opinion").input_value(), "")
        self.assertTrue(p.evaluate("PanelVoice.listening()"))
        p.evaluate("window.waitFinish=false;pcm()")
        p.locator(".pv-preview").wait_for()
        p.evaluate("PanelVoice.stop()")
        self.assertEqual(p.locator("#opinion").input_value(),"202 项目 CKB 的 PR")
        self.assertFalse(p.evaluate("PanelVoice.busy()"))
        self.assertTrue(p.evaluate("tracks.every(track=>track.closed)"))
        self.assertEqual(p.evaluate("calls.map(c=>c[0])"),["voice"]*6)
        self.assertEqual(p.evaluate("calls.filter(c=>c[1].action==='start').map(c=>c[1].topic_id)"),["101","202"])
        self.assertEqual(p.evaluate("unwritten"),[])

    def test_final_past_drain_timeout_uses_previous_cards_archive(self):
        p = self.p
        p.evaluate("show('101')")
        self.start(follow=True)
        p.evaluate("window.waitFinish=true; pcm()")
        p.locator(".pv-preview").wait_for()
        p.evaluate("""async()=>{
          const original = window.setTimeout;
          window.setTimeout=(fn,ms,...args)=>original(fn,ms===8500?10:ms,...args);
          await PanelVoice.detach({follow:true});
          window.setTimeout=original;
          await show('202');
          window.flush();
        }""")
        p.wait_for_function("unwritten.length===1")
        self.assertEqual(p.evaluate("unwritten"),[["hanssen","101","〔待核对〕101 项目 six k b 的 PR"]])
        self.assertEqual(p.locator("#opinion").input_value(),"")
        self.assertEqual(p.evaluate("inputs"),[])

    def test_interim_and_overflow_never_replace_manual_text(self):
        p = self.p
        p.evaluate("window.live=false;show('101')")
        self.start()
        p.locator("#opinion").fill("原文")
        p.evaluate("""async()=>{
          document.querySelector('#opinion').maxLength=2;
          rec.say('超长内容',true);
          rec.say('未确定的结果',false);
          await PanelVoice.stop();
        }""")
        self.assertEqual(p.evaluate("unwritten"),[
            ["hanssen","101","〔待核对〕超长内容"],
            ["hanssen","101","〔未定稿〕未确定的结果"]])
        self.assertEqual(p.locator("#opinion").input_value(),"原文")
        self.assertIn("未写入",p.locator(".pv-status").inner_text())

    def test_no_implicit_follow_or_cross_session_and_no_silent_fallback(self):
        p = self.p
        p.evaluate("show('101')")
        self.start()
        p.evaluate("PanelVoice.detach({follow:true}).then(()=>show('202'))")
        self.assertEqual(p.evaluate("tracks.length"), 1)
        self.start(follow=True)
        p.evaluate("PanelVoice.detach({follow:true}).then(()=>show('303','other-meeting'))")
        self.assertEqual(p.evaluate("tracks.length"), 2)
        self.start(follow=True)
        p.evaluate("window.rejectChunk=true;pcm()")
        p.wait_for_function("!PanelVoice.listening()")
        self.assertIn("额度不足",p.locator(".pv-status").inner_text())
        self.assertEqual(p.evaluate("[starts,inputs.length]"),[0,0])

    def test_cancel_follow_while_waiting_for_next_topic(self):
        p = self.p
        p.evaluate("show('101')")
        self.start(follow=True)
        p.evaluate("PanelVoice.stop({follow:true})")
        p.get_by_role('button',name='下项自动继续听写 · 点击取消').click()
        p.evaluate("PanelVoice.detach({follow:true}).then(()=>show('202'))")
        self.assertEqual(p.evaluate("tracks.length"),1)
        self.assertFalse(p.evaluate("PanelVoice.listening()"))

    def test_no_restart_with_expired_session(self):
        p = self.p
        p.evaluate("show('101')")
        self.start(follow=True)
        p.evaluate("""async()=>{
          await PanelVoice.detach({follow:true});
          window.api=async()=>{throw Object.assign(new Error('请登录'),{signedOut:true})};
          await show('202');
        }""")
        self.assertIn("登录已过期",p.locator(".pv-status").inner_text())
        self.assertTrue(p.locator(".pv-mic").is_disabled())
        self.assertTrue(p.locator(".pv-polish").is_disabled())
        self.assertEqual(p.evaluate("tracks.length"),1)

    def test_local_worklet_outputs_real_pcm_frames(self):
        # Chromium loads AudioWorklet modules outside page.route(). Serve only
        # the packaged module via loopback; all other requests stay mocked.
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/voice-worklet.js":
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Type","application/javascript")
                self.end_headers()
                self.wfile.write((PANEL / "voice-worklet.js").read_bytes())

        http = self.enterContext(ThreadingHTTPServer(("127.0.0.1",0), Handler))
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.shutdown)
        p = self.p
        p.context.set_offline(False)
        p.goto(f"http://127.0.0.1:{http.server_port}/")
        p.evaluate("""async () => {
          window.AudioContext = RealAudio;
          window.AudioWorkletNode = RealNode;
          navigator.mediaDevices.getUserMedia = async () => {
            const context = window.context = new RealAudio({sampleRate:16000});
            const source = context.createOscillator();
            const sink = context.createMediaStreamDestination();
            source.connect(sink);
            source.start();
            await context.resume();
            return sink.stream;
          };
          await show('101');
        }""")
        self.start()
        p.locator('.pv-preview').wait_for()
        p.evaluate("PanelVoice.stop().then(()=>context.close())")
        # 640 signed 16-bit samples per frame, batched up to 45 frames.
        samples = p.evaluate("""() => {
          const bytes = atob(calls.find(([,data])=>data.action==='chunk')[1].audio);
          return [bytes.length,Array.from(bytes).some(x=>x.charCodeAt(0)>0)];
        }""")
        self.assertEqual(samples[0] % 1280,0)
        self.assertLessEqual(samples[0],45*1280)
        self.assertTrue(samples[1])

    def test_logout_drops_late_final_and_pending_mic_request(self):
        p = self.p
        p.evaluate("show('101')")
        self.start(follow=True)
        p.evaluate("window.waitFinish=true; pcm()")
        p.locator(".pv-preview").wait_for()
        p.evaluate("()=>{window.stopping=PanelVoice.stop({follow:true})}")
        p.wait_for_function("!!window.flush")
        p.evaluate("PanelVoice.reset(); window.flush(); stopping.then(()=>show('202','meeting','other'))")
        self.assertFalse(p.evaluate("PanelVoice.listening()"))
        self.assertEqual(p.evaluate("inputs"),[])
        self.assertEqual(p.evaluate("unwritten"),[])
        p.evaluate("window.delayPermission=true")
        p.locator(".pv-mic").click()
        p.get_by_role("button",name="同意并开启").click()
        p.wait_for_function("!!window.allow")
        p.evaluate("PanelVoice.reset(); window.allow()")
        p.wait_for_function("tracks.every(track=>track.closed)")

    def test_browser_finals_polish_conflict_and_keyboard(self):
        p = self.p
        p.evaluate("window.live=false;show('101','')")
        self.start()
        p.evaluate("rec.say('预览',false)")
        self.assertEqual(p.locator("#opinion").input_value(),"")
        p.locator("#opinion").fill("人工意见")
        p.evaluate("rec.say('six k b 的 PR',true)")
        p.locator(".pv-mic").click()
        self.assertEqual(p.locator("#opinion").input_value(),"人工意见\nCKB 的 PR")
        self.assertEqual(p.evaluate("calls"),[])
        for changed in (True,False):
            p.locator(".pv-polish").click()
            p.get_by_role("button",name="确认整理").click()
            result = p.get_by_role("button",name="采用整理结果")
            result.wait_for()
            self.assertTrue(p.evaluate("document.documentElement.scrollWidth<=innerWidth"))
            self.assertEqual(result.evaluate("el=>getComputedStyle(el).color"),"rgb(20, 32, 0)")
            if changed:
                p.locator("#opinion").fill("修改原文")
            result.click()
            self.assertEqual(p.locator("#opinion").input_value(),"修改原文" if changed else "整理后的意见。")
        p.locator(".panel-voice select").select_option("keyboard")
        p.locator(".pv-mic").click()
        self.assertTrue(p.evaluate("document.activeElement.id==='opinion'"))
        self.assertEqual(p.evaluate("[starts,tracks.length]"),[1,0])
