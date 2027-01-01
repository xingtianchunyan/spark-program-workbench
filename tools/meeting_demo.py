"""Standalone, disposable committee rehearsal. Never import or install in a web server."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
ADDRESS = ("127.0.0.1", 18765)
HOST = "%s:%d" % ADDRESS
URL = "http://" + HOST
CHAIR = "xingtianchunyan"
VOTERS = ("hanssen", "zz_tovarishch", "yixiu.ckbfans.bit")
CASES = [
    ("Aurora · 最终交付", "final", "通过并结项", "", "项目已完成，已提交恢复演示及文档。申请结项并发放全部剩余资金。", "恢复演示与操作文档均已核验。"),
    ("Birch · 部分交付", "final", "部分通过并结项", "20%", "已完成导出，缺少批量导入。申请最终验收及剩余资金。", "导出已核验，批量导入未交付，仅认可已验收的部分。"),
    ("Cedar · 第二阶段", "milestone", "通过评审", "40%", "已交付 M2 测试工具，申请里程碑评审并拨款。", "测试工具可复现，请继续下一阶段。"),
    ("Dawn · 日常跟进", "progress", "提醒更新", "", "进度更新：已完成原型设计。", "请更新原型进度和下一步计划。"),
]
GET = frozenset("""
    workbench business-records live-meeting meeting-items meeting-items/opinions meeting-items/focus
    meeting-items/pre-review weekly-minutes/brief forum-weekly drafts drafts/item
    review-phrases execution-settings templates
""".split())
POST = frozenset("""
    live-meeting live-meeting/suggest meeting-items/opinions meeting-items/continuity
    weekly-minutes/confirm weekly-minutes/suggest weekly-minutes/edit execution-settings
    ai/meeting-drafts/plan ai/draft ai/drafts/choices ai/drafts/template-guard
    meeting-items/restart drafts/edit drafts/reviewed drafts/approve drafts/comment drafts/endorse drafts/reopen
    drafts/comment/update drafts/comment/delete drafts/comment/resolve drafts/round
""".split())


def _offline(event, args):
    if event in {"socket.connect", "socket.sendto", "socket.getaddrinfo"}:
        raise PermissionError("演练模式已禁用外部连接")


def _model(*args, **kwargs):
    prompt = str(args) + str(kwargs)
    if "Budget Utilization" in prompt and "Aurora" in prompt:
        return """## 1. Project Overview

Aurora demonstrates how to recover a project and documents the steps for users.
[[basis:V1]]

## 2. Deliverables Checklist

- Recovery demonstration — verified.
- Operating guide — verified.
[[basis:V1]]

## 3. Verification & Testing

The committee reviewed the demonstration alongside the instructions in the guide.
[[basis:V1]]""", None
    if "Budget Utilization" in prompt and "Birch" in prompt:
        return """## 1. Project Overview

Birch's delivery scope covered export and batch import.
[[basis:V1]]

## 2. Deliverables Checklist

- Export — verified.
- Batch import — not delivered.
[[basis:V1]]

## 3. Verification & Testing

The committee verified export. Batch import was unavailable for verification.
[[basis:V1]]""", None
    for name, result in (
        ("Aurora", "The recovery demonstration and the accompanying guide were reviewed."),
        ("Birch", "Export was verified. Batch import was not delivered."),
        ("Cedar", "The testing tool was verified."),
        ("Dawn", "Please share a progress update on the prototype and the next steps."),
    ):
        if name in prompt:
            return result + "\n[[basis:V1]]", None
    return "已核对本次交付，请根据实际演练结果确认说明。", None


def _seed(s):
    legacy = s.legacy
    topics, cards = {}, []
    # The first payment date and forum posts must fall in the same Beijing
    # reporting cycles, even when the machine is still on the previous UTC day.
    now = dt.datetime.now(s.meeting_agenda.BEIJING)
    week = s._meeting_week(None)
    previous = (dt.date.fromisoformat(week) - dt.timedelta(days=28)).isoformat()

    def post(author, floor, text, days):
        return dict(username=author, post_number=floor, cooked=text,
                    created_at=(now - dt.timedelta(days=days)).isoformat())

    for i, (title, scene, _, _, update, _) in enumerate(CASES):
        number = 99100001 + i
        card = dict(id=number, title=title, url=f"https://talk.nervos.org/t/{number}",
                    author="alice", tags=["In-Progress"], created_at=previous)
        cards.append(card)
        topics[str(number)] = dict(card, post_stream=dict(posts=[
            post("alice", 1, "交付计划：" + title + "。附可复现演示和操作文档。", 45),
            post(CHAIR, 3, "The committee has approved your proposal. Grant: 1,000 USD, 500,000 CKB.", 34),
            post(CHAIR, 4, "The first payment of 100,000 CKB has been sent.", 33),
            post("alice", 30, update, 19 if scene == "progress" else 1),
        ]))
    # Exercise the complete built-in template library without loading a user's
    # workspace, AI credentials, personal overrides or knowledge base.
    try:
        defaults = legacy.tracker_module().TEMPLATES
    except ImportError:  # Python distributions without Tk can use the web catalog.
        defaults = {}
    tracker = SimpleNamespace(
        TEMPLATES=defaults,
        PHRASING_SECTION_MAP={}, PHRASING_DEFAULT_SECTIONS=[], ZZ_SECTION_MAP={}, ZZ_DEFAULT_SECTIONS=[],
        load_knowledge_chunks=lambda: [], retrieve_knowledge_context=lambda *a, **kw: "",
        route_phrasing_sections=lambda *a, **kw: "", call_ai_api=_model)
    s.tracker_module = legacy.tracker_module = lambda: tracker
    s.quick_links = lambda: {}
    s._wallet_login_available = lambda: False
    s._call_ai = _model
    legacy.ai_settings = lambda: dict(provider="kimi", model="demo", has_key=True)
    legacy.ai_credentials = lambda: ("kimi", "demo", "demo")
    legacy.knowledge_files = lambda: []
    legacy.fetch_topic = s.fetch_topic = lambda topic_id: topics[str(topic_id)]
    legacy.fetch_topic_posts = lambda topic_id: topics[str(topic_id)]["post_stream"]["posts"]
    legacy.topic_text = lambda value: dict(id=legacy.topic_id_from_url(value))
    legacy.parse_post_from_topic = lambda topic: dict(
        title=topic["title"], author="alice", content=topic["post_stream"]["posts"][0]["cooked"],
        full_url=topic["url"], budget_amount=1000)
    legacy.save_cache(dict(classified=dict(in_progress=cards)))
    s.project_tracking.save(dict(projects=[
        dict(topic_id=topic, title=card["title"], first_payment_date=(now.date()-dt.timedelta(days=33)).isoformat(),
             acceptance_criteria="提供可复现的交付演示及简明操作文档。")
        for topic, card in topics.items()]))
    s._sync_agenda(legacy.meeting_items_refresh())
    for topic, (_, scene, decision, amount, _, comment) in zip(topics, CASES):
        with s.STORE.transaction() as conn:
            info = s.agenda_rounds.read(conn, topic, week)
            s.agenda_rounds.write(conn, topic, week, dict(info, execution_scene=scene))
            for floor, body, context in [
                (3, "1,000 USD, 500,000 CKB", dict(approval=dict(
                    confirmed=True, amount="1000", ckb_total="500000", rate="0.002"))),
                (4, "100,000 CKB", dict(materials=dict(payment=dict(
                    amount="100000", currency="CKB", tx_hash="0x" + topic.zfill(64))))),
            ]:
                conn.execute("""INSERT INTO review_drafts
                    (topic_id,reply_week,reply_number,created_at,draft_content,published_floor,basis_json)
                    VALUES(?,?,?,?,?,?,?)""", (topic, previous, floor-2, previous, body, floor,
                                               json.dumps(dict(draft_context=context))))
        # Include a dissenting ballot so that the practice agenda remains open.
        for member in VOTERS:
            if member == VOTERS[-1]:
                decision = "暂无沟通" if scene == "progress" else "待补充说明"
                comment, amount = "建议再看一次最新进展。", ""
            s.STORE.save_meeting_opinion(topic, week, member, decision, comment,
                                         review_scene=scene, budget=amount)


def _handler(s):
    def session(name):
        return dict(username=name, role="operator", forum_username=name,
                    csrf_token=secrets.token_urlsafe(32), auth_method="demo")

    class DemoHandler(s.Handler):
        current = session(CHAIR)

        def _session(self):
            return self.current

        def _guest_session(self):
            return None

        def log_message(self, *args):
            pass

        def _allowed(self):
            origin = self.headers.get("Origin", "")
            self.extension = bool(re.fullmatch(r"chrome-extension://[a-p]{32}", origin))
            if self.headers.get("Host") != HOST or not (
                origin in ("", URL) or self.extension and (
                    self.command == "OPTIONS" or self.headers.get("X-Spark-Demo") == "1")
            ):
                self.json(403, dict(error="请使用本机演练地址"))
                return False
            return True

        def end_headers(self):
            if getattr(self, "extension", False):
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-CSRF-Token, X-Spark-Demo")
            self.send_header("Permissions-Policy", "microphone=(), camera=()")
            super().end_headers()

        def do_OPTIONS(self):
            if self._allowed():
                self._send(204, b"", "text/plain")

        def do_GET(self):
            if not self._allowed():
                return
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/":
                html = (ROOT / "spark_web/static/index.html").read_text(encoding="utf-8")
                html = html.replace("<title>", "<title>本地演练 · ").replace(
                    "</head>", '<link rel="stylesheet" href="/demo.css"></head>').replace(
                    "</header>", BAR + "</header>", 1).replace(
                    "</body>", '<script src="/demo.js"></script></body>')
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            if path == "/demo.css":
                return self._send(200, CSS.encode(), "text/css; charset=utf-8")
            if path == "/demo.js":
                return self._send(200, CLIENT.encode(), "text/javascript; charset=utf-8")
            if not self.extension and path in {"/api/meeting-calendar", "/api/review-reconcile",
                                               "/api/committee-tasks", "/api/committee-tasks/detail",
                                               "/api/committee-tasks/drafts", "/api/refresh/status"}:
                return super().do_GET()
            if path == "/api/health":
                return self.json(200, dict(demo=True))
            if path == "/api/review-panel/detail" or (
                    path == "/api/review-panel" and "contract" in parse_qs(parsed.query, keep_blank_values=True)):
                return self._serve_committee(parsed, self._session(), panel=True)
            if path == "/api/liaison-corpus" and not self.extension:
                return self.json(200, dict(indexed=0, analyzed=0, message="演练使用固定示例"))
            if path == "/api/review-panel":
                return self.json(200, dict(s._review_panel(self._session()), demo=True))
            if path in {"/api/notion/preview", "/api/settings/forum", "/api/voice"}:
                return self.json(200, {})
            if re.fullmatch(r"/static/[A-Za-z0-9_.-]+\.(js|css|svg|png|ico)", path) or (
                    path.startswith("/api/") and path[5:] in GET):
                return super().do_GET()
            self.json(403, dict(error="本地演练未启用此功能"))

        def do_POST(self):
            if not self._allowed():
                return
            path = urlparse(self.path).path
            if path in {"/api/client/open", "/api/client/heartbeat", "/api/client/close"}:
                return self.json(200, dict(ok=True, active_pages=1))
            if not self.extension and path in {"/api/templates/save", "/api/meeting-calendar", "/api/review-reconcile"}:
                return super().do_POST()
            if path.startswith("/api/") and path[5:] in POST:
                return super().do_POST()
            if not self.extension and path in {"/api/demo-role", "/api/demo-stop"}:
                try:
                    self.require_csrf(self._session())
                    data = self.body_json()
                except (ValueError, PermissionError):
                    return self.json(403, dict(error="请刷新演练页面"))
                if path == "/api/demo-stop":
                    self.json(200, dict(ok=True))
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return
                if data.get("member") in (CHAIR, *VOTERS):
                    DemoHandler.current = session(data["member"])
                    return self.json(200, dict(ok=True))
            self.json(403, dict(error="本地演练未启用此功能"))

    return DemoHandler


BAR = """<div id="demo-bar"><b>仅本地演练 · 模拟数据</b>
<select id="demo-role" aria-label="切换演练身份">
<option value="xingtianchunyan">主持人</option>
<option value="hanssen">委员 A</option>
<option value="zz_tovarishch">委员 B</option>
<option value="yixiu.ckbfans.bit">委员 C</option></select>
<button id="demo-stop">结束演练</button></div>"""

CSS = """
#demo-bar{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
#demo-bar b{color:var(--blue)}#demo-role{width:auto}
.topbar{height:auto;min-height:70px;flex-wrap:wrap}
#view-overview>.metrics,#view-overview>.grid-2,#view-overview>section:not(#committeeTasks),
#liaisonCorpusSync,#taskFromTemplate,#draftFromTemplate,.top-actions,#extensionStoreOpen,#logout,#reviewFloat,[data-live-action=float],#miFollowControl,#miDetailFloat,#miRefresh,
.live-opt:has(#liveAuto),.live-opt:has(#liveLink),a[href^="https://"],.spark-voice,#newMeeting,#importMeetingText,#importMeetings{display:none!important}
#demo-help{margin:0 0 1rem;line-height:1.7}
"""

CLIENT = """
(()=>{
  window.open = () => null;
  openMiDetailWindow = async () => null;
  document.addEventListener('click', e => {
    const link = e.target.closest('a');
    if(link && link.origin !== location.origin) e.preventDefault();
  }, true);
  const role = document.getElementById('demo-role');
  function ready(){
    if(!state?.session) return setTimeout(ready,100);
    role.value=state.session.username;
    for(const id of ['liveLink','liveAuto','miFollowTalk']){
      const control=document.getElementById(id);
      if(control)control.checked=false;
    }
    document.getElementById('view-meeting-items').insertAdjacentHTML('afterbegin',
      '<p id="demo-help" class="panel">可在「回复模板」试改核心模板。已预填三位委员的模拟表决，可切换身份重投。主持人进入会议模式，逐项确认后，在会议纪要中勾选并生成草稿。结项只生成简短回复，正式报告可另行起草。<br>所有身份共用本机演练状态。切换身份会刷新页面，请先保存。AI 使用固定示例，无法发帖或转账。结束演练将清空数据。</p>');
    switchView('meeting-items');
    // Keep all demo controls in the same tab on systems without picture-in-picture.
    const popupHint = '可在工作台内评审，或点击「项目浮窗」重试。';
    new MutationObserver(() => {
      for (const warning of document.querySelectorAll('.live-warning')) {
        if (warning.textContent.includes(popupHint))
          warning.textContent = warning.textContent.replace(popupHint, '演练在本页进行。');
      }
    }).observe(document.body,{subtree:true,childList:true});
  }
  const post=(path,body)=>api('/api/'+path,{method:'POST',body:JSON.stringify(body)});
  role.onchange=async()=>{
    await post('demo-role',{member:role.value});
    location.reload();
  };
  document.getElementById('demo-stop').onclick=async()=>{
    if(confirm('结束本机演练并清空演练数据？')){
      await post('demo-stop',{});
      document.body.textContent='本机演练已结束，可以关闭页面。重新运行启动器可恢复初始案例。';
    }
  };
  ready();
})();
"""


def main():
    if "spark_web" in sys.modules:
        raise RuntimeError("请在独立 Python 进程中运行演练")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="spark-practice-") as home:
        for key in list(os.environ):
            if key.upper().startswith(("SPARK_", "NOTION_", "RAILWAY_", "GEMINI_", "KIMI_")):
                del os.environ[key]
        os.environ.update(SPARK_DATA_DIR=home, SPARK_TEAM_MODE="1", SPARK_NOTION_AUTO_EXECUTE="0", SPARK_NOTION_MODE="off")
        sys.addaudithook(_offline)
        from spark_web import server
        server.TEAM_MODE = True
        _seed(server)
        with ThreadingHTTPServer(ADDRESS, _handler(server)) as httpd:
            if sys.stdout:
                print("仅本地演练", URL, flush=True)
            if "--no-browser" not in sys.argv:
                webbrowser.open(URL + "/")
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
