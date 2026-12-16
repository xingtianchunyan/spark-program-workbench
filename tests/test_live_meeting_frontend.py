"""Offline browser tests of the real meeting controls and the existing project card."""
import os
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit, parse_qs


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
LIAISON = "xingtianchunyan"
WEEK = "2026-12-16"


class MeetingUI(unittest.TestCase):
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
        self.page = self.browser.new_page(offline=True)
        self.addCleanup(self.page.close)
        self.errors = []
        self.calls = []
        self.drafts = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.set_default_timeout(3800)
        self.page.route("**/*", self.serve)
        self.page.goto("https://workbench.invalid/")
        js = (STATIC / "app.js").read_text("utf-8")
        self.page.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        self.queue = [dict(topic_id="32", bucket="in_progress", title="MeterNet", number=2),
                      dict(topic_id="11", bucket="pending", title="CellCat", number=1)]
        self.room = dict(active=False, member=LIAISON, host="", week=WEEK, phase="idle", revision=0, session_id="",
                         index=0, current=None, queue=self.queue, skipped=[], completed=[], missing=["hanssen"],
                         busy=["zz_tovarishch"], majority="通过", token="t1", opinions=[], review_topics=[], draft_id=0)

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
        if path == "/api/live-meeting/suggest":
            self.calls.append(dict(action="suggest", **route.request.post_data_json))
            return route.fulfill(json=dict(text="请提供 PR 记录。<b>500 美元</b>"))
        if path == "/api/live-meeting":
            if route.request.method == "POST":
                obj = route.request.post_data_json
                self.calls.append(obj)
                if obj["action"] == "start":
                    self.start()
                if obj["action"] == "next":
                    self.advance()
                if obj["action"] == "end":
                    self.room.update(active=False)
                if obj["action"] == "draft":
                    self.room.update(draft_id=obj["draft_id"], revision=self.room["revision"] + 1)
            return route.fulfill(json=self.room)
        if path == "/api/meeting-items/opinions":
            item = next(i for i in self.queue if i["topic_id"] == parse_qs(url.query)["topic_id"][0])
            return route.fulfill(json=dict(**item, week=WEEK, username=self.room["member"], items=[], votes={},
                                           can_vote=True, ballot_rules=dict(primary=["通过", "待定", "拒绝"], options={})))
        if path == "/api/drafts/item":
            return route.fulfill(json=next(d for d in self.drafts if d["id"] == int(parse_qs(url.query)["id"][0])))
        return route.fulfill(json=dict(records=[], drafts=self.drafts))

    def start(self):
        self.room.update(active=True, host=LIAISON, phase="discussion", current=self.queue[0],
                         session_id="session-123", revision=1)

    def advance(self):
        i = self.room["index"] + 1
        self.room.update(index=i, revision=i + 1, token=f"t{i + 1}", missing=[], busy=[],
                         phase="review" if i == len(self.queue) else "discussion",
                         current=self.queue[i] if i < len(self.queue) else None,
                         review_topics=[q["topic_id"] for q in self.queue[:i]])

    def show(self):
        p = self.page
        p.evaluate("""([member, week, queue])=>{
          state={session:{username:member,forum_username:member,role:'operator'},records:[]};
          currentAgendaWeek=preReviewWeek=week;
          lastMeetingItems={items:{in_progress:[{post_id:'32',title:'MeterNet'}],
            pending:[{post_id:'11',title:'CellCat'}],pre_review:[{post_id:'90',title:'FiberVPN'}]}};
          $('#view-overview').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          renderMeetingItems();
          openMiDetailWindow=async()=>{}; // popup blocked
          window.fixture={speech:false,called:[],talk:[],stop:0};
          window.SparkVoice={attachOpinion:()=>{},busy:()=>fixture.speech,stop:()=>fixture.stop++,session:s=>fixture.session=s};
          window.SparkMinutes={open:(s,a)=>fixture.called.push([a,s.finishedTopic])};
          miFollowAvailable=true;
          talkFollowMessage=(type,data)=>{if(type==='open-topic')fixture.talk.push(data)};
        }""", [self.room["member"], WEEK, self.queue])
        p.add_script_tag(path=STATIC / "live_meeting.js")
        p.locator("#liveEnter:enabled").wait_for()

    def step(self, name):
        self.page.locator(f".live-main [data-live-action={name}]").click()

    def test_host_approval_requires_fresh_confirmation_and_named_exceptions(self):
        self.show()
        p = self.page
        p.locator("#forumWeeklySearch").fill("CellCat")
        p.locator("#liveAuto").check()
        p.locator("#liveEnter").click()
        p.locator('.mi-item[data-topic="32"][aria-current=step]').wait_for(state="attached")
        self.assertEqual(self.calls[0], dict(action="start", topics=["32", "11", "90"]))
        self.assertTrue(p.evaluate("SparkMeeting.locked()"))
        self.assertEqual(p.evaluate("fixture.called"), [["prepare", ""]])
        p.evaluate("showMiDetail({post_id:'11',title:'Wrong card'},'Pending')")
        self.assertEqual(p.locator("#miDetailTitle").inner_text(), "MeterNet")
        self.step("next")
        box = p.locator(".live-dialog")
        self.assertIn("Hanssen", box.inner_text())
        self.assertIn("zz", box.inner_text())
        self.assertEqual(box.locator("select").input_value(), "反馈")
        self.assertFalse(box.locator("input[name=budget]").is_visible())
        box.locator("textarea").fill("请提交验收视频")
        box.locator("button[type=submit]").click()
        self.assertTrue(box.is_visible())
        box.locator("input[name=force]").check()
        box.locator("button[type=submit]").click()
        p.wait_for_function("fixture.session.current.topic_id==='11'")
        self.assertEqual(p.evaluate("fixture.called.at(-1)"), ["prepare", "32"])
        self.assertEqual(p.evaluate("fixture.talk"), [
            dict(url="https://talk.nervos.org/t/32", reuse=True),
            dict(url="https://talk.nervos.org/t/11", reuse=True)])
        first = next(o for o in self.calls if o["action"] == "next")
        self.assertEqual((first["force"], first["token"], first["decision"]), (True, "t1", "反馈"))
        self.step("next")
        p.set_viewport_size(dict(width=360, height=630))
        self.assertTrue(box.evaluate("b=>b.scrollWidth<=b.clientWidth"))
        box.locator("select").select_option("有条件通过")
        amount = box.locator("input[name=budget]")
        self.assertEqual(amount.input_value(), "")
        amount.fill("500 或 400")
        box.locator("button[type=submit]").click()
        self.assertIn("美元", box.locator("[role=alert]").inner_text())
        amount.fill("400")
        box.locator("button[type=submit]").click()
        p.wait_for_function("fixture.session.phase==='review'")
        self.assertFalse(p.evaluate("SparkMeeting.locked()"))
        self.assertEqual(p.evaluate("fixture.stop"), 1)
        nxt = [o for o in self.calls if o["action"] == "next"][-1]
        self.assertEqual((nxt["decision"], nxt["budget"], nxt["force"]), ("有条件通过", "400", False))
        self.step("drafts")
        self.assertEqual(p.evaluate("fixture.called.at(-1)"), ["drafts", None])

    def test_follower_protects_unsaved_note_and_pauses_review_during_voice(self):
        self.start()
        self.room.update(member="hanssen")
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        p.locator(".mi-own-opinion:enabled").wait_for()
        self.assertFalse(p.locator(".live-main [data-live-action=next]").count())
        self.assertFalse(p.locator("#liveAuto").is_visible())
        self.advance()
        p.locator(".mi-own-opinion").fill("上一项的意见")
        p.evaluate("SparkMeeting.busyChanged()")
        p.wait_for_function("fixture.session.current.topic_id==='11'")
        self.assertTrue(any(o.get("busy") for o in self.calls))
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "")
        self.assertTrue(p.evaluate("meetingOpinionEdits.size===1"))
        self.advance()
        self.room["draft_id"] = 8
        p.evaluate("fixture.speech=true; window.dispatchEvent(new Event('pageshow'))")
        p.wait_for_function("fixture.session.phase==='review'")
        self.assertIn("已暂停跟随", p.locator(".live-main").inner_text())
        self.step("leave")
        self.assertFalse(p.evaluate("SparkMeeting.locked()"))
        self.assertIsNone(p.evaluate("fixture.session"))

    def test_no_majority_and_stale_dialog_never_create_resolution(self):
        self.show()
        p = self.page
        self.room.update(majority="")
        p.locator("#liveEnter").click()
        self.step("next")
        box = p.locator(".live-dialog")
        self.assertEqual(box.locator("select").input_value(), "defer")
        self.room.update(token="changed")
        p.evaluate("window.dispatchEvent(new Event('pageshow'))")
        box.locator("[type=submit]:disabled").wait_for()
        self.assertIn("已变化", box.locator("[role=alert]").inner_text())
        self.assertFalse([o for o in self.calls if o["action"] == "next"])

    def test_active_review_scopes_navigation_and_restores_all_drafts_on_end(self):
        self.start()
        self.advance()
        self.advance()
        self.drafts = [
            dict(id=i, topic_id=topic, title="Project " + topic, revision="r1", round_token="t1",
                 decision_stamp="d1", reply_week=WEEK, viewer_status="pending", draft_content="Hi!",
                 round_number=1, history=[], reviewers=[], other_reviews=[], approvals=[], comments=[])
            for i, topic in enumerate(["88", "11", "32"], 1)]
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        self.step("review")
        p.wait_for_function("fixture.session.draft_id===2")
        self.assertEqual(p.evaluate("reviewList.map(i=>i.topic_id)"), ["11", "32"])
        self.assertEqual(p.evaluate("reviewDocument.id"), 2)
        p.on("dialog", lambda dialog: dialog.accept())
        self.step("end")
        p.wait_for_function("!fixture.session")
        self.assertEqual(p.evaluate("reviewList.map(i=>i.topic_id)"), ["88", "11", "32"])
        self.assertEqual(p.evaluate("reviewList[reviewIndex].id"), 2)

    def test_blocked_tab_remains_optional_and_auto_drafting_is_off_by_default(self):
        self.show()
        p = self.page
        p.evaluate("miFollowAvailable=false; window.open=()=>null")
        p.locator("#liveEnter").click()
        retry = p.locator(".live-main [data-live-action=talk]")
        retry.wait_for()
        self.assertEqual(p.evaluate("fixture.called"), [])
        self.assertTrue(p.locator(".mi-own-opinion").is_visible())
        p.evaluate("miFollowAvailable=true")
        retry.click()
        self.assertEqual(p.evaluate("fixture.talk.length"), 1)
        self.assertFalse(retry.is_visible())

    def test_ai_summary_requires_opt_in_and_explicit_adoption_and_does_not_touch_amount(self):
        self.start()
        self.advance()
        self.room["opinions"] = [dict(username="hanssen", decision="通过", note="需要 PR")]
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        self.step("next")
        box = p.locator(".live-dialog")
        box.locator("select").select_option("有条件通过")
        box.locator("input[name=budget]").fill("400")
        box.locator("textarea").fill("手动说明")
        box.locator(".live-suggest").click()
        self.assertIn("可能产生费用", box.locator(".live-consent").inner_text())
        self.assertFalse([c for c in self.calls if c["action"] == "suggest"])
        box.locator(".live-consent button").click()
        box.locator(".live-summary-text").wait_for()
        self.assertEqual([c for c in self.calls if c["action"] == "suggest"],
                         [dict(action="suggest", session_id="session-123", token="t2")])
        self.assertFalse(box.locator(".live-summary-text b").count())
        self.assertEqual(box.locator("textarea").input_value(), "手动说明")
        box.locator(".live-use").click()
        self.assertEqual(box.locator("textarea").input_value(), "请提供 PR 记录。<b>500 美元</b>")
        self.assertEqual(box.locator("select").input_value(), "有条件通过")
        self.assertEqual(box.locator("input[name=budget]").input_value(), "400")
        self.assertFalse([c for c in self.calls if c["action"] == "next"])
