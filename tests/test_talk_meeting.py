"""Talk navigation stays scoped to the meeting and the requesting workbench."""
from pathlib import Path
import shutil
import subprocess
import unittest


EXT = Path(__file__).resolve().parents[1] / "browser-extension" / "spark-talk-follow"


@unittest.skipUnless(shutil.which("node"), "Node.js required")
class MeetingTabTests(unittest.TestCase):
    def test_reuse_is_explicit_and_only_for_an_existing_owned_topic(self):
        subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const hook = () => ({addListener(fn){this.fire = fn}});
const worker = hook(), pages = new Map(), cache = {}, events = [], updates = [];
let nextId = 101;
const chrome = {
  action:{onClicked:hook()}, runtime:{onMessage:worker,id:'extension'},
  storage:{session:{get:async()=>({...cache}),set:async d=>Object.assign(cache,d),remove:async k=>delete cache[k]}},
  windows:{onFocusChanged:hook(),update:async()=>{}},
  tabs:{onActivated:hook(),onUpdated:hook(),onRemoved:hook(),
    get:async id=>{if(!pages.has(id))throw Error('closed');return pages.get(id)},
    create:async details=>{const added={id:nextId++,...details};pages.set(added.id,added);return added},
    update:async(id,details)=>{updates.push(id);return Object.assign(pages.get(id),details)}}};
const startWorker = () => vm.runInNewContext(fs.readFileSync('background.js','utf8'), {URL,chrome,console});
const base='https://talk.nervos.org/t/', origin='http://localhost:8765';
function workbench(id) {
  const tab = {id,windowId:1};
  const message=hook(), window={location:{origin},addEventListener:(name,fn)=>message.addListener(fn),
    postMessage:msg=>events.push(msg.type)};
  const api={runtime:{onMessage:hook(),sendMessage:msg=>new Promise(resolve=>worker.fire(
    msg,{id:'extension',frameId:0,tab},resolve))}};
  vm.runInNewContext(fs.readFileSync('bridge.js','utf8'),
    {window,location:window.location,document:{querySelector:()=>true},chrome:api});
  return (url,reuse)=>message.fire({source:window,origin,data:{source:'spark-workbench',type:'open-topic',url,reuse}});
}
const settle=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  startWorker();
  const a=workbench(1), b=workbench(2);
  await Promise.all([a(base+'2',true),a(base+'3',true)]);
  assert.equal(pages.size,1);
  assert.equal(pages.get(101).url,base+'3');
  startWorker(); // MV3 may suspend, the tab association must survive.
  await a(base+'4/2',true);
  assert.equal(pages.get(101).url,base+'4/2');
  await a(base+'5'); await b(base+'6',true);
  assert.equal(pages.size,3);
  await a(base+'7',true);
  assert.equal(pages.get(101).url,base+'7');
  assert.equal(pages.get(102).url,base+'5');
  assert.equal(pages.get(103).url,base+'6');
  await a('https://example.org/t/8',true);
  assert.equal(events.at(-1),'failed');
  assert.equal(pages.size,3);
  pages.get(101).url='https://example.org/t/9';
  await a(base+'10',true);
  assert.equal(pages.get(101).url,'https://example.org/t/9');
  assert.equal(pages.get(104).url,base+'10');
  pages.get(104).pendingUrl='https://example.org/t/11';
  await a(base+'12',true);
  assert.equal(pages.get(105).url,base+'12');
  pages.get(105).pinned=true;
  await a(base+'13',true);
  assert.equal(pages.get(106).url,base+'13');
  assert.deepEqual(updates,[101,101,101]);
  pages.delete(106);
  await a(base+'14',true);
  assert.equal(pages.get(107).url,base+'14');
  chrome.tabs.onRemoved.fire(107); await settle();
  assert.deepEqual(Object.values(cache),[103]);
  chrome.tabs.onRemoved.fire(2); await settle();
  assert.deepEqual(cache,{});
})().catch(error=>{console.error(error);process.exitCode=1});
"""], cwd=EXT, check=True, timeout=10)
