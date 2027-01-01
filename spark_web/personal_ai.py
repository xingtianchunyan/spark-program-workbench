"""Per-member text AI settings. No profile or key is stored in business data."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
import json
import os
from pathlib import Path
import re
import tempfile
import threading

from . import ai_providers
from .config import setting


_LOCK = threading.RLock()
_CURRENT = ContextVar("spark_personal_ai", default=None)
_UNAVAILABLE = "个人 AI 配置无法读取，请检查加密密钥或重新配置。此次操作未改用共用 AI。"


def normalize_api_key(value: str) -> str:
    """Accept a bare key or a pasted Bearer header. Never join separate lines."""
    message = "AI 密钥格式无效，请在设置中填写单行 API Key"
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError(message)
    key = re.sub(r"^(?:Authorization:[ \t]*)?(?:Bearer[ \t]+)+", "",
                 value.strip(" \t"), flags=re.I | re.ASCII)
    if key.lower() == "bearer" or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", key):
        raise ValueError(message)
    return key


@dataclass(frozen=True)
class _Profile:
    enabled: bool
    provider: str
    model: str
    api_key: str = field(repr=False)
    base_url: str = field(default="", repr=False)  # Existing encrypted profiles predate custom providers.

    def public(self):
        public = dict(enabled=self.enabled, provider=self.provider, model=self.model, has_key=bool(self.api_key))
        if self.base_url:
            public["base_url"] = self.base_url
        return public


def _path(directory: Path, member: str) -> Path:
    # Member is the server-verified, canonical Talk name, never a request field.
    if not re.fullmatch(r"[a-z0-9_][a-z0-9_.-]*", member):
        raise ValueError("委员身份无效")
    return directory / ".personal-ai" / (member + ".bin")


def _write(path: Path, content: bytes):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _cipher(folder: Path, *, create=False):
    # The optional dependency is needed only when a personal profile is used.
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise RuntimeError("个人 AI 功能需要在工作台服务器安装 cryptography") from None
    external = setting("SPARK_PERSONAL_AI_MASTER_KEY")
    if external:
        return Fernet(external.encode("ascii"))
    path = folder / "master.key"
    if create and not path.exists():
        if any(folder.glob("*.bin")):
            raise RuntimeError(_UNAVAILABLE)
        _write(path, Fernet.generate_key())
    return Fernet(path.read_bytes())


def _read(directory: Path, member: str) -> _Profile | None:
    path = _path(directory, member)
    with _LOCK:
        try:
            token = path.read_bytes()
        except FileNotFoundError:
            return None
        data = json.loads(_cipher(path.parent).decrypt(token))
        if data.pop("member") != member:
            raise ValueError("个人配置与当前委员不匹配")
        return _Profile(**data)


def settings(directory: Path, member: str) -> dict:
    try:
        profile = _read(directory, member)
    except Exception:
        # Keep the rest of the workbench accessible. Never silently charge the team.
        return dict(enabled=True, provider="", model="", has_key=False, unavailable=True)
    return profile.public() if profile else dict(enabled=False, provider="", model="", has_key=False)


def save(directory: Path, member: str, data: dict) -> dict:
    path = _path(directory, member)
    with _LOCK:
        if isinstance(data, dict) and set(data) == {"clear"} and data["clear"] is True:
            path.unlink(missing_ok=True)
            return settings(directory, member)
        if not isinstance(data, dict) or set(data) - {"provider", "model", "enabled", "api_key", "base_url"}:
            raise ValueError("只能修改本人的 AI 设置")
        provider, enabled = data.get("provider"), data.get("enabled")
        model, key = data.get("model", ""), data.get("api_key", "")
        if not isinstance(provider, str) or type(enabled) is not bool:
            raise ValueError("请检查个人 AI 服务商、模型、密钥和开关")
        model, base_url = ai_providers.validate(provider, model, data.get("base_url", ""))
        if key == "":
            prior = _read(directory, member)
            if not prior or provider != prior.provider or base_url != prior.base_url or not prior.api_key:
                raise ValueError("首次配置或切换服务商、地址时，请填写对应的个人 API Key")
            key = prior.api_key
        else:
            key = normalize_api_key(key)
        profile = _Profile(enabled, provider, model, key, base_url)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = json.dumps(dict(member=member, **vars(profile))).encode()
        _write(path, _cipher(path.parent, create=True).encrypt(payload))
        return profile.public()


@contextmanager
def request_scope(directory: Path, member: str | None):
    """Snapshot credentials lazily, once per authenticated request, including batch work."""
    def resolve():
        try:
            profile = _read(directory, member) if member else None
            if not profile or not profile.enabled:
                return None
            if not profile.api_key:
                raise ValueError
            model, base_url = ai_providers.validate(profile.provider, profile.model, profile.base_url)
            return profile.provider, ai_providers.bind_key(profile.provider, profile.api_key, base_url), model
        except Exception:
            raise RuntimeError(_UNAVAILABLE) from None

    token = _CURRENT.set(cache(resolve) if member else None)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def credentials() -> tuple[str, str, str] | None:
    resolver = _CURRENT.get()
    return resolver() if resolver else None
