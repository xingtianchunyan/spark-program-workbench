"""Browser regressions for the persistent read-only proposal tab. No network or microphone."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

PANEL = Path(__file__).resolve().parents[1]/"browser-extension"/"spark-review-panel"


class ProposalPanelTest(unittest.TestCase):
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
        p = self.page = self.browser.new_page(offline=True, viewport={"width":315, "height":650})
        self.addCleanup(p.close)
        p.set_default_timeout(4000)
        self.errors = []
        p.on("pageerror", lambda error: self.errors.append(str(error)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.hostname != "panel.invalid" or url.path[1:] not in {p.name for p in PANEL.iterdir()}:
                self.errors.append(route.request.url)
                return route.abort()
            return route.fulfill(path=PANEL / url.path[1:])

        p.route("**/*",serve)
        p.add_init_script("""
          const alpha={topic_id:'101',title:'Alpha',bucket:'in_progress',number:1,
            overdue_7d:true, warning:'上次同步 2026-12-15',
            execution:{scene:'milestone', reason:'首次更新逾期', choices:['通过评审','待补充说明']}};
          const beta={topic_id:'202',title:'Beta',bucket:'pending',number:2};
          const old={topic_id:'303',title:'Archived',bucket:'pre_review',archived:true};
          const profile={week:'2026-12-16',member:'hanssen',csrf_token:'synthetic',can_vote:true,
            projects:[alpha,beta], detail_projects:[alpha,beta,old]};
          const room={active:true,member:profile.member,host:'xingtianchunyan',week:profile.week,
            phase:'discussion',session_id:'session',revision:1,current:alpha,queue:[alpha,beta],
            index:0, opinions:[],votes:{},missing:[],busy:[]};
          let active='101', tabEvent;
          window.chrome=window.chrome || {};
          window.opened=[];window.writes=[];window.reads=[];window.requests=[];
          window.asLiaison=async(closed=false)=>{
            alpha.closed=closed;
            profile.member=room.member='xingtianchunyan';
            profile.can_vote=false;
            room.active=false;
            await refresh(false);
          };
          chrome.tabs={query:async()=>[{url:'https://talk.nervos.org/t/'+active}],
            onActivated:{addListener:f=>{tabEvent=f}},onUpdated:{addListener(){}},
            create:async info=>{opened.push(info.url);return {id:5}}};
          window.talk=async id=>{active=id;await tabEvent()};
          window.next=async()=>{room.current=beta;room.index++;room.revision++;await PanelMeeting.refresh()};
          window.SpeechRecognition=class {
            start(){window.speech=this;this.onstart()}
            stop(){this.onend()}
            say(text){const r=[{transcript:text}];r.isFinal=true;this.onresult({results:[r],resultIndex:0})}
          };
          window.fetch=async (address,options)=>{
            const url=new URL(address), path=url.pathname.slice(5), topic_id=url.searchParams.get('topic_id');
            const p=profile.detail_projects.find(p=>p.topic_id===topic_id);
            requests.push(path);
            const body=options.body && JSON.parse(options.body);
            const json=(obj,status=200)=>new Response(JSON.stringify(obj),{status});
            if (body && body.action!=='heartbeat') writes.push(body);
            if (path==='review-panel') return json(profile);
            if (path==='live-meeting') return json(room);
            if (path==='meeting-items/opinions') return json({...p,username:profile.member,items:[],votes:{},
              can_vote:profile.can_vote,ballot_rules:{primary:['通过','待定','拒绝'],
                counted_as:{'待定 · 偏拒绝':'拒绝'},options:{'待定':{choice:'待定 · 偏拒绝',label:'偏拒绝'}}}});
            if (path==='review-panel/detail') {
              reads.push(topic_id);
              if (window.delay===topic_id) await new Promise(done=>window.release=done);
              if (window.expired) return json({},401);
              if (!p) return json({},404);
              return json({...p, member:profile.member, week:profile.week, author:'alice',
                body:'<em>plain text</em>', update:'Update '+p.title, majority:'通过',
                opinions:[{username:'B',decision:'通过',note:'Checked'}],
                pre_review:p===old?{outcome:'已预审',analysis:'Preliminary notes'}:null,
                weekly:{entries:[{summary:'Weekly brief',links:[{floor:8,url:'https://untrusted.invalid/'}]}]},
                history:[{week:'2026-12-09',outcome:'待定',text:'Previously discussed'}]});
            }
            if (path==='drafts'||path.startsWith('voice')) return json({});
            throw new Error('Unexpected request '+address);
          };
        """)
        p.goto("https://panel.invalid/panel.html")
        p.locator("main>textarea").wait_for()

    def tearDown(self):
        self.assertFalse(self.errors)

    def test_read_other_topic_preserving_vote_text_amount_and_speech(self):
        p=self.page
        p.get_by_role("button",name="通过评审",exact=True).click()
        p.locator("[name=suggested_budget]").fill("40%")
        p.locator("main>textarea").fill("本人意见")
        p.locator(".pv-mic").click()
        p.get_by_text("同意并开启",exact=True).click()
        p.wait_for_function("PanelVoice.listening()")
        p.locator("#proposalTab").click()
        p.evaluate("talk('202')")
        p.get_by_text("Update Beta").wait_for()
        self.assertIn('评审仍为 #101',p.locator("#proposalEditing").inner_text())
        self.assertTrue(p.locator("#actions").is_hidden())
        self.assertFalse(p.locator("#proposalBody textarea, #proposalBody em").count())
        self.assertTrue(p.locator("#proposalBody").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.evaluate("speech.say('检查完成')")
        p.locator("#reviewTab").click()
        self.assertTrue(p.evaluate("PanelVoice.listening()"))
        self.assertEqual(p.locator("[name=suggested_budget]").input_value(),"40%")
        self.assertIn("本人意见",p.locator("main>textarea").input_value())
        self.assertIn("检查完成",p.locator("main>textarea").input_value())
        self.assertEqual(p.locator("main h1").inner_text(),"Alpha")
        self.assertFalse(p.evaluate("writes"))
        p.locator(".pv-mic").click()
        p.locator("footer button").click()
        p.wait_for_function("writes.length===1")
        self.assertEqual(p.evaluate("writes[0].topic_id"),"101")
        self.assertEqual(p.evaluate("writes[0].budget"),"40%")

    def test_liaison_preview_is_local_and_separate_from_real_comment(self):
        p=self.page
        p.evaluate("asLiaison()")
        p.get_by_text("待办 0",exact=True).wait_for()
        p.get_by_text("全部项目",exact=True).click()
        p.locator("main .card").filter(has_text="Beta").click()
        box=p.get_by_role("region",name="委员评审预览")
        box.get_by_text("委员评审 · 仅预览，不计票",exact=True).wait_for()
        self.assertTrue(p.get_by_text("提交留言",exact=True).is_disabled())
        p.evaluate("requests.length=0")
        box.get_by_role("button",name="待定").click()
        box.get_by_label("偏拒绝").check()
        self.assertIn("模拟票向 · 拒绝",box.inner_text())
        box.get_by_text("模拟提交评审").click()
        self.assertIn("待定 · 偏拒绝 · 未发送，不计票",box.inner_text())
        self.assertEqual(p.evaluate("requests"),[])
        self.assertFalse(p.evaluate("state.dirty || state.busy || state.editor.choice()"))
        p.locator("#home").click()
        p.get_by_text("待办 0",exact=True).wait_for()
        p.locator("main .card").filter(has_text="Alpha").click()
        box.get_by_text("模拟提交评审").wait_for()
        p.evaluate("requests.length=0")
        box.get_by_text("通过评审",exact=True).click()
        box.locator("input[name=preview_budget]").fill("110%")
        box.get_by_text("模拟提交评审").click()
        self.assertIn("不超过 100%",box.inner_text())
        box.locator("input[name=preview_budget]").fill("40%")
        box.get_by_text("模拟提交评审").click()
        self.assertIn("通过评审 · 40% · 未发送，不计票",box.inner_text())
        self.assertTrue(p.locator("main").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertFalse(p.evaluate("state.dirty || state.busy || state.editor.choice()"))
        self.assertEqual(p.evaluate("requests"),[])
        self.assertFalse(p.evaluate("writes"))
        p.locator("main>textarea").fill("请核对演示")
        p.get_by_text("提交留言",exact=True).click()
        p.wait_for_function("writes.length===1")
        body=p.evaluate("writes[0]")
        self.assertEqual(body["decision"],"")
        self.assertEqual(body["note"],"请核对演示")
        self.assertNotIn("budget",body)
        self.assertNotIn("40%",str(body))
        p.get_by_text("待办 0",exact=True).wait_for()

    def test_closed_project_has_no_practice_or_comment_actions(self):
        p=self.page
        p.evaluate("asLiaison(true)")
        p.get_by_text("全部项目",exact=True).click()
        p.locator("main .card").filter(has_text="Alpha").click()
        p.get_by_text("本轮已发布",exact=True).wait_for()
        self.assertFalse(p.locator("main .practice, main textarea, footer button").count())
        self.assertFalse(p.evaluate("writes"))

    def test_archive_links_races_unknown_and_signout(self):
        p=self.page
        p.evaluate("window.delay='101'")
        p.locator("#proposalTab").click()
        p.wait_for_function("window.release!==undefined")
        p.evaluate("talk('202')")
        p.get_by_text("Update Beta").wait_for()
        p.evaluate("release()")
        p.get_by_text("查看跟帖 #8 ↗").click()
        self.assertEqual(p.evaluate("opened"),["https://talk.nervos.org/t/202/8"])
        p.locator("#proposalPicker").select_option("303")
        p.get_by_text("Update Archived").wait_for()
        self.assertIn("归档记录",p.locator("#proposalBody").inner_text())
        self.assertIn("历史预审存档（只读）",p.locator("#proposalBody").inner_text())
        self.assertIn("Preliminary notes",p.locator("#proposalBody").text_content())
        self.assertIn("Previously discussed",p.locator("#proposalBody").text_content())
        self.assertNotIn("Update Alpha",p.locator("#proposalBody").text_content())
        p.evaluate("talk('404')")
        p.locator("#proposalPicker").select_option("")
        p.get_by_text("工作台未收录",exact=False).wait_for()
        self.assertNotIn("Archived",p.locator("#proposalBody").text_content())
        p.evaluate("window.expired=true;talk('202')")
        p.get_by_text("打开钱包登录",exact=True).wait_for()
        self.assertTrue(p.locator("#panelTabs").is_hidden())
        self.assertFalse(p.locator("#proposalBody").text_content())
        self.assertFalse(p.locator("#proposalPicker").text_content())
        self.assertFalse(p.evaluate("writes"))

    def test_meeting_follows_host_and_personal_browsing_cannot_change_the_vote(self):
        p=self.page
        p.get_by_role("button",name="加入会议").click()
        p.get_by_role("button",name="退出跟随").wait_for()
        p.locator("#proposalTab").click()
        p.get_by_text("Update Alpha").wait_for()
        detail=p.locator("#proposalBody").inner_text()
        self.assertIn("上次同步 2026-12-15",detail)
        self.assertIn("首次更新逾期",detail)
        self.assertNotIn("委员会回复超过 7 天",detail)
        p.evaluate("talk('303')")
        self.assertEqual(p.locator("#proposalBody h1").inner_text(),"Alpha")
        p.locator("#personalProposal").click()
        p.get_by_text("Update Archived").wait_for()
        self.assertIn("会议评审仍为 #101",p.locator("#proposalEditing").inner_text())
        p.evaluate("next()")
        self.assertIn("会议评审仍为 #202",p.locator("#proposalEditing").inner_text())
        self.assertEqual(p.locator("#proposalBody h1").inner_text(),"Archived")
        self.assertEqual(p.evaluate("opened"),["https://talk.nervos.org/t/101"])
        p.locator("#hostProposal").click()
        p.get_by_text("Update Beta").wait_for()
        p.locator("#reviewTab").click()
        self.assertEqual(p.locator("main h1").inner_text(),"Beta")
        self.assertFalse(p.evaluate("writes"))
