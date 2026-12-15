"""Run the MV3 worker and bridge against offline Chrome event fixtures."""
import json
import io
import zipfile
from unittest.mock import Mock
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "browser-extension" / "spark-talk-follow"


class TalkFollowTests(unittest.TestCase):
    def test_download_only_packages_extension_sources_for_workbench_members(self):
        from spark_web.server import Handler
        request = Mock(path="/api/talk-follow.zip")
        request._session.return_value = None
        Handler.do_GET(request)
        self.assertEqual(request.json.call_args.args[0], 401)
        request._send.assert_not_called()
        request._session.return_value = {"username":"member"}
        Handler.do_GET(request)
        code, content, mime, _ = request._send.call_args.args
        self.assertEqual((code,mime), (200,"application/zip"))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertEqual(set(archive.namelist()), {"background.js","bridge.js","manifest.json"})
            for name in archive.namelist():
                self.assertEqual(archive.read(name), (EXT/name).read_bytes())

    def test_online_auto_injection_and_agenda(self):
        config = json.loads((EXT/"manifest.json").read_text())
        self.assertIn("https://spark-workbench-pilot-production.up.railway.app/*",
                      config["content_scripts"][0]["matches"])
        self.assertIn("https://talk.nervos.org/*", config["host_permissions"])
        self.assertNotIn("tabs", config["permissions"])
        html = (ROOT/"spark_web/static/index.html").read_text()
        self.assertNotIn('miCol-other', html)
        self.assertNotIn('data-mi-focus="other"', html)
        self.assertIn('id="reviewFloat"', html)
        self.assertIn('type="checkbox" class="check" id="reviewApprove"', html)

    @unittest.skipUnless(shutil.which("node"), "Node.js required")
    def test_tab_focus_spa_floor_reload_and_pause(self):
        subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'), vm=require('node:vm'),fs=require('node:fs');
const hook=()=>({addListener(fn){this.fire=fn}});
const worker=hook(), receiver=hook(), registered={}, events=[];
const tab={id:42,windowId:7};
let active=tab;
const chrome={
  storage:{session:{get:async()=>({...registered}),set:async d=>Object.assign(registered,d),
    remove:async k=>delete registered[k]}},
  action:{onClicked:hook(),setBadgeText:async()=>{}},windows:{onFocusChanged:hook(),WINDOW_ID_NONE:-1},
  tabs:{onActivated:hook(),onUpdated:hook(),onRemoved:hook(),query:async()=>[active],
    sendMessage:async(id,msg)=>{assert.equal(id,42);receiver.fire(msg)}},
  runtime:{onMessage:worker,id:'extension'}
};
const ctx=vm.createContext({URL,chrome,console});
vm.runInContext(fs.readFileSync('background.js','utf8'),ctx);
const origin='https://spark-workbench-pilot-production.up.railway.app';
const message=hook(),window={location:{origin},addEventListener:(name,fn)=>message.addListener(fn),
  postMessage:(msg,dest)=>{assert.equal(dest,origin);events.push(msg)}};
const bridge=vm.createContext({window,location:window.location,document:{querySelector:()=>true},chrome:{
 runtime:{onMessage:receiver,sendMessage:msg=>new Promise(resolve=>worker.fire(msg,
   {id:'extension',frameId:0,tab},resolve))}}});
const connect=()=>vm.runInContext(fs.readFileSync('bridge.js','utf8'),bridge);
const send=(type,enabled)=>message.fire({source:window,origin,data:{source:'spark-workbench',type,enabled}});
const settle=()=>new Promise(r=>setImmediate(r));
(async()=>{
 assert.equal(connect(),true);assert.equal(events.at(-1).type,'available');
 await send('hello');assert.equal(events.at(-1).type,'available');
 await send('subscribe',true);
 active={id:18,url:'https://talk.nervos.org/t/spark-project/101/8',active:true};
 chrome.tabs.onActivated.fire();await settle();
 assert.equal(events.at(-1).topic.topicId,'101');assert.equal(events.at(-1).topic.floor,'8');
 active.url='https://talk.nervos.org/t/205/4?u=example';
 chrome.tabs.onUpdated.fire(active.id,{url:active.url},active);await settle();
 assert.equal(events.at(-1).topic.topicId,'205');assert.equal(events.at(-1).topic.floor,'4');
 assert.equal(events.at(-1).topic.url,undefined);
 active.url='https://talk.nervos.org/t/205#post_19';
 chrome.windows.onFocusChanged.fire(7);await settle();
 assert.equal(events.at(-1).topic.floor,'19');
 active=tab;chrome.tabs.onActivated.fire();await settle();assert.equal(events.at(-1).topic,null);
 await send('subscribe',false);
 const count=events.length;
 active={id:18,url:'https://talk.nervos.org/t/901',active:true};
 chrome.tabs.onActivated.fire();await settle();assert.equal(events.length,count);
 connect();await send('subscribe',true);assert.equal(events.at(-1).topic.topicId,'901');
 chrome.tabs.onRemoved.fire(tab.id);await settle();
 assert.deepEqual(registered,{});
})().catch(e=>{console.error(e);process.exitCode=1});
"""], cwd=EXT, check=True, timeout=10)
