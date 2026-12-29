"""Run the team workbench behind Railway's HTTPS edge and a local proxy."""

from contextlib import closing
from http.client import HTTPConnection, HTTPException
import json
import os
import pwd
import re
import secrets
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Event


APP_PORT = 8765


def deployment_settings() -> tuple[Path, str]:
    mounted = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "")
    volume = Path(mounted)
    if not volume.is_absolute() or not volume.is_dir():
        raise SystemExit("Attach a Railway volume before starting the workbench.")
    domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").lower()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,62})\.up\.railway\.app", domain):
        raise SystemExit("Generate a Railway public HTTPS domain before starting the workbench.")
    port = os.environ.get("PORT", "")
    if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535 or int(port) in (APP_PORT, 8766):
        raise SystemExit("Set PORT to the Railway proxy port (for example 8080).")
    return volume / "state", domain


def prepare_state(state: Path, user) -> None:
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o700)
    if user:
        os.chown(state, user.pw_uid, user.pw_gid)
    env_file = state / ".env"
    try:
        with env_file.open("x", encoding="utf-8") as stream:
            stream.write(f"SPARK_SESSION_SECRET={secrets.token_hex(32)}\n")
        if user:
            os.chown(env_file, user.pw_uid, user.pw_gid)
    except FileExistsError:
        pass
    env_file.chmod(0o600)
    if not os.environ.get("SPARK_SESSION_SECRET") and not any(
            line.partition("=")[0] == "SPARK_SESSION_SECRET" and line.partition("=")[2].strip()
            for line in env_file.read_text(encoding="utf-8").splitlines()):
        raise SystemExit("The persistent session secret is missing.")


def preserve_tasks(state: Path) -> None:
    """Take a private, write-once task snapshot before either process migrates SQLite."""
    database = state / "spark_workbench.db"
    target = state.parent / "pre-2.34.0-tasks.json"
    if not database.is_file() or target.exists():
        return
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone():
            return
        rows = [dict(row) for row in conn.execute("SELECT * FROM tasks ORDER BY id")]
    if not rows:
        return
    # The snapshot is outside the exported data directory, without users or sessions.
    with tempfile.NamedTemporaryFile(dir=target.parent, mode="w+", encoding="utf-8") as tmp:
        json.dump(rows, tmp, ensure_ascii=False)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.seek(0)
        if json.load(tmp) != rows:
            raise RuntimeError("Task backup verification failed")
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            return
    print(f"Verified pre-2.34.0 task snapshot ({len(rows)} rows)", flush=True)


def _tracking_bytes(path: Path, *, private: bool = False) -> bytes:
    # Do not follow a link supplied by the unprivileged workbench process.
    with open(path, "rb", opener=lambda name, flags: os.open(
            name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or (private and info.st_mode & 0o077):
            raise ValueError("Unsafe snapshot file")
        return stream.read()


def preserve_tracking(state: Path) -> None:
    """Save the original timeline once, outside the exported state directory."""
    target = state.parent / "pre-2.37.0-project_tracking.json"
    label = "pre-2.37.0 timeline snapshot"
    try:
        try:
            raw = _tracking_bytes(target, private=True)
            existing = True
        except FileNotFoundError:
            try:
                raw = _tracking_bytes(state / "project_tracking.json")
            except FileNotFoundError:
                print(f"Skipped {label} (source missing)", flush=True)
                return
            existing = False
        value = json.loads(raw.decode("utf-8"))
        rows = value.get("projects") if isinstance(value, dict) else None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Invalid project list")
        if existing:
            print(f"Retained {label} ({len(rows)} rows)", flush=True)
            return
        with tempfile.NamedTemporaryFile(dir=target.parent) as tmp:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.seek(0)
            if tmp.read() != raw:
                raise ValueError("Snapshot mismatch")
            os.link(tmp.name, target)
        if _tracking_bytes(target, private=True) != raw:
            raise ValueError("Snapshot mismatch")
        print(f"Verified {label} ({len(rows)} rows)", flush=True)
    except (OSError, ValueError, RecursionError) as error:
        # Do not print raw project data or prevent a read-only review of damaged data.
        print(f"WARNING: Failed {label} ({type(error).__name__}). Pause timeline edits.",
              file=sys.stderr, flush=True)


def history_backup(state: Path, version: str) -> bytes:
    """Keep a write-once private copy outside the exported directory."""
    if not re.fullmatch("[0-9a-f]{64}", version):
        raise ValueError("Invalid snapshot version")
    target = state.parent / f"pre-2.37.2-{version}-project_tracking.json"
    raw = _tracking_bytes(state / "project_tracking.json")
    with tempfile.NamedTemporaryFile(dir=state.parent) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, target)
        except FileExistsError:
            pass
    saved = _tracking_bytes(target, private=True)
    if saved != raw:
        raise ValueError("Timeline backup mismatch")
    directory = os.open(state.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return saved


def run_timeline_job(state: Path, environment: dict, permissions: dict) -> None:
    """An operator must explicitly select an audited snapshot. Never expose the flag to the app."""
    version = environment.pop("SPARK_TIMELINE_FIX_2371", "")
    history = environment.pop("SPARK_TIMELINE_FIX_2372", "")
    if history and version:
        print("Skipped conflicting timeline jobs", flush=True)
        return
    flag = "SPARK_TIMELINE_FIX_2372" if history else "SPARK_TIMELINE_FIX_2371"
    version = history or version
    if not version:
        return
    if not re.fullmatch("[0-9a-f]{64}", version):
        print("Skipped timeline correction (invalid version)", flush=True)
        return
    try:
        saved = (history_backup(state, version) if history else
                 _tracking_bytes(state.parent / "pre-2.37.0-project_tracking.json", private=True))
        subprocess.run([sys.executable, "-m", "spark_web.timeline_maintenance"],
                       input=saved, check=True, timeout=60, **permissions,
                       env={**environment, flag: version})
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Timeline correction not verified ({type(error).__name__})", file=sys.stderr, flush=True)


def web_ready(nonce: str) -> bool:
    """Only the web process that just checked the volume may unlock MCP."""
    with closing(HTTPConnection("127.0.0.1", APP_PORT, timeout=2)) as conn:
        conn.request("GET", "/api/ready")
        response = conn.getresponse()
        data = json.loads(response.read(4096))
    if not isinstance(data, dict) or data.get("launch_nonce") != nonce:
        raise RuntimeError("Unexpected web process on the internal port")
    if response.status == 200 and data.get("ok") is True and data.get("recovery_required") is False:
        return True
    if response.status == 503 and data.get("ok") is False and data.get("recovery_required") is True:
        return False
    raise RuntimeError("Unexpected workbench readiness response")


def main() -> int:
    os.umask(0o077)
    state, domain = deployment_settings()
    user = pwd.getpwnam("www-data") if os.geteuid() == 0 else None
    prepare_state(state, user)
    preserve_tracking(state)
    preserve_tasks(state)
    environment = {**os.environ, "SPARK_DATA_DIR": str(state),
                   "SPARK_TEAM_MODE": "1", "SPARK_TEAM_HTTPS_ORIGIN": f"https://{domain}",
                   "SPARK_WALLET_ONLY_LOGIN": "1", "SPARK_MCP_ENABLED": os.getenv("SPARK_MCP_ENABLED", "1"),
                   "SPARK_NOTION_MODE": "off", "SPARK_NOTION_AUTO_EXECUTE": "0",
                   "NOTION_TOKEN": "", "RAILWAY_PUBLIC_DOMAIN": domain}
    permissions = {"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []} if user else {}
    run_timeline_job(state, environment, permissions)
    stopped = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopped.set())
    processes = []
    try:
        nonce = secrets.token_hex(16)
        command = [sys.executable, "-m", "spark_web.server", "--no-browser",
                   "--host", "127.0.0.1", "--port", str(APP_PORT)]
        web = subprocess.Popen(command, env=dict(environment, SPARK_LAUNCH_NONCE=nonce), **permissions)
        processes.append(web)
        # Do not race the web process's recovery journal and decision validation.
        while not stopped.is_set():
            if web.poll() is not None:
                return 1
            try:
                ready = web_ready(nonce)
                break
            except (OSError, HTTPException):
                stopped.wait(0.25)
        if stopped.is_set():
            return 0
        if not ready:
            print("Recovery required. Serving diagnostics only, MCP disabled.", flush=True)
        elif environment["SPARK_MCP_ENABLED"] == "1":
            mcp_env = dict(environment, PYTHONPATH="/opt/mcp")
            processes.append(subprocess.Popen([sys.executable, "-m", "spark_web.mcp_service"],
                                              env=mcp_env, **permissions))
        proxy = ["caddy", "run", "--config", "deploy/railway/Caddyfile", "--adapter", "caddyfile"]
        processes.append(subprocess.Popen(proxy, env=environment, **permissions))
        while not stopped.wait(0.5):
            if any(process.poll() is not None for process in processes):
                return 1
        return 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
