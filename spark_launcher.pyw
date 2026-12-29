# -*- coding: utf-8 -*-
"""Spark Program Workbench 启动器。

只清理当前项目的服务和隧道，并在本地显示本次域名与四把成员密钥。
GUI 模块仅在直接运行时创建，核心流程支持无头测试。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk
from typing import NamedTuple
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parent
PORT = 8765
# 快速隧道可能遇到 429，并需要 15/45/90 秒退避；为公网健康检查保留独立余量。
RESTART_SECONDS = 320
LOCAL_URL = f"http://127.0.0.1:{PORT}/"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from spark_web import code_update, config, legacy, netlify_gateway, runtime_control

ACCESS_ENTRY = re.compile(r"^([A-Za-z0-9_.]+)：([A-Z2-9]{4}(?:-[A-Z2-9]{4}){3})$", re.M)
TUNNEL_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def lan_ipv4_addresses() -> list[str]:
    import socket
    addresses: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if not ip.startswith("127.") and ip not in addresses:
                addresses.append(ip)
    except OSError:
        pass
    return addresses


def port_in_use(port: int = PORT) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def run_notion_setup(parent: tk.Misc | None = None) -> bool:
    """运行 Notion 首次配置并返回是否成功。"""
    if not config.NOTION_ENABLED:
        return False
    token = simpledialog.askstring(
        "Spark Program Workbench · Notion 设置",
        "请粘贴已启用 Notion API 的 Personal Access Token：",
        show="*",
        parent=parent,
    )
    if not token or not token.strip():
        return False
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from spark_web import setup

    output = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        result = setup.cli(token)
    if result == 0:
        try:
            setup.LOG_PATH.unlink()
        except FileNotFoundError:
            pass
        messagebox.showinfo("Spark Program Workbench",
                            "Notion 连接验证成功，密钥已安全写入 .env。", parent=parent)
        return True
    details = output.getvalue().strip()
    if setup.LOG_PATH.exists():
        details = setup.LOG_PATH.read_text(encoding="utf-8", errors="replace").strip()
    messagebox.showerror("Spark Program Workbench",
                         "Notion 设置失败。\n\n" + details[-3000:], parent=parent)
    return False


def start_team_server(open_page: bool, console: bool = True, *, nonce: str = "") -> subprocess.Popen:
    args = [sys.executable, "-m", "spark_web.server", "--runtime-file",
            str(runtime_control.team_runtime_path(ROOT))]
    if not open_page:
        args.append("--no-browser")
    flags = subprocess.CREATE_NEW_CONSOLE if console else 0
    env = dict(os.environ, SPARK_TEAM_MODE="1", SPARK_LAUNCH_NONCE=nonce)
    return subprocess.Popen(args, cwd=str(ROOT), creationflags=flags, env=env)


def start_local_server(open_page: bool, console: bool = True, *, nonce: str = "") -> subprocess.Popen:
    flags = subprocess.CREATE_NEW_CONSOLE if console else 0
    env = dict(os.environ, SPARK_TEAM_MODE="0", SPARK_LAUNCH_NONCE=nonce)
    env.setdefault("PYTHONUTF8", "1")
    args = [sys.executable, str(ROOT / "Launch-Web.pyw")]
    if not open_page:
        args.append("--no-browser")
    return subprocess.Popen(args, cwd=str(ROOT), creationflags=flags, env=env)


def start_tunnel(console: bool = True, *, deadline: float, nonce: str) -> subprocess.Popen:
    flags = subprocess.CREATE_NEW_CONSOLE if console else 0
    # cloudflared 自身写 tunnel.log；这里另外保存 Python 健康检查和密钥签发错误。
    with (ROOT / "tunnel-launch.log").open("w", encoding="utf-8") as output:
        return subprocess.Popen([sys.executable, str(ROOT / "tools" / "cloudflared_tunnel.py"),
                                 "--deadline", str(deadline), "--nonce", nonce],
                                cwd=str(ROOT), creationflags=flags,
                                stdout=output, stderr=subprocess.STDOUT)


def start_keepalive() -> subprocess.Popen:
    """后台启动隧道保活进程（无独立控制台窗口）。"""
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.Popen([sys.executable, str(ROOT / "tools" / "tunnel_keepalive.py")],
                            cwd=str(ROOT), creationflags=flags)


def existing_tunnel_url(max_age: float = 7200) -> str:
    """兼容旧调用；完全重启流程不会复用该地址。"""
    import urllib.request
    url_file = ROOT / "tunnel.url"
    try:
        if time.time() - url_file.stat().st_mtime > max_age:
            return ""
        url = url_file.read_text(encoding="utf-8", errors="replace").strip()
        if not url.startswith("https://"):
            return ""
        with urllib.request.urlopen(url, timeout=6) as response:
            return url if response.status < 500 else ""
    except (OSError, ValueError, urllib.error.URLError):
        return ""


def wait_for_service(process: subprocess.Popen, mode: str, nonce: str, deadline: float) -> None:
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("工作台进程已退出，请查看启动窗口或 launch-web.log。")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with opener.open(LOCAL_URL + "api/health", timeout=min(1, remaining)) as response:
                health = json.load(response)
            if (isinstance(health, dict) and health.get("ok") is True
                    and health.get("team_mode") is (mode == "team") and health.get("launch_nonce") == nonce):
                return
        except (OSError, ValueError):
            pass
        time.sleep(max(0, min(0.2, deadline - time.monotonic())))
    raise RuntimeError("本机工作台未在时限内就绪，请查看启动窗口或 launch-web.log。")


def start_workbench(mode: str, open_page: bool, deadline: float) -> str:
    nonce = secrets.token_hex(16)
    start = start_team_server if mode == "team" else start_local_server
    service = start(open_page=open_page, nonce=nonce)
    try:
        runtime_control.write_pid("service", service.pid, ROOT)
        wait_for_service(service, mode, nonce, deadline)
    except Exception:
        if service.poll() is None:
            service.terminate()
            service.wait(timeout=5)
        runtime_control.clear_pid("service", service.pid, ROOT)
        raise
    return nonce


class WorkbenchInstance(NamedTuple):
    mode: str
    pids: frozenset[int]
    nonce: str


def running_workbench() -> WorkbenchInstance | None:
    if not port_in_use():
        return None
    services = runtime_control.find_project_processes(ROOT, roles={"service"})
    listeners = runtime_control.listening_pids(PORT)
    if not any(process.pid in listeners for process in services):
        raise RuntimeError(f"端口 {PORT} 的服务不属于当前工作台目录，请检查正在运行的服务。")
    try:
        with build_opener(ProxyHandler({})).open(LOCAL_URL + "api/health", timeout=2) as response:
            health = json.load(response)
    except (OSError, ValueError):
        health = None
    if not isinstance(health, dict) or health.get("ok") is not True or type(health.get("team_mode")) is not bool:
        raise RuntimeError("无法确认正在运行的工作台模式，请等本机服务就绪后重试。")
    return WorkbenchInstance("team" if health["team_mode"] else "local",
                             frozenset(process.pid for process in services), health.get("launch_nonce") or "")


class TunnelSnapshot(NamedTuple):
    pids: frozenset[int]
    url: str
    access_hash: bytes | None


def tunnel_snapshot() -> TunnelSnapshot:
    processes = runtime_control.find_project_processes(ROOT, roles={"tunnel", "cloudflared", "keepalive"})
    try:
        url = (ROOT / "tunnel.url").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        url = ""
    try:
        with (ROOT / "current_access.txt").open("rb") as access_file:
            access_hash = hashlib.file_digest(access_file, "sha256").digest()
    except FileNotFoundError:
        access_hash = None
    return TunnelSnapshot(frozenset(process.pid for process in processes), url, access_hash)


def verify_updated_workbench(before: WorkbenchInstance, tunnel_before: TunnelSnapshot, nonce: str) -> str:
    after = running_workbench()
    if (after is None or before.pids & after.pids or after.mode != before.mode
            or after.nonce != nonce or after.nonce == before.nonce):
        raise RuntimeError("无法确认本机端口由新启动的工作台进程提供服务。")

    tunnel_after = tunnel_snapshot()
    changes = []
    if tunnel_after.pids != tunnel_before.pids:
        changes.append("公网隧道或保活进程的 PID 已变化")
    if tunnel_after.url != tunnel_before.url:
        changes.append("公网隧道地址已变化")
    if tunnel_after.access_hash != tunnel_before.access_hash:
        changes.append("密钥文件的 SHA-256 已变化")
    if changes:
        raise RuntimeError("；".join(changes) + "。")
    if not tunnel_after.pids:
        return "本机新服务已就绪。当前无运行中的公网隧道，已跳过公网检查。"
    if not TUNNEL_URL.fullmatch(tunnel_after.url) or tunnel_after.access_hash is None:
        raise RuntimeError("本机新服务已就绪，但缺少有效的隧道地址或密钥文件。")
    if not runtime_control.public_workbench_ready(tunnel_after.url, nonce, time.monotonic() + 15):
        raise RuntimeError("本机新服务已就绪，但原公网地址未在时限内返回新服务的启动标识。")
    return "服务 PID 已更新，隧道 PID 和密钥文件 SHA-256 一致，公网已连到新服务。"


def update_code_workflow() -> str:
    with runtime_control.project_operation(ROOT):
        update = code_update.fetch_main(ROOT)
        if update is None:
            return "本机 main 已包含 origin/main 的全部提交，无需更新。"
        previous, latest = update
        before = running_workbench()
        tunnel_before = tunnel_snapshot() if before else None
        code_update.apply_main(ROOT, previous, latest)
        if before is None:
            return f"代码已更新到 {latest[:7]}。工作台服务当前未运行。"

        try:
            runtime_control.stop_existing(ROOT, roles={"service"}, deadline=time.monotonic() + 12)
            if port_in_use():
                raise RuntimeError(f"端口 {PORT} 仍被占用，无法重启工作台服务。")
            nonce = start_workbench(before.mode, False, time.monotonic() + 15)
        except Exception as start_error:
            try:
                code_update.restore_main(ROOT, previous, latest)
            except Exception as rollback_error:
                raise RuntimeError(f"更新后服务启动失败。{start_error}\n自动回退失败。{rollback_error}") from start_error
            try:
                running = running_workbench()
                if running is None:
                    start_workbench(before.mode, False, time.monotonic() + 15)
                elif running.mode != before.mode:
                    raise RuntimeError("端口上的工作台模式与更新前不同。")
            except Exception as recovery_error:
                raise RuntimeError(f"已回退代码，但未能恢复工作台服务。{recovery_error}") from start_error
            raise RuntimeError(f"新版服务启动失败，已回退代码并恢复工作台。{start_error}") from start_error
        try:
            verification = verify_updated_workbench(before, tunnel_before, nonce)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"代码已更新到 {latest[:7]}，后续验证未通过。{exc}") from exc
        return f"已更新到 {latest[:7]}。{verification}"


def update_https_origin(url: str, env_path: Path | None = None) -> None:
    """Compatibility wrapper; the shared implementation lives in spark_web.config."""
    from spark_web.config import update_https_origin as update
    update(url, env_path=env_path)


def display_access_lines(lines: list[str]) -> list[str]:
    """展示和复制时以固定入口为主地址，同时保留其实际指向的临时隧道。"""
    if not lines:
        return []
    displayed = list(lines)
    tunnel_url = displayed[0].removeprefix("域名：").strip()
    if tunnel_url:
        displayed[0] = ("域名：https://spark-program-workbench.netlify.app"
                        f"（当前隧道：{tunnel_url}）")
    return displayed


def read_access_bundle(path: Path, url: str, since: float | None = None) -> list[str]:
    """读取并严格校验本次四成员访问文件，异常不包含密钥内容。"""
    try:
        if since is not None and path.stat().st_mtime < since:
            raise ValueError("访问文件不是本次启动生成的")
        text = path.read_text(encoding="utf-8")
        address = re.search(r"^访问地址：(\S+)$", text, re.M)
        expiry = re.search(r"^过期时间（UTC）：(.+)$", text, re.M)
        if not address or address.group(1).rstrip("/") != url.rstrip("/") or not expiry:
            raise ValueError("访问文件的域名或有效期缺失")
        expires_at = dt.datetime.fromisoformat(expiry.group(1).strip())
        if expires_at.tzinfo is None or expires_at <= dt.datetime.now(dt.timezone.utc):
            raise ValueError("访问密钥已过期")
        entries = ACCESS_ENTRY.findall(text)
        names = [name.casefold() for name, _ in entries]
        codes = [code for _, code in entries]
        if len(entries) != 4 or set(names) != set(legacy.COMMITTEE_MEMBERS) or len(set(codes)) != 4:
            raise ValueError("访问文件必须包含四位预期成员的不同密钥")
        return [f"域名：{url.rstrip('/')}"] + [
            f"{name}：{code}"
            for name, code in sorted(entries, key=lambda item: item[0].casefold())
        ]
    except (OSError, UnicodeError) as exc:
        raise ValueError("无法读取本次访问文件") from exc


def restore_access_lines(root: Path = ROOT) -> list[str]:
    """恢复最近签发的五条信息；文件缺失、过期或域名不匹配时不展示。"""
    try:
        url = (root / "tunnel.url").read_text(encoding="utf-8", errors="replace").strip()
        if not TUNNEL_URL.fullmatch(url):
            return []
        return read_access_bundle(root / "current_access.txt", url)
    except (OSError, UnicodeError, ValueError):
        return []


def wait_for_tunnel(process: subprocess.Popen, deadline: float) -> list[str]:
    while time.monotonic() < deadline:
        if process.poll() is not None:
            try:
                if "429" in (ROOT / "tunnel.log").read_text(encoding="utf-8", errors="replace"):
                    raise RuntimeError("Cloudflare 公网隧道被限流（429），请稍后重试。")
            except OSError:
                pass
            raise RuntimeError("公网隧道进程已退出，请查看隧道窗口或 tunnel.log。")
        lines = restore_access_lines(ROOT)
        if lines:
            return lines
        time.sleep(max(0, min(0.25, deadline - time.monotonic())))
    raise RuntimeError("公网隧道和访问密钥未在重启时限内就绪，可能遇到网络问题或 Cloudflare 限流。")


def public_login_url(url: str, lines: list[str], member: str = "xingtianchunyan") -> str:
    """只把指定成员的一次性密钥放入 fragment；不会进入 HTTP 请求路径。"""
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


def restart_state_path(root: Path = ROOT) -> Path:
    return root / ".runtime" / "launcher-restart.json"


class PublicRestartError(RuntimeError):
    """The new local service is ready, but the public tunnel did not start."""


def write_restart_state(state: str, root: Path = ROOT, *,
                        owner_pid: int | None = None, error: str = "") -> None:
    """原子记录重启进度；访问域名和密钥仍只保存在既有专用文件中。"""
    if state not in {"restarting", "ready", "local_ready", "failed"}:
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
        "restarting", "ready", "local_ready", "failed"} else {}


def restart_owner_alive(state: dict) -> bool:
    try:
        pid = int(state.get("owner_pid") or 0)
    except (TypeError, ValueError):
        return False
    return pid > 0 and any(process.pid == pid for process in runtime_control.list_processes())


def restart_in_progress(root: Path = ROOT) -> bool:
    state = read_restart_state(root)
    return state.get("state") == "restarting" and restart_owner_alive(state)


def restart_workflow(mode: str, open_page: bool, tunnel_enabled: bool) -> list[str]:
    """完全重启当前项目；返回本次五条访问信息，未启用隧道时返回空列表。"""
    if mode not in {"team", "local"}:
        raise ValueError("未知服务启动模式")
    if tunnel_enabled and mode != "team":
        raise ValueError("公网隧道需要启用团队服务。")
    with runtime_control.project_operation(ROOT):
        return _restart_workflow(mode, open_page, tunnel_enabled)


def _restart_workflow(mode: str, open_page: bool, tunnel_enabled: bool) -> list[str]:
    deadline = time.monotonic() + RESTART_SECONDS
    ready_deadline = deadline - 4
    write_restart_state("restarting", root=ROOT)
    try:
        runtime_control.stop_existing(ROOT, deadline=min(ready_deadline, time.monotonic() + 12))
        for name in ("tunnel.url", "tunnel.log", "current_access.txt"):
            (ROOT / name).unlink(missing_ok=True)
        runtime_control.team_runtime_path(ROOT).unlink(missing_ok=True)
        if port_in_use():
            raise RuntimeError(f"端口 {PORT} 仍被其他程序占用；未启动新服务，也未强制结束该程序。")
        service_open_page = open_page and not tunnel_enabled
        nonce = start_workbench(mode, service_open_page, min(ready_deadline, time.monotonic() + 12))
        if not tunnel_enabled:
            write_restart_state("ready", root=ROOT)
            return []

        tunnel_process = None
        try:
            tunnel_process = start_tunnel(deadline=ready_deadline, nonce=nonce)
            runtime_control.write_pid("tunnel", tunnel_process.pid, ROOT)
            lines = wait_for_tunnel(tunnel_process, ready_deadline)
            # 保活脚本在单例检查后自行记录真实子进程 PID。
            # 这里若记录 Popen 的 Python 外层 PID，子进程会误判已有实例并退出。
            start_keepalive()
        except Exception as exc:
            if tunnel_process is not None:
                try:
                    runtime_control.stop_existing(ROOT, roles={"tunnel", "cloudflared"}, deadline=deadline)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    if tunnel_process.poll() is None:
                        tunnel_process.terminate()
            for name in ("tunnel.url", "current_access.txt"):
                (ROOT / name).unlink(missing_ok=True)
            raise PublicRestartError(str(exc)) from exc
        url = lines[0].removeprefix("域名：")
        if open_page:
            try:
                if not open_public_workbench(url, lines):
                    raise RuntimeError("浏览器未接受打开请求")
            except Exception:
                # 浏览器错误不得泄漏包含密钥的链接，也不影响已成功的服务和隧道。
                try:
                    with (ROOT / "launcher.log").open("a", encoding="utf-8") as handle:
                        handle.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                                     "公网页面自动打开失败；请在启动器复制域名后手动打开。\n")
                except OSError:
                    pass
        write_restart_state("ready", root=ROOT)
        return lines
    except PublicRestartError as exc:
        write_restart_state("local_ready", ROOT, error=str(exc))
        raise
    except Exception as exc:
        write_restart_state("failed", ROOT, error=str(exc))
        raise


def shutdown_workflow(root: Path = ROOT) -> list[int]:
    """停止当前项目的全部服务与隧道；仅在成功后清理本次运行缓存。"""
    with runtime_control.project_operation(root):
        stopped = runtime_control.stop_existing(root)
        for name in ("tunnel.url", "tunnel.log", "current_access.txt"):
            (root / name).unlink(missing_ok=True)
        for role in ("service", "tunnel", "cloudflared", "keepalive"):
            (root / ".runtime" / f"{role}.pid").unlink(missing_ok=True)
        runtime_control.team_runtime_path(root).unlink(missing_ok=True)
        restart_state_path(root).unlink(missing_ok=True)
        return stopped


class LauncherApp:
    def __init__(self) -> None:
        os.environ.setdefault("PYTHONUTF8", "1")
        self.root = tk.Tk()
        self.root.title("Spark Program Workbench · 启动器")
        self.root.resizable(False, False)
        self.access_lines: list[str] = []
        frame = ttk.Frame(self.root, padding=16)
        frame.grid(sticky="nsew")

        ttk.Label(frame, text="服务器模式（二选一）", font=("", 10, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.mode = tk.StringVar(value="team")
        ttk.Radiobutton(frame, text="团队服务（推荐）：常驻运行，由本启动器自动管理旧实例",
                        value="team", variable=self.mode
                        ).grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Radiobutton(frame, text="本机快速：仅本机使用，浏览器全部关闭后自动退出",
                        value="local", variable=self.mode
                        ).grid(row=2, column=0, columnspan=2, sticky="w")

        self.open_page = tk.BooleanVar(value=True)
        ttk.Checkbutton(frame, text="启动后自动打开工作台（启用隧道时使用公网地址并自动登录）",
                        variable=self.open_page).grid(row=3, column=0, columnspan=2,
                                                      sticky="w", pady=(10, 0))
        self.notion_first = tk.BooleanVar(value=False)
        if config.NOTION_ENABLED:
            ttk.Checkbutton(frame, text="启动前先配置 Notion（可选）",
                            variable=self.notion_first).grid(row=4, column=0, columnspan=2,
                                                             sticky="w")
        self.tunnel = tk.BooleanVar(value=True)
        self.tunnel_check = ttk.Checkbutton(frame, text="启动新公网隧道（仅团队服务，每次生成新域名和密钥）",
                                            variable=self.tunnel)
        self.tunnel_check.grid(row=5, column=0, columnspan=2, sticky="w")
        self.mode.trace_add("write", self._update_tunnel_option)

        ttk.Label(frame, text="本机访问：http://127.0.0.1:8765/", foreground="#666").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
        self.status = ttk.Label(frame, text="“拉取最新代码”只更新工作台服务，保留现有域名和密钥。",
                                foreground="#2a7", wraplength=600)
        self.status.grid(row=7, column=0, columnspan=2, sticky="w", pady=(4, 8))

        self.access_text = tk.Text(frame, width=76, height=7, wrap="word", state="disabled")
        self.access_text.grid(row=8, column=0, columnspan=2, sticky="ew")
        self.copy_btn = ttk.Button(frame, text="复制全部五条信息", command=self.copy_access,
                                   state="disabled")
        self.copy_btn.grid(row=9, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.refresh_buttons: list[ttk.Button] = []
        refresh_frame = ttk.Frame(frame)
        refresh_frame.grid(row=10, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(refresh_frame, text="单独刷新（域名与其他成员不变）：",
                  foreground="#666").pack(side="left")
        for name in sorted(legacy.COMMITTEE_MEMBERS):
            button = ttk.Button(refresh_frame, text=name, state="disabled",
                                command=lambda member=name: self.refresh_code(member))
            button.pack(side="left", padx=(6, 0))
            self.refresh_buttons.append(button)
        restored_lines = restore_access_lines()
        self._show_access_lines(restored_lines)
        if restored_lines:
            self.status.config(text="已恢复最近签发的域名和四把密钥；单次密钥使用后即失效。")

        self.ui_alive = True
        self.root.protocol("WM_DELETE_WINDOW", self.keep_running)
        action_frame = ttk.Frame(frame)
        action_frame.grid(row=11, column=0, columnspan=2, sticky="w", pady=(14, 0))
        self.launch_btn = ttk.Button(action_frame, text="完全重启", command=self.launch)
        self.launch_btn.pack(side="left", padx=(0, 8))
        self.update_btn = ttk.Button(action_frame, text="拉取最新代码", command=self.update_code)
        self.update_btn.pack(side="left", padx=(0, 8))
        self.shutdown_btn = ttk.Button(action_frame, text="完全关闭并退出", command=self.shutdown)
        self.shutdown_btn.pack(side="left", padx=(0, 8))
        self.keep_running_btn = ttk.Button(action_frame, text="后台运行", command=self.keep_running)
        self.keep_running_btn.pack(side="left", padx=(0, 8))
        ttk.Button(action_frame, text="固定网址设置", command=self.configure_fixed_entry).pack(side="left")
        if not restored_lines:
            self._poll_restart()

    def _poll_restart(self) -> None:
        """恢复另一个启动器正在完成的同一次重启，绝不并发执行第二次。"""
        if not self.ui_alive:
            return
        lines = restore_access_lines()
        if lines:
            self._restart_succeeded(lines, True)
            return
        state = read_restart_state()
        if state.get("state") == "restarting" and restart_owner_alive(state):
            self._set_service_controls("disabled")
            self.status.config(text="另一个启动器正在完全重启；等待本次域名和密钥就绪…")
            self.root.after(2000, self._poll_restart)
            return
        self._set_service_controls("normal")
        if state.get("state") == "failed":
            self.status.config(text="上次完全重启失败；请重新执行完全重启。")
        elif state.get("state") == "restarting":
            self.status.config(text="上次重启被中断；请重新执行完全重启。")
        elif state.get("state") == "ready":
            self.status.config(text="上次重启未留下有效访问信息；请重新执行完全重启。")
        elif state.get("state") == "local_ready":
            self.status.config(text=f"本机工作台已就绪：{LOCAL_URL}。上次重启未能开放公网访问。")

    def keep_running(self) -> None:
        """只关闭窗口；非守护重启线程会继续到本次流程结束。"""
        self.ui_alive = False
        self.root.destroy()

    def configure_fixed_entry(self) -> None:
        try:
            current = netlify_gateway.settings(ROOT)
        except (OSError, ValueError):
            current = None
        origin = simpledialog.askstring("固定网址设置", "请输入 Netlify 项目网址。",
                                        initialvalue=current.origin if current else "", parent=self.root)
        if not origin:
            return
        try:
            gateway = netlify_gateway.configure(origin, root=ROOT)
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("固定网址设置", str(exc), parent=self.root)
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(gateway.fingerprint)
        self.status.config(text=f"固定网址：{gateway.origin}")
        messagebox.showinfo("固定网址设置", "配对摘要（SHA-256）已复制。请把摘要提供给 Netlify 项目管理员完成配对。"
                            "\n\n同步密钥已保存在本机。配对后，保活进程会自动同步公网地址。",
                            parent=self.root)

    def _dispatch(self, callback, *args) -> None:
        if not self.ui_alive:
            return
        try:
            self.root.after(0, callback, *args)
        except tk.TclError:
            pass

    def _show_access_lines(self, lines: list[str]) -> None:
        self.access_lines = lines
        self.access_text.config(state="normal")
        self.access_text.delete("1.0", "end")
        self.access_text.insert("1.0", "\n".join(display_access_lines(lines)) if lines else
                                "完全重启并启用公网隧道后，这里会显示一个域名和四把成员密钥。")
        self.access_text.config(state="disabled")
        self.copy_btn.config(state="normal" if lines else "disabled")
        for button in self.refresh_buttons:
            button.config(state="normal" if lines else "disabled")

    def refresh_code(self, member: str) -> None:
        """只刷新指定成员的密钥，保留当前隧道域名和其他成员密钥。"""
        if not self.access_lines:
            return
        url = self.access_lines[0].split("：", 1)[-1].strip()
        if not messagebox.askyesno(
                "单独刷新密钥",
                f"将为 {member} 签发一把新密钥，并使其旧密钥立即失效。\n"
                "当前域名和其他成员的密钥保持不变。是否继续？", parent=self.root):
            return
        try:
            from spark_web import access_codes, config
            from spark_web.storage import Store
            result = access_codes.refresh_member(
                member, url, store=Store(), secret=config.SESSION_SECRET, root=ROOT)
        except Exception as exc:
            self._log_exception()
            messagebox.showerror("单独刷新密钥", str(exc), parent=self.root)
            return
        lines = list(self.access_lines)
        prefix = f"{member}："
        lines = [f"{prefix}{result['code']}" if line.startswith(prefix) else line
                 for line in lines]
        self._show_access_lines(lines)
        self.status.config(
            text=f"已为 {member} 刷新密钥；请把域名和新密钥单独发给本人，其他成员无需更换。")

    def copy_access(self) -> None:
        if not self.access_lines:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(display_access_lines(self.access_lines)))
        self.root.update()
        self.status.config(text="已复制五条信息。请分别私下发送对应成员的域名和密钥，不要群发全部密钥。")

    def _log_exception(self) -> None:
        try:
            with (ROOT / "launcher.log").open("a", encoding="utf-8") as handle:
                import traceback
                handle.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
                handle.write(traceback.format_exc())
        except OSError:
            pass

    def _update_tunnel_option(self, *_args: str) -> None:
        if self.mode.get() == "team":
            self.tunnel_check.config(state="normal")
        else:
            self.tunnel.set(False)
            self.tunnel_check.config(state="disabled")

    def _set_service_controls(self, state: str) -> None:
        for button in (self.launch_btn, self.update_btn, self.shutdown_btn):
            button.config(state=state)

    def update_code(self) -> None:
        self._set_service_controls("disabled")
        self.status.config(text="正在检查 GitHub main 分支的更新…")
        threading.Thread(target=self._update_worker, daemon=False).start()

    def _update_worker(self) -> None:
        try:
            self._dispatch(self._update_finished, update_code_workflow())
        except Exception as exc:
            self._log_exception()
            self._dispatch(self._update_finished, str(exc), True)

    def _update_finished(self, message: str, failed: bool = False) -> None:
        self._set_service_controls("normal")
        self.status.config(text=message)
        if failed:
            messagebox.showerror("拉取最新代码", message, parent=self.root)

    def launch(self) -> None:
        if config.NOTION_ENABLED and self.notion_first.get() and not run_notion_setup(parent=self.root):
            return
        self._set_service_controls("disabled")
        self.copy_btn.config(state="disabled")
        self.status.config(text="正在完全重启，最多等待约 1 分钟…")
        self._show_access_lines([])
        mode = self.mode.get()
        options = (mode, self.open_page.get(), mode == "team" and self.tunnel.get())
        threading.Thread(target=self._restart_worker, args=options, daemon=False).start()

    def shutdown(self) -> None:
        if not messagebox.askyesno("完全关闭并退出",
                                   "将停止当前项目的服务和公网隧道，并清除本次访问信息。是否继续？",
                                   parent=self.root):
            return
        self._set_service_controls("disabled")
        self.keep_running_btn.config(state="disabled")
        self.copy_btn.config(state="disabled")
        self._show_access_lines([])
        self.status.config(text="正在完全关闭当前项目的服务和隧道；请稍候…")
        threading.Thread(target=self._shutdown_worker, daemon=True).start()

    def _shutdown_worker(self) -> None:
        try:
            shutdown_workflow()
            self._dispatch(self.root.destroy)
        except Exception as exc:
            self._log_exception()
            self._dispatch(self._shutdown_failed, str(exc))

    def _shutdown_failed(self, message: str) -> None:
        self._set_service_controls("normal")
        self.keep_running_btn.config(state="normal")
        self.status.config(text="完全关闭失败；请查看错误后重试，访问信息已从面板隐藏。")
        messagebox.showerror("完全关闭并退出", message, parent=self.root)

    def _restart_worker(self, mode: str, open_page: bool, tunnel_enabled: bool) -> None:
        try:
            lines = restart_workflow(mode, open_page, tunnel_enabled)
            self._dispatch(self._restart_succeeded, lines, tunnel_enabled)
        except PublicRestartError as exc:
            self._dispatch(self._restart_local_only, str(exc))
        except Exception as exc:
            self._log_exception()
            self._dispatch(self._restart_failed, str(exc))

    def _restart_succeeded(self, lines: list[str], tunnel_enabled: bool) -> None:
        self._set_service_controls("normal")
        self._show_access_lines(lines)
        if tunnel_enabled and lines:
            self.status.config(text="完全重启成功。以下为本次新域名和新密钥；密钥在当前隧道周期内单次使用，最长 5 天。")
        else:
            self.status.config(text="服务已完全重启；本次未启用公网隧道。")

    def _restart_failed(self, message: str) -> None:
        self._set_service_controls("normal")
        self._show_access_lines([])
        self.status.config(text="完全重启失败；未展示任何旧密钥。")
        messagebox.showerror("完全重启", message, parent=self.root)

    def _restart_local_only(self, message: str) -> None:
        self._set_service_controls("normal")
        self._show_access_lines([])
        self.status.config(text=f"本机团队服务已启动：{LOCAL_URL}。{message}")

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    LauncherApp().run()


if __name__ == "__main__":
    main()
