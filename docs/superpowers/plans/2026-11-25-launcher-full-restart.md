# Launcher Full Restart Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让现有 Windows 启动器一键清理当前项目的旧服务和隧道、完全重启，并显示及一次复制一个域名和四把成员密钥。

**Architecture:** 新建与 GUI 无关的 `runtime_control` 进程生命周期模块；启动器只负责后台编排、界面和剪贴板；隧道包装器继续负责域名及密钥签发，并补充子进程 PID 记录。所有运行状态放入被 Git 忽略的 `.runtime/`。

**Tech Stack:** Python 3.13 标准库、Tkinter/ttk、Windows CIM/PowerShell、`taskkill`、`unittest`。

## Global Constraints

- 只关闭当前项目的进程，禁止按 `python.exe` 或 `cloudflared.exe` 名称全局结束进程。
- 每次完全重启都生成新快速隧道域名和新密钥，不复用旧地址。
- 五条信息只显示在本地启动器，不进入公网 API 或日志。
- 密钥仍为四位预期成员各自一把、默认 30 分钟有效、单次使用，新批次撤销旧批次。
- 保留团队服务、本机快速模式、Notion 配置和自动打开浏览器选项。
- 所有新行为先写失败测试，再写最小实现；不新增第三方依赖。

---

### Task 1: 项目级进程生命周期模块

**Files:**
- Create: `spark_web/runtime_control.py`
- Create: `tests/test_runtime_control.py`
- Modify: `.gitignore`

**Interfaces:**
- Produces: `ProcessInfo(pid: int, ppid: int, name: str, executable: str, command: str)`。
- Produces: `find_project_processes(root: Path, roles: set[str] | None = None) -> list[ProcessInfo]`。
- Produces: `stop_existing(root: Path, roles: set[str] | None = None) -> list[int]`。
- Produces: `write_pid(role: str, pid: int, root: Path) -> None` 和 `clear_pid(role: str, pid: int, root: Path) -> None`。

- [ ] **Step 1: 写进程识别失败测试**

```python
processes = [
    ProcessInfo(10, 1, "python.exe", "", f'python "{root}/tools/cloudflared_tunnel.py"'),
    ProcessInfo(11, 10, "cloudflared.exe", str(root / "tools/cloudflared.exe"), "tunnel"),
    ProcessInfo(12, 1, "python.exe", "", "python -m spark_web.server --no-browser"),
    ProcessInfo(20, 1, "python.exe", "", "python -m unrelated_server"),
    ProcessInfo(21, 1, "cloudflared.exe", "C:/other/cloudflared.exe", "tunnel"),
]
with patch.object(runtime_control, "list_processes", return_value=processes), \
     patch.object(runtime_control, "listening_pids", return_value={12}):
    found = runtime_control.find_project_processes(root)
assert {p.pid for p in found} == {10, 11, 12}
```

另写 stale PID 测试：PID 文件指向 `unrelated_server` 时不得匹配；角色过滤 `{"tunnel", "cloudflared"}` 不得包含服务进程。

- [ ] **Step 2: 运行测试并确认因模块不存在而失败**

Run: `py -3.13 -m unittest tests.test_runtime_control -v`
Expected: FAIL，提示没有 `spark_web.runtime_control`。

- [ ] **Step 3: 实现进程枚举、识别与 PID 文件**

使用 `ProcessInfo` 数据类。`list_processes()` 以无窗口 PowerShell CIM 查询返回进程 JSON；`listening_pids(8765)` 查询监听进程。匹配规则只接受：

```python
roles_for(process, root, listeners) == {
    "service" if process.pid in listeners and "spark_web.server" in process.command else None,
    "service" if normalized(root / "Launch-Web.pyw") in normalized(process.command) else None,
    "tunnel" if normalized(root / "tools/cloudflared_tunnel.py") in normalized(process.command) else None,
    "cloudflared" if normalized(process.executable) == normalized(root / "tools/cloudflared.exe") else None,
}
```

实际实现用集合容纳多角色并排除 `os.getpid()`。PID 文件只在进程本身也满足相同角色规则时生效。`.gitignore` 添加 `.runtime/`。

- [ ] **Step 4: 写停止顺序和无关进程保护测试**

```python
with patch.object(runtime_control, "find_project_processes", side_effect=[[parent, child], []]), \
     patch.object(runtime_control, "kill_process_tree") as kill:
    stopped = runtime_control.stop_existing(root)
kill.assert_called_once_with(parent.pid)
assert stopped == [parent.pid]
```

当第一次结束失败后仍存在匹配进程时，`stop_existing` 必须抛出 `RuntimeError`，不得返回成功。

- [ ] **Step 5: 实现最小停止逻辑并验证**

`kill_process_tree(pid)` 调用 `taskkill /PID <pid> /T /F`，捕获输出并使用 `errors="replace"`。只结束匹配集合中的根进程，等待最多 10 秒；仍有匹配进程则失败。

Run: `py -3.13 -m unittest tests.test_runtime_control -v`
Expected: 全部 PASS。

- [ ] **Step 6: 提交进程控制模块**

```bash
git add .gitignore spark_web/runtime_control.py tests/test_runtime_control.py
git commit -m "feat: add project-scoped runtime process control"
```

### Task 2: 启动器完全重启、五条信息展示与复制

**Files:**
- Modify: `spark_launcher.pyw`
- Modify: `tests/test_launcher.py`

**Interfaces:**
- Consumes: Task 1 的 `stop_existing`、`write_pid`。
- Produces: `read_access_bundle(path: Path, url: str, since: float | None = None) -> list[str]`。
- Produces: `wait_for_access_bundle(url: str, since: float, timeout: float = 150) -> list[str]`。
- Produces: `restart_workflow(mode: str, open_page: bool, tunnel_enabled: bool) -> list[str]`。
- GUI: `LauncherApp.copy_access()` 把 `self.access_lines` 以单个换行符连接写入剪贴板。

- [ ] **Step 1: 写访问文件与五条格式失败测试**

```python
path.write_text(
    "Spark Program 工作台一次性访问密钥\n"
    f"访问地址：{url}\n"
    f"过期时间（UTC）：{future}\n"
    "hanssen：AAAA-AAAA-AAAA-AAAA\n"
    "xingtianchunyan：BBBB-BBBB-BBBB-BBBB\n"
    "yixiu.ckbfans.bit：CCCC-CCCC-CCCC-CCCC\n"
    "zz_tovarishch：DDDD-DDDD-DDDD-DDDD\n", encoding="utf-8")
lines = launcher.read_access_bundle(path, url)
assert lines[0] == f"域名：{url}"
assert len(lines) == 5
assert lines[1] == "hanssen：AAAA-AAAA-AAAA-AAAA"
```

分别验证域名不匹配、少于四把、成员不符、文件旧于 `since`、已过期都抛出 `ValueError`，不得返回旧密钥。

- [ ] **Step 2: 运行测试并确认函数缺失**

Run: `py -3.13 -m unittest tests.test_launcher.LauncherAccessTests -v`
Expected: FAIL，提示没有 `read_access_bundle`。

- [ ] **Step 3: 实现严格读取与等待函数**

用现有访问密钥正则解析成员行，集合必须等于 `legacy.COMMITTEE_MEMBERS`，密钥不得重复，URL 和过期时间必须有效。`wait_for_access_bundle` 只接受本次启动后的文件，轮询至超时后抛出不含文件内容的 `RuntimeError`。

- [ ] **Step 4: 写完全重启顺序测试**

```python
with patch.object(launcher.runtime_control, "stop_existing") as stop, \
     patch.object(launcher, "port_in_use", return_value=False), \
     patch.object(launcher, "start_team_server", return_value=FakeProcess(321)), \
     patch.object(launcher, "start_tunnel", return_value=FakeProcess(654)), \
     patch.object(launcher, "read_tunnel_url", return_value=url), \
     patch.object(launcher, "wait_for_access_bundle", return_value=lines):
    assert launcher.restart_workflow("team", False, True) == lines
stop.assert_called_once_with(launcher.ROOT)
```

另验证 `tunnel_enabled=False` 时不启动隧道且返回空列表；停止后端口仍占用时抛出 `RuntimeError`，不得调用服务启动函数。

- [ ] **Step 5: 实现后台完全重启流程与界面**

`restart_workflow` 严格执行：停止旧实例、删除旧隧道状态和旧分发文件、检查端口、启动并记录新服务、按需启动并记录新隧道、等待新 URL、等待本次访问文件。隧道异常时只清理隧道角色，保留新服务。

Tk 界面默认 `team` 和 `tunnel=True`；主按钮改为“完全重启”。点击后在后台线程执行，期间禁用按钮；保持窗口打开，以只读 `tk.Text` 显示五行，并提供“复制全部五条信息”。复制状态不得包含密钥。退出按钮注明“关闭启动器（保持服务运行）”。

- [ ] **Step 6: 写剪贴板测试并运行启动器测试**

用带 `clipboard_clear`、`clipboard_append`、`update` 的假 root 和假的文本部件调用 `LauncherApp.copy_access()`；断言剪贴板严格等于 `"\n".join(lines)`，状态只显示“已复制五条信息”。

Run: `py -3.13 -m unittest tests.test_launcher tests.test_runtime_control -v`
Expected: 全部 PASS。

- [ ] **Step 7: 提交启动器功能**

```bash
git add spark_launcher.pyw tests/test_launcher.py
git commit -m "feat: restart services and copy tunnel access from launcher"
```

### Task 3: 隧道 PID、文档与真实部署验证

**Files:**
- Modify: `tools/cloudflared_tunnel.py`
- Modify: `tests/test_launcher.py`
- Modify: `README_BROWSER.md`
- Modify: `SECURITY_AND_SETUP.md`

**Interfaces:**
- Consumes: Task 1 的 `write_pid("cloudflared", pid, ROOT)` 和 `clear_pid("cloudflared", pid, ROOT)`。
- Preserves: 隧道现有的 URL 获取、HTTPS Origin 更新、四密钥签发和无密钥日志行为。

- [ ] **Step 1: 写 cloudflared PID 生命周期失败测试**

扩展现有 fake 进程为 `pid=1234`；断言启动后写入 PID，正常退出后清理。运行测试确认缺少调用。

- [ ] **Step 2: 实现 PID 写入和 finally 清理**

`Popen` 成功后立即 `write_pid`；用 `try/finally` 包住等待和所有后续退出路径，仅当文件仍记录同一 PID 时删除。不得改变现有密钥签发顺序。

Run: `py -3.13 -m unittest tests.test_launcher tests.test_runtime_control -v`
Expected: 全部 PASS。

- [ ] **Step 3: 更新使用文档并运行完整回归**

文档明确：双击 `启动工作台.bat`，点击“完全重启”会自动关闭当前项目旧服务和旧隧道；窗口显示五行访问信息；复制按钮一次复制全部；每次重启会作废旧地址和旧密钥。安全文档补充本地明文显示边界和进程匹配保护。

Run: `py -3.13 -m unittest discover -s tests -v`
Expected: 全部 PASS，0 failures。

```bash
git add tools/cloudflared_tunnel.py tests/test_launcher.py README_BROWSER.md SECURITY_AND_SETUP.md
git commit -m "feat: complete launcher lifecycle guidance"
```

- [ ] **Step 4: 在真实 Windows 服务上验证**

先记录旧服务、旧隧道及旧 `cloudflared.exe` 身份，通过启动器同一 `restart_workflow` 执行完全重启。验证：

```text
旧进程全部消失，新服务和新隧道均存在
本地 / 与新公网 / 均返回 HTTP 200
隧道 URL、.env Origin、启动器五条信息中的域名一致
四位成员和四把不同密钥完整，数据库记录均未使用且未过期
密钥未出现在 tunnel.log 或 launcher.log
current_access.txt 仍仅当前 Windows 用户可访问
复制文本严格为五行，不包含额外说明
Git 工作区无未提交源码改动
```

保留 `feature/launcher-full-restart` 分支供当前服务运行，不擅自合并到 `master`。
