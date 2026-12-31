"""Offline browser tests of the real meeting controls and the existing project card."""
import os
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit, parse_qs

from spark_web.meeting_agenda import ballot_rules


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
        self.page.add_script_tag(path=STATIC / "talk_brief.js")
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
          state={session:{role:'operator'},can_confirm_week:true,meetings};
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

    def test_original_editor_preserves_old_rejections_without_copying_invitation_to_new_round(self):
        p = self.page
        p.evaluate("""() => {
          state = {session:{role:'operator'}, meetings:[]};
          $('#view-overview').classList.remove('active');
          $('#view-meetings').classList.add('active');
          renderResolutionRows({resolutions:[
            {project:'Old', decision:'拒绝', note:'欢迎重提', round:'1'},
            {project:'New', decision:'拒绝', resubmission:'allow', round:'1'}
          ]});
        }""")
        self.assertNotIn("resubmission", p.evaluate("collectResolutions()[0]"))
        self.assertEqual(p.evaluate("collectResolutions()[1].resubmission"), "allow")
        p.locator(".res-row .res-round").last.fill("2")
        p.locator(".res-row .res-round").last.blur()
        self.assertEqual(p.evaluate("collectResolutions()[1].resubmission"), "unspecified")
        p.locator(".res-row .res-options").last.click()
        p.locator(".wm-resubmission").select_option("deny")
        p.locator(".wm-save").click()
        p.locator(".wm-dialog").wait_for(state="detached")
        self.assertEqual(p.evaluate("collectResolutions()[1].resubmission"), "deny")
        self.assertNotIn("resubmission", p.evaluate("collectResolutions()[0]"))
        p.locator(".res-row .res-decision").last.select_option("待定")
        self.assertNotIn("resubmission", p.evaluate("collectResolutions()[1]"))
        p.locator(".res-row .res-decision").last.select_option("拒绝")
        self.assertEqual(p.evaluate("collectResolutions()[1].resubmission"), "unspecified")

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
                if obj["action"] == "skip":
                    self.room["completed"].append(dict(self.room["current"], skipped=True, defer=False, decision=""))
                    self.advance()
                    self.room["review_topics"] = []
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

    def show(self, *, popup=False):
        p = self.page
        p.evaluate("""([member, week, popup])=>{
          state={session:{username:member,forum_username:member,role:'operator'},records:[]};
          state.agenda={week,items:{in_progress:[{post_id:'32',title:'MeterNet'}],
            pending:[{post_id:'11',title:'CellCat'}],pre_review:[{post_id:'90',title:'FiberVPN'}]}};
          lastMeetingItems={items:{pre_review:[{post_id:'32',title:'Old'}, {post_id:'91',title:'Stale'}]}};
          $('#view-overview').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          renderMeetingItems();
          if (popup) miPreferPictureInPicture=false; // exercise the real detached window
          else openMiDetailWindow=async()=>{}; // popup blocked
          window.fixture={speech:false,called:[],talk:[],stop:0};
          window.SparkVoice={attachOpinion:()=>{},busy:()=>fixture.speech,stop:()=>fixture.stop++,session:s=>fixture.session=s};
          window.SparkMinutes={open:(s,a)=>fixture.called.push([a,s.finishedTopic])};
          miFollowAvailable=true;
          if (popup) window.addEventListener('message', event=>{
            if (event.source===window && event.origin===location.origin &&
                event.data?.source==='spark-workbench' && event.data.type==='open-topic') {
              const {source,type,...details}=event.data;
              fixture.talk.push(details);
            }
          });
          else talkFollowMessage=(type,data)=>{if(type==='open-topic')fixture.talk.push(data)};
        }""", [self.room["member"], WEEK, popup])
        p.add_script_tag(path=STATIC / "live_meeting.js")
        p.locator("#liveEnter:enabled").wait_for()

    def step(self, name):
        self.page.locator(f".live-main [data-live-action={name}]").click()

    def cellcat(self, *, popup=False):
        proposal = ["合约测试", "预算与里程碑", "交付验收标准", "M1", "https://example.invalid/image.png", "主帖附件"]
        update = ["测试网合约部署完成", "共 4 个 Rust 合约", "配置验证", "下一步计划",
                  "Weekly Update", "https://example.invalid/" + "a" * 130, "补充材料", "代码仓库", "测试结果"]
        lines = (["#9 委员会范围调整，待核对 · 分阶段拨款", "#9 委员会范围调整，待核对 · 已确认预算"] +
                 ["#1 原提案，须核对最终约定 · " + part for part in proposal] +
                 ["#12 申请人提交，待核验 · 已更新预算", "#18 申请人提交，待核验 · 公测地址"] +
                 ["#19 申请人提交，待核验 · " + part for part in update])
        execution = dict(scene="progress", choices=ballot_rules()["execution"]["progress"],
                         request_floor="18", request_summary="#18 公测地址",
                         requests=[dict(floor="18", summary="公测地址"), dict(floor="12", summary="已更新预算")],
                         grant_usd="580", grant_ckb="645160", grant_source="立项通知第 9 楼",
                         checklist="#19 复核合约地址", follow_up="#19 请补充收款地址", warning="付款记录待核对", evidence="\n".join(lines))
        self.queue[0].update(topic_id="11308", title="CellCat", execution=execution, floor=19)
        self.show(popup=popup)
        self.page.evaluate("""item=>{
          miPanelVersion='2.4.1';
          state.agenda.items.in_progress=[item];
          renderMeetingItems();
        }""", dict(post_id="11308", title="CellCat", latest_op_floor=19, ai_summary="CellCat 完成合约部署。",
                   weekly=dict(entries=[dict(summary="周报提到预算调整。", links=[
                       dict(topic_id="11308", floor=12), dict(topic_id="11308", floor=12),
                       dict(topic_id="9999", floor=88)])]),
                   latest_op_content="Hi @committee,\n" + "本周进展详情。" * 150 + "末尾原文不应铺开"))

    def test_meeting_popup_keeps_one_link_per_floor_and_unsent_opinion(self):
        self.cellcat(popup=True)
        p = self.page
        with p.context.expect_page(timeout=5000) as detached:
            p.locator("#liveEnter").click()
        popup = detached.value
        self.addCleanup(popup.close)
        popup.set_default_timeout(3800)
        popup.on("pageerror", lambda err: self.errors.append(str(err)))
        popup.locator("body.mi-floating-detail .execution-card").wait_for()
        latest = popup.locator(".mi-update")
        self.assertIn("CellCat 完成合约部署", latest.inner_text())
        self.assertNotIn("末尾原文不应铺开", popup.locator("#miDetail").text_content())
        self.assertNotIn("[object Object]", popup.locator("#miDetail").text_content())
        self.assertLess(len(latest.text_content()), 160)
        self.assertEqual(latest.locator("details").count(), 0)
        self.assertIn("付款记录待核对", popup.locator(".execution-card").inner_text())
        popup.locator(".execution-card details > summary").click()
        evidence = popup.locator(".execution-card details")
        for value in ("580", "645160", "复核合约地址", "请补充收款地址"):
            self.assertIn(value, evidence.inner_text())
        self.assertNotIn("a" * 100, evidence.inner_text())
        links = evidence.locator(".wm-source a")
        topic = "https://talk.nervos.org/t/11308"
        self.assertEqual(popup.locator(".mi-weekly-line a").evaluate_all("nodes=>nodes.map(n=>n.href)"),
                         [topic + "/12"])
        floors = [9, 19, 18, 12, 1]
        self.assertEqual(evidence.locator("[data-evidence-section]").evaluate_all(
            "nodes=>nodes.map(n=>n.dataset.evidenceSection)"), ["funds", "materials", "originals"])
        self.assertEqual(links.evaluate_all("nodes=>nodes.map(n=>n.href)"),
                         [f"{topic}/{floor}" for floor in floors])
        self.assertEqual(re.findall(r"#\d+", evidence.inner_text()), [f"#{floor}" for floor in floors])
        editor = popup.locator(".mi-own-opinion")
        editor.fill("请核对部署记录。")
        self.assertEqual(p.locator(".mi-opinion-status").text_content(), "尚未提交")
        self.assertEqual(p.evaluate("fixture.talk"), [dict(url=topic, reuse=True)])
        jumps = [(19, latest.locator("a")), (18, popup.locator(".execution-card .wm-line a"))]
        jumps.extend((n, evidence.locator(f'.wm-source a[href="{topic}/{n}"]')) for n in floors)
        for index, (floor, anchor) in enumerate(jumps, 2):
            anchor.click()
            p.wait_for_function("n=>fixture.talk.length===n", arg=index)
            self.assertEqual(p.evaluate("fixture.talk.at(-1).url"), f"{topic}/{floor}")
            self.assertTrue(p.evaluate("fixture.talk.at(-1).floorJump"))
        self.assertEqual(p.evaluate("fixture.talk.length"), 3 + len(floors))
        self.assertEqual(editor.input_value(), "请核对部署记录。")
        self.assertEqual(p.evaluate("fixture.session.current.topic_id"), "11308")
        self.assertEqual(len(p.context.pages), 2)
        self.assertTrue(all(c["action"] in ("start", "heartbeat") for c in self.calls))
        # An extension reload can disconnect the bridge while a popup is still open.
        p.evaluate("miFollowAvailable=false")
        self.check_direct_link(latest.locator("a"), topic + "/19")
        self.assertEqual(p.evaluate("fixture.talk.length"), 3 + len(floors))
        self.assertEqual(editor.input_value(), "请核对部署记录。")

    def check_direct_link(self, anchor, url):
        context = self.page.context
        context.route(url, lambda route: route.fulfill(body="Testnet", content_type="text/html"))
        with context.expect_page(timeout=5000) as opened:
            anchor.click()
        original = opened.value
        self.addCleanup(original.close)
        original.wait_for_url(url, timeout=3800)
        self.assertTrue(original.evaluate("window.opener === null"))

    def test_agenda_floor_link_still_opens_original_without_extension(self):
        self.cellcat()
        p = self.page
        p.evaluate("""() => {
          miFollowAvailable=false;miPanelVersion='';
          state.agenda.items.in_progress[0].ai_summary='';
          renderMeetingItems();
        }""")
        p.locator("#mi-in_progress .mi-item").click()
        latest = p.locator(".mi-update").inner_text()
        self.assertIn("本周进展详情", latest)
        self.assertNotIn("Hi @committee", latest)
        self.assertLess(len(latest), 160)
        p.locator(".execution-card details > summary").click()
        url = "https://talk.nervos.org/t/11308/19"
        self.check_direct_link(p.locator('.execution-card details a[href="' + url + '"]'), url)
        self.assertEqual(p.evaluate("fixture.talk"), [])
        self.assertEqual(p.locator("#miDetailBody").get_attribute("data-topic"), "11308")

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

    def test_extension_links_open_only_the_official_store_and_keep_the_workbench_open(self):
        p = self.page
        store = "https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca"
        # A popup's first navigation must be intercepted at the context level.
        p.context.route(store, lambda route: route.fulfill(body="store", content_type="text/plain"))
        self.assertEqual(p.locator('#extensionGuide, a[href$=".zip"][download]').count(), 0)

        def check_link(link):
            self.assertIn("安装/更新扩展", link.inner_text())
            self.assertEqual(link.get_attribute("href"), store)
            self.assertEqual(link.get_attribute("target"), "_blank")
            self.assertEqual(set(link.get_attribute("rel").split()), {"noopener", "noreferrer"})
            self.assertIsNone(link.get_attribute("download"))
            with p.context.expect_page(timeout=3800) as opened:
                link.click()
            tab = opened.value
            tab.wait_for_url(store, timeout=3800)
            self.assertTrue(tab.evaluate("window.opener === null && document.referrer === ''"))
            tab.close()
            self.assertEqual(p.url, "https://workbench.invalid/")

        check_link(p.locator("#accountTools #extensionStoreOpen[data-committee-only]"))
        p.evaluate("""() => {
          $('#view-overview').classList.remove('active');
          $('#view-settings').classList.add('active');
          $('#extensionStoreSettings').closest('details').open = true;
        }""")
        p.set_viewport_size(dict(width=360, height=630))
        check_link(p.locator('#extensionStoreSettings'))
        self.assertIn("添加至 Chrome", p.locator("#view-settings").inner_text())
        with p.context.expect_page(timeout=3800) as floating:
            p.evaluate("""() => {
              miPreferPictureInPicture=false;
              showMiTopicHeader('MeterNet','https://talk.nervos.org/t/32');
              return openMiDetailWindow();
            }""")
        install = floating.value.locator("#miFollowInstall")
        check_link(install)

        status = p.locator("#extensionStatus")
        self.assertIn("未检测到", status.inner_text())
        p.evaluate("window.postMessage({source:'spark-talk-extension',type:'available'},location.origin)")
        status.filter(has_text="已连接").wait_for()
        self.assertNotIn("评审侧栏 v", status.inner_text())
        self.assertTrue(install.is_hidden())
        p.evaluate("""window.postMessage({source:'spark-talk-extension',type:'available',
                      kind:'review-panel',version:'2.1.0'}, location.origin)""")
        status.filter(has_text="评审侧栏 v2.1.0 已连接").wait_for()
        p.evaluate("window.postMessage({source:'spark-talk-extension',type:'unavailable'},location.origin)")
        status.filter(has_text="未检测到").wait_for()
        self.assertTrue(install.is_visible())
        p.evaluate("closeMiDetailWindow()")

    def test_review_escape_shortcut_still_closes_the_review(self):
        p = self.page
        p.evaluate("""() => {
          $('#view-overview').classList.remove('active');
          $('#view-review').classList.add('active');
          window.reviewCloseCalls = 0;
          closeReview = () => { window.reviewCloseCalls++ };
        }""")
        p.keyboard.press("Escape")
        self.assertEqual(p.evaluate("reviewCloseCalls"), 1)

    def test_agenda_removes_import_panel_and_still_shows_saved_weekly_evidence(self):
        self.show()
        p = self.page
        view = p.locator("#view-meeting-items")
        self.assertEqual(view.locator(
            ".forum-weekly-panel,#forumWeeklyUpload,#forumWeeklyFile,#forumWeeklyStatus,#forumWeeklySearch"
        ).count(), 0)
        self.assertNotIn("论坛巡查周报", view.inner_text())
        self.assertTrue(view.locator("#miRefresh").is_visible())
        report = dict(report=dict(agenda_week=WEEK),
                      agenda=[dict(bucket="pending", topic_id="11", title="CellCat",
                                   entries=[dict(summary="本周已完成部署")])])
        methods = []

        def weekly(route):
            methods.append(route.request.method)
            route.fulfill(json=report)

        p.route("**/api/forum-weekly", weekly)
        p.evaluate("""async () => {
          state.agenda = null;
          lastMeetingItems = {items:{pending:[{post_id:'11', title:'CellCat'}]}};
          await loadForumWeekly();
        }""")
        self.assertEqual(methods, ["GET"])
        view.locator('#mi-pending .mi-item[data-topic="11"]').click()
        self.assertIn("本周已完成部署", view.locator(".mi-weekly-line").inner_text())

    def test_mixed_weeks_show_one_current_card_per_topic_and_keep_formal_review(self):
        page = self.page

        def cards(ids):
            return [dict(post_id=str(i), title="Topic " + str(i)) for i in ids]

        items = dict(in_progress=cards(range(1, 11)), pending=cards([11, 12]), pre_review=[])
        old = [dict(week="2026-12-09", topic_id=str(i), phase="pre_review", title="Old",
                    history=[], formal=[], votes={}, publications=[{"floor": 3}], alerts=[], drafts=[])
               for i in (1, 2, 11)]
        current = [dict(r, week=WEEK, phase="pending" if r["topic_id"] == "11" else "in_progress",
                        publications=[], new_floors=[4]) for r in old]
        snapshot = dict(records=old + current, agenda=dict(week=WEEK, items=items))
        requests = []
        page.on("request", lambda req: requests.append(urlsplit(req.url).path))
        page.route("**/api/business-records", lambda route: route.fulfill(json=snapshot))
        page.evaluate("""() => {
          state={session:{username:'xingtianchunyan',role:'operator'},records:[]};
          localStorage.setItem('sparkPreReviewWeek','2026-12-09');
          weeklyAgendaWeek='2026-12-02';
          forumWeeklyAgenda=[{bucket:'pre_review',topic_id:'11',title:'Stale report',entries:[]}];
          lastMeetingItems={items:{pre_review:[{post_id:'1',title:'Stale cache'}]}};
          $('#view-overview').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          return refreshRecords('meeting-items');
        }""")
        self.assertEqual(page.evaluate("currentAgendaWeek"), WEEK)
        self.assertEqual(page.locator("#miPreReviewWeek,.mi-pre-review-group").count(), 0)
        self.assertEqual([page.locator(f"#mi-{key} .mi-item").count() for key in items], [10, 2, 0])
        self.assertIn("全部项目 12", page.locator("#recordProgress").inner_text())
        self.assertNotIn("已发布", page.locator("#recordProgress").inner_text())
        page.get_by_text("申请人新回复 3", exact=True).click()
        self.assertEqual(page.locator(".mi-item").evaluate_all("es=>es.map(e=>e.dataset.topic)"), ["1", "2", "11"])
        page.get_by_text("全部项目 12", exact=True).click()
        self.queue.append(dict(topic_id="90", title="New proposal", bucket="pre_review", number=1))
        items["pre_review"] = cards([90])
        page.evaluate("refreshRecords('meeting-items')")
        self.assertEqual(page.locator("#mi-pre_review .mi-item").count(), 1)
        self.assertNotRegex(page.locator("#mi-pre_review").inner_text(), "直接上会|建议优化|直接拒绝|待生成预审决议")
        with page.expect_request("**/api/meeting-items/opinions?*") as review:
            page.locator('#mi-pre_review [data-topic="90"]').click()
        self.assertEqual(parse_qs(urlsplit(review.value.url).query)["week"], [WEEK])
        page.locator(".mi-opinion-buttons button").filter(has_text="待定").wait_for()
        self.assertTrue(page.get_by_text("按委员会评审起草", exact=True).is_visible())
        self.assertNotRegex(page.locator("#miDetail").inner_text(), "生成预审决议|重新预审")
        self.assertFalse([path for path in requests if "pre-review" in path])

    def test_board_import_only_sends_ids_and_immediately_shows_candidate(self):
        page = self.page
        requests = []
        page.on("request", lambda req: requests.append(urlsplit(req.url).path))
        page.route("**/api/meeting-items/pre-review/import",
                   lambda route: route.fulfill(json=dict(week=WEEK, count=1)))
        items = dict(in_progress=[], pending=[], pre_review=[dict(post_id="90", title="New proposal")])
        page.route("**/api/business-records", lambda route: route.fulfill(
            json=dict(records=[], agenda=dict(week=WEEK, items=items))))
        page.evaluate("""() => {
          state={session:{role:'operator'},records:[],board:{classified:{spark_program:{
            pre_review:[{id:90,title:'New proposal'}],non_proposal:[{id:91,title:'Discussion'}]}}}};
          $('#view-overview').classList.remove('active');
          $('#view-board').classList.add('active');
          renderBoard();
        }""")
        self.assertEqual(page.locator(".board-import-check").count(), 1)
        page.locator(".board-import-check").check()
        with page.expect_request("**/api/meeting-items/pre-review/import") as submitted:
            page.locator("#boardPreReviewImport").click()
        self.assertEqual(submitted.value.post_data_json, {"ids": ["90"]})
        page.locator('#mi-pre_review [data-topic="90"]').wait_for(state="attached")
        self.assertEqual([path for path in requests if "pre-review" in path or "/api/ai/" in path],
                         ["/api/meeting-items/pre-review/import"])

    def test_historical_ai_review_is_on_demand_and_read_only(self):
        page = self.page
        calls = []
        archived = dict(topic_id="11", week="2026-12-09", title="Earlier review",
                        outcome="建议优化", analysis="Keep <b>historical text</b>")

        def archive(route):
            calls.append(route.request.method)
            return route.fulfill(json=dict(items=[archived]))

        page.route("**/api/meeting-items/pre-review", archive)
        self.show()
        self.assertEqual(calls, [])
        page.locator("#miPreArchive > summary").click()
        page.locator("#miPreArchiveBody summary").click()
        self.assertEqual(calls, ["GET"])
        self.assertIn("建议优化", page.locator("#miPreArchiveBody").inner_text())
        self.assertIn(archived["analysis"], page.locator("#miPreArchiveBody").inner_text())
        self.assertEqual(page.locator("#miPreArchiveBody :is(b, button, textarea, input)").count(), 0)
        self.assertEqual(page.locator('#mi-pending [data-topic="11"]').count(), 1)
        self.assertEqual(page.locator('#mi-pre_review [data-topic="11"]').count(), 0)
        self.assertNotIn("建议优化", page.locator("#miLayout").inner_text())
        self.assertIn("全部项目 3", page.locator("#recordProgress").inner_text())

    def open_ballot(self, *, member=LIAISON, scene="", can_vote=False, closed=False, role="operator", material=None,
                    own=None):
        page = self.page
        bucket = "in_progress" if scene else "pending"
        data = dict(topic_id="45", username=member, week=WEEK, bucket=bucket, number=2,
                    items=[], votes={"待定": 1}, can_vote=can_vote, closed=closed, ballot_rules=ballot_rules())
        if material:
            data["material"] = material
        if own:
            data["items"] = [dict(username=member, **own)]
        if scene:
            data["execution"] = dict(scene=scene, choices=data["ballot_rules"]["execution"][scene])
        writes = []
        page.on("request", lambda req: writes.append(urlsplit(req.url).path)
                if req.method == "POST" and "/api/client/" not in req.url else None)
        page.route("**/api/meeting-items/opinions*", lambda route: route.fulfill(json=data))
        page.evaluate("""([member,role,week,bucket])=>{
          state={session:{username:member,forum_username:member,role},records:[]};
          currentAgendaWeek=week;
          $('#view-overview').classList.remove('active');
          $('#view-meeting-items').classList.add('active');
          showMiDetail({post_id:'45',title:'Example'},MEETING_BUCKET_LABELS[bucket]);
        }""", [member, role, WEEK, bucket])
        page.locator(".mi-tally").wait_for()
        return writes

    def test_inherited_vote_needs_explicit_confirmation_or_withdrawal(self):
        page = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="carried",
                         own=dict(decision="拒绝", note="原话", origin_week="2026-12-09"))
        save, editor = page.locator(".mi-save-opinion"), page.locator(".mi-own-opinion")

        def answer(route):
            patch = route.request.post_data_json
            row = dict(username="hanssen", decision=patch.get("decision", "拒绝"), note=patch["note"])
            if "decision" not in patch:
                row.update(origin_week="2026-12-09")
            route.fulfill(json=dict(topic_id="45", week=WEEK, username="hanssen", number=2, bucket="pending",
                                    can_vote=True, material="carried", items=[row], ballot_rules=ballot_rules(),
                                    votes={"拒绝": 1} if row["decision"] else {}))

        page.route("**/api/meeting-items/opinions", answer)

        def submit(button):
            with page.expect_request("**/api/meeting-items/opinions") as post:
                button.click()
            page.locator(".mi-reload-opinions:enabled").wait_for()
            return post.value.post_data_json

        editor.fill("补充意见")
        self.assertEqual(save.inner_text(), "保留原票，更新留言")
        self.assertEqual(submit(save), dict(topic_id="45", week=WEEK, number=2, material="carried", note="补充意见"))
        self.assertEqual(save.inner_text(), "本周继续「拒绝」")
        self.assertEqual(submit(save)["decision"], "拒绝")
        page.locator(".mi-opinion-buttons [aria-pressed=true]").click()
        save.click()
        warning = page.locator(".mi-withdraw-dialog")
        self.assertEqual(submit(warning.get_by_role("button", name="撤票并留言"))["decision"], "")

    def test_comment_omits_existing_funding_and_scene(self):
        page = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="original", scene="milestone",
                         own=dict(decision="通过评审", budget="40%", note="已阅"))
        page.locator(".mi-own-opinion").fill("只补充依据")
        with page.expect_request("**/api/meeting-items/opinions") as post:
            page.locator(".mi-save-opinion").click()
        self.assertEqual(post.value.post_data_json, dict(topic_id="45", week=WEEK, number=2,
                                                         material="original", note="只补充依据"))

    def test_stale_note_is_preserved_without_adopting_a_newer_vote_on_refresh(self):
        p = self.page
        writes = self.open_ballot(member="hanssen", can_vote=True, material="original")
        editor, save = p.locator(".mi-own-opinion"), p.locator(".mi-save-opinion")
        restore = p.locator(".mi-restore-opinion")
        editor.fill("旧页面的补充")
        latest = dict(username="hanssen", number=2, bucket="pending", can_vote=True, material="new",
                      items=[dict(username="hanssen", decision="拒绝", note="新页面的意见")],
                      votes={"拒绝": 1}, ballot_rules=ballot_rules())

        def answer(route):
            if route.request.method == "POST" and route.request.post_data_json["material"] == "original":
                return route.fulfill(status=409, json={"error": "意见已更新，请刷新意见"})
            return route.fulfill(json=latest)

        p.route("**/api/meeting-items/opinions*", answer)
        save.click()
        p.get_by_text("意见已更新，请刷新意见", exact=True).wait_for()
        # The sidebar checks this exact text before navigating the workbench tab.
        status = p.locator(".mi-opinion-status")
        self.assertEqual(status.text_content(), "尚未提交")
        self.assertTrue(save.is_disabled())
        self.assertEqual(editor.input_value(), "旧页面的补充")
        p.locator(".mi-reload-opinions").click()
        restore.wait_for()
        self.assertEqual(status.text_content(), "尚未提交")
        self.assertIn("新页面的意见", p.locator(".mi-opinion-list").inner_text())
        self.assertEqual(editor.input_value(), "旧页面的补充")
        editor.fill("继续补充")
        p.locator(".mi-reload-opinions").click()
        p.locator(".mi-reload-opinions:enabled").wait_for()
        self.assertTrue(save.is_disabled())
        p.once("dialog", lambda dialog: dialog.dismiss())
        restore.click()
        self.assertEqual(editor.input_value(), "继续补充")
        self.assertEqual(writes, ["/api/meeting-items/opinions"])
        p.once("dialog", lambda dialog: dialog.accept())
        restore.click()
        self.assertEqual(editor.input_value(), "新页面的意见")
        self.assertEqual(p.evaluate("meetingOpinionEdits.size"), 0)
        editor.fill("核对后的补充")
        with p.expect_request("**/api/meeting-items/opinions") as request:
            save.click()
        data = request.value.post_data_json
        self.assertNotIn("decision", data)
        self.assertEqual((data["material"], data["note"]), ("new", "核对后的补充"))

    def test_reopening_a_project_keeps_the_version_of_unsent_changes(self):
        p = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="a")
        p.locator(".mi-opinion-buttons").get_by_text("待定", exact=True).click()
        p.locator(".mi-own-opinion").fill("保留草稿")
        for version, blocked in [("a", False), ("b", True), ("b", True)]:
            with self.subTest(version=version):
                self.open_ballot(member="hanssen", can_vote=True, material=version)
                self.assertEqual(p.locator(".mi-own-opinion").input_value(), "保留草稿")
                self.assertEqual(p.locator(".mi-save-opinion").is_disabled(), blocked)
                self.assertEqual(p.locator(".mi-restore-opinion").is_visible(), blocked)

    def test_refresh_recognizes_a_saved_ballot_after_a_lost_response(self):
        p = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="old")
        p.locator(".mi-opinion-buttons").get_by_text("待定", exact=True).click()
        p.locator(".mi-own-opinion").fill(" 请补充预算 ")
        saved = dict(username="hanssen", number=2, bucket="pending", can_vote=True, material="new",
                     items=[dict(username="hanssen", decision="待定", note="请补充预算")],
                     votes={"待定": 1}, ballot_rules=ballot_rules())
        p.route("**/api/meeting-items/opinions*", lambda r: r.abort() if r.request.method == "POST"
                else r.fulfill(json=saved))
        p.locator(".mi-save-opinion").click()
        p.locator(".mi-reload-opinions:enabled").wait_for()
        self.assertEqual(p.locator(".mi-opinion-status").text_content(), "尚未提交")
        p.locator(".mi-reload-opinions").click()
        p.locator(".mi-opinion-list", has_text="请补充预算").wait_for()
        self.assertEqual(p.evaluate("meetingOpinionEdits.size"), 0)
        self.assertNotEqual(p.locator(".mi-opinion-status").text_content(), "尚未提交")
        self.assertTrue(p.locator(".mi-save-opinion").is_disabled())
        self.assertIn("无新修改", p.locator(".mi-save-opinion").inner_text())
        p.locator(".mi-own-opinion").fill("请同时核对预算来源")
        self.assertTrue(p.locator(".mi-save-opinion").is_enabled())

    def test_late_success_does_not_clear_newer_edits(self):
        p, held = self.page, []
        self.open_ballot(material="old")
        p.locator(".mi-own-opinion").fill("第一次提交")
        p.route("**/api/meeting-items/opinions", lambda route: held.append(route))
        with p.expect_request("**/api/meeting-items/opinions"):
            p.locator(".mi-save-opinion").click()
        self.assertEqual(p.locator(".mi-opinion-status").text_content(), "尚未提交")
        self.open_ballot(material="old")
        p.locator(".mi-own-opinion").fill("后来写的意见")
        with p.expect_request("**/api/business-records"):
            held[0].fulfill(json=dict(username=LIAISON, number=2, bucket="pending", can_vote=False, material="new",
                                      items=[dict(username=LIAISON, decision="", note="第一次提交")], votes={}))
        self.open_ballot(material="new", own=dict(decision="", note="第一次提交"))
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "后来写的意见")
        self.assertTrue(p.locator(".mi-save-opinion").is_disabled())

    def test_meeting_conflict_names_the_required_refresh_action(self):
        p = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="old")
        p.locator(".mi-own-opinion").fill("交接时提交的意见")
        p.route("**/api/meeting-items/opinions", lambda r: r.fulfill(status=409, json={"error": "会议进度已变化，请同步后重试"}))
        p.locator(".mi-save-opinion").click()
        p.locator(".mi-opinion-notice", has_text="刷新意见").wait_for()
        self.assertTrue(p.locator(".mi-save-opinion").is_disabled())

    def test_keeping_a_note_takes_the_latest_vote_and_checks_the_next_version(self):
        p = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="old")
        p.locator(".mi-own-opinion").fill("我写的意见")
        writes = self.open_ballot(member="hanssen", can_vote=True, material="new",
                                  own=dict(decision="拒绝", note=""))
        p.locator(".mi-keep-opinion").click()
        self.assertEqual(writes, [])
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "我写的意见")
        self.assertEqual(p.locator(".mi-opinion-buttons [aria-pressed=true]").inner_text(), "拒绝")
        p.route("**/api/meeting-items/opinions", lambda r: r.fulfill(status=409, json={"error": "请刷新意见"}))
        with p.expect_request("**/api/meeting-items/opinions") as post:
            p.locator(".mi-save-opinion").click()
        body = post.value.post_data_json
        self.assertNotIn("decision", body)
        self.assertEqual((body["note"], body["material"]), ("我写的意见", "new"))
        p.locator(".mi-opinion-notice", has_text="请刷新意见").wait_for()
        self.assertTrue(p.locator(".mi-save-opinion").is_disabled())

    def test_keeping_a_vote_does_not_overwrite_a_newer_note(self):
        p = self.page
        self.open_ballot(member="hanssen", can_vote=True, material="old", own=dict(decision="通过", note="原文"))
        p.locator(".mi-opinion-buttons").get_by_text("待定", exact=True).click()
        self.open_ballot(member="hanssen", can_vote=True, material="new", own=dict(decision="通过", note="新留言"))
        p.locator(".mi-keep-opinion").click()
        self.assertEqual(p.locator(".mi-own-opinion").input_value(), "新留言")
        with p.expect_request("**/api/meeting-items/opinions") as post:
            p.locator(".mi-save-opinion").click()
        body = post.value.post_data_json
        self.assertEqual((body["decision"], body["note"]), ("待定", "新留言"))

    def test_conflicting_edits_to_the_same_note_need_confirmation_before_reuse(self):
        p = self.page
        self.open_ballot(material="first")
        editor = p.locator(".mi-own-opinion")
        editor.fill("本页留言")
        writes = self.open_ballot(material="second", own=dict(decision="", note="其他页面的留言"))
        keep = p.locator(".mi-keep-opinion")
        p.once("dialog", lambda dialog: dialog.dismiss())
        keep.click()
        self.assertTrue(p.locator(".mi-save-opinion").is_disabled())
        p.once("dialog", lambda dialog: dialog.accept())
        keep.click()
        self.assertEqual(editor.input_value(), "本页留言")
        self.assertTrue(p.locator(".mi-save-opinion").is_enabled())
        self.assertEqual(writes, [])

    def test_keeping_a_note_preserves_the_latest_partial_amount_and_basis_together(self):
        p = self.page
        p.add_script_tag(path=STATIC / "partial_settlement.js")
        original = dict(decision="部分通过并结项", note="", budget="20", budget_basis="add")
        self.open_ballot(member="hanssen", can_vote=True, scene="final", material="old", own=original)
        p.locator(".mi-own-opinion").fill("金额已核对")
        latest = dict(original, budget="35", budget_basis="cut")
        self.open_ballot(member="hanssen", can_vote=True, scene="final", material="new", own=latest)
        p.locator(".mi-keep-opinion").click()
        self.assertEqual(p.locator(".mi-vote-budget").input_value(), "35")
        self.assertEqual(p.locator(".mi-opinions .partial-mode").input_value(), "cut")
        with p.expect_request("**/api/meeting-items/opinions") as post:
            p.locator(".mi-save-opinion").click()
        body = post.value.post_data_json
        self.assertEqual(body, dict(topic_id="45", week=WEEK, number=2, material="new", note="金额已核对"))

    def test_refresh_cannot_silently_discard_a_note_when_the_round_ends(self):
        p = self.page
        editor, reload = p.locator(".mi-own-opinion"), p.locator(".mi-reload-opinions")
        for number, closed in [(3, False), (2, True)]:
            with self.subTest(number=number, closed=closed):
                writes = self.open_ballot(material="open")
                editor.fill("尚未提交的旧轮留言")
                changed = dict(username=LIAISON, number=number, bucket="pending", closed=closed,
                               items=[], votes={}, can_vote=False, material="changed")
                p.route("**/api/meeting-items/opinions*", lambda route: route.fulfill(json=changed))
                p.once("dialog", lambda dialog: dialog.dismiss())
                reload.click()
                p.locator(".mi-opinion-notice", has_text="请先复制").wait_for()
                self.assertEqual(editor.input_value(), "尚未提交的旧轮留言")
                self.assertTrue(p.locator(".mi-save-opinion").is_disabled())
                p.once("dialog", lambda dialog: dialog.accept())
                reload.click()
                p.locator(".mi-opinion-week", has_text="本轮已发布" if closed else "第 3 轮").wait_for()
                self.assertEqual(editor.input_value(), "")
                self.assertEqual(p.evaluate("meetingOpinionEdits.size"), 0)
                self.assertEqual(writes, [])

    def test_liaison_preview_never_writes_votes_or_marks_member_busy(self):
        writes = self.open_ballot()
        find = self.page.locator
        self.assertIn("不计票", find(".mi-preview-hint").inner_text())
        self.assertEqual(find(".mi-opinion-buttons button").all_text_contents(), ["通过", "待定", "拒绝"])
        original = find(".mi-tally").inner_text()
        find(".mi-opinion-buttons button").filter(has_text="待定").click()
        find(".mi-lean").check()
        find(".mi-preview-submit").click()
        self.assertIn("预览", find(".mi-preview-status").inner_text())
        self.assertIn("偏拒绝", find(".mi-preview-status").inner_text())
        self.assertEqual(find(".mi-tally").inner_text(), original)
        self.assertEqual(self.page.evaluate("meetingOpinionEdits.size"), 0)
        self.assertTrue(find(".mi-submit-note").is_disabled())
        self.assertEqual(writes, [])

    def test_liaison_real_note_excludes_preview_decision_and_funding(self):
        writes = self.open_ballot(scene="milestone")
        find = self.page.locator
        note = "请补充验收记录。"
        find(".mi-own-opinion").fill(note)
        find(".mi-opinion-buttons button").filter(has_text="通过评审").click()
        find(".mi-vote-budget").fill("40%")
        find(".mi-preview-submit").click()
        self.assertIn("40%", find(".mi-preview-status").inner_text())
        self.assertEqual(find(".mi-own-opinion").input_value(), note)
        staged, = self.page.evaluate("[...meetingOpinionEdits.values()]")
        self.assertEqual(staged["note"], note)
        self.assertFalse(staged.get("decision") or staged.get("budget"))
        self.assertEqual(writes, [])
        with self.page.expect_request("**/api/meeting-items/opinions") as posted:
            find(".mi-submit-note").click()
        body = posted.value.post_data_json
        self.assertEqual(writes, ["/api/meeting-items/opinions"])
        self.assertEqual(body, dict(topic_id="45", week=WEEK, number=2, note=note))

    def test_voting_member_still_submits_real_ballot_and_funding(self):
        writes = self.open_ballot(member="hanssen", scene="milestone", can_vote=True)
        find = self.page.locator
        self.assertTrue(find(".mi-preview-submit").is_hidden())
        find(".mi-opinion-buttons button").filter(has_text="通过评审").click()
        find(".mi-vote-budget").fill("40%")
        self.assertEqual(writes, [])
        with self.page.expect_request("**/api/meeting-items/opinions") as posted:
            find(".mi-save-opinion").click()
        body = posted.value.post_data_json
        self.assertEqual((body["decision"], body["budget"], body["review_scene"]), ("通过评审", "40%", "milestone"))

    def test_account_switch_keeps_the_warning_during_meeting_sync(self):
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        p.locator(".live-main [data-live-action=next]").wait_for()
        p.route("**/api/live-meeting", lambda route: route.fulfill(
            status=403, json={"error": "CSRF"}) if route.request.method == "POST" else route.fallback())
        p.route("**/api/workbench", lambda route: route.fulfill(json={
            "session": {"username": "other", "csrf_token": "new"}}))
        p.evaluate("window.dispatchEvent(new Event('pageshow'))")
        p.locator(".live-main .live-warning").filter(has_text="身份").wait_for()
        self.assertEqual(p.evaluate("state.session.username"), LIAISON)

    def test_account_switch_does_not_replay_or_discard_a_ballot(self):
        writes = self.open_ballot(member="member-a", can_vote=True)
        p = self.page
        p.evaluate("state.config={team_mode:true}; csrf='original'")
        p.route("**/api/meeting-items/opinions", lambda route: route.fulfill(
            status=403, json={"error": "CSRF 校验失败"}))
        p.route("**/api/workbench", lambda route: route.fulfill(json={
            "config": {"team_mode": True},
            "session": {"username": "member-b", "forum_username": "member-b", "csrf_token": "other"}}))
        p.locator(".mi-opinion-buttons button").filter(has_text="待定").click()
        editor = p.locator(".mi-own-opinion")
        editor.fill("Please clarify the scope.")
        p.locator(".mi-save-opinion").click()
        p.locator(".mi-opinion-notice").filter(has_text="登录身份已变化").wait_for()
        self.assertEqual(p.locator(".mi-opinion-status").text_content(), "尚未提交")
        self.assertEqual(p.evaluate("document.documentElement.dataset.sparkUnsaved"), "1")
        self.assertEqual(writes, ["/api/meeting-items/opinions"])
        # Task toggles also refresh the workbench after a rejected write.
        p.route("**/api/tasks/1/toggle", lambda route: route.fulfill(status=403, json={"error": "CSRF"}))
        checked = p.evaluate("""async () => {
          state.tasks=[{id:1,done:false}];
          const task={dataset:{id:'1'},checked:true};
          await toggleTask(task);
          return task.checked;
        }""")
        self.assertFalse(checked)
        self.assertEqual(writes, ["/api/meeting-items/opinions", "/api/tasks/1/toggle"])
        self.assertEqual(p.evaluate("[state.session.username, csrf]"), ["member-a", "original"])
        self.assertEqual(editor.input_value(), "Please clarify the scope.")
        self.assertEqual(p.locator(".mi-opinion-buttons [aria-pressed=true]").inner_text(), "待定")

    def test_preview_is_restricted_to_the_liaison_in_a_writable_session(self):
        for role, member in (("viewer", LIAISON), ("operator", "another-account")):
            with self.subTest(role=role):
                writes = self.open_ballot(member=member, role=role)
                self.assertEqual(self.page.locator(".mi-opinion-buttons button").count(), 0)
                self.assertTrue(self.page.locator(".mi-preview-submit").is_hidden())
                self.assertEqual(writes, [])

    def test_closed_round_does_not_offer_liaison_preview(self):
        writes = self.open_ballot(closed=True)
        self.assertTrue(self.page.locator(".mi-preview-submit").is_hidden())
        self.assertTrue(self.page.locator(".mi-own-opinion").is_disabled())
        self.assertEqual(writes, [])

    def test_complete_agenda_lists_and_visits_optional_projects_in_order(self):
        self.room.update(can_skip=True, busy=[], majority="", missing=["hanssen", "zz_tovarishch", "yixiu.ckbfans.bit"])
        self.show()
        p = self.page
        p.evaluate("""() => {
          const item=state.agenda.items.in_progress[0];
          Object.assign(item,{agenda_label:'立项跟进',review_optional:true,
            agenda_hint:'核对资助条件、收款钱包、约定更新时间和首款发放记录。'});
          state.records=[{topic_id:'32',week:state.agenda.week,phase:'in_progress',execution:{quiet:true},
            alerts:[],publications:[],drafts:[],history:[],formal:[],new_floors:[7,8],votes:{}}];
          Object.assign(state.agenda.items.pending[0],{agenda_label:'本周无更新',review_optional:true});
          renderMeetingItems();
        }""")
        stats = p.locator("#recordProgress")
        for label in ("全部项目 3", "立项跟进 1", "无需回复 1", "本周无更新 1", "待评审 1"):
            self.assertIn(label, stats.inner_text())
        self.assertNotIn("待评审", p.locator("#mi-pending").inner_text())
        self.assertIn("立项跟进", p.locator("#mi-in_progress").inner_text())
        stats.get_by_text("本周无更新 1", exact=True).click()
        self.assertEqual(p.locator(".mi-item").count(), 1)
        p.locator("#liveAuto").check()
        p.locator("#liveEnter").click()
        p.locator(".live-main .live-skip").wait_for()
        self.assertEqual(self.calls[0], dict(action="start", topics=["32", "11", "90"]))
        self.assertEqual(p.evaluate("fixture.session.current.topic_id"), "32")
        self.assertIn("可按需表决", p.locator(".live-main").inner_text())
        self.assertIn("收款钱包", p.locator("#miDetail .mi-agenda-hint").inner_text())
        self.step("skip")
        p.wait_for_function("fixture.session.current?.topic_id==='11'")
        self.assertIn("本周无更新", p.locator(".live-main").inner_text())
        self.assertEqual([c for c in self.calls if c["action"] != "heartbeat"][1:],
                         [dict(action="skip", session_id="session-123", revision=1, token="t1", force=False)])
        self.assertEqual(p.evaluate("fixture.called"), [["prepare", ""]])
        self.step("queue")
        self.assertIn("已跳过 · In-Progress · #32", p.locator(".live-schedule").inner_text())
        self.assertIn("讨论中 · Pending · #11", p.locator(".live-schedule").inner_text())
        p.locator(".live-dialog button").click()
        self.step("skip")
        p.wait_for_function("fixture.session.phase==='review'")
        self.assertEqual(p.locator(".live-main .live-skip").count(), 0)
        self.assertIn("已跳过 2 项", p.locator(".live-main").inner_text())
        self.assertEqual(p.evaluate("fixture.called"), [["prepare", ""]])

    def test_popup_skip_requires_explicit_confirmation_if_member_is_typing(self):
        self.room.update(can_skip=True)
        self.show(popup=True)
        with self.page.context.expect_page(timeout=5000) as detached:
            self.page.locator("#liveEnter").click()
        popup = detached.value
        self.addCleanup(popup.close)
        popup.set_default_timeout(3800)
        popup.set_viewport_size(dict(width=340, height=610))
        button = popup.locator(".live-mini .live-skip")
        button.wait_for()
        self.assertTrue(button.evaluate("e=>e.getBoundingClientRect().right<=innerWidth"))
        popup.once("dialog", lambda dialog: dialog.dismiss())
        button.click()
        self.assertFalse(any(c["action"] == "skip" for c in self.calls))
        popup.once("dialog", lambda dialog: dialog.accept())
        button.click()
        self.page.wait_for_function("fixture.session.current?.topic_id==='11'")
        self.assertEqual([c for c in self.calls if c["action"] == "skip"],
                         [dict(action="skip", session_id="session-123", revision=1, token="t1", force=True)])

    def test_follower_does_not_see_skip_even_on_an_optional_item(self):
        self.start()
        self.room.update(member="hanssen", can_skip=False)
        self.show()
        self.page.evaluate("""() => {
          Object.assign(state.agenda.items.in_progress[0], {agenda_label:'无需回复', review_optional:true});
          renderMeetingItems();
        }""")
        self.page.locator("#liveEnter").click()
        self.page.locator(".live-main [data-live-action=leave]").wait_for()
        self.assertIn("无需回复", self.page.locator(".live-main").inner_text())
        self.assertEqual(self.page.locator("[data-live-action=skip]").count(), 0)

    def test_voting_host_can_skip_but_must_finish_their_own_input_first(self):
        self.start()
        self.room.update(member="hanssen", host="hanssen", can_skip=True, busy=[])
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        p.locator(".mi-own-opinion:enabled").wait_for()
        p.evaluate("fixture.speech=true")
        self.step("skip")
        self.assertFalse(any(c["action"] == "skip" for c in self.calls))
        self.assertIn("转写", p.locator(".live-main").inner_text())
        p.evaluate("fixture.speech=false")
        self.step("skip")
        p.wait_for_function("fixture.session.current?.topic_id==='11'")
        self.assertEqual(sum(c["action"] == "skip" for c in self.calls), 1)

    def test_host_approval_requires_fresh_confirmation_and_named_exceptions(self):
        self.show()
        p = self.page
        p.evaluate("""() => {
          state.agenda.items.pending[0].agenda_label='需回复';
          renderMeetingItems();
        }""")
        p.get_by_role("button", name="需回复 1", exact=True).click()
        self.assertEqual(p.locator(".mi-item").count(), 1)
        self.assertIn("CellCat", p.locator(".mi-item").inner_text())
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

    def test_rejection_invitation_requires_host_selection(self):
        self.room.update(majority="拒绝", busy=[], missing=[])
        self.queue.pop(0)
        self.show()
        p = self.page
        p.locator("#liveEnter").click()
        self.step("next")
        box = p.locator(".live-dialog")
        invitation = box.locator("[name=resubmission]")
        self.assertEqual(invitation.input_value(), "unspecified")
        invitation.select_option("allow")
        box.locator("[name=decision]").select_option("defer")
        self.assertTrue(invitation.is_hidden())
        box.locator("[name=decision]").select_option("拒绝")
        self.assertEqual(invitation.input_value(), "unspecified")
        invitation.select_option("deny")
        box.locator("button[type=submit]").click()
        p.wait_for_function("fixture.session.phase==='review'")
        result, = [c for c in self.calls if c["action"] == "next"]
        self.assertEqual((result["decision"], result["resubmission"]), ("拒绝", "deny"))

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
