"""Build a loopback-only exercise panel from the verified v2.3.1 ZIP.

No production files are rewritten. The input hash pins every replacement below.
Recheck the browser capabilities and test the exercise before changing that hash.
"""
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

DIRECTORY = Path(__file__).resolve().parents[1] / 'browser-extension'
SOURCE = DIRECTORY / 'spark-review-panel-v2.3.1.zip'
TARGET = DIRECTORY / 'spark-review-panel-local-demo-v2.3.1.zip'
DIGEST = 'e30d54bbe486c5b21bafbd98f68386817e1609b684ba15eaa0907ce5d04a884a'
BASE = 'http://127.0.0.1:18765'


def section(text, start, end, replacement=''):
    left = text.index(start)
    return text[:left] + replacement + text[text.index(end, left + len(start)):]


def manifest(raw):
    doc = json.loads(raw)
    doc.update(name='【本地演示】Spark 评审侧栏',
               description='仅连接本机 127.0.0.1 的模拟会议，使用演示资料练习评审。无外部连接。',
               permissions=['sidePanel'], host_permissions=['http://127.0.0.1/*'])
    doc.pop('content_scripts')
    doc['action']['default_title'] = '打开 Spark 本地演示'
    doc['content_security_policy']['extension_pages'] = (
        "default-src 'none'; script-src 'self'; object-src 'none'; style-src 'self'; "
        f"img-src 'self'; connect-src {BASE}; base-uri 'none'; form-action 'none'")
    return json.dumps(doc, ensure_ascii=False, indent=2) + '\n'


def html(text):
    text = re.sub(r'^.*(?:talk\.js|voice\.(?:css|js)|id="(?:follow|logout|linkLabel)").*\n',
                  '', text, flags=re.M)
    text = text.replace('<title>', '<title>【本地演示】')
    text = text.replace('<header>', '''<aside class="demo">
  <strong>本地演示</strong> · 模拟数据 · 127.0.0.1:18765
  <small>在演示网页切换角色后，请刷新侧栏。</small>
</aside>
<header>''').replace('正在连接工作台…', '正在连接本地演示…')
    return text


DEMO_API = """const readable = new Set(['review-panel','review-panel/detail','drafts','meeting-items/opinions','live-meeting']);
const writable = new Set(['meeting-items/opinions','live-meeting']);
async function api(path, body) {
  if (!(body ? writable : readable).has(path.split('?')[0])) throw Error('演示不支持此操作。');
  const options={credentials:'omit', cache:'no-store', redirect:'error',
    signal:AbortSignal.timeout(10000), headers:{'X-Spark-Demo':'1'}};
  if (body) {
    if (state.user?.demo !== true || !state.user.csrf_token)
      throw Error('请先连接本机演示服务。');
    options.method='POST';
    options.body=JSON.stringify(body);
    Object.assign(options.headers, {'Content-Type':'application/json','X-CSRF-Token':state.user.csrf_token});
  }
  let response;
  try {
    response=await fetch(BASE+'/api/'+path,options);
  } catch {
    throw Error('请启动本地演示服务，再点击刷新。');
  }
  const result=await response.json().catch(()=>({}));
  if (path==='review-panel' && result.demo !== true)
    throw Object.assign(Error('服务未标记为本地演示，已停止连接。'),{signedOut:true});
  if (!response.ok)
    throw Object.assign(Error(result.error || '请在本地演示中核对当前身份并刷新。'),
      {status:response.status,signedOut:[401,403].includes(response.status)});
  return result;
}
"""


def panel(text):
    text = section(text, "const BASE =", "const $ =", f"const BASE = '{BASE}';\n")
    text = text.replace('follow:true, dirty:false, busy:false, talk:null, pendingFollow:false',
                        'dirty:false, busy:false')
    text = text.replace(", $('follow'), $('logout')", "")
    text = section(text, '    if (state.pendingFollow)', 'function header()', '  }\n}\n' + DEMO_API)
    text = section(text, '  const lock =', "  $('home').disabled")
    text = section(text, "  $('follow').hidden", 'function page(', """
  $('place').textContent = state.dirty ? '尚未提交' : user ? user.week + ' 起' : '';
}
""")
    text = section(text, 'function login()', 'async function load()', """function resetDemo() {
  PanelMeeting.reset();
  state.user = null;
  state.editor = null;
  state.drafts = [];
  page('demo');
  add(main,'h1','请刷新以连接本地演示');
}
async function canLeave() {
  return !state.dirty || await ask('离开当前项目？','将放弃当前未提交的演示内容。');
}
""")
    text = text.replace('    const current = topic===state.talk?.topicId;', '    const current = false;')
    text = section(text, '  const active = project(state.talk', 'function title(', '}\n')
    text = section(text, '  const topic = String(p.topic_id)', 'function opinions(', '}\n')
    text = section(text, '  if (/^[1-9]', '  if (ex.waiting)',
                   "  if (ex.request_floor) add(box,'small','模拟申请 #'+ex.request_floor);\n")
    text = text.replace('  if (state.editor) await PanelVoice.detach();', '')
    text = section(text, '  PanelVoice.attach(', '  actions.hidden=false;')
    text = section(text, '    if (PanelVoice.busy()', '    if (amount()')
    text = text.replace('    await PanelVoice.detach();', '')
    text = text.replace('  const active=project(state.talk?.topicId);', '')
    text = text.replace('  if (resume && state.follow && active) return openProject(active);', '')
    text = section(text, 'async function readTalk()', "$('home').onclick")
    text = section(text, "$('follow').onclick", 'PanelProposal.setup();')
    text = text[:text.index('chrome.tabs.onActivated')] + """task(()=>refresh());
"""
    text = text.replace("  const user = await api('review-panel');", """  let user;
  try { user=await api('review-panel'); }
  catch (err) {resetDemo(); throw err;}""")
    # A switched exercise role should be picked up even during an active meeting.
    text = text.replace("  if(PanelMeeting.joined())return PanelMeeting.refresh();",
                        """  if(PanelMeeting.joined()) {
    if (!(await canLeave())) return;
    PanelMeeting.reset();
    state.editor=null;
    page('demo');
    return refresh(false);
  }""")
    return text.replace(', votes and logout', ' and votes').replace('登录身份','演示身份').replace('login()', 'resetDemo()').replace('工作台需要更新到 2.22.0 或以上','请检查本机演示服务版本')


def meeting(text):
    text = text[text.index('(() => {'):]
    text = text.replace('tabId=null, ', '').replace('tabId=null;', '')
    text = text.replace('|| PanelVoice.busy()', '').replace("    $('linkLabel').hidden=active && !talk;", '')
    text = section(text, '  async function focusTopic', '  async function review')
    text = text.replace('    await PanelVoice.detach({follow});', '')
    text = text.replace("      if ($('link').checked && !PanelProposal.browsing()) await focusTopic(r.current.topic_id);", '')
    text = section(text, "    if (!latest.active && !(user.meeting_topics", '    if (user.csrf_token')
    text = section(text, "    $('link').onchange", "    $('leave').onclick")
    text = text.replace('请先提交意见或结束听写', '请先提交意见')
    text = text.replace('请先刷新上会项目', '请先检查演示资料')
    return text.replace(', votes and logout', ' and votes').replace('登录身份','演示身份').replace('login()', 'resetDemo()')


def proposal(text):
    text = text[text.index('(() => {'):]
    text = section(text, '  function talk(', '  function render(', '''  function talk(parent, topic, floor) {
    if (floor) add(parent,'small','模拟跟帖 #'+floor);
  }

''')
    text = text.replace('PanelVoice.listening() || PanelVoice.busy()', 'false')
    return text.replace('login()', 'resetDemo()')


def host(text):
    text = section(text, '  function offerSummary', '  async function confirmCard')
    text = section(text, '    if (majority && choices.length', '    dialog.onclose')
    return text.replace('仍在录入、转写或等待提交', '仍在录入或等待提交')


def build(target=TARGET):
    if hashlib.sha256(SOURCE.read_bytes()).hexdigest() != DIGEST:
        raise ValueError('Unexpected source ZIP. Recheck demo isolation before updating.')
    with ZipFile(SOURCE) as source:
        files = {name: source.read(name) for name in
                 ('icon32.png', 'icon48.png', 'icon128.png', 'host.css', 'panel.css')}
        for name, convert in [('manifest.json',manifest),('panel.html',html),
                              ('panel.js',panel),('proposal.js',proposal),('meeting.js',meeting),('host.js',host)]:
            files[name] = convert(source.read(name).decode()).encode()
    files['background.js'] = b'chrome.sidePanel.setPanelBehavior({openPanelOnActionClick:true}).catch(console.warn);\n'
    files['panel.css'] += b"""
.demo {background:#ffda70;color:#241c00;font-size:13px;line-height:1.5;padding:6px 14px}
.demo small {display:block;color:#3b2c00}
"""
    for name, value in files.items():
        if name.endswith('.png'):
            continue
        text = value.decode()
        for forbidden in ['https:', 'railway.app', 'talk.nervos.org', 'wallet', 'logout', '登录',
                          'PanelVoice', 'SpeechRecognition', 'getUserMedia', 'chrome.storage',
                          'chrome.tabs.query', 'live-meeting/suggest', 'meeting-items/refresh']:
            if forbidden in text:
                raise ValueError(f'Undesired capability in {name}: {forbidden}')
        allowed = text.replace(BASE, '')
        if name == 'manifest.json':
            allowed = allowed.replace('http://127.0.0.1/*', '')
        if 'http:' in allowed:
            raise ValueError(f'Unexpected external address in {name}')
    with ZipFile(target, 'w') as output:
        for name, payload in files.items():
            output.writestr(ZipInfo(name), payload, compress_type=ZIP_DEFLATED, compresslevel=9)
    print(target.name, hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == '__main__':
    build()
