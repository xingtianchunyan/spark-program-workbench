"""Current-tab floor links from the panel and the workbench popup, offline."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class FloorNavigationTests(unittest.TestCase):
    def test_corven_floor_order_with_legacy_or_structured_evidence(self):
        subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
require('./talk_brief.js');
const {reviewItems,brief}=TalkBrief;
const old={request_floor:'44',request_summary:'#44 input\n#28 payment\n#18 installment\n#45 Any update?\n#41 links\n#36 report\n#23 explanation\n#21 clarification\n#17 news'};
const floors=ex=>reviewItems(ex,10807).map(row=>row.floor);
assert.deepEqual(floors(old),['45','44','41','36','28','23','21','18','17']);
old.requests=[{floor:44,summary:'input',scene:'milestone'},{floor:'45',summary:'Any update?',scene:'progress'},
              {floor:'9',summary:'extra',waiting:true}];
const extra=reviewItems(old,10807);
assert.equal(extra.length,10);
assert.equal(extra[0].scene,'progress');
assert.equal(extra.at(-1).status,'waiting');
assert.equal(extra.at(-1).floor,'9');
assert.equal(old.requests[0].floor,44);
assert.deepEqual(floors({...old,review_items:[{floor:40},{floor:'40'},{floor:'../45'},{floor:99,topic_id:99},
                                             {floor:[46]},null,{floor:45}]}),['45','40']);
const long='Waiting for the next event. '.repeat(4)+'Request for an early installment.';
const focus=reviewItems({request_floor:'28',review_items:[{floor:28,summary:long}]},10807);
assert.equal(focus[0].text,long);
assert.ok(!brief('through the event-specific sign-up link (?cohort=<event>) for the new survey. Long sentence follows.',80).endsWith('(?'));
"""], cwd=PANEL, check=True, timeout=15)

    def test_floor_excerpts_keep_instructions_and_distinguish_project_links(self):
        subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
require('./talk_brief.js');
const {groups,references,brief}=TalkBrief;
const warning='第 9 楼和 #12 待核验，PR #573，缺少 645,160 CKB 记录';
const pieces=references(warning,11308);
assert.equal(pieces.map(p=>p.text).join(''),warning);
assert.deepEqual(pieces.map(p=>p.floor).filter(Boolean),['9','12']);
assert.equal(references('https://talk.nervos.org/t/other/11309/21  #0',11308).some(p=>p.floor),false);
const rows=groups([
  {text:'#19 申请人提交，待核验 · '+'部署'.repeat(90)+'\n#1 原提案，须核对最终约定 · 交付\n仓库 · https://github.com/test/long/path\n演示 · javascript:foo',resources:true},
  {text:'https://talk.nervos.org/t/spark-cellcat/11308/19 合约'},
  {text:'#19 须检查第二项交付物',keep:true,label:'核验'},
  {text:'#19 核对余额 12,345 CKB',keep:true,label:'跟进'}
],11308);
assert.deepEqual(rows.map(p=>p.floor).filter(Boolean),['19','1']);
assert.ok(rows[0].text.length<140 && rows[0].text.includes('须检查第二项交付物') &&
          rows[0].text.includes('核对余额 12,345 CKB'));
assert.deepEqual(rows.filter(p=>p.url),[{floor:'',label:'仓库',text:'github.com',url:'https://github.com/test/long/path'}]);
assert.equal(brief('Hi @committee,\n完成部署\nhttps://example.org/long\n完成部署'),'完成部署');
"""], cwd=PANEL, check=True, timeout=15)

    def test_panel_and_popup_reuse_only_verified_tabs(self):
        subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'), vm=require('node:vm'), fs=require('node:fs');
const read=file=>fs.readFileSync(file,'utf8');
const hook=()=>({addListener(handler){this.fire=handler}});
const worker=hook(), pageMessages=hook(), events=[], pages=new Map(), scroll=[], opens=[], updates=[], session={};
const base='https://talk.nervos.org/t/', origin='http://localhost:8765';
const put=(id,url,extra={})=>pages.set(id,{id,url,windowId:3,active:false,...extra});
let ack=true, beforeReply=()=>{};
const chrome={
  sidePanel:{setPanelBehavior:async()=>{}}, runtime:{onMessage:worker,id:'extension'},
  storage:{session:{get:async()=>session, set:async d=>Object.assign(session,d), remove:async k=>delete session[k]}},
  windows:{onFocusChanged:hook(), update:async()=>{}, getCurrent:async()=>({id:3})},
  tabs:{onActivated:hook(), onUpdated:hook(), onRemoved:hook(),
    query:async scope=>{assert.equal(scope.windowId,3);return [...pages.values()]},
    get:async id=>{if(!pages.has(id)) throw Error('closed'); return {...pages.get(id)}},
    sendMessage:async(id,msg,frame)=>{
      assert.equal(frame.frameId,0);assert.equal(msg.type,'focus-floor');
      scroll.push([id,msg.topicId,msg.floor]);beforeReply(id);
      if(ack===null)throw Error('no receiver');
      return {ok:ack};
    },
    update:async(id,details)=>{
      if(pages.get(id).busy)throw Error('dragging');
      updates.push([id,details.url]);return Object.assign(pages.get(id),details);
    },
    create:async info=>{
      assert.equal(info.windowId,3);opens.push(info.url);
      const id=100+opens.length;put(id,'',{pendingUrl:info.url,active:true});return pages.get(id);
    }}
};
const ctx=vm.createContext({URL,chrome,console});
ctx.importScripts=file=>vm.runInContext(read(file),ctx);
vm.runInContext(read('background.js'),ctx);
const panel=vm.createContext({URL,chrome}); vm.runInContext(read('talk.js'),panel);
const jump=panel.focusTalkFloor;
const window={location:{origin},addEventListener:(name,fn)=>pageMessages.addListener(fn),
              postMessage:msg=>events.push(msg.type)};
const api={runtime:{onMessage:hook(),getManifest:()=>({version:'2.4.1'}),
  sendMessage:msg=>new Promise(resolve=>worker.fire(msg,{tab:{id:77,windowId:3,url:origin},origin,
    url:origin+'/workbench',frameId:0,id:'extension'},resolve))}};
vm.runInNewContext(read('bridge.js'),{window,location:window.location,document:{querySelector:()=>true},chrome:api});
const popup=(url,flags={floorJump:true})=>pageMessages.fire({source:window,origin,
  data:{source:'spark-workbench',type:'open-topic',url,...flags}});
(async()=>{
  const sender={tab:{id:77,windowId:3},frameId:0,id:'extension',url:origin};
  for (const bad of [{url:base+'101'},{origin:'https://talk.nervos.org'}, {url:'http://localhost:9090'},
                     {tab:{id:77,url:base+'101'}}, {frameId:1}, {id:'other'}, {url:undefined}]) {
    for (const type of ['open-topic','subscribe'])
      assert.equal(worker.fire({type,url:base+'101/12',floorJump:true}, {...sender,...bad},()=>{}),false);
  }
  for (const bad of [0,-1,'01',null, '19?x', [19], '19/20', true, '1234567890123456']) {
    await assert.rejects(jump(101,bad));await assert.rejects(jump(bad,19));
  }
  put(1,base+'101/17');put(2,base+'cell-cat/101/18?u=me',{active:true});
  put(3,base+'101/19',{active:true,windowId:4});put(4,base+'1101/2');
  await jump('101',19);await popup(base+'cat/101#post_9');await jump(101);
  assert.deepEqual(scroll,[[2,'101','19'],[2,'101','9'],[2,'101','1']]);
  assert.deepEqual(updates,[]);assert.deepEqual(opens,[]);
  // A new topic is loading in the active tab. Only activate another matching tab.
  pages.get(2).pendingUrl=base+'300';
  await popup(base+'101/8',{floorJump:true,reuse:true});
  assert.deepEqual(updates.pop(),[1,undefined]);assert.deepEqual(session,{});
  // A missing virtualized post or older tab without the content script uses the same tab.
  ack=false;await jump(101,20);assert.deepEqual(updates.pop(),[1,base+'101/20']);
  ack=null;await popup(base+'slug/101/1');assert.deepEqual(updates.pop(),[1,base+'101/1']);
  pages.get(1).busy=true;await assert.rejects(jump(101,9),/dragging/);pages.get(1).busy=false;
  assert.deepEqual(opens,[]);
  // A navigating page must never be replaced after the content-script handshake.
  beforeReply=id=>{pages.get(id).url='https://example.org/'};
  await jump(101,19);assert.deepEqual(opens,[base+'101/19']);assert.deepEqual(updates,[]);
  beforeReply=()=>{};
  // Before the first tab commits, another click uses its matching pending URL.
  await Promise.all([jump(202,7),jump(202,8)]);
  assert.deepEqual(opens,[base+'101/19',base+'202/7']);assert.deepEqual(updates.pop(),[102,base+'202/8']);
  assert.equal(pages.get(3).url,base+'101/19');assert.equal(pages.get(4).url,base+'1101/2');
  await popup('https://other.invalid/t/101/9');assert.equal(events.at(-1),'failed');
  await popup(base+'101/1',{});assert.equal(opens.at(-1),base+'101/1');
  // Only the meeting's automatic navigation owns a tab and can change its topic.
  await popup(base+'700',{reuse:true});assert.equal(session['meeting-topic:77'],104);
  Object.assign(pages.get(104),{url:base+'700',pendingUrl:undefined});
  await popup(base+'701',{reuse:true});assert.deepEqual(updates.pop(),[104,base+'701']);
  assert.equal(opens.length,4);
})().catch(e=>{console.error(e);process.exitCode=1});
"""], cwd=PANEL, check=True, timeout=10)


class TalkScrollTests(unittest.TestCase):
    def test_loaded_post_scrolls_without_reload_or_content_disclosure(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright required")
        with sync_playwright() as playwright:
            path = os.environ.get("SPARK_TEST_CHROMIUM", playwright.chromium.executable_path)
            if not Path(path).is_file():
                self.skipTest("Chromium required")
            browser = playwright.chromium.launch(headless=True, executable_path=path)
            page = browser.new_page(offline=True, viewport={"width": 360, "height": 580})
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
              <style>body{margin:0}.d-header{position:fixed;top:0;height:50px}article{height:900px}</style>
              <div class="d-header">Forum</div><div style="height:60px"></div>
              <article id="post_1"><textarea></textarea><div class="cooked"><div id="post_7">fake</div></div></article>
              <article data-post-number="9">Committee reply</article>
              <article id="post_19">Applicant update</article>
            """))
            page.goto("https://talk.nervos.org/t/cell-cat/101/1")
            page.evaluate("""() => {
              const getURL=p=>'chrome-extension://extension/'+p;
              window.chrome=window.chrome || {};
              window.chrome.runtime={id:'extension',getURL,onMessage:{addListener:fn=>window.handle=fn}};
              window.jump=(floor,topicId=101,sender={id:'extension',url:getURL('panel.html')})=>{
                let response=null;
                handle({type:'focus-floor',topicId,floor},sender,v=>{response=v});
                return response;
              };
            }""")
            page.add_script_tag(path=PANEL / "talk.js")
            page.locator("textarea").fill("unsaved comment")
            for value, selector in [(19,"#post_19"), (9,"[data-post-number]"), (19,"#post_19"), (1,"#post_1")]:
                self.assertEqual(page.evaluate("f=>jump(f)", value), {"ok": True})
                top = page.locator(selector).evaluate("el=>el.getBoundingClientRect().top")
                self.assertTrue(50 <= top <= 65, top)
            self.assertEqual(page.locator("textarea").input_value(), "unsaved comment")
            self.assertEqual(page.evaluate("jump(19,101,{id:'extension'})"), {"ok":True})
            self.assertIsNone(page.evaluate("jump(1,101,{id:'other'})"))
            self.assertIsNone(page.evaluate("jump(1,101,{id:'extension',tab:{id:99},url:location.href})"))
            for floor in (3,7,"#19",0):
                self.assertEqual(page.evaluate("f=>jump(f)",floor), {"ok":False})
            page.evaluate("history.replaceState({},'', '/t/202/1')")
            self.assertEqual(page.evaluate("jump(9,101)"), {"ok":False})
            self.assertEqual(page.evaluate("jump(9,202)"), {"ok":True})
            browser.close()
