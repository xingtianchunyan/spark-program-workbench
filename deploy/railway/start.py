"""Run the team workbench behind Railway's HTTPS edge and a local proxy."""

from contextlib import closing
import json
import os
import pwd
import re
import secrets
import signal
import sqlite3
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


def main() -> int:
    os.umask(0o077)
    state, domain = deployment_settings()
    user = pwd.getpwnam("www-data") if os.geteuid() == 0 else None
    prepare_state(state, user)
    preserve_tasks(state)
    environment = {**os.environ, "SPARK_DATA_DIR": str(state),
                   "SPARK_TEAM_MODE": "1", "SPARK_TEAM_HTTPS_ORIGIN": f"https://{domain}",
                   "SPARK_WALLET_ONLY_LOGIN": "1", "SPARK_MCP_ENABLED": os.getenv("SPARK_MCP_ENABLED", "1"),
                   "SPARK_NOTION_AUTO_EXECUTE": "0", "RAILWAY_PUBLIC_DOMAIN": domain}
    permissions = {"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []} if user else {}
    stopped = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stopped.set())
    processes = []
    try:
        for command in (
            [sys.executable, "-m", "spark_web.server", "--no-browser", "--host", "127.0.0.1", "--port", str(APP_PORT)],
            ["caddy", "run", "--config", "deploy/railway/Caddyfile", "--adapter", "caddyfile"],
        ):
            processes.append(subprocess.Popen(command, env=environment, **permissions))
        if environment["SPARK_MCP_ENABLED"] == "1":
            mcp_env = dict(environment, PYTHONPATH="/opt/mcp")
            processes.append(subprocess.Popen([sys.executable, "-m", "spark_web.mcp_service"],
                                              env=mcp_env, **permissions))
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
