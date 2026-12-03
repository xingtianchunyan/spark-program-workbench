from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
ROLES = {"service", "tunnel", "cloudflared", "keepalive"}
NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    name: str
    executable: str
    command: str


def _normalized(value: str | Path) -> str:
    return os.path.normcase(str(value)).replace("\\", "/").strip().strip('"')


def _run_json(command: str, allow_empty_failure: bool = False) -> object:
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW,
    )
    empty_failure = allow_empty_failure and not result.stdout.strip() and not result.stderr.strip()
    if result.returncode != 0 and not empty_failure:
        raise RuntimeError(result.stderr.strip() or "无法读取 Windows 进程状态")
    output = result.stdout.strip()
    return json.loads(output) if output else []


def list_processes() -> list[ProcessInfo]:
    if os.name != "nt":
        return []
    data = _run_json(
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,"
        "Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress"
    )
    if isinstance(data, dict):
        data = [data]
    return [
        ProcessInfo(
            pid=int(item.get("ProcessId") or 0),
            ppid=int(item.get("ParentProcessId") or 0),
            name=str(item.get("Name") or ""),
            executable=str(item.get("ExecutablePath") or ""),
            command=str(item.get("CommandLine") or ""),
        )
        for item in data
    ]


def listening_pids(port: int = PORT) -> set[int]:
    if os.name != "nt":
        return set()
    data = _run_json(
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
        f"Get-NetTCPConnection -State Listen -LocalPort {int(port)} "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess "
        "| ConvertTo-Json -Compress",
        allow_empty_failure=True,
    )
    if data is None:
        return set()
    values = data if isinstance(data, list) else [data]
    return {int(value) for value in values}


def _recorded_roles(root: Path) -> dict[int, set[str]]:
    recorded: dict[int, set[str]] = {}
    for role in ROLES:
        try:
            pid = int((root / ".runtime" / f"{role}.pid").read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            continue
        recorded.setdefault(pid, set()).add(role)
    return recorded


def team_runtime_path(root: Path) -> Path:
    return root / ".runtime" / "team-service.state"


def _identity_roles(process: ProcessInfo, root: Path, listeners: set[int],
                    recorded: dict[int, set[str]]) -> set[str]:
    command = _normalized(process.command)
    executable = _normalized(process.executable)
    own_roles = recorded.get(process.pid, set())
    roles: set[str] = set()
    if "spark_web.server" in command:
        if "--runtime-file" in command and _normalized(team_runtime_path(root)) in command:
            roles.add("service")
        elif "--runtime-file" not in command and "service" in own_roles and process.pid in listeners:
            # Earlier launchers only recorded a PID. Also require the expected listener.
            roles.add("service")
    if _normalized(root / "Launch-Web.pyw") in command:
        roles.add("service")
    if _normalized(root / "tools" / "cloudflared_tunnel.py") in command:
        roles.add("tunnel")
    if _normalized(root / "tools" / "tunnel_keepalive.py") in command:
        roles.add("keepalive")
    cloudflared = _normalized(root / "tools" / "cloudflared.exe")
    if executable == cloudflared or (not executable and cloudflared in command):
        roles.add("cloudflared")
    return roles


def find_project_processes(root: Path = ROOT, roles: set[str] | None = None) -> list[ProcessInfo]:
    root = Path(os.path.abspath(root))
    listeners = listening_pids()
    recorded = _recorded_roles(root)
    selected: list[ProcessInfo] = []
    for process in list_processes():
        if process.pid == os.getpid():
            continue
        identity = _identity_roles(process, root, listeners, recorded)
        if identity and (roles is None or identity & roles):
            selected.append(process)
    return selected


def write_pid(role: str, pid: int, root: Path = ROOT) -> None:
    if role not in ROLES or pid <= 0:
        raise ValueError("无效的运行进程记录")
    directory = root / ".runtime"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{role}.pid").write_text(f"{pid}\n", encoding="ascii")


def clear_pid(role: str, pid: int, root: Path = ROOT) -> None:
    path = root / ".runtime" / f"{role}.pid"
    try:
        if int(path.read_text(encoding="ascii").strip()) == pid:
            path.unlink()
    except (OSError, ValueError):
        pass


def kill_process_tree(pid: int) -> None:
    result = subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW,
    )
    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip() or "进程拒绝停止"
        raise RuntimeError(f"无法停止进程 {pid}：{details}")


def stop_existing(root: Path = ROOT, roles: set[str] | None = None) -> list[int]:
    matched = find_project_processes(root, roles=roles)
    matched_pids = {process.pid for process in matched}
    roots = sorted(
        (process for process in matched if process.ppid not in matched_pids),
        key=lambda process: process.pid,
    )
    errors: list[str] = []
    for process in roots:
        try:
            kill_process_tree(process.pid)
        except RuntimeError as exc:
            errors.append(str(exc))
    deadline = time.monotonic() + 10
    while True:
        remaining = find_project_processes(root, roles=roles)
        if not remaining:
            return [process.pid for process in roots]
        if time.monotonic() >= deadline:
            pids = ", ".join(str(process.pid) for process in remaining)
            details = "；".join(errors)
            raise RuntimeError(f"旧进程仍未停止：{pids}" + (f"。{details}" if details else ""))
        time.sleep(0.2)
