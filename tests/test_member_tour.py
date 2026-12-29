"""Run the local practice tasks with no network, wallet or production fixtures."""
from pathlib import Path
import os
import unittest
from urllib.parse import urlsplit

STATIC = Path(__file__).resolve().parents[1] / 'spark_web' / 'static'


class MemberTour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright required")
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        path = os.environ.get('SPARK_TEST_CHROMIUM', pw.chromium.executable_path)
        if not Path(path).is_file():
            raise unittest.SkipTest('Chromium required')
        cls.browser = pw.chromium.launch(executable_path=path)
        cls.addClassCleanup(cls.browser.close)

    def load(self, width, role):
        requests, errors = [], []
        page = self.browser.new_page(offline=True, viewport={'width':width,'height':650})
        self.addCleanup(page.close)
        page.on('console', lambda m: errors.append(m.text) if 'Content Security Policy' in m.text else None)
        page.on('popup', lambda p: errors.append('Practice must not open another tab'))
        page.on('pageerror', lambda err: errors.append(str(err)))
        def serve(route):
            name = urlsplit(route.request.url).path
            if name == '/':
                return route.fulfill(content_type='text/html', headers={
                    'Content-Security-Policy':
                        "default-src 'self'; script-src 'self'; style-src 'self'; frame-src 'none'; connect-src 'none'"
                }, body="""
                    <meta charset="utf-8"><link rel="stylesheet" href="/member_tour.css">
                    <script src="/member_tour.js"></script>
                    <nav id="nav">
                        <button class="workspace-link" data-section="meeting">会议</button>
                        <button class="workspace-link" data-section="reply">回复</button>
                    </nav>
                    <nav id="sectionNav">
                        <button data-view="meeting-items">上会项目</button>
                        <button data-view="meetings">会议纪要</button>
                        <button data-view="review" hidden>审阅队列</button>
                    </nav>
                    <details id="accountTools">
                        <summary>帮助与账号</summary><a id="extensionStoreOpen" href="#">安装/更新扩展</a>
                    </details>
                    <button data-spark-tour="auto">新手教程</button>
                    <div id="view-meetings" class="view active"></div>
                """)
            if name in ('/member_tour.css','/member_tour.js'):
                return route.fulfill(path=STATIC / name[1:])
            requests.append(name)
            route.abort()
        page.route("**/*", serve)
        page.goto('https://training.invalid/')
        page.evaluate("""role=>{
            window.clicks=0;
            document.querySelectorAll('nav button').forEach(button=>button.onclick=()=>clicks++);
            SparkTour.bind({surface:'web',account:'test',role});
            SparkTour.open();
        }""",role)
        self.assertEqual(page.locator('.st-start button').get_attribute('data-go'),'minutes')
        self.page=page
        self.requests=requests
        self.errors=errors

    def route(self, role, width):
        self.load(width,role)
        self.page.emulate_media(reduced_motion='reduce')
        self.page.evaluate("""async liaison => {
          const d = document.querySelector('#sparkTraining');
          const root=d.querySelector('#stPractice').shadowRoot;
          const controls=root.querySelector('#coach').shadowRoot;
          const q=s=>root.querySelector(s)||controls.querySelector(s)||d.querySelector(s);
          const check=(ok,what)=>{if(!ok)throw Error(q('#chapter').innerText+' · '+what)};
          const visible=(s)=>q(s)&&q(s).getClientRects().length;
          const tap=s=>{
            const el=q(s);
            check(visible(s)&&!el.disabled,'not clickable '+s);
            el.click();
            check(d.scrollWidth<=d.clientWidth,'modal overflow');
            if(!q('#tip').hidden)check(q('#tip').scrollWidth<=q('#tip').clientWidth,'tip overflow');
          };
          const choose=(s,value)=>{
            const el=q(s);
            check(visible(s)&&!el.disabled,s);
            el.value=value;
            el.dispatchEvent(new Event('change',{bubbles:true}));
          };
          const feedback=()=>!q('#feedback').hidden;
          tap('[data-go=agenda]');
          const sections=[...root.querySelectorAll('#nav .workspace-link')];
          check(sections.map(el=>el.dataset.section).join(',')==='desk,projects,meeting,reply,funds,more','workspace order');
          check(sections.every(el=>el.getBoundingClientRect().right<=innerWidth),'workspace overflow');
          check(q('#sectionTitle').innerText==='工作台'&&q('#sectionNav [data-view=tasks]').innerText==='任务管理','desk labels');
          check(sections.every(el=>el.querySelector('svg path')),'missing workspace icon');
          if(innerWidth<=740)check(sections.every(el=>el.offsetTop===sections[0].offsetTop),'misaligned navigation');
          check(q('.topbar #sectionNav .active').innerText==='待办','wrong starting point');
          check(q('#view-overview').innerText.includes(liaison?'待我跟进':'待我表决'),'wrong home group');
          check(q('#accountTools').open===(innerWidth>740),'account area default');
          check(q('#accountTools #memberGuide')&&q('#accountTools #logout'),'missing account controls');
          tap('#nav [data-section=meeting]');
          check(q('#sectionTitle').innerText==='会议'&&q('#sectionNav .active').dataset.view==='meeting-items','wrong meeting page');
          tap('#liveEnter');check(feedback(),'no hint on meeting mode');
          tap('[data-topic="9001"]');
          check(!!q('.mi-scene-edit')===liaison,'scope of scene switching');
          check(q('.mi-opinion-buttons').innerText.includes('通过评审'),'wrong initial votes');
          tap('#continue');
          check(q('#role').innerText.includes('联络员'),'liaison demonstration');
          choose('.mi-scene-edit select','progress');
          check(visible('.mi-scene-hint'),'unsaved switch');
          tap('.mi-scene-edit button');tap('#cancel');
          check(q('.mi-scene-edit select').value==='milestone','cancellation');
          choose('.mi-scene-edit select','progress');
          tap('.mi-scene-edit button');tap('#yes');
          check(q('.mi-opinion-week').innerText.includes('第 2 轮'),'new round missing');
          check(!!q('.mi-scene-edit')===liaison,'wrong identity after switching');
          check(q('.mi-opinion-buttons').innerText.includes('回应问题'),'vote choices');
          tap('#replay');tap('#continue');
          tap('.mi-opinion-buttons button');check(feedback(),'wrong vote');
          tap('.mi-opinion-buttons button:nth-child(3)');
          check(q('.mi-save-opinion').innerText===(liaison?'提交留言':'提交评审'),'submit label');
          check(q('.mi-save-opinion').disabled,'blank opinion can be submitted');
          tap('#sample');tap('.mi-save-opinion');
          check(q('.mi-tally').innerText.includes(liaison?'1 票':'2 票'),'wrong tally');
          tap('#continue');tap('[data-view=meetings]');
          tap('[data-week="2026-12-23"]');check(feedback(),'wrong week');
          tap('[data-week="2026-12-16"]');
          tap('[data-key="topic-9001"] .wm-toggle');
          check(q('.wm-originals').innerText.includes('录屏可选'),'missing original');
          tap('#continue');tap('.wm-history summary');tap('#weeklyReview');
          tap('#reviewMark');check(feedback(),'premature review');
          tap('[data-review-mode=meeting]');
          check(q('#reviewCommentAdd').disabled,'annotation without selection');
          tap('#drag');
          await new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok)));
          check(!q('#reviewCommentAdd').disabled,'drag did not select quote');
          tap('#reviewCommentAdd');
          check(q('#reviewCommentQuote').innerText==='私信','wrong quote');
          choose('#reviewCommentKind','replace');
          check(feedback()&&q('#sample').disabled,'wrong mode');
          choose('#reviewCommentKind','note');
          check(!feedback()&&q('#reviewCommentSave').disabled,'empty comment');
          tap('#sample');
          const input=q('#reviewCommentText');
          input.value='<b>本地隐私</b>';
          input.dispatchEvent(new Event('input',{bubbles:true}));
          tap('#reviewCommentSave');
          check(!q('.review-comment b')&&q('.review-comment p').innerText==='<b>本地隐私</b>','HTML in comment');
          tap('#reviewApprove');tap('#reviewMark');check(feedback(),'conflates approval and review');
          tap('#reviewApprove');check(!feedback(),'stale feedback');tap('#reviewMark');
          tap('#reviewReviewedTab');tap('#continue');
          check(q('#accountTools').open&&visible('#accountTools #extensionStoreOpen'),'hidden extension link');
          tap('#extensionStoreOpen');tap('#wallet');
          tap('#draft');check(feedback(),'wrong task');
          tap('#wind');tap('#proposalTab');
          check(q('#proposalBody').innerText.includes('暂不申请'),'read-only evidence');
          tap('#reviewTab');tap('#continue');
          choose('#panelScene','progress');tap('#switchScene');
          tap('#confirm button[value=yes]');
          check(!!q('#panelScene')===liaison,'panel did not restore role');
          tap('#continue');tap('.execution-votes button');
          if(liaison)tap('#simulate');
          check(q('#actions button').innerText===(liaison?'提交留言':'提交第 2 轮评审'),'panel submission');
          tap('#sample');tap('#actions button');tap('#draft');
          check(q('#reviewTitle').innerText.includes('回复 #2'),'wrong draft');
          check(q('#reviewPracticeQuote').innerText.includes('原帖回复'),'unrevised copy');
          tap('#continue');
          check(visible('.st-finish')&&d.innerText.includes('4/4'),'unfinished');
          check(!JSON.stringify(localStorage).includes('本地隐私'),'saved free text');
          tap('[data-demo="0"]');
          check(visible('.mi-opinions .execution-card'),'web replay missing');
          tap('#catalog');tap('[data-demo="3"]');
          check(visible('.execution-votes'),'panel replay missing');
          tap('#catalog');tap('[data-go=agenda]');
          tap('#catalog');tap('[data-act=locate]');
          check(!d.open&&!window.clicks&&document.activeElement.matches('#sectionNav [data-view=meeting-items]'),'focus without triggering real click');
        }""",role=='liaison')
        self.assertEqual(self.requests+self.errors,[])

    def test_member(self):
        self.route('voter',1120)

    def test_liaison_narrow(self):
        self.route('liaison',315)

    def test_exit_highlights_visible_workspace_when_target_tab_is_hidden(self):
        self.load(800,'voter')
        self.page.evaluate("""() => {
          const dialog=document.querySelector('#sparkTraining');
          dialog.querySelector('[data-go=review]').click();
          const root=dialog.querySelector('#stPractice').shadowRoot;
          if(root.querySelector('#sectionTitle').innerText!=='回复'||
             !root.querySelector('#nav .active[data-section=reply]')||
             !root.querySelector('#sectionNav .active[data-view=review]'))throw Error('review location');
          root.querySelector('#coach').shadowRoot.getElementById('catalog').click();
          dialog.querySelector('[data-act=locate]').click();
        }""")
        self.assertTrue(self.page.evaluate("""() => !window.clicks && !SparkTour.active() &&
            document.activeElement.matches('#nav [data-section=reply].st-entry-highlight')"""))
        self.assertEqual(self.requests+self.errors,[])

    def test_extension_lesson_points_to_closed_account_area_without_opening_store(self):
        self.load(390,'voter')
        self.page.locator('[data-go=panel]').click()
        self.page.locator('#sparkTraining #catalog').click()
        self.page.locator('[data-act=locate]').click()
        self.assertTrue(self.page.evaluate("""() => !SparkTour.active() &&
            document.activeElement.matches('#accountTools:not([open]) > summary.st-entry-highlight')"""))
        self.assertEqual(self.requests+self.errors,[])

    def test_reopen_skip_and_account_isolation(self):
        self.load(390,'voter')
        self.page.evaluate("""()=>{
          const d=()=>document.querySelector('dialog#sparkTraining');
          const q=s=>{
            const root=d().querySelector('#stPractice').shadowRoot;
            return root.querySelector(s)||root.querySelector('#coach').shadowRoot.querySelector(s)||d().querySelector(s);
          };
          const tap=s=>q(s).click();
          const check=b=>{if(!b)throw Error(d().innerText)};
          tap('[data-go=agenda]');tap('#nav [data-section=meeting]');tap('#exit');
          SparkTour.open();tap('.st-start button');check(q('#chapter').textContent.includes('2 / 9'));
          tap('#catalog');tap('[data-start]');
          check(document.activeElement.id==='stPractice');
          tap('#shrink');check(document.activeElement.id==='stPractice');
          tap('#mini');check(document.activeElement.id==='stPractice');
          tap('#skip');check(q('#title').textContent.includes('上方的评审事项'));
          tap('#catalog');check(d().innerText.includes('0/4'));
          const previous=d();
          SparkTour.bind({surface:'web',account:'another',role:'voter'});
          check(!previous.open);SparkTour.open();check(!d().innerText.includes('继续练习'));
          SparkTour.bind({surface:'web',account:'visitor',role:'guest'});
          SparkTour.open();check(!d());
        }""")
        self.assertEqual(self.requests+self.errors,[])
