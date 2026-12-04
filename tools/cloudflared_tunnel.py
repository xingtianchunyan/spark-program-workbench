# -*- coding: utf-8 -*-
"""启动 Cloudflare 快速隧道，并签发四把单次使用的成员访问密钥。"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spark_web import access_codes, config, runtime_control, storage

EXE = Path(__file__).resolve().parent / "cloudflared.exe"
LOG = ROOT / "tunnel.log"
URL_FILE = ROOT / "tunnel.url"
URL_PATTERN = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
BACKOFF_SECONDS = (15, 45, 90)
WORKBENCH_URL = "http://127.0.0.1:8765"


def wait_for_team_server(timeout: float = 20, *, nonce: str = "") -> None:
    """Wait for the loopback workbench and require authenticated team mode."""
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with opener.open(f"{WORKBENCH_URL}/api/health", timeout=2) as response:
                health = json.load(response)
        except (OSError, ValueError):
            time.sleep(0.5)
            continue
        if isinstance(health, dict) and health.get("ok") is True:
            if health.get("team_mode") is not True:
                raise RuntimeError("工作台未启用团队服务；公网隧道未启动。")
            if not nonce or health.get("launch_nonce") == nonce:
                return
        time.sleep(0.5)
    raise RuntimeError("未能确认团队服务已就绪；公网隧道未启动。")


def launch_quick_tunnel(*, popen=None, sleep=None,
                        attempts: int = 4, per_attempt_seconds: float = 60,
                        deadline: float | None = None,
                        on_status=lambda text: None):
    """启动快速隧道并等待公网地址；失败（含 429 限流）时按退避自动重试。"""
    popen = subprocess.Popen if popen is None else popen
    sleep = time.sleep if sleep is None else sleep
    saw_rate_limit = False
    process = None
    try:
        for attempt in range(1, attempts + 1):
            if deadline is not None and time.monotonic() >= deadline:
                break
            LOG.unlink(missing_ok=True)
            process = popen(
                [str(EXE), "tunnel", "--url", WORKBENCH_URL, "--no-autoupdate",
                 "--edge-ip-version", "4", "--protocol", "http2",
                 "--logfile", str(LOG), "--loglevel", "info"],
                cwd=str(ROOT))
            runtime_control.write_pid("cloudflared", process.pid, ROOT)
            on_status(f"隧道启动中，正在获取公网地址（第 {attempt}/{attempts} 次）…")
            attempt_deadline = time.monotonic() + per_attempt_seconds
            if deadline is not None:
                attempt_deadline = min(attempt_deadline, deadline)
            url = ""
            while time.monotonic() < attempt_deadline:
                text = LOG.read_text(errors="replace") if LOG.exists() else ""
                match = URL_PATTERN.search(text)
                if match:
                    url = match.group(0)
                    break
                if "429" in text:
                    saw_rate_limit = True
                if process.poll() is not None:
                    break  # cloudflared 已退出（例如 429 限流），立即进入重试而非干等
                sleep(min(0.5 if deadline is not None else 2,
                          max(0, attempt_deadline - time.monotonic())))
            if url:
                return process, url
            process.terminate()
            runtime_control.clear_pid("cloudflared", process.pid, ROOT)
            process = None
            if attempt < attempts:
                wait = BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)]
                if deadline is not None and deadline - time.monotonic() < wait + 3:
                    break
                on_status(f"本次未拿到公网地址，{wait} 秒后自动重试…")
                sleep(wait)
    except BaseException:
        if process is not None:
            process.terminate()
            runtime_control.clear_pid("cloudflared", process.pid, ROOT)
        raise
    detail = "；trycloudflare 返回 429 限流（通常是短时间内新建隧道过多），已自动重试仍未成功，请稍后再试" if saw_rate_limit else "，详见 tunnel.log"
    raise RuntimeError(f"未能获取公网地址{detail}")


def wait_for_public_server(url: str, nonce: str, process, deadline: float) -> None:
    """Require the public URL to serve the new team instance before issuing any codes."""
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with urlopen(url + "/api/health", timeout=min(2, remaining)) as response:
                health = json.load(response)
            if (isinstance(health, dict) and health.get("ok") is True
                    and health.get("team_mode") is True and health.get("launch_nonce") == nonce):
                return
        except (OSError, ValueError):
            pass
        time.sleep(max(0, min(.5, deadline - time.monotonic())))
    raise RuntimeError("已取得公网地址，但新服务尚未通过公网连通检查。")


def main(deadline: float | None = None, nonce: str = "") -> int:
    if not EXE.exists():
        print(f"缺少 {EXE.name}，请先下载 cloudflared Windows 版放到 tools 目录。")
        return 1
    if not config.setting("SPARK_SESSION_SECRET"):
        print("请先在 .env 中配置持久化的 SPARK_SESSION_SECRET；隧道未启动。")
        return 1
    try:
        if deadline is None:
            wait_for_team_server()
        else:
            # The launcher already confirmed local service readiness before spawning this process.
            wait_for_team_server(timeout=runtime_control.time_budget(deadline, 3), nonce=nonce)
        LOG.unlink(missing_ok=True)
        URL_FILE.unlink(missing_ok=True)
        process, url = launch_quick_tunnel(on_status=print, deadline=deadline,
                                           per_attempt_seconds=25 if deadline is not None else 60)
    except RuntimeError as exc:
        print(str(exc))
        return 1
    try:
        try:
            if deadline is not None:
                wait_for_public_server(url, nonce, process, deadline - 3)
            config.update_https_origin(url)
            issued = access_codes.issue_batch(
                url, store=storage.Store(), secret=config.SESSION_SECRET, root=ROOT,
            )
        except Exception as exc:
            process.terminate()
            print(f"隧道已停止：一次性访问密钥签发失败：{exc}")
            return 1
        URL_FILE.write_text(url + "\n", encoding="utf-8")
        print(f"\n公网地址：{url}")
        print(f"访问域名与四把一次性密钥已写入：{issued['path']}")
        print("每把密钥在当前隧道周期内只能使用一次，最长 5 天；请分别发给对应成员，不要群发整个文件。")
        print("关闭本窗口即停止隧道。\n")
        try:
            return process.wait()
        except KeyboardInterrupt:
            process.terminate()
            return 0
    except BaseException:
        process.terminate()
        raise
    finally:
        runtime_control.clear_pid("cloudflared", process.pid, ROOT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--deadline", type=float)
    parser.add_argument("--nonce", default="")
    args = parser.parse_args()
    sys.exit(main(args.deadline, args.nonce))
