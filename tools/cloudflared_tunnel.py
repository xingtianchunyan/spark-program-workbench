# -*- coding: utf-8 -*-
"""启动 Cloudflare 快速隧道，并签发四把单次使用的成员访问密钥。"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spark_web import access_codes, config, runtime_control, storage

EXE = Path(__file__).resolve().parent / "cloudflared.exe"
LOG = ROOT / "tunnel.log"
URL_FILE = ROOT / "tunnel.url"


def main() -> int:
    if not EXE.exists():
        print(f"缺少 {EXE.name}，请先下载 cloudflared Windows 版放到 tools 目录。")
        return 1
    if not config.setting("SPARK_SESSION_SECRET"):
        print("请先在 .env 中配置持久化的 SPARK_SESSION_SECRET；隧道未启动。")
        return 1
    LOG.unlink(missing_ok=True)
    URL_FILE.unlink(missing_ok=True)
    process = subprocess.Popen(
        [str(EXE), "tunnel", "--url", "http://127.0.0.1:8765", "--no-autoupdate",
         "--edge-ip-version", "4", "--protocol", "http2",
         "--logfile", str(LOG), "--loglevel", "info"],
        cwd=str(ROOT))
    runtime_control.write_pid("cloudflared", process.pid, ROOT)
    try:
        print("隧道启动中，正在获取公网地址…")
        url = ""
        for _ in range(60):
            time.sleep(2)
            if LOG.exists():
                match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", LOG.read_text(errors="replace"))
                if match:
                    url = match.group(0)
                    break
        if not url:
            print("未能获取公网地址，详见 tunnel.log")
            process.terminate()
            return 1
        try:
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
    sys.exit(main())
