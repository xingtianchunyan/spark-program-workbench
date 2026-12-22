"""Current-tab floor links from the panel and the workbench popup, offline."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

PANEL = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-review-panel"


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class FloorNavigationTests(unittest.TestCase):
    def test_evidence_groups_amounts_revisions_links_and_explicit_instructions(self):
        subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict');
require('./talk_brief.js');
const {evidenceSections:split,groups}=TalkBrief;
const input={
  grant_source:'https://talk.nervos.org/t/sample/123/6', reserved_ckb:'0',paid_ckb:'61538.4',
  evidence:[
    '#9 底稿已修订，按发布正文与已核收款输出核算',
    '#6 已核定立项通知 · 400 USD / 307692 CKB',
    '#9 链上收款输出 · 61538.4 CKB',
    '#1 原提案，须核对最终约定 · 原始申请',
    '#6 委员会立项通知 · 已确认工期',
    '#8 申请人提交，待核验 · 链上收款输出 · 不是付款凭据',
    '#11 申请人提交，待核验 · 公开测试版',
    '#11 申请人提交，待核验 · 公开测试版',
    '#23 申请人提交，待核验 · The deliverables are complete',
    '仓库 · https://github.com/owner/repo','演示 · javascript:bad'
  ].join('\n'),
  review_items:[{floor:23,summary:'Can the $80 for user feedback be held back?'}],
  follow_up:'复测首次启动\n#11 需重新验证',checklist:'#11 复核地址'
};
const copy=JSON.stringify(input), s=split(input,123);
const floors=rows=>rows.map(r=>r.floor).filter(Boolean);
assert.deepEqual(floors(s.funds),['6','9']);
assert.deepEqual(floors(s.materials),['23','11','8']);
assert.deepEqual(floors(s.originals),['1']);
assert.match(s.funds[0].text,/400 USD \/ 307692 CKB/);
assert.match(s.funds[0].text,/已确认工期/);
assert.equal(s.funds[1].label,'链上收款输出');
assert.equal(TalkBrief.receiptCheck(input,s.funds),'收款输出合计与实付一致');
assert.match(s.funds[1].text,/61538\.4 CKB/);
assert.match(s.funds[1].text,/底稿已修订/);
assert.match(s.materials.find(r=>r.floor==='23').text,/\$80/);
const row=s.materials.find(r=>r.floor==='11');
assert.equal(row.text.match(/公开测试版/g).length,1);
assert.match(row.text,/复核地址/);
assert.match(row.text,/需重新验证/);
assert.equal(s.notes[0].text,'复测首次启动');
assert.deepEqual(Object.values(s).flat().map(r=>r.url).filter(Boolean),['https://github.com/owner/repo']);
assert.equal(JSON.stringify(input),copy);
assert.deepEqual(split(input,123),s);
assert.deepEqual(floors(groups([{floor:2,text:'早'},{floor:8,text:'晚'}],123)),['2','8']);
"""], cwd=PANEL, check=True, timeout=15)

    def test_material_summary_requires_same_topic_and_unambiguous_floor(self):
        subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict');
require('./talk_brief.js');
const {evidenceSections:split}=TalkBrief;
const source={request_summary:'#17 另一项',primary_summary:'不应借用',request_floor:17,
  evidence:'#2 历史立项通知 · 500 USD / 384615 CKB\n#12 历史打款通知 · 8 CKB\n#7 打款通知 · 5 CKB\n'+
    '#20 申请人提交，待核验 · https://example.org/file\n#17 申请人提交，待核验 · https://example.org/file'};
const floors=items=>items.map(r=>r.floor);
const plain=split(source,'123');
assert.deepEqual(floors(plain.funds),['2','12','7']);
assert.deepEqual(floors(plain.materials),['20','17']);
assert(plain.materials.every(r=>r.text.includes('仅链接')));
for(const review_items of [
  [{topic_id:124,floor:20,summary:'其他主题'}],
  [{floor:[20],summary:'非法楼层'}],
  [{floor:'20',summary:'甲'},{floor:20,summary:'乙'}],
  [{floor:'20',summary:'https://example.org/photo'}],
  [{floor:'20',summary:'b'.repeat(64)}]
])assert.deepEqual(split({...source,review_items},'123'),plain);
const review_items=[{floor:'20',topic_id:'123',summary:'这里是附件说明'}];
assert.deepEqual(split({...source,topic_id:'124',review_items},123),plain);
assert.equal(split({...source,review_items},123).materials[0].text,'这里是附件说明');
const material=(text,summary)=>split({evidence:'#7 申请人提交，待核验 · '+text,review_items:[{floor:7,summary}]},123).materials[0];
assert.equal(material('','新交付').text,'新交付');
assert.equal(material('开发进度 90%','另申请 80 USD').text,'开发进度 90%\n同楼摘录 · 另申请 80 USD');
assert.equal(material('申请 80 USD：','已交付').text,'申请 80 USD：\n同楼摘录 · 已交付');
assert.equal(material('申请 80 USD：','申请 80 USD：已交付').text,'申请 80 USD：已交付');
assert.equal(material('支付 1,500 CKB','已支付 1500 CKB').text,'支付 1,500 CKB');
assert.equal(material('已发布','1. CKB Testnet').text,'已发布');
assert.equal(material('测试：','调整界面。测试：登录失败').text,'调整界面。测试：登录失败');
assert.equal(material('测试：','测试： image557×884 25.2 KB 解码器为 160 KB').text,'测试： [图片] 解码器为 160 KB');
const funds=split({evidence:'#6 链上收款输出 · 0.1 CKB\n#7 链上收款输出 · 0.2 CKB'},123).funds;
const check=(extra,rows=funds)=>TalkBrief.receiptCheck({paid_ckb:'0.3',...extra},rows);
assert.equal(check({}),'收款输出合计与实付一致');
for (const extra of [{paid_ckb:'0.30000001'},{paid_ckb:''},{budget_conflict:true},{warning:'付款交易已关联其他项目，未计入实付，请核对'}])
  assert.equal(check(extra),'');
assert.equal(check({},[...funds,{label:'历史打款通知',text:'2 CKB'}]),'');
const other=split({grant_source:'https://talk.nervos.org/t/124/9',evidence:'PR #44 已修复'},123);
assert.deepEqual(floors(Object.values(other).flat()).filter(Boolean),[]);
assert.deepEqual(split({},123),{funds:[],materials:[],originals:[],notes:[]});
"""], cwd=PANEL, check=True, timeout=15)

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
