"""Browser regressions for the proposal tab and local tutorial. No network or microphone."""
import json
import os
from pathlib import Path
import unittest
from time import monotonic
from urllib.parse import urlsplit

PANEL = Path(__file__).resolve().parents[1]/"browser-extension"/"spark-review-panel"


def wait_for_panel(page, expression):
    # Chromium may block Playwright's wait_for_function string evaluation under
    # the MV3 script-src policy. Poll the same read-only test predicates.
    deadline = monotonic() + 4
    while not page.evaluate(expression):
        if monotonic() >= deadline:
            raise AssertionError(f"Panel state did not settle: {expression}")
        page.wait_for_timeout(20)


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
            if url.path == "/panel.html":
                manifest = json.loads((PANEL/"manifest.json").read_text(encoding="utf-8"))
                return route.fulfill(path=PANEL/"panel.html", headers={
                    "Content-Security-Policy": manifest["content_security_policy"]["extension_pages"]})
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
          window.fixture={alpha,beta,profile,room};
          window.setProposal=fields=>Object.assign(alpha,fields);
          window.asLiaison=async(closed=false)=>{
            alpha.closed=closed;
            profile.member=room.member='xingtianchunyan';
            profile.can_vote=false;
            room.active=false;
            await refresh(false);
          };
          chrome.windows={create:async info=>{opened.push(info.url);return {id:7}}};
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
            if (path==='meeting-items/scene') {
              window.sceneRequest={method:options.method,csrf:options.headers['X-CSRF-Token']};
              if (window.stale) return json({error:'评审事项已变化，请刷新。'},409);
              alpha.number++;
              alpha.execution={scene:body.review_scene,manual:true,suggested_scene:'milestone',
                choices:['部分通过并结项','通过并结项']};
              alpha.scene_edit={token:'second'};
              if (window.loseProject) profile.projects=[beta];
              return json({...alpha,username:profile.member,items:[],votes:{},can_vote:false});
            }
            if (path==='meeting-items/opinions') return json({...p,username:profile.member,items:[],votes:{},
              can_vote:profile.can_vote,ballot_rules:{primary:['通过','待定','拒绝'],
                counted_as:{'待定 · 偏拒绝':'拒绝'},options:{'待定':{choice:'待定 · 偏拒绝',label:'偏拒绝'}}}});
            if (path==='review-panel/detail') {
              reads.push(topic_id);
              if (window.delay===topic_id) await new Promise(done=>window.release=done);
              if (window.expired) return json({},401);
              if (!p) return json({},404);
              return json({...p, member:profile.member, week:profile.week, author:'alice',
                body:p.body||'<em>plain text</em>', update:p.update||'Update '+p.title, majority:'通过',
                opinions:[{username:'B',decision:'通过',note:'Checked'}],
                pre_review:p===old?{outcome:'已预审',analysis:'Preliminary notes'}:null,
                weekly:{entries:[{summary:'Weekly brief',links:[{floor:8,url:'https://untrusted.invalid/'}]}]},
                history:[{week:'2026-12-09',outcome:'待定',text:'Previously discussed'}]});
            }
            if (path==='drafts') return json({drafts:window.pendingDrafts||[]});
            if (path.startsWith('voice')) return json({});
            throw new Error('Unexpected request '+address);
          };
        """)
        # Loading packaged styles and the practice snapshot can take longer on a busy CI runner.
        p.goto("https://panel.invalid/panel.html",timeout=15000)
        p.locator("main>textarea").wait_for(timeout=15000)

    def tearDown(self):
        self.assertFalse(self.errors)

    def start_panel_practice(self):
        dialog=self.page.locator("dialog#sparkTraining[open]")
        # The first chapter compiles the real page and sidebar styles in the isolated view.
        dialog.locator('.st-recommended[data-go="panel"]').click(timeout=15000)

    def test_tutorial_keeps_the_real_review_and_read_only_detail_intact(self):
        p=self.page
        p.get_by_role("button",name="通过评审",exact=True).click()
        p.locator("[name=suggested_budget]").fill("40%")
        p.locator("main>textarea").fill("未发送的意见")
        launch=p.locator('button[data-spark-tour="panel"]:visible')
        dialog=p.locator("dialog#sparkTraining[open]")
        self.assertEqual(launch.count(),1)
        self.assertTrue(p.locator("header > .row").first.evaluate(
            "row=>row.scrollWidth<=row.clientWidth && row.offsetHeight<48"))
        saved_choice=p.evaluate("state.editor.choice()")
        launch.click()
        self.start_panel_practice()
        self.assertTrue(dialog.evaluate("d=>d.matches(':modal') && d.scrollWidth<=d.clientWidth"))
        self.assertNotIn("未发送的意见",dialog.locator("#screen").inner_text())
        # IDs in the practice DOM intentionally match the live panel. Never leak its keystrokes.
        p.evaluate("""()=>{
          window.tourKeys=[];
          document.addEventListener('keydown', e=>tourKeys.push(e.key));
        }""")
        p.keyboard.press("Control+s")
        dialog.locator("#coach #catalog").click()
        dialog.locator(".st-directory [data-start]").click()
        p.keyboard.press("Control+s")
        p.keyboard.press("ArrowRight")
        self.assertEqual(p.evaluate("tourKeys"),[])
        # Keep the real pending vote intact across tab updates and header rebinds.
        p.evaluate("talk('202')")
        self.assertTrue(dialog.is_visible())
        p.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        p.locator("#proposalTab").click()
        p.get_by_text("Update Beta").wait_for()
        self.assertEqual(launch.count(),1)
        launch.click()
        dialog.locator(".st-directory [data-exit]").click()
        dialog.wait_for(state="hidden")
        self.assertEqual(p.locator("#proposalBody h1").inner_text(),"Beta")
        p.locator("#reviewTab").click()
        self.assertTrue(p.evaluate("state.dirty && state.editor.topic==='101'"))
        self.assertEqual(p.evaluate("state.editor.choice()"),saved_choice)
        self.assertEqual(p.locator("[name=suggested_budget]").input_value(),"40%")
        self.assertEqual(p.locator("main>textarea").input_value(),"未发送的意见")
        self.assertFalse(p.evaluate("writes.length || opened.length || PanelVoice.listening()"))

    def test_tutorial_availability_during_speech_meeting_and_signout(self):
        p=self.page
        launch=p.locator('button[data-spark-tour="panel"]:visible')
        p.locator(".pv-mic").click()
        p.get_by_text("同意并开启",exact=True).click()
        wait_for_panel(p, "PanelVoice.listening()")
        self.assertTrue(launch.is_disabled())
        selector = p.locator("#workbenchOrigin")
        if selector.is_enabled():
            selector.select_option("https://workbench.nervospark.org")
        self.assertFalse(p.locator("#confirm").is_visible())
        self.assertEqual(selector.input_value(), p.evaluate("BASE"))
        self.assertTrue(p.evaluate("PanelVoice.listening()"))
        p.locator("#proposalTab").click()
        self.assertTrue(launch.is_disabled())
        p.locator("#reviewTab").click()
        p.locator(".pv-mic").click()
        wait_for_panel(p, "!PanelVoice.listening() && !PanelVoice.busy()")
        self.assertTrue(launch.is_enabled())
        p.get_by_role("button",name="加入会议").click()
        p.get_by_role("button",name="退出跟随").wait_for()
        self.assertFalse(launch.count())
        p.locator("#proposalTab").click()
        self.assertFalse(launch.count())
        p.evaluate("login()")
        p.get_by_text("打开钱包登录",exact=True).wait_for()
        requests=p.evaluate("requests.length")
        # Joining the real meeting above can open the forum. Practice must not open a wallet.
        opened=p.evaluate("opened")
        launch.click()
        self.start_panel_practice()
        p.locator('#sparkTraining #screen #extensionStoreOpen').click()
        p.locator('#sparkTraining #screen #wallet').click()
        self.assertTrue(p.locator('#sparkTraining #screen #wind').is_visible())
        self.assertEqual(p.evaluate("opened"),opened)
        self.assertFalse(p.evaluate("state.user"))
        p.keyboard.press("Escape")
        p.locator("#sparkTraining").wait_for(state="hidden")
        self.assertTrue(p.get_by_text("打开钱包登录",exact=True).is_visible())
        self.assertEqual(p.evaluate("requests.length"),requests)
        self.assertFalse(p.evaluate("writes"))

    def run_panel_practice(self, liaison):
        p=self.page
        launch=p.locator('button[data-spark-tour="panel"]:visible')
        dialog=p.locator("dialog#sparkTraining[open]")
        self.assertEqual(launch.get_attribute("data-new"),"true")
        launch.click()
        self.assertTrue(dialog.locator(".st-scroll").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.start_panel_practice()
        screen=dialog.locator("#screen")
        coach=dialog.locator("#coach")
        screen.locator("#extensionStoreOpen").click()
        screen.locator("#wallet").click()
        self.assertFalse(p.evaluate("opened.length"))
        screen.locator("#wind").click()
        self.assertEqual(screen.locator("#reviewTab").get_attribute("aria-selected"),"true")
        screen.locator("#proposalTab").click()
        self.assertIn("暂不申请阶段验收",screen.locator("#proposalBody").inner_text())
        screen.locator("#reviewTab").click()
        self.assertIn("通过评审",screen.locator(".execution-votes").inner_text())
        self.assertEqual(screen.locator("#panelScene").count(),int(liaison))
        coach.locator("#continue").click()
        scene=screen.locator("#panelScene")
        change=screen.locator("#switchScene")
        self.assertTrue(change.is_disabled())
        self.assertTrue(screen.locator("#main").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertTrue(coach.locator("#tip").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        self.assertLess(scene.bounding_box()["y"],screen.locator(".execution-votes").bounding_box()["y"])
        scene.select_option(label="日常项目跟进")
        change.click()
        self.assertIn("第 1 轮",screen.locator("#confirm").inner_text())
        screen.locator('#confirm button[value="yes"]').click()
        self.assertIn("In-Progress · 第 2 轮",screen.locator("#main").inner_text())
        self.assertEqual(screen.locator(".execution > .accent").inner_text(),"日常项目跟进")
        self.assertEqual(screen.locator("#panelScene").count(),int(liaison))
        coach.locator("#continue").click()
        self.assertIn("肯定与鼓励",screen.locator(".execution-votes").inner_text())
        self.assertEqual(screen.locator("#actions .primary").inner_text(),"提交留言")
        screen.locator(".execution-votes button").filter(has_text="肯定与鼓励").click()
        if liaison:
            screen.locator("#simulate").click()
            self.assertIn("不计票",screen.locator("#practiceHint").inner_text())
        submit=screen.locator("#actions .primary")
        self.assertEqual(submit.inner_text(),"提交留言" if liaison else "提交第 2 轮评审")
        self.assertTrue(submit.is_disabled())
        coach.locator("#sample").click()
        field=screen.locator("#panelNote")
        self.assertTrue(field.input_value())
        field.fill("练习输入只留在当前步骤")
        submit.click()
        self.assertIn("仅留言" if liaison else "计入肯定与鼓励",screen.locator("#notice").inner_text())
        screen.locator("#draft").click()
        self.assertIn("萤火地图 · 回复 #2",screen.locator("#reviewTitle").inner_text())
        self.assertIn("请在原帖回复测试结果",screen.locator("#reviewPracticeQuote").inner_text())
        coach.locator("#continue").click()
        dialog.locator(".st-finish").wait_for()
        dialog.locator(".st-finish [data-exit]").click()
        self.assertNotIn("练习输入只留在当前步骤",p.evaluate("JSON.stringify(localStorage)"))
        self.assertEqual(launch.get_attribute("data-new"),"false")
        self.assertFalse(p.evaluate("writes.length || opened.length || state.dirty || PanelVoice.listening()"))
        self.assertEqual(p.locator("body > main > textarea").input_value(),"")
        self.assertFalse(p.evaluate("state.editor.choice()"))
        launch.click()
        self.assertIn("1/4",dialog.locator(".st-kicker").inner_text())
        dialog.locator(".st-directory [data-exit]").click()

    def test_panel_tutorial_finishes_locally_and_keeps_progress_per_account(self):
        p=self.page
        self.run_panel_practice(liaison=False)
        launch=p.locator('button[data-spark-tour="panel"]:visible')
        dialog=p.locator("dialog#sparkTraining[open]")
        p.evaluate("asLiaison()")
        self.assertEqual(launch.get_attribute("data-new"),"true")
        launch.click()
        self.assertIn("联络员练习",dialog.locator(".st-kicker").inner_text())
        self.assertIn("0/4",dialog.locator(".st-kicker").inner_text())
        dialog.locator('[data-act="role"]').click()
        self.assertIn("委员练习",dialog.locator(".st-kicker").inner_text())
        self.assertIn("0/4",dialog.locator(".st-kicker").inner_text())
        dialog.locator(".st-directory [data-exit]").click()
        self.assertFalse(p.evaluate("state.user.can_vote || writes.length || opened.length"))

    def test_panel_tutorial_liaison_switches_then_leaves_a_comment_without_a_vote(self):
        self.page.set_viewport_size({"width":390, "height":780})
        self.page.evaluate("async()=>{await asLiaison();await refresh()}")
        self.run_panel_practice(liaison=True)
        self.assertFalse(self.page.evaluate("state.user.can_vote || writes.length || opened.length"))

    def open_scene(self):
        self.page.evaluate("""async()=>{
          await asLiaison();
          setProposal({review_week:'2026-12-09',scene_edit:{token:'original',has_opinions:true}});
          await refresh();
        }""")
        return self.page.get_by_label("调整评审事项")

    def test_async_liaison_scene_confirmation_new_round_and_preview_only(self):
        p=self.page
        self.assertEqual(p.locator("main .execution select").count(),0)
        select=self.open_scene()
        button=p.get_by_role("button",name="切换事项")
        self.assertEqual(select.input_value(),"milestone")
        self.assertTrue(button.is_disabled())
        self.assertTrue(p.locator("main").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.locator("#proposalTab").click()
        p.locator("#proposalBody .execution").wait_for()
        self.assertFalse(p.locator("#proposalBody select").count())
        p.locator("#reviewTab").click()
        preview=p.locator("main .practice")
        preview.get_by_text("通过评审",exact=True).click()
        amount=preview.locator("[name=preview_budget]")
        amount.fill("30%")
        select.select_option("final")
        button.click()
        info=p.locator("#info").inner_text()
        for token in ("#101","2026-12-09","最终交付评审","所有委员","归档","模拟选择"):
            self.assertIn(token,info)
        p.locator("#confirm button[value=cancel]").click()
        self.assertFalse(p.evaluate("writes"))
        self.assertEqual(amount.input_value(),"30%")
        button.click()
        p.locator("#confirm button[value=yes]").click()
        p.locator("#notice").filter(has_text="已切换到").wait_for()
        self.assertEqual(p.evaluate("writes"),[dict(topic_id="101",week="2026-12-09",number=1,
                                                   review_scene="final",token="original")])
        self.assertEqual(p.evaluate("sceneRequest"),dict(method="POST",csrf="synthetic"))
        self.assertIn("meeting-items/opinions",p.evaluate("requests.slice(requests.indexOf('meeting-items/scene'))"))
        self.assertEqual(select.input_value(),"final")
        self.assertTrue(button.is_disabled())
        self.assertEqual(p.evaluate("state.editor.number"),2)
        self.assertFalse(p.evaluate("state.dirty || state.editor.choice()"))
        self.assertEqual(amount.input_value(),"")
        self.assertFalse(preview.get_by_text("通过评审",exact=True).count())
        preview.get_by_text("部分通过并结项",exact=True).click()
        amount.fill("50%")
        preview.get_by_text("模拟提交评审").click()
        self.assertIn("未发送，不计票",preview.inner_text())
        self.assertEqual(len(p.evaluate("writes")),1)
        self.assertTrue(p.get_by_text("提交留言",exact=True).is_disabled())

    def test_async_scene_protects_unsent_notes_voice_and_conflicts(self):
        p=self.page
        select=self.open_scene()
        select.select_option("final")
        button=p.get_by_role("button",name="切换事项")
        note=p.locator("main>textarea")
        note.fill("保留未提交的留言")
        button.click()
        p.locator("#notice").filter(has_text="正在编辑").wait_for()
        self.assertEqual(note.input_value(),"保留未提交的留言")
        note.fill("")
        p.evaluate("PanelVoice.listening=()=>true")
        button.click()
        p.locator("#notice").filter(has_text="语音输入").wait_for()
        self.assertFalse(p.evaluate("writes"))
        p.evaluate("PanelVoice.listening=()=>false; window.stale=true")
        button.click()
        p.locator("#confirm button[value=yes]").click()
        p.locator("#notice").filter(has_text="评审事项已变化").wait_for()
        self.assertEqual(p.evaluate("state.editor.number"),1)
        self.assertTrue(p.locator(".practice").get_by_text("通过评审",exact=True).is_visible())
        p.evaluate("window.stale=false; window.loseProject=true")
        button.click()
        p.locator("#confirm button[value=yes]").click()
        p.locator("#notice").filter(has_text="切换已保存").wait_for()
        self.assertFalse(p.locator(".practice,main>textarea,footer button").count())

    def test_async_scene_only_for_granted_and_active_reviews(self):
        p=self.page
        p.evaluate("asLiaison()")
        p.evaluate("refresh()")
        self.assertFalse(p.locator("main .execution select").count())
        p.evaluate("setProposal({scene_edit:{blocked:'已有决议，请核对原纪要'}});refresh()")
        p.locator("main .execution").filter(has_text="已有决议").wait_for()
        self.assertFalse(p.locator("main .execution select").count())
        for field in ("closed","archived"):
            p.evaluate("field=>{setProposal({scene_edit:{token:'inactive'},closed:false,[field]:true});return refresh()}",field)
            self.assertFalse(p.locator("main .execution select").count())
        self.assertFalse(p.evaluate("writes"))

    def test_review_focus_does_not_reorder_requests_or_reopen_history(self):
        p=self.page
        p.evaluate("""async()=>{
          Object.assign(fixture.alpha.execution,{
            reason:'申请提前拨款',request_floor:'28',request_summary:'#44 旧摘要',
            requests:[{floor:1,summary:'兼容字段'}],
            review_items:[
              {floor:28,kind:'payment',status:'open',summary:'Early installment'},
              {floor:18,kind:'payment',status:'handled',summary:'Second installment',reply_floor:19,payment_floor:22},
              {floor:44,kind:'progress',status:'reference',summary:'Survey draft'},
              {floor:45,kind:'question',status:'open',summary:'Any update?'},
              {floor:36,kind:'supplement',status:'acknowledged',summary:'Evidence',origin_floor:29,reply_floor:37},
              {floor:23,kind:'review',status:'waiting',summary:'Demo <img src=x>',reply_floor:'../evil'},
              {floor:17,kind:'progress',status:'reference',summary:'Week two'},
              {floor:9,kind:'payment',status:'handled',summary:'Earlier',reply_floor:12,payment_floor:12}
            ]
          });
          await refresh();
        }""")
        p.locator("main>textarea").fill("留着讨论")
        for view in ("main","#proposalBody"):
            if view=="#proposalBody":
                p.locator("#proposalTab").click()
            card=p.locator(view+" .execution")
            focus=card.locator(".review-focus")
            focus.wait_for()
            self.assertIn("申请提前拨款",focus.inner_text())
            self.assertEqual(focus.locator("a").inner_text(),"#28")
            items=card.locator(":scope > .review-list .review-item")
            self.assertEqual(items.locator(":scope > :first-child a").all_text_contents(),["#45","#36","#28","#23"])
            self.assertEqual(items.locator(".brief-label").all_text_contents(),["追问","补充材料","拨款申请","评审申请"])
            self.assertEqual(items.locator(".review-state").all_text_contents(),["待处理","已阶段回复","待处理","等补充"])
            self.assertEqual(items.locator(".meta a").all_text_contents(),["原帖 #29","回复 #37"])
            self.assertEqual(card.text_content().count("Early installment"),1)
            for stale in ("旧摘要","兼容字段","../evil"):
                self.assertNotIn(stale,card.text_content())
            self.assertFalse(card.locator("img").count())
            for title,excerpts in (("已处理",["Second installment","Earlier"]),("参考记录",["Survey draft","Week two"])):
                history=card.locator("details").filter(has_text=title)
                self.assertFalse(history.evaluate("el=>el.open"))
                history.locator("summary").click()
                self.assertEqual(history.locator(".brief-text").all_text_contents(),excerpts)
            self.assertEqual(card.locator("details .meta a").evaluate_all("els=>els.map(e=>e.href)"),
                             [f"https://talk.nervos.org/t/101/{n}" for n in (19,22,12)])
            self.assertTrue(card.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.locator("#reviewTab").click()
        self.assertEqual(p.locator("main>textarea").input_value(),"留着讨论")
        self.assertFalse(p.evaluate("writes"))

    def test_primary_progress_stays_visible_even_when_only_reference(self):
        p=self.page
        p.evaluate("""async()=>{
          Object.assign(fixture.alpha.execution,{scene:'progress',reason:'普通进展',request_floor:'45',
            review_items:[{floor:45,kind:'progress',status:'reference',summary:'New report'}]});
          await refresh();
        }""")
        self.assertIn('New report',p.locator('main .execution').inner_text())
        self.assertEqual(p.locator('main .execution .review-item').count(),1)
        self.assertFalse(p.evaluate("writes"))

    def test_evidence_sections_keep_receipts_and_applicant_materials_separate(self):
        p = self.page
        p.evaluate("""async fields=>{
            setProposal({floor:19,title:'Seedsong',summary:'',update:''});
            Object.assign(fixture.alpha.execution, fields);
            await refresh();
        }""", dict(grant_usd="1000", grant_ckb="679348", paid_ckb="169838", reserved_ckb="0",
                    grant_source="https://talk.nervos.org/t/101/2", follow_up="复测首次铸造\n确认钱包连接\n#19 核对第 19 楼",
                    evidence="\n".join([
                        "#2 委员会立项公告 · 1000 USD / 679348 CKB",
                        "#4 链上收款输出 · 135870 CKB", "#6 链上收款输出 · 33968 CKB",
                        "#2 委员会范围调整，待核对 · 交付要求",
                        "#1 原提案，须核对最终约定 · 原计划分四个里程碑",
                        "#7 申请人提交，待核验 · https://demo.invalid/",
                        "#15 申请人提交，待核验 · https://demo.invalid/",
                        "#10 申请人提交，待核验 · 修复轻客户端问题",
                        "#17 申请人提交，待核验 · 复测记录",
                        "#19 申请人提交，待核验 · 测试钱包时遇到了问题：",
                        "仓库 · https://github.com/example/synthetic"]),
                    review_items=[
                        dict(floor=19,topic_id=202,summary="其他主题摘要"),
                        dict(floor=19,summary="优先使用公共 RPC 并调整界面"),
                        dict(floor=15,summary="征集 Listening Room 用户反馈"),
                        dict(floor=7,summary="M2 已完成")]))
        p.locator("main>textarea").fill("保留正在编辑的意见")
        self.assertIn("优先使用公共 RPC",p.locator("main .applicant-brief").inner_text())
        for parent in ("main","#proposalBody"):
            if parent=="#proposalBody":
                p.locator("#proposalTab").click()
            details=p.locator(parent+" .execution details").filter(has_text="查看依据与资金")
            details.locator("summary").click()
            self.assertEqual(details.locator("h2").all_text_contents(),[
                "资金与批准依据","申请人提交材料","原提案与跟进要求"])
            for name, expected in (("funds",[2,6,4]),("materials",[19,17,15,10,7]),("originals",[1])):
                block=details.locator(f'[data-evidence-section="{name}"]')
                self.assertEqual(block.locator("a.talk-floor").evaluate_all("a=>a.map(x=>x.href)"),
                                 [f"https://talk.nervos.org/t/101/{n}" for n in expected])
            amounts=details.locator(".fund-row span:last-child").all_text_contents()
            self.assertEqual(amounts,["1000 USD · 679348 CKB","169838 CKB","0 CKB"])
            self.assertIn("核对第 19 楼",details.inner_text())
            funds=details.locator('[data-evidence-section="funds"]')
            self.assertNotIn("待核材料",funds.inner_text())
            self.assertIn("收款输出合计与实付一致",funds.inner_text())
            self.assertEqual(funds.inner_text().count("链上收款输出"),2)
            for value in ("135870 CKB","33968 CKB"):
                self.assertIn(value,funds.inner_text())
            materials=details.locator('[data-evidence-section="materials"]')
            for value in ("M2 已完成","Listening Room","优先使用公共 RPC"):
                self.assertIn(value,materials.inner_text())
            self.assertNotIn("其他主题摘要",p.locator(parent).text_content())
            originals=details.locator('[data-evidence-section="originals"]')
            self.assertIn("原计划分四个里程碑",originals.inner_text())
            self.assertIn("确认钱包连接",originals.inner_text())
            self.assertEqual(originals.locator('a.link').get_attribute('href'),'https://github.com/example/synthetic')
            self.assertTrue(details.evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.locator("#reviewTab").click()
        self.assertEqual(p.locator("main>textarea").input_value(),"保留正在编辑的意见")
        self.assertFalse(p.evaluate("writes"))

    def test_amounts_only_and_missing_same_floor_do_not_invent_content(self):
        p=self.page
        p.evaluate("""async()=>{
          setProposal({floor:19,summary:'',update:''});
          Object.assign(fixture.alpha.execution,{
            paid_ckb:0,request_floor:'19',primary_summary:'不能借用主事项',
            review_items:[{floor:19,topic_id:202,summary:'其他主题'},
                          {floor:17,summary:'其他楼层'}]});
          await refresh();
        }""")
        preview=p.locator("main .applicant-brief")
        self.assertEqual(preview.inner_text(),"#19 申请人更新")
        detail=p.locator("main .execution details").filter(has_text="查看依据与资金")
        detail.locator("summary").click()
        self.assertEqual(detail.locator("h2").all_text_contents(),["资金与批准依据"])
        self.assertEqual(detail.locator(".fund-row span:last-child").inner_text(),"0 CKB")
        self.assertFalse(p.evaluate("writes"))

    def test_cellcat_floor_links_keep_the_current_tab_vote_and_meeting(self):
        p=self.page
        proposal = "#1 原提案，须核对最终约定 · "
        update = "#19 申请人提交，待核验 · "
        scope = "#9 委员会范围调整，待核对 · "
        p.evaluate("fields=>setProposal(fields)",dict(
            title="CellCat", floor=19, summary="CellCat 完成 CKB 测试网合约部署。",
            update="Hi @committee,\n本周完成合约部署。\n" + "合约 OutPoint 和部署细节\n"*75+"更新正文尾部",
            body="CellCat 提案\n" + "原始说明\n"*140+"主帖正文尾部",
            execution=dict(scene="milestone", choices=["通过评审","待补充说明"],
                request_floor="18",request_summary="#18 公测地址 Beta Test",
                requests=[dict(floor="18",summary="公测地址"),dict(floor="12",summary="预算修订")],
                warning="第 9 楼未核实的金额请人工确认", grant_usd="580",grant_ckb="645160",
                paid_ckb="125000",reserved_ckb="33333",grant_source="https://talk.nervos.org/t/101/9",
                checklist="\n".join([scope+"拨款按里程碑划分",scope+"请核对金额",proposal+"合约测试",
                                      proposal+"里程碑和预算计划",scope+"核对交付范围"]),
                evidence="\n".join([proposal+"M1 验收", "#12 申请人提交，待核验 · 预算修订",
                                     "#18 申请人提交，待核验 · 公测地址",update+"Testnet 部署与内测",
                                     update+"Testnet 部署与内测",update+"合约测试已通过",
                                     update+"https://cellcat.invalid/"+"1"*210,update+"下期计划"]),
                follow_up="#19 跟进钱包地址")))
        p.get_by_role("button",name="加入会议").click()
        p.locator("main h1").filter(has_text="CellCat").wait_for()
        p.get_by_role("button",name="通过评审",exact=True).click()
        p.locator("[name=suggested_budget]").fill("40%")
        p.locator("main>textarea").fill("核对交付后再确认")
        # A loaded post can scroll immediately. Discourse must load virtualized
        # posts by URL, while keeping the very same tab in the same window.
        p.evaluate("""() => {
          const tab={id:5,windowId:7,url:'https://talk.nervos.org/t/cellcat/101/2',active:true};
          window.opened.length=0;
          window.scrolled=[];window.navigated=[];
          chrome.windows={getCurrent:async()=>({id:7})};
          Object.assign(chrome.tabs,{
            query:async()=>[tab],get:async id=>id===tab.id?tab:null,
            sendMessage:async(id,msg)=>{
              if(msg.type!=='focus-floor'||msg.topicId!=='101'||!['1','19'].includes(msg.floor))return {ok:false};
              scrolled.push([id,msg.floor]);
              return {ok:true};
            },
            update:async(id,fields)=>{
              if(fields.url){
                navigated.push([id,fields.url]);
                tab.url=fields.url;
                await talk('101');
              }
              return tab;
            }
          });
        }""")
        for view in ("main","#proposalBody"):
            if view=="#proposalBody":
                p.locator("#proposalTab").click()
            card=p.locator(view)
            summary=card.locator(".applicant-brief")
            summary.wait_for()
            self.assertLess(len(summary.inner_text()),180)
            self.assertIn("部署",summary.inner_text())
            self.assertNotIn("正文尾部",card.text_content())
            self.assertFalse(summary.locator("details").count())
            link=summary.locator("a.talk-floor")
            self.assertEqual(link.get_attribute("href"),"https://talk.nervos.org/t/101/19")
            link.click()
            wait_for_panel(p, "scrolled.length===1")
            self.assertEqual(p.evaluate("scrolled"),[[5,"19"]])
            warning=card.locator(".execution .warn a.talk-floor")
            self.assertEqual(warning.get_attribute("href"),"https://talk.nervos.org/t/101/9")
            details=card.locator(".execution details")
            details.locator("summary").click()
            self.assertNotIn("cellcat.invalid",details.inner_text())
            self.assertEqual(details.inner_text().count("Testnet 部署与内测"),1)
            rows=details.locator(".brief-row")
            targets=rows.locator("a.talk-floor").evaluate_all("a=>a.map(x=>x.href)")
            self.assertEqual(targets,[f"https://talk.nervos.org/t/101/{n}" for n in (9,19,18,12,1)])
            for floor in (1,9,12,18,19):
                row=rows.filter(has=p.locator(f'a[href$="/101/{floor}"]'))
                self.assertEqual(row.locator("a.talk-floor").count(),1)
                self.assertEqual(row.locator(":scope > :first-child").inner_text(),f"#{floor}")
                self.assertLess(len(row.inner_text()),220)
            for expected in ("580","645160","125000","33333","跟进钱包地址","未核实的金额请人工确认"):
                self.assertIn(expected,card.inner_text().replace(",",""))
            rows.locator('a[href$="/101/1"]').click()
            rows.locator('a[href$="/101/9"]').click()
            wait_for_panel(p, "navigated.length===1")
            self.assertEqual(p.evaluate("scrolled"),[[5,"19"],[5,"1"]])
            self.assertEqual(p.evaluate("navigated"),[[5,"https://talk.nervos.org/t/101/9"]])
            self.assertEqual(p.evaluate("opened"),[])
            self.assertEqual(p.context.pages,[p])
            self.assertTrue(card.evaluate("el=>el.scrollWidth<=el.clientWidth"))
            self.assertTrue(details.evaluate("el=>el.open"))
            p.evaluate("scrolled.length=navigated.length=0")
        p.locator("#reviewTab").click()
        self.assertEqual(p.locator("main>textarea").input_value(),"核对交付后再确认")
        self.assertEqual(p.locator("[name=suggested_budget]").input_value(),"40%")
        self.assertIn("通过评审",p.evaluate("state.editor.choice()"))
        self.assertTrue(p.evaluate("state.dirty && PanelMeeting.joined()"))
        self.assertEqual(p.evaluate("PanelMeeting.current().current.topic_id"),"101")
        self.assertEqual(p.evaluate("writes"),[])

    def test_read_other_topic_preserving_vote_text_amount_and_speech(self):
        p=self.page
        p.get_by_role("button",name="通过评审",exact=True).click()
        p.locator("[name=suggested_budget]").fill("40%")
        p.locator("main>textarea").fill("本人意见")
        p.locator(".pv-mic").click()
        p.get_by_text("同意并开启",exact=True).click()
        wait_for_panel(p, "PanelVoice.listening()")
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
        wait_for_panel(p, "writes.length===1")
        self.assertEqual(p.evaluate("writes[0].topic_id"),"101")
        self.assertEqual(p.evaluate("writes[0].budget"),"40%")

    def draft_tabs(self):
        self.page.evaluate("""async () => {
          const first={topic_id:'101',title:'Draft one',id:9,reply_number:1,reply_week:fixture.profile.week};
          window.pendingDrafts=[first,{...first,title:'Draft two',id:10,reply_number:2}];
          await asLiaison();
          window.tabs=new Map();
          window.moves=[];window.focused=[];window.checked=[];
          window.put=(id,path='/',fields={})=>tabs.set(id,{id,windowId:7,url:BASE+path,...fields});
          chrome.windows={getCurrent:async()=>({id:7}),update:async(id,info)=>focused.push([id,info.focused])};
          Object.assign(chrome.tabs,{
            query:async q=>q.active?[]:[...tabs.values()].filter(t=>!q.windowType || q.windowType===(t.type||'normal')),
            get:async id=>{if(!tabs.has(id)) throw Error('closed'); return {...tabs.get(id)}},
            sendMessage:async(id,msg,frame)=>{
              checked.push([id,msg.type,frame.frameId,msg.draftId]);
              if(window.beforeReply) beforeReply(id);
              if(!tabs.has(id)||tabs.get(id).legacy)throw Error('no receiver');
              return {blocked:!!tabs.get(id).blocked,accepted:!tabs.get(id).blocked};
            },
            update:async(id,info)=>{
              if(tabs.get(id).dragging) throw Error('dragging');
              moves.push([id,info.active,info.url]);
              const t=tabs.get(id);
              // The workbench consumes the fragment only on document startup.
              if(info.url) t.url=info.url.split('#')[0];
              t.active=info.active;return t;
            },
            create:async info=>{
              opened.push(info.url);
              put(81,'',{url:'',pendingUrl:info.url,active:true});
              return tabs.get(81);
            }
          });
        }""")

    def test_pending_cards_and_project_buttons_reuse_the_workbench(self):
        p=self.page
        self.draft_tabs()
        p.evaluate("""() => {
          put(1,'/',{windowId:8,active:true});
          put(2,'/',{legacy:true});
          put(3,'/api/workbench',{active:true});
          put(4,'/',{url:'http://localhost:8765/'});
          put(5,'/',{url:BASE+'.invalid/'});
          put(6,'/',{pendingUrl:'https://example.org/'});
          put(7,'/',{active:true,incognito:true});
          put(8,'/',{active:true,type:'popup'});
        }""")
        p.locator('.card').filter(has_text="Draft two").click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("opened"),[])
        self.assertEqual(p.evaluate("checked"),[[2,"open-pending-draft",0,10],[1,"open-pending-draft",0,10]])
        self.assertEqual(p.evaluate("moves"),[[1,True,None]])
        p.get_by_text("全部项目",exact=True).click()
        p.locator('.card').filter(has_text="Alpha").click()
        p.get_by_role("button",name="审阅 2026-12-16 · 回复 #1 →").click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("moves.at(-1)"),[1,True,None])
        self.assertEqual(p.evaluate("[opened,focused,writes]"),[[],[[8,True],[8,True]],[]])
        self.assertEqual(p.evaluate("checked.at(-1)[3]"),9)

    def test_draft_other_window_and_busy_or_disappearing_tabs(self):
        p=self.page
        self.draft_tabs()
        card=p.locator(".card").filter(has_text="Draft one")
        p.evaluate("() => {put(1,'/',{windowId:8,blocked:true})}")
        card.click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("[moves,focused,opened]"),[[[1,True,None]],[[8,True]],[]])
        self.assertIn("工作台",p.locator("#notice").inner_text())
        p.evaluate("() => {tabs.get(1).blocked=false; tabs.get(1).dragging=true}")
        card.click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("opened"),[])
        p.evaluate("""() => {
          tabs.get(1).dragging=false;
          put(2);put(3);
          window.beforeReply=id=>{if(id===2) tabs.delete(id);if(id===3) tabs.get(id).url='https://example.org/'};
        }""")
        card.click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("moves.at(-1)"),[1,True,None])
        self.assertEqual(p.evaluate("focused.at(-1)"),[8,True])
        self.assertEqual(p.evaluate("[opened,writes]"),[[],[]])

    def test_draft_skips_workbenches_with_edits_and_pending_authorization(self):
        p=self.page
        self.draft_tabs()
        p.evaluate("""() => {
          put(1,'/',{active:true,blocked:true});
          put(2,'/',{pendingUrl:BASE+'/#ai_authorize=demo'});
          put(3,'/#access_code=demo');
          put(4,'/static/index.html',{windowId:8});
        }""")
        p.locator(".card").filter(has_text="Draft one").click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("moves"),[[4,True,None]])
        self.assertEqual(p.evaluate("[focused,opened,writes]"),[[[8,True]],[],[]])

    def test_draft_guard_is_private_to_the_panel_and_only_returns_a_flag(self):
        work=self.browser.new_page(offline=True)
        self.addCleanup(work.close)
        work.route("**/*",lambda route:route.fulfill(content_type="text/html",body="""
          <meta name="spark-workbench" content="talk-follow-v1">
          <button id="reviewSave" disabled></button><dialog>private comment</dialog>
          <section class="live-strip" hidden></section>
        """))
        work.goto(self.page.evaluate("BASE")+"/")
        work.evaluate("""() => {
          window.chrome=window.chrome||{};
          chrome.runtime={id:'ext',getManifest:()=>({version:'test'}),getURL:path=>'chrome-extension://ext/'+path,
            onMessage:{addListener:fn=>window.receive=fn}};
          window.check=(path='panel.html')=>{
            let result=null;
            receive({type:'check-draft-navigation',workbenchOrigin:location.origin},{id:'ext',url:chrome.runtime.getURL(path)},r=>result=r);
            return result;
          };
        }""")
        work.add_script_tag(path=PANEL/"bridge.js")
        self.assertIsNone(work.evaluate("check('talk.js')"))
        self.assertEqual(work.evaluate("check()"),{"blocked":False})
        for selector,field in (("#reviewSave","disabled"),("dialog","open"),(".live-strip","hidden")):
            control=work.locator(selector)
            control.evaluate("(el,key)=>el[key]=!el[key]",field)
            self.assertEqual(work.evaluate("check()"),{"blocked":True})
            control.evaluate("(el,key)=>el[key]=!el[key]",field)
            self.assertEqual(work.evaluate("check()"),{"blocked":False})

        work.evaluate("document.documentElement.dataset.sparkUnsaved='1'")
        self.assertEqual(work.evaluate("check()"),{"blocked":True})
        work.evaluate("""() => {
          window.requests=[];
          window.navigate=()=>new Promise(resolve=>receive({type:'open-pending-draft',workbenchOrigin:location.origin,draftId:9},
            {id:'ext',url:chrome.runtime.getURL('panel.html')},resolve));
          window.addEventListener('message',ev=>{
            if(ev.data?.type!=='open-pending-draft')return;
            requests.push(ev.data.draftId);
            window.postMessage({source:'spark-workbench',type:'draft-handoff',requestId:ev.data.requestId,accepted:true},location.origin);
          });
        }""")
        self.assertEqual(work.evaluate("navigate()"),{"blocked":True})
        self.assertEqual(work.evaluate("requests"),[])
        work.evaluate("delete document.documentElement.dataset.sparkUnsaved")
        self.assertEqual(work.evaluate("navigate()"),{"blocked":False,"accepted":True})
        self.assertEqual(work.evaluate("requests"),[9])

    def test_nonresponsive_workbench_is_focused_but_never_reloaded(self):
        p=self.page
        self.draft_tabs()
        p.evaluate("put(2,'/',{legacy:true})")
        p.locator(".card").filter(has_text="Draft one").click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("[moves,opened,writes]"),[[[2,True,None]],[],[]])
        self.assertIn("保留原页面",p.locator("#notice").inner_text())

    def test_reload_shows_snapshot_and_keeps_pending_editor(self):
        p=self.page
        p.evaluate("""() => {fixture.profile.refresh_status={last_status:'partial',last_success_at:'2026-12-24T02:15:00Z'};}""")
        p.locator('#reload').click()
        wait_for_panel(p, "!state.busy")
        self.assertIn("10:15",p.locator("#scanTime").inner_text())
        self.assertIn("部分失败",p.locator("#scanTime").inner_text())
        note=p.locator("main>textarea")
        note.fill("保留在当前项目")
        p.locator("#reload").click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(note.input_value(),"保留在当前项目")
        self.assertEqual(p.evaluate("writes"),[])
        self.assertIn("已保留",p.locator("#notice").inner_text())

    def test_first_draft_opens_once_then_reuses_the_loading_tab(self):
        p=self.page
        self.draft_tabs()
        for title in ("Draft one","Draft one","Draft two"):
            p.locator(".card").filter(has_text=title).click()
            wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("opened"),[p.evaluate("BASE+'/#review-draft-9'")])
        self.assertEqual(p.evaluate("moves.at(-1)[0]"),81)
        self.assertTrue(p.evaluate("moves.every(m=>m[2]===undefined)"))
        self.assertIn("保留原页面",p.locator("#notice").inner_text())
        self.assertEqual(p.evaluate("writes"),[])

    def test_liaison_todo_counts_followups_and_draft_ids_without_votes(self):
        p=self.page
        p.evaluate("""async()=>{
          const {alpha,beta,profile}=fixture;
          Object.assign(alpha,{floor:21,followup_floor:21,followup_required:true,followup_deferred:true,
            execution:{scene:'final',request_floor:19,choices:['通过并结项','待补充说明']}});
          Object.assign(beta,{floor:3,followup_floor:3,followup_required:true});
          profile.projects.push({...alpha});
          const draft={topic_id:'101',id:9,reply_number:1,reply_week:profile.week,title:'Draft one'};
          window.pendingDrafts=[draft,{...draft},{...draft,id:10,reply_number:2,title:'Draft two'}];
          await asLiaison();
        }""")
        p.get_by_text("待办 4",exact=True).wait_for()
        p.get_by_text("申请人跟进 · 2",exact=True).wait_for()
        p.get_by_text("待审稿 · 2",exact=True).wait_for()
        self.assertFalse(p.get_by_text("待表决",exact=False).count())
        self.assertEqual(p.locator("main .card").count(),4)
        alpha=p.locator("main .followup").filter(has_text="Alpha")
        self.assertIn("已暂缓 · 仅跟进",alpha.inner_text())
        self.assertTrue(p.locator("main").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        link=alpha.locator("a")
        self.assertEqual(link.get_attribute("href"),"https://talk.nervos.org/t/101/21")
        p.evaluate("requests.length=0")
        link.click()
        wait_for_panel(p, "opened.length===1")
        self.assertEqual(p.evaluate("opened"),["https://talk.nervos.org/t/101/21"])
        self.assertFalse(p.evaluate("requests.length"))
        alpha.locator("button").click()
        p.get_by_text("委员评审 · 仅预览，不计票",exact=True).wait_for()
        p.get_by_role("button",name="待补充说明",exact=True).click()
        p.get_by_text("模拟提交评审",exact=True).click()
        self.assertFalse(p.evaluate("writes"))
        p.locator("#home").click()
        p.get_by_text("待办 4",exact=True).wait_for()
        p.get_by_text("已处理",exact=True).click()
        self.assertFalse(p.locator("main .followup").count())
        p.get_by_text("全部项目",exact=True).click()
        self.assertEqual(p.locator("main .followup").count(),2)
        p.get_by_text("待办 4",exact=True).click()
        p.evaluate("""async()=>{
          const {alpha,beta,profile}=fixture;
          window.pendingDrafts=[];
          profile.projects=[alpha,beta];
          alpha.closed=true;
          beta.followup_required=false;
          await refresh(false);
        }""")
        p.get_by_text("待办 0",exact=True).wait_for()
        self.assertFalse(p.locator("main .followup").count())
        self.assertFalse(p.evaluate("writes"))

    def test_followup_flags_do_not_change_voters_or_old_profiles(self):
        p=self.page
        p.evaluate("""async()=>{
          const {alpha,beta}=fixture;
          Object.assign(alpha,{floor:19,followup_required:true,followup_deferred:true,voted:true});
          Object.assign(beta,{followup_required:true,floor:3});
          await refresh(false);
        }""")
        p.get_by_text("待办 1",exact=True).wait_for()
        p.get_by_text("待表决 · 1",exact=True).wait_for()
        self.assertFalse(p.locator("main .followup").count())
        self.assertEqual(p.locator("main .card").count(),1)
        self.assertIn("Beta",p.locator("main .card").inner_text())
        p.evaluate("""async()=>{
          const {alpha,beta}=fixture;
          delete alpha.followup_required;
          alpha.execution.needs_reply=true;
          beta.followup_required='false';
          await asLiaison();
        }""")
        p.get_by_text("待办 0",exact=True).wait_for()
        self.assertFalse(p.locator("main .followup").count())
        self.assertFalse(p.evaluate("writes"))

    def test_optional_projects_visible_without_creating_required_ballots(self):
        p=self.page
        p.evaluate("""async()=>{
          const {alpha,beta,profile}=fixture;
          Object.assign(alpha,{review_optional:true,agenda_label:'立项跟进',agenda_hint:'核对首款与更新时间',
            execution:{scene:'progress',quiet:true,choices:['肯定与鼓励','暂无沟通']}});
          Object.assign(beta,{review_optional:true,agenda_label:'本周无更新'});
          profile.projects.push({...alpha});
          await refresh(false);
        }""")
        p.get_by_text("待办 0",exact=True).wait_for()
        self.assertIn("含 2 项可选评审",p.locator('main').inner_text())
        p.get_by_text("全部项目",exact=True).click()
        cards=p.locator("main .card")
        self.assertEqual(cards.count(),2)
        self.assertIn("In-Progress · 立项跟进",cards.first.inner_text())
        self.assertIn("Pending · 本周无更新",cards.last.inner_text())
        cards.first.click()
        p.get_by_text("核对首款与更新时间",exact=True).wait_for()
        p.get_by_role("button",name="暂无沟通",exact=True).click()
        self.assertTrue(p.locator("footer button").is_enabled())
        p.locator("#proposalTab").click()
        p.locator("#proposalBody .agenda-note").filter(has_text="立项跟进").wait_for()
        self.assertFalse(p.evaluate("writes"))

    def test_skip_requires_host_and_server_support_and_guards_revision(self):
        p=self.page
        p.evaluate("Object.assign(fixture.room,{can_skip:true,token:'first'})")
        p.locator("#meet").click()
        p.get_by_role("button",name="退出跟随").wait_for()
        self.assertTrue(p.locator("#skip").is_hidden())
        p.evaluate("""async()=>{
          const {room}=fixture;
          room.host=room.member;
          delete room.can_skip;
          await PanelMeeting.refresh();
        }""")
        self.assertTrue(p.locator("#skip").is_hidden())
        p.evaluate("""async()=>{
          fixture.room.can_skip=true;
          await PanelMeeting.refresh();
        }""")
        p.locator("#skip").wait_for()
        p.evaluate("""()=>{
          const {room,beta}=fixture;
          Object.assign(room,{current:beta,index:1,revision:2,token:'next'});
        }""")
        p.locator("#skip").click()
        p.locator("main h1").filter(has_text="Beta").wait_for()
        self.assertFalse(p.evaluate("writes"))

    def test_host_press_cannot_follow_a_revision_change_or_a_new_round(self):
        p=self.page
        p.evaluate("""async()=>{
          const {room}=fixture;
          Object.assign(room,{host:room.member,can_skip:true,token:'first'});
          await refresh(false);
        }""")
        p.locator("#meet").click()
        skip=p.locator("#skip")
        skip.wait_for()
        def bump():
            p.evaluate("""async()=>{
              status();
              fixture.room.revision++;
              await PanelMeeting.refresh();
            }""")
        changed=p.locator("#notice").filter(has_text="会议进度已变化")
        skip.focus()
        p.keyboard.down("Space")
        bump()
        p.keyboard.up("Space")
        changed.wait_for()
        self.assertFalse(p.evaluate("writes"))

        touch=p.context.new_cdp_session(p)
        touch.send("Emulation.setTouchEmulationEnabled",dict(enabled=True))
        rect=skip.bounding_box()
        location=dict(x=rect["x"]+rect["width"]/2,y=rect["y"]+rect["height"]/2)
        touch.send("Input.dispatchTouchEvent",dict(type="touchStart",touchPoints=[location]))
        bump()
        touch.send("Input.dispatchTouchEvent",dict(type="touchEnd",touchPoints=[]))
        changed.wait_for()
        self.assertFalse(p.evaluate("writes"))
        touch.send("Emulation.setTouchEmulationEnabled",dict(enabled=False))
        touch.detach()

        p.locator("#advance").hover()
        p.mouse.down()
        p.evaluate("""async()=>{
          status();
          fixture.alpha.number++;
          await PanelMeeting.refresh();
        }""")
        p.mouse.up()
        changed.wait_for()
        self.assertFalse(p.evaluate("PanelHost.open() || writes.length"))
        skip.press("Enter")
        wait_for_panel(p, "writes.length===1")
        self.assertEqual(p.evaluate("writes.map(w=>[w.action,w.revision])"),[["skip",3]])

    def test_comment_preserves_vote_until_explicit_withdrawal_and_blocks_new_identity(self):
        p=self.page
        p.evaluate("""async()=>{
          const original=window.fetch;
          window.fetch=async(address,options)=>{
            const response=await original(address,options);
            if (new URL(address).pathname!=='/api/meeting-items/opinions' || options.body) return response;
            const d=await response.json();
            d.items=[{username:'hanssen',decision:'通过评审',review_scene:'milestone',budget:'25%',note:'先前意见'}];
            return new Response(JSON.stringify(d));
          };
          await refresh();
        }""")
        note=p.locator('main>textarea')
        save=p.locator('#actions .primary')
        note.fill("补充意见")
        save.click()
        wait_for_panel(p, "writes.length===1 && !state.busy")
        self.assertEqual(p.evaluate("writes.map(w=>[w.decision,w.budget,w.note])"),[["通过评审","25%","补充意见"]])
        p.evaluate("refresh()")
        p.get_by_role("button",name="通过评审",exact=True).click()
        note.fill("只留文字")
        save.click()
        p.locator('#confirm button[value=cancel]').click()
        wait_for_panel(p, "!state.busy")
        self.assertEqual(p.evaluate("writes.length"),1)
        save.click()
        p.locator('#confirm button[value=yes]').click()
        wait_for_panel(p, "writes.length===2 && !state.busy")
        self.assertEqual(p.evaluate("[writes[1].decision,writes[1].budget,writes[1].note]"),["","","只留文字"])
        p.evaluate("refresh()")
        note.fill("登录切换前的意见")
        p.evaluate("Object.assign(fixture.profile,{member:'zz_tovarishch',csrf_token:'other'})")
        save.click()
        p.locator("#notice").filter(has_text="身份已变化").wait_for()
        self.assertEqual(p.evaluate("writes.length"),2)
        self.assertFalse(p.evaluate("state.user"))

    def test_unsynced_project_not_published_or_editable(self):
        p=self.page
        p.evaluate("""async()=>{
          Object.assign(fixture.beta,{number:0,closed:true,review_optional:true,
            agenda_label:'待同步',agenda_hint:'刷新上会项目后可评审。'});
          await refresh(false);
        }""")
        p.get_by_text("已处理",exact=True).click()
        self.assertFalse(p.locator('main .card').count())
        p.get_by_text("全部项目",exact=True).click()
        row=p.locator("main .card").filter(has_text="Beta")
        self.assertIn("待同步",row.inner_text())
        self.assertNotIn("已发布",row.inner_text())
        p.evaluate("requests.length=0")
        row.click()
        p.get_by_text("更新已知项目的跟帖",exact=True).wait_for()
        self.assertFalse(p.locator("main textarea").count())
        self.assertFalse(p.evaluate("requests"))

    def test_skip_warns_on_active_input_and_never_sends_a_ballot(self):
        p=self.page
        p.evaluate("""async()=>{
          const {room,alpha}=fixture;
          Object.assign(room,{host:room.member,can_skip:true,token:'quiet-card',missing:['hanssen'],
            busy:['zz_tovarishch']});
          Object.assign(alpha,{agenda_label:'立项跟进',review_optional:true});
          await refresh(false);
        }""")
        p.locator("#meet").click()
        p.locator("main .agenda-note").filter(has_text="立项跟进").wait_for()
        p.locator("main>textarea").fill("尚未核对地址")
        p.locator("#skip").click()
        p.locator("#confirm").wait_for()
        self.assertIn("zz",p.locator("#info").inner_text())
        self.assertIn("#101",p.locator("#info").inner_text())
        p.locator("#confirm button[value=cancel]").click()
        self.assertFalse(p.evaluate("writes"))
        self.assertEqual(p.locator("main>textarea").input_value(),"尚未核对地址")
        p.locator("#skip").click()
        p.locator("#confirm button[value=yes]").click()
        wait_for_panel(p, "writes.length===1")
        self.assertEqual(p.evaluate("writes"),[dict(action="skip",session_id="session",
            revision=1,token="quiet-card",force=True)])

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
        wait_for_panel(p, "writes.length===1")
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
        wait_for_panel(p, "window.release!==undefined")
        p.evaluate("talk('202')")
        p.get_by_text("Update Beta").wait_for()
        p.evaluate("release()")
        # Ignore an untrusted supplied URL. Only the verified topic and floor
        # form the target, even if the browser has no reusable tab.
        target=p.locator('#proposalBody a[href="https://talk.nervos.org/t/202/8"]')
        self.assertIn("#8",target.inner_text())
        target.click()
        wait_for_panel(p, "opened.length===1")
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

    def test_update_agreement_shared_by_ballot_and_detail_never_posts(self):
        p=self.page
        p.evaluate("""async()=>{
          Object.assign(fixture.alpha.execution,{
            reason:'', due_date:'legacy-due', last_update:'legacy-update',
            update_agreement:{status:'confirmed', status_label:'已确认', original:'每周六 22:00 WAT 前',
              timezone:'WAT (UTC+1)', beijing:'每周日 05:00 前', first_due:'12/19（当地）',
              evidence:[{post_number:12,label:'申请人说明',summary:'<img src=x> #123',url:'https://example.invalid/'},
                        {post_number:14,label:'首报日期',summary:'周六更新',selected:true},
                        {post_number:1,topic_id:202,label:'其他帖'}, {post_number:'../evil',label:'无效'}],
              simulation:{last_update:'2026-12-20',due:'2026-12-27 05:00',grace_days:7,
                           remind_at:'2027-01-03 05:00',period:'2026-12-19',as_of:'2026-12-21'},
              agreement_review:{version:'SECRET',history:['留在本地']}}});
          await refresh();
        }""")
        p.locator("main>textarea").fill("留着讨论")
        for parent in ("main","#proposalBody"):
            if parent=="#proposalBody":
                p.locator("#proposalTab").click()
            card=p.locator(parent+" .update-agreement")
            card.wait_for()
            self.assertEqual(card.count(),1)
            for phrase in ("已确认","每周六 22:00 WAT 前","每周日 05:00 前","WAT (UTC+1)","12/19（当地）"):
                self.assertIn(phrase,card.inner_text())
            self.assertFalse(card.locator("button,input,select,textarea,img").count())
            card.locator("summary").click()
            for phrase in ("只读模拟","不自动发送","2026-12-20","2026-12-27 05:00","7 天","2027-01-03 05:00",
                           "2026-12-19","2026-12-21","<img src=x> #123","首报日期 · 已引用"):
                self.assertIn(phrase,card.inner_text())
            for phrase in ("legacy-due","legacy-update","其他帖","无效","SECRET","留在本地"):
                self.assertNotIn(phrase,p.locator(parent+" .execution").text_content())
            self.assertEqual(card.locator("a").evaluate_all("a=>a.map(v=>v.href)"),
                             ["https://talk.nervos.org/t/101/12","https://talk.nervos.org/t/101/14"])
            self.assertTrue(card.evaluate("e=>e.scrollWidth<=e.clientWidth"))
        p.locator("#reviewTab").click()
        self.assertEqual(p.locator("main>textarea").input_value(),"留着讨论")
        self.assertFalse(p.evaluate("writes"))
        self.assertFalse(p.evaluate("requests.some(v=>v.includes('project-tracking'))"))

    def test_meeting_update_does_not_reset_ballot_or_lend_its_dates_to_another_topic(self):
        p=self.page
        p.evaluate("""()=>{
          Object.assign(fixture.alpha.execution,{reason:'',update_agreement:{
            status:'proposed',status_label:'申请人提议',original:'每周一',notice:'时区未注明',
            simulation:{note:'起算条件待核',grace_days:null}}});
        }""")
        p.get_by_role("button",name="加入会议").click()
        card=p.locator("main .update-agreement")
        card.wait_for()
        self.assertIn("申请人提议",card.inner_text())
        self.assertIn("时区未注明",card.inner_text())
        card.locator("summary").click()
        self.assertIn("起算条件待核",card.inner_text())
        self.assertNotIn("00:00",card.inner_text())
        self.assertNotIn("0 天",card.inner_text())
        p.get_by_role("button",name="通过评审",exact=True).click()
        p.locator("main>textarea").fill("等待核对")
        p.locator("#proposalTab").click()
        body=p.locator("#proposalBody .update-agreement")
        body.wait_for()
        p.evaluate("""async()=>{
          Object.assign(fixture.alpha.execution.update_agreement,{status:'conflict',status_label:'需复核',
            notice:'日期冲突', simulation:{note:'暂停计算'}});
          await PanelMeeting.refresh();
        }""")
        self.assertIn("日期冲突",body.inner_text())
        p.locator("#reviewTab").click()
        self.assertIn("暂停计算",card.inner_text())
        self.assertTrue(card.locator("details").evaluate("e=>e.open"))
        self.assertEqual(p.locator("main>textarea").input_value(),"等待核对")
        self.assertEqual(p.get_by_role("button",name="通过评审",exact=True).get_attribute("aria-pressed"),"true")
        p.locator("#proposalTab").click()
        p.evaluate("next()")
        p.get_by_text("Update Beta").wait_for()
        self.assertFalse(p.locator(".update-agreement").count())
        self.assertFalse(p.evaluate("writes"))

    def test_old_server_uses_original_dates_and_archives_do_not_inherit_agreements(self):
        p=self.page
        p.evaluate("""async()=>{
          Object.assign(fixture.alpha.execution,{reason:'',due_date:'2026-12-24',last_update:'2026-12-17'});
          fixture.profile.detail_projects[2].execution={scene:'progress',
            update_agreement:{status:'confirmed',status_label:'已确认',original:'不应借用'}};
          await refresh();
        }""")
        self.assertFalse(p.locator(".update-agreement").count())
        p.locator("main .execution summary").click()
        self.assertIn("应更新 2026-12-24",p.locator("main").inner_text())
        self.assertIn("上次更新 2026-12-17",p.locator("main").inner_text())
        p.locator("#proposalTab").click()
        p.select_option("#proposalPicker","303")
        p.get_by_text("Update Archived").wait_for()
        self.assertNotIn("不应借用",p.locator("#proposalBody").text_content())
        p.locator("#reviewTab").click()
        p.evaluate("""async()=>{
          fixture.alpha.archived=true;
          fixture.alpha.execution.update_agreement={status:'confirmed',original:'归档阶段不显示'};
          await openProject(fixture.alpha);
        }""")
        self.assertIn("历史记录",p.locator("main").inner_text())
        self.assertFalse(p.locator("main .update-agreement").count())
        self.assertFalse(p.evaluate("writes"))

    def test_async_conflict_keeps_original_revision_and_text_until_reviewer_loads_latest(self):
        p=self.page
        p.evaluate("""async()=>{
          const original=window.fetch;
          window.fetch=async(address,options)=>{
            if (new URL(address).pathname!=='/api/meeting-items/opinions') return original(address,options);
            if (options.body) {
              writes.push(JSON.parse(options.body));
              return new Response(JSON.stringify({error:'本人意见已变化'}),{status:409});
            }
            const fresh=await (await original(address,options)).json();
            fresh.material=writes.length?'second':'first';
            if(writes.length) fresh.items=[{username:'hanssen',decision:'待补充说明',review_scene:'milestone',note:'另一端已改'}];
            return new Response(JSON.stringify(fresh));
          };
          await refresh();
        }""")
        p.get_by_role("button",name="通过评审",exact=True).click()
        p.locator("[name=suggested_budget]").fill("30%")
        p.locator("main>textarea").fill("我还没发的意见")
        p.locator("#actions .primary").click()
        p.locator("#notice").filter(has_text="本人意见已变化").wait_for()
        self.assertEqual(p.evaluate("writes[0].material"),"first")
        self.assertEqual(p.locator("main>textarea").input_value(),"我还没发的意见")
        self.assertTrue(p.locator("#actions .primary").is_disabled())
        p.get_by_role("button",name="保留输入并载入新版").click()
        p.locator("#notice").filter(has_text="已载入新版").wait_for()
        self.assertEqual(p.locator("main>textarea").input_value(),"另一端已改")
        p.locator("#saved summary").click()
        for expected in ("#101","通过评审","30%","我还没发的意见"):
            self.assertIn(expected,p.locator("#previous").inner_text())
        self.assertEqual(p.evaluate("writes.length"),1)
        p.evaluate("login()")
        self.assertFalse(p.locator("#previous").text_content())

    def test_personal_tasks_and_pending_handoff_share_one_snapshot(self):
        p=self.page
        self.draft_tabs()
        p.evaluate("""async()=>{
          put(2);
          const {profile,alpha,beta,room}=fixture;
          profile.member=room.member='hanssen'; profile.can_vote=true;
          alpha.own_status='仅留言';
          Object.assign(beta,{voted:true,own_status:'已投票'});
          const vote={kind:'vote',topic_id:'101',title:'Alpha',number:1,status:'仅留言',
            next:'核对材料并表决',missing:['private-name']};
          const draft={kind:'review',topic_id:'101',title:'Draft one',draft_id:9,week:profile.week,number:1,
            status:'待审阅 · 同意措辞',next:'核对措辞并完成审阅'};
          profile.tasks={vote:[vote,vote],followup:[],review:[draft,draft,
            {...draft,draft_id:10,title:'Draft two',number:2,status:'待审阅'}],
            waiting:[{...vote,topic_id:'202',title:'Beta',status:'已投票',next:'等待其他委员表决'},
              {...draft,title:'Another draft',draft_id:11,status:'已审阅 · 同意措辞',next:'等待其他委员核稿'}],
            reviewed:[{...draft,draft_id:12,title:'Last draft',status:'超期自动已阅',next:'查看审阅记录'}]};
          requests.length=0;
          await refresh(false);
        }""")
        p.get_by_text("待办 3",exact=True).wait_for()
        self.assertEqual(p.locator('main .task-card').count(),3)
        for text in ("待我表决 · 1","仅留言","待我核稿 · 2","待审阅 · 同意措辞"):
            self.assertIn(text,p.locator("main").inner_text())
        self.assertNotIn("private-name",p.locator("main").inner_text())
        self.assertNotIn("drafts",p.evaluate("requests"))
        p.locator('.card button').filter(has_text='Draft two').click()
        wait_for_panel(p, '!state.busy')
        self.assertEqual(p.evaluate("checked"),[[2,"open-pending-draft",0,10]])
        self.assertEqual(p.evaluate('opened'),[])
        p.locator('nav').get_by_text('等待他人 2',exact=True).click()
        self.assertEqual(p.locator('.task-card button').count(),1)
        self.assertIn("已投票",p.locator("main").inner_text())
        self.assertIn("已审阅 · 同意措辞",p.locator("main").inner_text())
        p.locator('nav').get_by_text('已处理',exact=True).click()
        self.assertIn("超期自动已阅",p.locator("main").inner_text())
        self.assertNotIn('同意措辞',p.locator("main").inner_text())
        self.assertNotIn('Beta',p.locator("main").inner_text())
        p.locator('nav').get_by_text('全部项目',exact=True).click()
        self.assertIn("仅留言",p.locator("main").inner_text())
        self.assertIn("已投票",p.locator("main").inner_text())
        p.locator('.card').filter(has_text='Alpha').click()
        p.get_by_role("button",name="审阅 2026-12-16 · 回复 #1 →").click()
        wait_for_panel(p, '!state.busy')
        self.assertEqual(p.evaluate("checked.at(-1)[3]"),9)
        self.assertFalse(p.evaluate("writes"))

    def test_liaison_tasks_retain_followup_links_and_distinguish_automatic(self):
        p=self.page
        p.evaluate("""async()=>{
          const {profile,alpha}=fixture;
          Object.assign(alpha,{floor:21,followup_required:true,followup_floor:19,followup_deferred:true});
          const vote={kind:'vote',topic_id:'101',title:'Alpha',number:1,status:'仅留言',
            next:'已暂缓，仅跟进',missing:['hanssen']};
          const draft={kind:'review',topic_id:'101',title:'Draft',number:3,draft_id:41,week:profile.week,
            next:'核对措辞并完成审阅',status:'待审阅',missing:['zz_tovarishch'],automatic:['yixiu.ckbfans.bit']};
          profile.tasks={vote:[],followup:[vote],review:[draft],waiting:[],reviewed:[]};
          await asLiaison();
        }""")
        p.get_by_text("待办 2",exact=True).wait_for()
        for text in ('缺票人 · hanssen','未审人 · zz_tovarishch','超期自动已阅 · yixiu.ckbfans.bit','已暂缓，仅跟进'):
            self.assertIn(text,p.locator("main").inner_text())
        self.assertNotIn('待我表决',p.locator("main").inner_text())
        self.assertTrue(p.locator("main").evaluate("el=>el.scrollWidth<=el.clientWidth"))
        anchor=p.locator('[data-group=followup] a')
        self.assertEqual(anchor.get_attribute("href"),"https://talk.nervos.org/t/101/19")
        anchor.click()
        wait_for_panel(p, 'opened.length===1')
        self.assertEqual(p.evaluate('opened'),['https://talk.nervos.org/t/101/19'])
        p.locator('nav').get_by_text('等待他人 0').click()
        p.evaluate("""async()=>{delete fixture.profile.tasks; await refresh(false)}""")
        self.assertNotIn('等待他人',p.locator("nav").inner_text())
        self.assertIn('申请人跟进',p.locator("main").inner_text())
        self.assertFalse(p.evaluate("writes"))

    def test_detail_focus_for_each_scene_preserves_editor_and_does_not_guess_funds(self):
        p=self.page
        note=p.locator("main>textarea")
        note.fill("切换详情不能改动草稿")
        for i,scene in enumerate(("新案","补件","在研","验收")):
            p.evaluate("""scene=>setProposal({focus:{scene,
              items:[{label:'来源',value:'<i>材料</i>',floor:2},{label:'说明',value:'原文',floor:-1}],
              funds:[{label:'已批未付',value:'0 CKB'},{label:'本次申请',value:'待核对'},
                {label:'付款凭证',value:'0x'+'d'.repeat(64),floor:17}],
              warning:'请核对申请楼层'}})""",scene)
            p.locator('#refreshProposal' if i else '#proposalTab').click()
            box=p.locator('.proposal-focus')
            box.get_by_text('本轮重点 · '+scene,exact=True).wait_for()
            self.assertEqual(box.locator("a").evaluate_all("a=>a.map(x=>x.href)"),
                             ["https://talk.nervos.org/t/101/2","https://talk.nervos.org/t/101/17"])
            self.assertEqual(box.locator('i').count(),0)
            for text in ("请核对申请楼层","<i>材料</i>","0 CKB","待核对","0x"+"d"*64):
                self.assertIn(text,box.inner_text())
            self.assertTrue(p.locator('#proposalBody').evaluate("el=>el.scrollWidth<=el.clientWidth"))
        p.locator('#reviewTab').click()
        self.assertEqual(note.input_value(),"切换详情不能改动草稿")
        self.assertEqual(p.evaluate("state.editor.topic"),"101")
        self.assertFalse(p.evaluate("writes"))
