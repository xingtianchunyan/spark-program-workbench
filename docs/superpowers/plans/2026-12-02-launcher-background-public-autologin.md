# Launcher Background Recovery and Public Autologin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 允许完全重启期间安全切到后台并恢复访问信息，以真实应用请求保活，并在隧道就绪后自动打开公网工作台和登录指定成员。

**Architecture:** 启动器继续使用现有重启线程，但通过原子状态文件和非守护线程支持窗口关闭后的完成与恢复。保活模块只执行无凭据的只读页面/API 请求；启动器只负责生成公网 fragment 登录链接，前端负责立即清除 fragment 并复用现有登录接口。

**Tech Stack:** Python 3.12 标准库、Tkinter、unittest、原生 JavaScript、Cloudflare Quick Tunnel。

## Global Constraints

- 不引入第三方依赖，不新增公网免认证接口。
- 密钥只能来自本次严格校验后的 `current_access.txt`，不得写入日志或重启状态文件。
- 状态文件只含 `state`、`owner_pid`、`updated_at` 和必要的非敏感 `error`。
- 保活间隔保持 240 秒，连续失败阈值保持 3 次，自动重建规则不变。
- Quick Tunnel 不承诺 24 小时或 72 小时可用性；本项目只提供保活和失效恢复。
- 所有改动均在 `feature/meeting-batch-drafts` 分支，本地分步提交，不主动推送。

---

### Task 1: 原子重启状态与后台线程

**Files:**
- Modify: `spark_launcher.pyw`
- Test: `tests/test_launcher.py`

**Interfaces:**
- Produces: `write_restart_state(state: str, *, root: Path = ROOT, owner_pid: int | None = None, error: str = "") -> None`
- Produces: `read_restart_state(root: Path = ROOT) -> dict`
- Produces: `restart_owner_alive(state: dict) -> bool`
- Produces: `restart_in_progress(root: Path = ROOT) -> bool`
- Changes: `restart_workflow(mode: str, open_page: bool, tunnel_enabled: bool) -> list[str]` 在开始时写 `restarting`，成功写 `ready`，异常写 `failed` 后重抛。

- [ ] **Step 1: 写状态文件和生命周期的失败测试**

在 `tests/test_launcher.py` 新增独立测试类，使用临时目录避免触碰真实运行状态：

```python
class RestartStateTests(unittest.TestCase):
    def test_atomic_state_and_live_owner(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            launcher.write_restart_state("restarting", root=root, owner_pid=123)
            state = launcher.read_restart_state(root)
            self.assertEqual(state["state"], "restarting")
            self.assertEqual(state["owner_pid"], 123)
            self.assertFalse((root / ".runtime" / "launcher-restart.tmp").exists())
            with patch.object(launcher.runtime_control, "list_processes",
                              return_value=[SimpleNamespace(pid=123)]):
                self.assertTrue(launcher.restart_in_progress(root))
            with patch.object(launcher.runtime_control, "list_processes", return_value=[]):
                self.assertFalse(launcher.restart_in_progress(root))

    def test_closed_ui_worker_still_finishes_without_tk_callback(self):
        app = launcher.LauncherApp.__new__(launcher.LauncherApp)
        app.ui_alive = False
        app.root = unittest.mock.MagicMock()
        with patch.object(launcher, "restart_workflow", return_value=[]):
            app._restart_worker("team", False, False)
        app.root.after.assert_not_called()
```

同时为现有成功、失败重启测试增加状态断言：`ready` 包含当前 `owner_pid`，`failed` 包含非敏感错误摘要。

- [ ] **Step 2: 运行测试并确认因接口缺失而失败**

Run: `python -m unittest tests.test_launcher.RestartStateTests`

Expected: FAIL，提示 `write_restart_state` 或 `ui_alive` 尚不存在。

- [ ] **Step 3: 实现原子状态和重启生命周期**

在启动器核心函数区加入：

```python
def restart_state_path(root: Path = ROOT) -> Path:
    return root / ".runtime" / "launcher-restart.json"


def write_restart_state(state: str, *, root: Path = ROOT,
                        owner_pid: int | None = None, error: str = "") -> None:
    if state not in {"restarting", "ready", "failed"}:
        raise ValueError("无效的启动器重启状态")
    path = restart_state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "state": state,
        "owner_pid": int(owner_pid or os.getpid()),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "error": str(error)[:1000],
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def read_restart_state(root: Path = ROOT) -> dict:
    try:
        value = json.loads(restart_state_path(root).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    return value if isinstance(value, dict) and value.get("state") in {
        "restarting", "ready", "failed"} else {}


def restart_owner_alive(state: dict) -> bool:
    try:
        pid = int(state.get("owner_pid") or 0)
    except (TypeError, ValueError):
        return False
    return pid > 0 and any(p.pid == pid for p in runtime_control.list_processes())


def restart_in_progress(root: Path = ROOT) -> bool:
    state = read_restart_state(root)
    return state.get("state") == "restarting" and restart_owner_alive(state)
```

在 `restart_workflow` 开始写 `restarting`，成功返回前写 `ready`；用 `except Exception as exc` 写 `failed` 后重抛。`shutdown_workflow` 成功停止后删除 `launcher-restart.json`。

在 `LauncherApp.__init__` 设置 `self.ui_alive = True`，将窗口关闭协议和“后台运行”都绑定到 `keep_running()`：

```python
def keep_running(self) -> None:
    self.ui_alive = False
    self.root.destroy()


def _dispatch(self, callback, *args) -> None:
    if not self.ui_alive:
        return
    try:
        self.root.after(0, callback, *args)
    except tk.TclError:
        pass
```

`launch()` 在创建线程前同步写入 `restarting`，线程使用 `daemon=False`。`_restart_worker` 和 `_shutdown_worker` 的 UI 回调统一改用 `_dispatch`。

- [ ] **Step 4: 运行启动器测试并确认通过**

Run: `python -m unittest tests.test_launcher`

Expected: 全部 PASS，原有五条信息恢复和关闭流程测试不回归。

- [ ] **Step 5: 提交状态恢复核心**

```bash
git add spark_launcher.pyw tests/test_launcher.py
git commit -m "fix: preserve launcher restart state in background"
```

---

### Task 2: 新启动器等待并恢复进行中的重启

**Files:**
- Modify: `spark_launcher.pyw`
- Test: `tests/test_launcher.py`

**Interfaces:**
- Consumes: Task 1 的 `read_restart_state()`、`restart_owner_alive()`、`restore_access_lines()` 和 `_restart_succeeded()`。
- Produces: `_poll_restart(self) -> None`，每 2000 ms 检查一次；只在五条信息校验成功后恢复面板。

- [ ] **Step 1: 写轮询恢复和防重复启动的失败测试**

```python
def test_new_launcher_waits_then_recovers_same_access_lines(self):
    app = launcher.LauncherApp.__new__(launcher.LauncherApp)
    app.ui_alive = True
    app.launch_btn = unittest.mock.MagicMock()
    app.shutdown_btn = unittest.mock.MagicMock()
    app.status = unittest.mock.MagicMock()
    app.root = unittest.mock.MagicMock()
    app._show_access_lines = unittest.mock.MagicMock()
    lines = ["域名：https://new.trycloudflare.com"]
    with patch.object(launcher, "restore_access_lines", side_effect=[[], lines]), \
         patch.object(launcher, "read_restart_state",
                      return_value={"state": "restarting", "owner_pid": 123}), \
         patch.object(launcher, "restart_owner_alive", return_value=True):
        app._poll_restart()
        app.root.after.assert_called_once_with(2000, app._poll_restart)
        app._poll_restart()
    app._show_access_lines.assert_called_once_with(lines)
```

另写 `restarting` 时禁用启动按钮、`failed` 或 owner 消失时恢复按钮且不展示旧密钥的测试。

- [ ] **Step 2: 运行新增测试并确认失败**

Run: `python -m unittest tests.test_launcher -k restart`

Expected: 新测试因 `_poll_restart` 不存在而 FAIL，既有测试 PASS。

- [ ] **Step 3: 实现恢复轮询**

在 `__init__` 完成所有按钮创建后调用 `_poll_restart()`。核心逻辑：

```python
def _poll_restart(self) -> None:
    if not self.ui_alive:
        return
    lines = restore_access_lines()
    if lines:
        self._restart_succeeded(lines, True)
        return
    state = read_restart_state()
    if state.get("state") == "restarting" and restart_owner_alive(state):
        self.launch_btn.config(state="disabled")
        self.shutdown_btn.config(state="disabled")
        self.status.config(text="另一个启动器正在完全重启；等待本次域名和密钥就绪…")
        self.root.after(2000, self._poll_restart)
        return
    self.launch_btn.config(state="normal")
    self.shutdown_btn.config(state="normal")
    if state.get("state") == "failed":
        self.status.config(text="上次完全重启失败；请重新执行完全重启。")
    elif state.get("state") == "restarting":
        self.status.config(text="上次重启被中断；请重新执行完全重启。")
```

仅在对应状态存在时覆盖默认提示，避免无重启历史的启动器显示错误。

- [ ] **Step 4: 运行启动器测试并确认通过**

Run: `python -m unittest tests.test_launcher`

Expected: 全部 PASS。

- [ ] **Step 5: 提交恢复界面**

```bash
git add spark_launcher.pyw tests/test_launcher.py
git commit -m "feat: recover access details after background restart"
```

---

### Task 3: 真实页面和认证 API 保活

**Files:**
- Modify: `tools/tunnel_keepalive.py`
- Test: `tests/test_tunnel_keepalive.py`

**Interfaces:**
- Keeps: `probe(url: str, *, opener=None, timeout: int = REQUEST_TIMEOUT) -> bool`
- Produces: `_response(opener, url: str, timeout: int) -> tuple[int, str]`，HTTPError 也返回状态码和响应正文。
- Consumes: 现有 `supervise(probe_fn=probe)`，调用签名不变。

- [ ] **Step 1: 写真实应用旅程测试**

用 `io.BytesIO` 构造 HTTPError 正文，并用自定义响应对象记录两个完整 URL：

```python
def test_probe_loads_workbench_and_authentication_api(self):
    calls = []
    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return b"<title>Spark Program Workbench</title>"
    def opener(url, timeout):
        calls.append(url)
        if url.endswith("/api/workbench"):
            body = io.BytesIO('{"error":"请先登录"}'.encode("utf-8"))
            raise urllib.error.HTTPError(url, 401, "unauthorized", None, body)
        return Response()
    self.assertTrue(keepalive.probe("https://example.trycloudflare.com", opener=opener))
    self.assertEqual(calls, [
        "https://example.trycloudflare.com/",
        "https://example.trycloudflare.com/api/workbench",
    ])
```

另测首页 200 但正文不符、API 返回 200、网络异常均为 False，确保旧“401 就算存活”的宽松逻辑被替换。

- [ ] **Step 2: 运行保活测试并确认旧实现失败**

Run: `python -m unittest tests.test_tunnel_keepalive.ProbeTests`

Expected: 新测试 FAIL，因为旧实现只请求根 URL 且把任意 401 当成功。

- [ ] **Step 3: 实现双请求只读探测**

```python
def _response(opener, url: str, timeout: int) -> tuple[int, str]:
    try:
        with opener(url, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def probe(url: str, *, opener=None, timeout: int = REQUEST_TIMEOUT) -> bool:
    opener = urllib.request.urlopen if opener is None else opener
    base = url.rstrip("/")
    try:
        status, body = _response(opener, base + "/", timeout)
        if status != 200 or "<title>Spark Program Workbench</title>" not in body:
            return False
        status, body = _response(opener, base + "/api/workbench", timeout)
        if status != 401:
            return False
        payload = json.loads(body)
        return "登录" in str(payload.get("error") or "")
    except (OSError, ValueError, urllib.error.URLError):
        return False
```

`supervise()` 不变；健康状态继续只在真实应用旅程成功后写入。

- [ ] **Step 4: 运行保活和启动器测试**

Run: `python -m unittest tests.test_tunnel_keepalive tests.test_launcher`

Expected: 全部 PASS。

- [ ] **Step 5: 提交真实保活**

```bash
git add tools/tunnel_keepalive.py tests/test_tunnel_keepalive.py
git commit -m "feat: exercise workbench through tunnel keepalive"
```

---

### Task 4: 公网自动打开与一次性密钥自动登录

**Files:**
- Modify: `spark_launcher.pyw`
- Modify: `spark_web/static/app.js`
- Create: `tests/test_public_autologin_frontend.py`
- Test: `tests/test_launcher.py`

**Interfaces:**
- Produces: `public_login_url(url: str, lines: list[str], member: str = "xingtianchunyan") -> str`
- Produces: `open_public_workbench(url: str, lines: list[str]) -> bool`
- Changes: `restart_workflow()` 在启用隧道时先关闭服务自身的本地自动打开，待五条信息和保活就绪后再调用 `open_public_workbench()`。
- Frontend: `takeAccessCodeFromUrl()` 返回密钥并立即用 `history.replaceState()` 清除 fragment；`load()` 复用 `/api/login`。

- [ ] **Step 1: 写公网 URL、启动顺序和前端清理测试**

启动器测试使用包含四位成员的 `lines`，断言：

```python
link = launcher.public_login_url(self.url, lines)
parsed = urllib.parse.urlparse(link)
self.assertEqual(parsed.scheme, "https")
self.assertEqual(parsed.netloc, "new.trycloudflare.com")
self.assertEqual(urllib.parse.parse_qs(parsed.fragment)["access_code"],
                 ["BBBB-BBBB-BBBB-BBBB"])
self.assertNotIn("AAAA-AAAA-AAAA-AAAA", link)
self.assertNotIn("CCCC-CCCC-CCCC-CCCC", link)
self.assertNotIn("DDDD-DDDD-DDDD-DDDD", link)
```

重启测试断言启用隧道且 `open_page=True` 时，`start_team_server(open_page=False)`，最后才 `webbrowser.open(public_link)`；`open_page=False` 不打开浏览器；未启用隧道时保留 `start_team_server(open_page=True)`，不构造公网链接。

前端测试读取 `app.js`，要求存在 `takeAccessCodeFromUrl()`、`URLSearchParams`、`history.replaceState` 和自动登录分支；随后用 `node --check spark_web/static/app.js` 做语法检查。

- [ ] **Step 2: 运行新增测试并确认失败**

Run: `python -m unittest tests.test_public_autologin_frontend tests.test_launcher -k public`

Expected: FAIL，因为公网链接函数和 fragment 清理尚不存在。

- [ ] **Step 3: 实现启动器公网链接和延迟打开**

```python
def public_login_url(url: str, lines: list[str], member: str = "xingtianchunyan") -> str:
    import urllib.parse
    prefix = f"{member}："
    code = next((line[len(prefix):].strip() for line in lines
                 if line.startswith(prefix)), "")
    if not re.fullmatch(r"[A-Z2-9]{4}(?:-[A-Z2-9]{4}){3}", code):
        raise ValueError(f"本次访问信息缺少 {member} 的有效密钥")
    return url.rstrip("/") + "/#" + urllib.parse.urlencode({"access_code": code})


def open_public_workbench(url: str, lines: list[str]) -> bool:
    import webbrowser
    return webbrowser.open(public_login_url(url, lines))
```

`restart_workflow()` 使用 `service_open_page = open_page and not tunnel_enabled` 启动服务；拿到五条信息并启动保活后，仅在 `open_page and tunnel_enabled` 时调用 `open_public_workbench()`。浏览器调用失败只记录非敏感提示，不在异常中输出链接或密钥。

- [ ] **Step 4: 实现前端立即清理和自动登录**

在 `load()` 前加入：

```javascript
function takeAccessCodeFromUrl(){
  const params=new URLSearchParams(window.location.hash.replace(/^#/,''));
  const code=(params.get('access_code')||'').trim();
  if(window.location.hash){
    history.replaceState(null,'',window.location.pathname+window.location.search);
  }
  return code;
}
```

`load()` 开始先调用一次并保存 `autoCode`，确保已有会话时也清除 fragment。原 `/api/workbench` 返回未登录后，先 `requirePasswordTransport()`；若 `autoCode` 非空，自动调用一次 `/api/login`，失败则保留错误消息并进入现有手动登录循环。无论成功或失败都不再使用 `autoCode`，页面输入框继续立即清空密钥。

- [ ] **Step 5: 运行专项测试和 JavaScript 语法检查**

Run: `python -m unittest tests.test_public_autologin_frontend tests.test_launcher`

Run: `node --check spark_web/static/app.js`

Expected: 两条命令均 PASS，Node 无输出且退出码为 0。

- [ ] **Step 6: 提交公网自动登录**

```bash
git add spark_launcher.pyw spark_web/static/app.js tests/test_launcher.py tests/test_public_autologin_frontend.py
git commit -m "feat: open public workbench with one-time autologin"
```

---

### Task 5: 实际重启与完整验收

**Files:**
- Review: `docs/superpowers/specs/2026-12-02-launcher-background-public-autologin-design.md`
- Review: 本计划涉及的全部代码和测试。

**Interfaces:**
- Consumes: Tasks 1–4 的全部行为，不新增产品接口。

- [ ] **Step 1: 运行完整回归**

Run: `python -m unittest discover -s tests -p "test_*.py"`

Expected: `OK`，失败数为 0；记录实际测试数量。

- [ ] **Step 2: 检查敏感信息和改动格式**

Run: `git diff --check`

检查状态文件、`launcher.log`、`keepalive.log` 和测试输出不包含本次 `xingtianchunyan` 明文密钥。Expected: 无密钥泄露，无空白错误。

- [ ] **Step 3: 实际验证后台恢复**

通过测试替身启动一次受控完全重启，在访问文件生成前销毁 Tk 窗口，等待非守护线程结束；重新创建启动器并确认显示同一组五条信息。随后验证进行中的 owner 会禁用第二次重启，owner 消失后允许重试。

Expected: 不发生重复服务或隧道启动，五条信息完整恢复。

- [ ] **Step 4: 实际验证真实保活与公网登录**

保持当前隧道不变，运行一轮真实 `probe(current_url())`，确认首页和 `/api/workbench` 两个请求成功。通过本地浏览器打开生成的公网链接，确认地址栏 fragment 被清除、`xingtianchunyan` 登录成功且密钥不能再次登录。

Expected: 公网工作台可用，保活连续失败计数为 0，旧一次性密钥失效。

- [ ] **Step 5: 检查版本状态**

Run: `git status --short`

Expected: 无未提交产品代码；只汇报实际完成的验证，不把 Quick Tunnel 描述为有 24 小时或 72 小时 SLA。
