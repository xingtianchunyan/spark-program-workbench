"""Offline browser tests of the real meeting controls and the existing project card."""
import json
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
        self.page.add_script_tag(path=STATIC / "minutes_table.js")
        self.queue = [dict(topic_id="32", bucket="in_progress", title="MeterNet", number=2),
                      dict(topic_id="11", bucket="pending", title="CellCat", number=1)]
        self.room = dict(active=False, member=LIAISON, host="", week=WEEK, phase="idle", revision=0, session_id="",
                         index=0, current=None, queue=self.queue, skipped=[], completed=[], missing=["hanssen"],
                         busy=["zz_tovarishch"], majority="通过", token="t1", opinions=[], review_topics=[], draft_id=0)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_weekly_copy_and_legacy_minutes_share_the_compact_editor(self):
        p = self.page
        row = dict(project="CellCat", decision="有条件通过", budget="400", note="按里程碑拨付",
                   weekly_phase="pending", main_post_url="https://talk.nervos.org/t/11308",
                   talk_url="https://talk.nervos.org/t/11308/9", talk_file="saved.txt", round="2")
        auto = dict(id="async-" + WEEK, date=WEEK, title="周纪要", automatic=True, resolutions=[row])
        old = dict(id="old", date="2026-12-08", title="旧会议", resolutions=[row],
                   meet_link="https://meet.google.com/example", talk_topic_url="https://talk.nervos.org/t/11308",
                   transcript="旧转写", ai_summary="旧摘要")
        p.add_script_tag(path=STATIC / "weekly_minutes.js")
        p.evaluate("""meetings=>{
          state={session:{role:'operator'},meetings};
          $('#view-overview').classList.remove('active');
          $('#view-meetings').classList.add('active');
          renderMeetings();
          load=async()=>{};
        }""", [auto, old])
        self.assertEqual(p.locator('#meetingLink,#meetingTalk,#meetingTranscript,#meetingSummary,'
                                   '#summarizeMeeting,#settingHfToken,.asr-panel').count(), 0)
        self.assertTrue(p.locator("#draftWeeklyMinutes").is_visible())
        self.assertTrue(p.locator("#deleteMeeting").is_disabled())
        self.assertIn("另存", p.locator("#saveMeeting").inner_text())
        exported = p.evaluate("meetingMarkdown(state.meetings[0])")
        self.assertIn("按里程碑拨付", exported)
        for empty in ("Meet：", "Talk：", "## AI 总结", "## 转写文本"):
            self.assertNotIn(empty, exported)
        p.locator("#meetingTitle").fill("人工核对")
        p.evaluate("renderMeetings(true)")
        with p.expect_request("**/api/meetings") as request:
            p.locator("#saveMeeting").click()
        self.assertEqual(request.value.post_data_json, dict(date=WEEK, title="人工核对", resolutions=[row]))
        p.wait_for_function("$('#toast').textContent==='会议已保存'")
        p.locator('[data-meeting=old]').click()
        self.assertTrue(p.locator("#draftWeeklyMinutes").is_hidden())
        self.assertTrue(p.locator("#deleteMeeting").is_enabled())
        with p.expect_download() as downloaded:
            p.locator("#exportMeetingMd").click()
        exported = downloaded.value.path().read_text("utf-8")
        for field in ("transcript", "ai_summary", "meet_link", "talk_topic_url"):
            self.assertIn(old[field], exported)
        p.locator(".res-talk-url").fill("https://talk.nervos.org/t/11308/10")
        with p.expect_request("**/api/meetings/old/update") as request:
            p.locator("#saveMeeting").click()
        self.assertEqual(set(request.value.post_data_json), {"title", "date", "resolutions"})
        self.assertNotIn("talk_file", request.value.post_data_json["resolutions"][0])

    def test_review_matches_draft_basis_then_topic_and_week_and_keeps_old_transcripts(self):
        p = self.page
        p.evaluate("""week=>{
          state={session:{role:'operator'},meetings:[
            {id:'old',title:'旧会议',transcript:'CellCat 原文\\n\\n其他材料',talk_topic_url:'https://talk.nervos.org/t/slug/11308/9'}
          ],records:[
            {topic_id:'11308',week:'2026-12-09',opinions:[{username:'上周'}]},
            {topic_id:'11308',week,opinions:[{username:'本周',note:'新意见'}],weekly_resolution:{decision:'待定'}}
          ]};
          window.sample={topic_id:'11308',title:'CellCat',reply_week:week};
          renderReviewMeetings({...sample,basis:{resolution:{decision:'有条件通过',budget:'400'},
            committee_opinions:{week,items:[{username:'委员',note:'原始意见'}]}}});
        }""", WEEK)
        box = p.locator("#reviewMeeting")
        self.assertIn("预算：400", box.text_content())
        self.assertIn("原始意见", box.text_content())
        self.assertNotIn("新意见", box.text_content())
        self.assertEqual(p.locator("#reviewTranscript").text_content(), "CellCat 原文")
        p.evaluate("renderReviewMeetings(sample)")
        self.assertIn("待定", box.text_content())
        self.assertIn("新意见", box.text_content())
        self.assertNotIn("上周", box.text_content())
        p.evaluate("renderReviewMeetings({...sample,topic_id:'1130'})")
        self.assertIn("暂无", box.text_content())
        self.assertEqual(p.locator("#reviewMeetingSel").input_value(), "")
        self.assertEqual(p.locator("#reviewTranscript").text_content(), "")
        p.evaluate("state.meetings=[];renderReviewMeetings(sample)")
        self.assertTrue(p.locator("#reviewArchive").evaluate("el=>el.hidden"))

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

    def review_room(self):
        self.start()
        self.advance()
        self.advance()
        self.drafts = [
            dict(id=i, topic_id=topic, title="Project " + topic, revision="r1", round_token="t1",
                 decision_stamp="d1", reply_week=WEEK, viewer_status="pending", draft_content="Hi!",
                 round_number=1, history=[], reviewers=[], other_reviews=[], approvals=[], comments=[])
            for i, topic in enumerate(["88", "11", "32"], 1)]

    def handoff(self, fragment, *, delayed_login=False, guest=False):
        """Boot with a URL fragment and the real startup/login path but no external services."""
        p = self.page
        p.goto("about:blank")  # A new panel tab, not an in-page hash change.
        p.goto("https://workbench.invalid/#" + fragment)
        session = dict(role="guest" if guest else "operator", username=self.room["member"], csrf_token="demo")
        self.authenticated = not delayed_login
        requests = []

        def login(route):
            if not self.authenticated:
                return route.fulfill(status=401, json=dict(error="请登录"))
            return route.fulfill(json=dict(session=session, records=[]))

        p.route("**/api/workbench", login)
        p.on("request", lambda req: requests.append(urlsplit(req.url).path))
        js = (STATIC / "app.js").read_text("utf-8")
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        p.evaluate("""() => {
          render=loadForumSettings=loadReviewBadge=()=>{};
          teamLogin=()=>new Promise(resolve=>window.unlock=resolve);
          window.boot=loadInitialWorkbench();
        }""")
        if delayed_login:
            p.wait_for_function("!!window.unlock")
            p.add_script_tag(path=STATIC / "live_meeting.js")
            self.assertNotIn("/api/live-meeting", requests)
            self.assertNotIn("/api/drafts", requests)
            self.authenticated = True
            p.evaluate("window.unlock(); window.boot")
        else:
            p.evaluate("window.boot")
            p.add_script_tag(path=STATIC / "live_meeting.js")
        self.assertEqual(p.evaluate("location.hash"), "")
        return requests

    def test_panel_handoff_waits_for_login_follows_host_and_scopes_queue(self):
        self.review_room()
        self.room.update(member="hanssen", draft_id=3)
        p = self.page
        self.handoff("meeting-review", delayed_login=True)
        p.wait_for_function("reviewDocument?.id===3")
        self.assertEqual(p.evaluate("reviewList.map(d=>d.id)"), [2, 3])
        self.assertTrue(p.locator("#view-review.active .live-main").is_visible())
        self.assertEqual(len(p.context.pages), 1)
        self.room.update(draft_id=2, revision=4)
        p.evaluate("window.dispatchEvent(new Event('pageshow'))")
        p.wait_for_function("reviewDocument?.id===2")
        self.assertTrue(all(c["action"] == "heartbeat" for c in self.calls))

    def test_panel_handoff_host_does_not_broadcast_a_draft_by_opening_link(self):
        self.review_room()
        self.handoff("meeting-review")
        p = self.page
        p.wait_for_function("reviewDocument?.id===2")
        self.assertEqual(self.room["draft_id"], 0)
        self.assertFalse(self.calls)
        p.locator("#reviewNext").click()
        p.wait_for_function("reviewDocument?.id===3")
        p.locator(".live-main [data-live-action=review]:enabled").wait_for()
        self.assertEqual(self.room["draft_id"], 3)

    def test_panel_link_cannot_start_a_meeting_or_join_during_discussion(self):
        for active in (False, True):
            if active:
                self.start()
            requests = self.handoff("meeting-review")
            self.page.locator("#toast").filter(has_text="会议").wait_for()
            self.assertNotIn("/api/drafts", requests)
            self.assertFalse(self.page.evaluate("SparkMeeting.locked()"))
            self.assertFalse(self.calls)

    def test_panel_link_is_rejected_if_meeting_changes_during_queue_load(self):
        self.review_room()

        def replace_room(route):
            self.room.update(session_id="new-session")
            route.fulfill(json=dict(drafts=self.drafts))

        self.page.route("**/api/drafts", replace_room)
        requests = self.handoff("meeting-review")
        self.page.locator("#toast").filter(has_text="会议已结束或发生变化").wait_for()
        self.assertNotIn("/api/drafts/item", requests)
        self.assertFalse(self.calls)

    def test_panel_handoff_without_eligible_drafts_keeps_meeting_controls(self):
        self.review_room()
        self.drafts = self.drafts[:1]
        requests = self.handoff("meeting-review")
        self.page.locator(".live-main").filter(has_text="暂未找到可审阅").wait_for()
        self.assertTrue(self.page.locator(".live-main [data-live-action=drafts]").is_visible())
        self.assertNotIn("/api/drafts/item", requests)
        self.assertFalse(self.calls)

    def test_panel_single_pending_draft_and_general_queue(self):
        self.review_room()
        self.drafts[1].update(reply_week="2026-12-09")
        requests = self.handoff("review-draft-2")
        p = self.page
        p.wait_for_function("reviewDocument?.id===2")
        self.assertEqual(p.evaluate("reviewWeek"), "2026-12-09")
        self.assertNotIn("/api/live-meeting", requests)
        self.drafts = []
        self.handoff("review")
        p.locator("#view-review.active #reviewEmpty").wait_for()
        self.assertFalse(self.calls)

    def test_panel_link_refuses_guest_and_stale_draft_without_opening_a_different_one(self):
        self.review_room()
        requests = self.handoff("meeting-review", guest=True)
        p = self.page
        p.locator("#toast").filter(has_text="账号审阅").wait_for()
        self.assertNotIn("/api/live-meeting", requests)
        self.drafts[1].update(viewer_status="published")
        requests = self.handoff("review-draft-2")
        p.locator("#toast").filter(has_text="不在你的待审队列").wait_for()
        self.assertNotIn("/api/drafts/item", requests)
        self.assertFalse(self.calls)

    def test_extension_guide_keeps_store_and_manual_install_separate(self):
        p = self.page
        downloads = []
        p.on("download", lambda item: downloads.append(item.suggested_filename))
        p.on("request", lambda req: downloads.append(req.url)
             if req.url.endswith(("/api/talk-follow.zip", "/api/review-panel.zip")) else None)
        p.locator(".topbar #extensionGuideOpen[data-committee-only]").click()
        guide = p.locator("dialog#extensionGuide[open]")
        guide.wait_for()
        self.assertIn("安装/更新扩展", guide.inner_text())
        store = "https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca"
        self.assertEqual(guide.locator(f'a[href="{store}"]:not([download])').count(), 1)
        package = guide.locator('a[href="/api/talk-follow.zip"][download]')
        manifest = STATIC.parents[1] / "browser-extension" / "spark-talk-follow" / "manifest.json"
        version = json.loads(manifest.read_text("utf-8"))["version"]
        self.assertIn("v" + version, package.inner_text())
        p.evaluate("""() => {
          window.copied = [];
          Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>copied.push(text)}});
        }""")
        guide.locator("#copyExtensionManager").click()
        self.assertEqual(p.evaluate("copied"), ["chrome://extensions"])
        status = guide.locator("#extensionGuideStatus")
        self.assertIn("未检测到", status.inner_text())
        # Older Talk bridges only announce availability, not the installed version.
        p.evaluate("window.postMessage({source:'spark-talk-extension',type:'available'},location.origin)")
        status.filter(has_text="已连接").wait_for()
        self.assertNotIn(version, status.inner_text())
        self.assertNotIn("最新版", status.inner_text())
        side_panel = guide.locator('a[href="/api/review-panel.zip"][download]')
        self.assertFalse(side_panel.is_visible())
        p.set_viewport_size(dict(width=360, height=630))
        self.assertTrue(guide.evaluate("d=>d.scrollWidth<=d.clientWidth"))
        p.keyboard.press("Escape")
        guide.wait_for(state="hidden")
        p.evaluate("""() => {
          state = {session:{role:'operator', forum_username:'hanssen', auth_method:'wallet'}};
          $('#view-overview').classList.remove('active');
          $('#view-settings').classList.add('active');
          const panel = $('#extensionGuideSettings').closest('details');
          if (panel) panel.open = true;
        }""")
        p.locator("#extensionGuideSettings").click()
        guide.wait_for()
        side_panel.wait_for()
        panel_manifest = STATIC.parents[1] / "browser-extension" / "spark-review-panel" / "manifest.json"
        panel_version = json.loads(panel_manifest.read_text("utf-8"))["version"]
        self.assertIn("v" + panel_version, side_panel.inner_text())
        p.evaluate("""version=>window.postMessage({source:'spark-talk-extension',type:'available',
                      kind:'review-panel',version}, location.origin)""", panel_version)
        status.filter(has_text=f"评审侧栏 v{panel_version} 已连接").wait_for()
        self.assertTrue(guide.evaluate("d=>d.scrollWidth<=d.clientWidth"))
        self.assertEqual(downloads, [])

    def test_extension_guide_escape_only_dismisses_dialog_in_review(self):
        p = self.page
        p.evaluate("""() => {
          $('#view-overview').classList.remove('active');
          $('#view-review').classList.add('active');
          window.reviewCloseCalls = 0;
          closeReview = () => { window.reviewCloseCalls++ };
        }""")
        p.locator("#extensionGuideOpen").click()
        guide = p.locator("#extensionGuide")
        guide.wait_for()
        p.keyboard.press("Escape")
        guide.wait_for(state="hidden")
        self.assertEqual(p.evaluate("reviewCloseCalls"), 0)
        p.keyboard.press("Escape")
        self.assertEqual(p.evaluate("reviewCloseCalls"), 1)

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
        self.assertEqual(box.locator("select").input_value(), "")
        self.assertFalse(box.locator("option[value='未通过评审']").count())
        box.locator("select").select_option("通过评审")
        self.assertFalse(box.locator("input[name=payout]").is_checked())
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
        self.assertEqual((first["force"], first["token"], first["decision"], first["budget"]),
                         (True, "t1", "通过评审", ""))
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

    def test_stale_no_majority_dialog_never_creates_resolution(self):
        self.show()
        p = self.page
        self.room.update(majority="")
        p.locator("#liveEnter").click()
        self.step("next")
        box = p.locator(".live-dialog")
        self.assertEqual(box.locator("select").input_value(), "")
        self.assertEqual(box.locator("option").all_text_contents(),
                         ["请选择本次处理方式", "待定论 · 需回复", "提醒更新", "暂无沟通", "暂缓本项，不起草"])
        box.locator("select").select_option("待定论")
        self.room.update(token="changed")
        p.evaluate("window.dispatchEvent(new Event('pageshow'))")
        box.locator("[type=submit]:disabled").wait_for()
        self.assertIn("已变化", box.locator("[role=alert]").inner_text())
        self.assertTrue(box.locator("select").is_disabled())
        self.assertFalse([o for o in self.calls if o["action"] == "next"])

    def test_combined_milestone_payment_requires_separate_acknowledgement_and_amount(self):
        self.room.update(busy=[], missing=[])
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        self.step("next")
        box = p.locator(".live-dialog")
        box.locator("button[type=submit]").click()
        self.assertTrue(box.is_visible())
        box.locator("select").select_option("通过评审")
        check = box.locator("input[name=payout]")
        amount = box.locator("input[name=budget]")
        self.assertFalse(amount.is_visible())
        check.check()
        self.assertTrue(amount.is_visible())
        amount.fill("400 USD")
        check.uncheck()
        self.assertTrue(amount.is_hidden())
        self.assertEqual(amount.input_value(), "")
        check.check()
        amount.fill("100.01%")
        box.locator("button[type=submit]").click()
        self.assertIn("100%", box.get_by_role("alert").inner_text())
        self.assertFalse([o for o in self.calls if o["action"] == "next"])
        amount.fill("40%")
        box.locator("button[type=submit]").click()
        p.wait_for_function("fixture.session.current.topic_id==='11'")
        first = next(o for o in self.calls if o["action"] == "next")
        self.assertEqual((first["decision"], first["budget"]), ("通过评审 + 同意拨款", "40%"))

    def test_interim_reply_requires_force_and_leaves_unapproved_text_behind(self):
        self.room.update(majority="", opinions=[dict(username="hanssen", note="先查错")])
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        self.step("next")
        box = p.locator(".live-dialog")
        box.locator("select").select_option("提醒更新")
        box.locator("textarea").fill("请提交视频")
        box.locator("select").select_option("待定论")
        self.assertFalse(box.locator("textarea").is_visible())
        self.assertFalse(box.locator("input[name=budget]").is_visible())
        self.assertFalse(box.locator(".live-suggest").is_visible())
        box.locator("button[type=submit]").click()
        self.assertTrue(box.is_visible())
        box.locator("input[name=force]").check()
        box.locator("button[type=submit]").click()
        p.wait_for_function("fixture.session.current.topic_id==='11'")
        first = next(o for o in self.calls if o["action"] == "next")
        self.assertEqual((first["decision"], first["budget"], first["note"], first["force"]),
                         ("待定论", "", "", True))

    def test_no_communication_records_minutes_without_triggering_automatic_drafting(self):
        self.room.update(majority="待定", busy=[], missing=[])
        self.show()
        p = self.page
        p.locator("#liveAuto").check()
        p.locator("#liveEnter").click()
        for target in ("discussion", "review"):
            self.step("next")
            box = p.locator(".live-dialog")
            box.locator("select").select_option("暂无沟通")
            self.assertTrue(box.locator("input[name=budget]").is_hidden())
            box.locator("button[type=submit]").click()
            if target == "discussion":
                p.wait_for_function("fixture.session.current.topic_id==='11'")
            else:
                p.wait_for_function("fixture.session.phase==='review'")
        self.assertEqual([c["decision"] for c in self.calls if c["action"] == "next"], ["暂无沟通"] * 2)
        self.assertEqual(p.evaluate("fixture.called"), [["prepare", ""]])

    def test_active_review_scopes_navigation_and_restores_all_drafts_on_end(self):
        self.review_room()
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
