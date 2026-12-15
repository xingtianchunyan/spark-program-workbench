"""Run the team workbench behind Railway's HTTPS edge and a local proxy."""

import os
import pwd
import re
import secrets
import signal
import subprocess
import sys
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


def main() -> int:
    os.umask(0o077)
    state, domain = deployment_settings()
    user = pwd.getpwnam("www-data") if os.geteuid() == 0 else None
    prepare_state(state, user)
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
