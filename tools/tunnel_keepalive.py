# -*- coding: utf-8 -*-
"""Cloudflare 快速隧道保活：定期探测公网地址，失效时自动重建隧道。

- 每 4 分钟通过 HTTPS 请求当前 tunnel.url，保持隧道连接活跃；
- 连续 3 次探测失败判定隧道失效，停止残留进程并用 cloudflared_tunnel.py 重建；
- 重建后域名和四把密钥会更新（current_access.txt / tunnel.url），日志明确提示需重新分发。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spark_web import netlify_gateway, runtime_control

URL_FILE = ROOT / "tunnel.url"
LOG_FILE = ROOT / "keepalive.log"
STATUS_FILE = ROOT / ".runtime" / "keepalive.json"
PING_INTERVAL = 240          # 4 分钟一次探测，避免长时间闲置被提前回收
FAIL_THRESHOLD = 3           # 连续失败次数达到阈值才重建，容忍单次网络抖动
REQUEST_TIMEOUT = 15
RESTART_WAIT = 480           # 重建时等待新域名的上限（覆盖 429 自动重试）
RESTART_COOLDOWN = 300       # 重建失败后的冷却时间


def log(message: str, *, path: Path | None = None) -> None:
    path = LOG_FILE if path is None else path
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    try:
        if path.exists() and path.stat().st_size > 1024 * 1024:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def current_url(path: Path | None = None) -> str:
    path = URL_FILE if path is None else path
    try:
        url = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return url if url.startswith("https://") else ""


def _response(opener, url: str, timeout: int) -> tuple[int, str]:
    try:
        with opener(url, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def probe(url: str, *, opener=None, timeout: int = REQUEST_TIMEOUT) -> bool:
    """通过公网域名执行真实页面和认证 API 请求，不产生业务写操作。"""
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
    except Exception:
        return False


def write_status(**fields) -> None:
    try:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATUS_FILE.write_text(json.dumps(
            {"updated_at": dt.datetime.now(dt.timezone.utc).isoformat(), **fields},
            ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def restart_tunnel(*, sleep=time.sleep) -> bool:
    """停止残留隧道并按标准流程重建；返回是否拿到新域名。"""
    log("连续探测失败，开始自动重建隧道（旧进程将被清理）…")
    try:
        runtime_control.stop_existing(ROOT, roles={"cloudflared", "tunnel"})
    except Exception as exc:
        log(f"清理旧隧道进程时出错：{exc}；继续尝试重建。")
    started = time.time()
    URL_FILE.unlink(missing_ok=True)
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    subprocess.Popen([sys.executable, str(ROOT / "tools" / "cloudflared_tunnel.py")],
                     cwd=str(ROOT), creationflags=flags)
    while time.time() - started < RESTART_WAIT:
        if URL_FILE.exists() and URL_FILE.stat().st_mtime >= started and current_url():
            url = current_url()
            log(f"隧道已重建：{url}\n注意：域名已更换，current_access.txt 中的四把密钥已重新签发，请重新分发给成员。")
            write_status(url=url, last_restart=dt.datetime.now(dt.timezone.utc).isoformat())
            return True
        sleep(5)
    log("重建隧道超时（可能持续 429 限流），将在冷却后重试。")
    return False


def supervise(*, sleep=time.sleep, probe_fn=probe, restart_fn=restart_tunnel,
              max_cycles: int | None = None) -> None:
    failures = 0
    cycles = 0
    published_url = ""
    while max_cycles is None or cycles < max_cycles:
        cycles += 1
        url = current_url()
        if url and probe_fn(url):
            if failures:
                log("探测恢复正常。")
            failures = 0
            gateway_synced = False
            try:
                gateway_synced = netlify_gateway.publish_tunnel(url, root=ROOT)
                if gateway_synced and url != published_url:
                    log("Netlify 固定入口已同步当前隧道。")
                    published_url = url
            except (OSError, RuntimeError, ValueError) as exc:
                log(f"Netlify 固定入口暂未同步。{exc}")
            write_status(url=url, healthy=True, consecutive_failures=0, gateway_synced=gateway_synced)
        else:
            failures += 1
            log(f"第 {failures} 次探测失败：{url or '未取得隧道地址'}")
            write_status(url=url, healthy=False, consecutive_failures=failures)
            if failures >= FAIL_THRESHOLD:
                failures = 0
                try:
                    with runtime_control.project_operation(ROOT):
                        recovered = restart_fn()
                except runtime_control.OperationInProgress:
                    # An intentional service restart can briefly fail the HTTPS probe.
                    sleep(30)
                    continue
                if not recovered:
                    sleep(RESTART_COOLDOWN)
                continue
        sleep(PING_INTERVAL if url else 30)


def already_running() -> bool:
    """避免重复启动保活进程，防止多个实例同时重建隧道。"""
    try:
        pid = int((ROOT / ".runtime" / "keepalive.pid").read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return False
    if pid == os.getpid():
        return False
    return any(process.pid == pid for process in runtime_control.list_processes())


def main() -> int:
    if already_running():
        print("已有保活进程在运行，本次启动直接退出。", flush=True)
        return 0
    runtime_control.write_pid("keepalive", os.getpid(), ROOT)
    log("隧道保活已启动：每 4 分钟探测一次，连续 3 次失败自动重建。")
    supervise()
    return 0


if __name__ == "__main__":
    sys.exit(main())
