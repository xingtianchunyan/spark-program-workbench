from __future__ import annotations

import errno
import json
import os
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
ROLES = {"service", "tunnel", "cloudflared", "keepalive"}
NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


class OperationInProgress(RuntimeError):
    pass


@contextmanager
def project_operation(root: Path):
    """Serialize service updates, launcher restarts, and tunnel recovery."""
    path = root / ".runtime" / "launcher-operation.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise OperationInProgress("当前项目正在更新服务或恢复隧道，请稍后重试。") from None
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    name: str
    executable: str
    command: str


def public_workbench_ready(url: str, nonce: str, deadline: float, *, process=None) -> bool:
    """Check the public origin for the exact team-mode service instance."""
    endpoint = url.rstrip("/") + "/api/health"
    while (remaining := deadline - time.monotonic()) > 0:
        if process is not None and process.poll() is not None:
            break
        try:
            with urlopen(endpoint, timeout=min(2, remaining)) as response:
                health = json.load(response) if response.geturl() == endpoint else None
            if (isinstance(health, dict) and health.get("ok") is True
                    and health.get("team_mode") is True and health.get("launch_nonce") == nonce):
                return True
        except (OSError, ValueError):
            pass
        time.sleep(max(0, min(0.5, deadline - time.monotonic())))
    return False


def _normalized(value: str | Path) -> str:
    return os.path.normcase(str(value)).replace("\\", "/").strip().strip('"')


def time_budget(deadline: float | None, limit: float) -> float:
    remaining = limit if deadline is None else min(limit, deadline - time.monotonic())
    if remaining <= 0:
        raise RuntimeError("等待进程状态超时")
    return remaining


def _run_json(command: str, allow_empty_failure: bool = False, *, deadline: float | None = None) -> object:
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=NO_WINDOW, timeout=time_budget(deadline, 6),
    )
    empty_failure = allow_empty_failure and not result.stdout.strip() and not result.stderr.strip()
    if result.returncode != 0 and not empty_failure:
        raise RuntimeError(result.stderr.strip() or "无法读取 Windows 进程状态")
    output = result.stdout.strip()
    return json.loads(output) if output else []


def list_processes(*, deadline: float | None = None) -> list[ProcessInfo]:
    if os.name != "nt":
        return []
    data = _run_json(
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
        "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,"
        "Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress",
        deadline=deadline,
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


def listening_pids(port: int = PORT, *, deadline: float | None = None) -> set[int]:
    if os.name != "nt":
        return set()
    data = _run_json(
        "[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); "
        f"Get-NetTCPConnection -State Listen -LocalPort {int(port)} "
        "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess "
        "| ConvertTo-Json -Compress",
        allow_empty_failure=True, deadline=deadline,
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


def find_project_processes(root: Path = ROOT, roles: set[str] | None = None,
                           *, deadline: float | None = None) -> list[ProcessInfo]:
    root = Path(os.path.abspath(root))
    recorded = _recorded_roles(root)
    processes = list_processes(deadline=deadline)
    has_legacy_service = any("service" in recorded.get(process.pid, ()) and
                             "spark_web.server" in process.command.lower() and
                             "--runtime-file" not in process.command.lower() for process in processes)
    listeners = listening_pids(deadline=deadline) if has_legacy_service and (
        roles is None or "service" in roles) else set()
    selected: list[ProcessInfo] = []
    for process in processes:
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


def kill_process_tree(pid: int, *, deadline: float | None = None) -> None:
    result = subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW,
        timeout=time_budget(deadline, 5),
    )
    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip() or "进程拒绝停止"
        raise RuntimeError(f"无法停止进程 {pid}：{details}")


def stop_existing(root: Path = ROOT, roles: set[str] | None = None,
                  *, deadline: float | None = None) -> list[int]:
    matched = find_project_processes(root, roles=roles, deadline=deadline)
    if not matched:
        return []
    matched_pids = {process.pid for process in matched}
    roots = sorted(
        (process for process in matched if process.ppid not in matched_pids),
        key=lambda process: process.pid,
    )
    errors: list[str] = []
    for process in roots:
        try:
            if deadline is None:
                kill_process_tree(process.pid)
            else:
                kill_process_tree(process.pid, deadline=deadline)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            errors.append(str(exc))
    if deadline is None:
        deadline = time.monotonic() + 10
    while True:
        remaining = find_project_processes(root, roles=roles, deadline=deadline)
        if not remaining:
            return [process.pid for process in roots]
        if time.monotonic() >= deadline:
            pids = ", ".join(str(process.pid) for process in remaining)
            details = "；".join(errors)
            raise RuntimeError(f"旧进程仍未停止：{pids}" + (f"。{details}" if details else ""))
        time.sleep(0.2)
