"""Connect the fixed Netlify entry to the currently healthy public tunnel."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .config import ROOT, load_env
from .setup import write_env

SITE_URL = re.compile(r"https://[a-z0-9-]{1,63}\.netlify\.app/?", re.ASCII | re.IGNORECASE)
TUNNEL_URL = re.compile(r"https://[a-z0-9-]{1,63}\.trycloudflare\.com/?", re.ASCII)
TOKEN = re.compile(r"[a-f0-9]{64}", re.ASCII)
UPDATE_PATH = "/_workbench/tunnel"


@dataclass(frozen=True)
class Gateway:
    origin: str
    token: str = field(repr=False)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.token.encode("ascii")).hexdigest()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward the publisher token to a redirected URL.
        return None


def _config_path(root: Path) -> Path:
    return root / ".runtime" / "netlify-entry.env"


def _validate(origin: str, token: str) -> Gateway:
    origin = origin.strip().rstrip("/").lower()
    token = token.strip()
    if not SITE_URL.fullmatch(origin):
        raise ValueError("请输入 HTTPS 的 Netlify 默认项目网址。")
    if not TOKEN.fullmatch(token):
        raise ValueError("同步令牌应为 64 位小写十六进制字符。")
    return Gateway(origin, token)


def settings(root: Path = ROOT) -> Gateway | None:
    values = load_env(_config_path(root))
    if not values:
        return None
    return _validate(values.get("SPARK_NETLIFY_URL", ""), values.get("SPARK_NETLIFY_PUBLISH_TOKEN", ""))


def _publish(gateway: Gateway, tunnel: str) -> None:
    request = Request(
        gateway.origin + UPDATE_PATH,
        data=(tunnel.rstrip("/") + "/").encode("ascii"),
        method="PUT",
        headers={"Authorization": "Bearer " + gateway.token, "Content-Type": "text/plain; charset=utf-8"},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=5) as response:
            if response.status == 204:
                return
    except HTTPError as exc:
        if exc.code in {401, 403}:
            raise RuntimeError("固定入口未接受同步令牌，请核对项目设置。") from None
        raise RuntimeError(f"固定入口暂未就绪（HTTP {exc.code}）。") from None
    except OSError:
        raise RuntimeError("暂时无法连接 Netlify 固定入口。") from None
    raise RuntimeError("固定入口返回了无法识别的响应。")


def configure(origin: str, *, root: Path = ROOT) -> Gateway:
    normalized_origin = origin.strip().rstrip("/").lower()
    if not SITE_URL.fullmatch(normalized_origin):
        raise ValueError("请输入 HTTPS 的 Netlify 默认项目网址。")
    try:
        existing = settings(root)
    except ValueError:
        existing = None
    if existing and existing.origin == normalized_origin:
        return existing
    gateway = Gateway(normalized_origin, secrets.token_hex(32))
    path = _config_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_env({"SPARK_NETLIFY_URL": gateway.origin, "SPARK_NETLIFY_PUBLISH_TOKEN": gateway.token}, path)
    return gateway


def publish_tunnel(tunnel: str, *, root: Path = ROOT) -> bool:
    gateway = settings(root)
    if gateway is None:
        return False
    if not TUNNEL_URL.fullmatch(tunnel):
        raise ValueError("当前隧道网址无效。")
    _publish(gateway, tunnel)
    return True
