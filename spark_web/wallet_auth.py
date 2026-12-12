"""One-time CKB login challenges and committee wallet bindings."""

from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import subprocess
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore, Lock

from .config import setting

COOKIE = "__Host-spark_wallet_challenge"
CHALLENGE_SECONDS = 180
MAX_CHALLENGES = 256
VERIFIER = Path(__file__).with_name("wallet-auth-verify.cjs")
BROWSER_BUNDLE = Path(__file__).with_name("static") / "wallet-auth.js"
_NETWORK_BY_PREFIX = {"ckb1": "mainnet", "ckt1": "testnet"}
NETWORKS = tuple(_NETWORK_BY_PREFIX.values())

# CCC emits canonical lowercase CKB addresses.
_ADDRESS = re.compile(r"(?:ckb|ckt)1[023456789acdefghjklmnpqrstuvwxyz]{20,160}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_SIGN_TYPES = {"CkbSecp256k1", "JoyId"}
_PENDING: dict[str, Challenge] = {}
_PENDING_LOCK = Lock()
_ACTIVE_VERIFICATIONS = BoundedSemaphore(2)


@dataclass(frozen=True)
class Challenge:
    origin: str
    address: str
    network: str
    message: str
    expires: dt.datetime


def _unique_pairs(pairs: list[tuple[str, str]]) -> dict[str, str]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate wallet binding")
    return result


def address_network(address: object) -> str | None:
    if isinstance(address, str) and _ADDRESS.fullmatch(address):
        return _NETWORK_BY_PREFIX[address[:4]]
    return None


def available() -> bool:
    return VERIFIER.is_file() and BROWSER_BUNDLE.is_file()


def bindings(members: set[str]) -> dict[str, str]:
    """Load the deployment allowlist as address -> Talk identity."""
    raw = setting("SPARK_CKB_WALLET_BINDINGS")
    if not raw or not available():
        return {}
    try:
        values = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(values, dict):
            return {}
        result = {}
        for name, addresses in values.items():
            if isinstance(addresses, str):
                addresses = [addresses]
            if name not in members or not isinstance(addresses, list) or not addresses:
                return {}
            for address in addresses:
                if not address_network(address) or address in result:
                    return {}
                result[address] = name
        return result
    except (ValueError, RecursionError):
        return {}


def issue(origin: str, address: str) -> tuple[str, Challenge]:
    network = address_network(address)
    if not network:
        raise ValueError("请选择有效的 CKB 主网或测试网地址")
    now = dt.datetime.now(dt.timezone.utc)
    expires = now + dt.timedelta(seconds=CHALLENGE_SECONDS)
    message = (
        "Spark Program Workbench — Sign-in\n"
        f"Website: {origin}\n"
        f"CKB {network} address: {address}\n"
        "Purpose: Sign in to the workbench. No transaction.\n"
        f"Nonce: {secrets.token_urlsafe(32)}\n"
        f"Expires: {expires.isoformat()}"
    )
    token = secrets.token_urlsafe(32)
    challenge = Challenge(origin, address, network, message, expires)
    with _PENDING_LOCK:
        for expired in [key for key, value in _PENDING.items() if value.expires <= now]:
            del _PENDING[expired]
        if len(_PENDING) >= MAX_CHALLENGES:
            raise PermissionError("钱包登录请求过多，请稍后再试")
        _PENDING[token] = challenge
    return token, challenge


def consume(token: str, origin: str) -> Challenge | None:
    if not _TOKEN.fullmatch(token):
        return None
    with _PENDING_LOCK:
        challenge = _PENDING.pop(token, None)
    if challenge and challenge.origin == origin and challenge.expires > dt.datetime.now(dt.timezone.utc):
        return challenge
    return None


def verify(challenge: Challenge, signature: object) -> bool:
    if not isinstance(signature, dict):
        return False
    sign_type = signature.get("signType")
    identity = signature.get("identity")
    value = signature.get("signature")
    if (not isinstance(sign_type, str) or sign_type not in _SIGN_TYPES or
            not isinstance(identity, str) or not 0 < len(identity) <= 1024 or
            not isinstance(value, str) or not 0 < len(value) <= 8192):
        return False
    if not _ACTIVE_VERIFICATIONS.acquire(blocking=False):
        raise PermissionError("钱包验签繁忙，请重新发起登录")
    try:
        payload = {"address": challenge.address, "message": challenge.message, "network": challenge.network,
                   "signature": {"signType": sign_type, "identity": identity, "signature": value}}
        result = subprocess.run(
            ["node", str(VERIFIER)], input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, encoding="utf-8", timeout=12,
        )
        return result.returncode == 0 and result.stdout == "verified\n"
    except (OSError, subprocess.TimeoutExpired):
        raise PermissionError("钱包验签服务暂时不可用，请稍后再试") from None
    finally:
        _ACTIVE_VERIFICATIONS.release()
