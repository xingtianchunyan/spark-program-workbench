import shutil
import subprocess
import unittest
from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / "spark_web" / "static"


class TemplateFrontendTests(unittest.TestCase):
    def test_editor_defaults_to_sections_and_keeps_edits_after_failed_save(self):
        node = shutil.which("node") or shutil.which("node.cmd")
        if node is None:
            self.skipTest("Node.js is required for the template editor test")
        script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.join(process.argv[1], 'index.html'), 'utf8');
const source = fs.readFileSync(path.join(process.argv[1], 'app.js'), 'utf8');
const nodes = new Map([...html.matchAll(/<[^>]+ id="([^"]+)"[^>]*>/g)]
  .map(([tag, id]) => ['#' + id, {value:'', hidden:/\shidden[\s>]/.test(tag), open:false, focus(){},
    setAttribute(name, value){this[name]=value;}}]));
assert.match(html, /<details id="templateOriginal"[^>]*>/);
const state = {templates:{}, session:{role:'operator'}};
let posted, fail = true, optionsUpdated = false;
const api = async (url, request) => {
  assert.equal(url, '/api/templates/save');
  posted = JSON.parse(request.body);
  if (fail) throw new Error('试验性保存失败');
  return {name:posted.name, templates:{[posted.name]:{
    source_text:'', template:'兼容正文', desc:posted.desc, structure:posted.structure
  }}};
};
const $ = selector => {
  assert.ok(nodes.has(selector), 'Missing template editor element ' + selector);
  return nodes.get(selector);
};
const template = source.slice(source.indexOf('let templateEditing='),
                              source.indexOf('/* ============================== AI 起草'));
const test = `
(async()=>{
  newTemplate();
  assert.equal($('#templateReplySections').hidden, false);
  assert.equal($('#templateOriginal').open, false);
  assert.equal($('#legacyTemplateTab')['aria-pressed'], 'true');
  assert.equal($('#roleTemplateTab').hidden, true);
  $('#templateName').value='新模板';
  $('#templateDecision').value='只写本次决定';
  $('#templateEndingReply').value='感谢本轮讨论。';
  await assert.rejects(saveTemplate(), /试验性保存失败/);
  assert.equal($('#templateDecision').value,'只写本次决定');
  assert.equal($('#saveTemplate').disabled,false);
  finishRequest();
  await saveTemplate();
  assert.equal(postedRequest().template,'');
  assert.equal(postedRequest().structure.endings.reply,'感谢本轮讨论。');
  assert.equal($('#templateDecision').value,'只写本次决定');
  assert.equal($('#templateOriginal').open,false);
  assert.equal($('#templateContent').value,'');
  assert.equal($('#saveTemplate').hidden,true);
  assert.equal(draftOptionsUpdated(),true);
})()`;
const suite = vm.runInNewContext(template + test, {
  currentTemplate:'', state, $, $$:()=>[], esc:value=>value, empty:value=>value,
  api, assert, toast:()=>{}, renderDraftOptions:()=>{optionsUpdated=true},
  finishRequest:()=>{fail=false}, postedRequest:()=>posted, draftOptionsUpdated:()=>optionsUpdated
});
suite.catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run([node, "-e", script, str(STATIC)], capture_output=True,
                                text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
