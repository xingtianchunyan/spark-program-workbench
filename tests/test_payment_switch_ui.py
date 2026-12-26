"""Exercise the single-post editor with the browser offline and no real writes."""
import os
from pathlib import Path
import re
import unittest

from spark_web import legacy

STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"
OLD = "https://talk.nervos.org/t/sharecut/11218"
NEW = "https://talk.nervos.org/t/11396"
NOTE = "首次打款 20%，共 76,923 CKB，交易哈希 0x" + "ab" * 32


class PaymentSwitchUI(unittest.TestCase):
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
        p = self.page = self.browser.new_page(offline=True)
        self.addCleanup(p.close)
        p.set_default_timeout(4000)
        p.route("**/*", lambda route: route.fulfill(json={}))
        html = (STATIC / "index.html").read_text("utf-8")
        p.route("https://workbench.invalid/", lambda route: route.fulfill(
            body=re.sub(r"<script.*?</script>", "", html), content_type="text/html"))
        p.goto("https://workbench.invalid/")
        p.add_script_tag(path=STATIC / "talk_brief.js")
        js = (STATIC / "app.js").read_text("utf-8")
        p.add_script_tag(content=re.sub(r"(?m)^loadInitialWorkbench\(\).*", "", js))
        p.evaluate("""([templates, oldURL, newURL])=>{
          const projects=[{id:11218,title:'ShareCut',url:oldURL},{id:11396,title:'FiberContinuity',url:newURL}];
          state={session:{role:'operator'},templates,board:{classified:{in_progress:projects}}};
          window.sent=[];
          api=async (path,request)=>{
            if(path==='/api/ai/drafts/choices')return {drafts:[]};
            if(path==='/api/ai/draft'){
              sent.push(JSON.parse(request.body));
              return {content:'Reply',prompt:'Prompt',topic_id:'11396'};
            }
            return {items:[],weeks:[],votes:{}};
          };
          renderDraftOptions();switchView('draft');
        }""", [legacy.merged_templates(), OLD, NEW])
        self.project, self.url = p.locator("#draftProject"), p.locator("#draftUrl")
        self.extra, self.output = p.locator("#draftSupplement"), p.locator("#draftOutput")
        p.locator("#draftTemplate").select_option(label="实际拨款通知")
        self.project.select_option(value=OLD)
        self.extra.fill(NOTE)
        # Existing switch cases exercise an explicitly confirmed discard.
        self.accept = lambda dialog: dialog.accept()
        p.on("dialog", self.accept)

    def test_switch_clears_prior_receipt_and_result_before_generation(self):
        p = self.page
        p.evaluate("""() => {
          $('#draftOutput').value='Old payment';$('#draftPrompt').value='Old prompt';
          $('#draftOpenOriginal').hidden=false;showDraftContext({selected_template:'打款通知'});
        }""")
        self.project.select_option(value=NEW)
        self.assertEqual(self.url.input_value(), NEW)
        for box in (self.extra, self.output, p.locator("#draftPrompt")):
            self.assertEqual(box.input_value(), "")
        for name in ("#draftOpenOriginal", "#draftContext"):
            self.assertTrue(p.locator(name).is_hidden())
        self.assertIn("已清空", p.locator("#draftStatus").text_content())
        p.evaluate("generateDraft()")
        self.assertEqual(p.evaluate("sent.map(d=>[d.topic_url,d.supplement])"), [[NEW, ""]])

    def test_manual_url_matches_topic_and_resets_on_change(self):
        self.extra.fill("请补充技术说明。")
        self.url.fill("https://talk.nervos.org/t/11218/13?x=1")
        self.url.blur()
        self.page.evaluate("renderDraftOptions()")
        self.assertEqual(self.project.input_value(), OLD)
        self.assertEqual(self.extra.input_value(), "请补充技术说明。")
        self.extra.fill(NOTE)
        self.url.fill("https://talk.nervos.org/t/another/11218/4")
        self.url.blur()
        self.assertEqual(self.extra.input_value(), NOTE)
        self.url.fill(NEW)
        self.url.blur()
        self.assertEqual(self.project.input_value(), NEW)
        self.assertEqual(self.extra.input_value(), "")

    def test_board_and_agenda_routes_do_not_inherit_payment(self):
        p = self.page
        p.evaluate("""url=>{
          const button=document.createElement('button');
          button.className='use-draft';button.dataset.url=url;document.body.append(button);button.click();
        }""", NEW)
        self.assertEqual(self.url.input_value(), NEW)
        self.assertEqual(self.extra.input_value(), "")
        self.extra.fill(NOTE)
        p.evaluate("""url=>{
          showMiDetail({topic_id:11218,title:'ShareCut',url,detailWeek:'2026-12-16'},'In-Progress');
          [...miDetailBody.querySelectorAll('button')].find(b=>b.textContent==='用于起草').click();
        }""", OLD)
        self.assertEqual(self.url.input_value(), OLD)
        self.assertEqual(self.extra.input_value(), "")
        self.assertEqual(p.evaluate("draftOpinionSourceWeek"), "2026-12-16")

    def test_stale_choice_and_changed_confirmation_cannot_submit(self):
        p = self.page
        p.evaluate("""()=>{
          const orig=api;
          api=(path,...args)=>path.endsWith('/choices')?new Promise(r=>window.finish=r):orig(path,...args);
          window.done=generateDraft();
        }""")
        self.project.select_option(value=NEW)
        p.evaluate("finish({drafts:[]});done")
        self.assertEqual(p.evaluate("sent"), [])
        self.project.select_option(value=OLD)
        self.extra.fill(NOTE)
        p.evaluate("""()=>{
          api=async (path,request)=>{
            if(path.endsWith('/choices'))return {drafts:[]};
            sent.push(JSON.parse(request.body));
            throw Object.assign(new Error('confirm'),{status:409, firstPaymentConfirmation:{
              topic_id:'11218',amount:'76,923',percent:'20',wallet:'ckb1'+'a'.repeat(60),tx_hash:'0x'+'ab'.repeat(32)}});
          };
          window.done=generateDraft();
        }""")
        p.locator("#firstPaymentDialog").wait_for()
        p.evaluate("url=>{$('#draftUrl').value=url}", NEW)
        p.locator("#firstPaymentDialog [type=submit]").click()
        p.evaluate("done")
        self.assertEqual(p.evaluate("sent.length"), 1)
        self.assertEqual(self.output.input_value(), "")
        p.evaluate("generateDraft()")
        self.assertEqual(p.evaluate("sent.length"), 1)
        self.assertEqual(self.extra.input_value(), "")

    def test_delayed_reply_and_translation_do_not_overwrite_new_project(self):
        p = self.page
        p.evaluate("""()=>{
          api=(path)=>path.endsWith('/choices')?{drafts:[]}:new Promise(r=>window.finish=r);
          window.done=generateDraft();
        }""")
        self.project.select_option(value=NEW)
        self.project.select_option(value=OLD)
        self.extra.fill(NOTE)
        p.evaluate("finish({content:'Stale',prompt:'Stale',topic_id:'11218'});done")
        self.assertEqual(self.output.input_value(), "")
        self.output.fill("Old")
        p.evaluate("window.done=$('#translateDraft').onclick();void 0")
        self.project.select_option(value=NEW)
        self.output.fill("New")
        p.evaluate("finish({content:'Stale translation'});done")
        self.assertEqual(self.output.input_value(), "New")
