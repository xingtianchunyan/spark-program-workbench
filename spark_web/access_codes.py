from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import hmac
import os
import re
import secrets
import subprocess
import urllib.parse
from pathlib import Path

from . import legacy
from .storage import Store, utcnow


ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_PATTERN = re.compile(r"^[A-Z2-9]{16}$")


def normalize_code(code: str) -> str:
    """Normalize user input without accepting characters outside the code alphabet."""
    return "".join(character for character in code.strip().upper() if not character.isspace() and character != "-")


def _new_code() -> str:
    raw = "".join(secrets.choice(ALPHABET) for _ in range(16))
    return "-".join(raw[index:index + 4] for index in range(0, 16, 4))


def _code_hash(code: str, secret: str) -> str:
    normalized = normalize_code(code)
    return hmac.new(secret.encode("utf-8"), normalized.encode("ascii"), hashlib.sha256).hexdigest()


def _protect_file(path: Path) -> None:
    if os.name != "nt":
        path.chmod(0o600)
        return
    result = subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:F"],
        capture_output=True, text=True, errors="replace",
        creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
    )
    if result.returncode != 0:
        raise PermissionError(result.stderr.strip() or result.stdout.strip() or "无法限制访问密钥文件权限")


def issue_batch(url: str, *, store: Store, secret: str, root: Path,
                ttl_minutes: int = 5 * 24 * 60) -> dict:
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("访问密钥只能绑定有效的 HTTPS 公网地址")
    if ttl_minutes < 0 or ttl_minutes > 7200:
        raise ValueError("访问密钥有效期须在 0–7200 分钟之间")
    normalized_url = url.strip().rstrip("/")
    created = dt.datetime.now(dt.timezone.utc)
    # 密钥仅在本轮隧道中使用，最长 5 天；新批次签发时撤销所有未使用旧密钥。
    expires = created + dt.timedelta(minutes=ttl_minutes)
    created_at = created.isoformat()
    expires_at = expires.isoformat()
    batch_id = secrets.token_hex(16)
    codes = {name: _new_code() for name in sorted(legacy.COMMITTEE_MEMBERS)}
    with store.transaction() as conn:
        conn.execute(
            "UPDATE access_codes SET revoked_at=? WHERE used_at IS NULL AND revoked_at IS NULL",
            (created_at,),
        )
        for username, code in codes.items():
            conn.execute(
                "INSERT INTO access_codes VALUES(?,?,?,?,?,NULL,NULL)",
                (_code_hash(code, secret), username, batch_id, created_at, expires_at),
            )
    store.audit(
        "local-admin", "access_codes_generated", batch_id,
        {"usernames": sorted(codes), "expires_at": expires_at},
    )

    path = root / "current_access.txt"
    lines = [
        "Spark Program 工作台一次性访问密钥",
        "",
        f"访问地址：{normalized_url}",
        f"签发时间（UTC）：{created_at}",
        f"过期时间（UTC）：{expires_at}",
        "",
        "每把密钥在当前隧道周期内仅限对应成员使用一次，最长 5 天；新批次签发后，旧批次立即失效。",
        "请勿把本文件整体转发给其他人，请分别发送对应成员的地址和密钥。",
        "",
    ]
    lines.extend(f"{username}：{code}" for username, code in codes.items())
    try:
        path.touch(exist_ok=True)
        _protect_file(path)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {
        "batch_id": batch_id, "codes": codes, "created_at": created_at,
        "expires_at": expires_at, "path": path, "url": normalized_url,
    }


def refresh_member(username: str, url: str, *, store: Store, secret: str, root: Path,
                   ttl_minutes: int = 5 * 24 * 60) -> dict:
    """只刷新单个成员的密钥：域名、其他成员的未用密钥和已用记录全部保持不变。"""
    if username not in legacy.COMMITTEE_MEMBERS:
        raise ValueError("未知委员会成员，无法单独刷新密钥")
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("访问密钥只能绑定有效的 HTTPS 公网地址")
    if ttl_minutes < 0 or ttl_minutes > 7200:
        raise ValueError("访问密钥有效期须在 0–7200 分钟之间")
    normalized_url = url.strip().rstrip("/")
    path = root / "current_access.txt"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError("未找到当前访问文件，请先完全重启生成域名和密钥") from exc
    address = re.search(r"^访问地址：(\S+)$", text, re.M)
    if not address or address.group(1).rstrip("/") != normalized_url:
        raise ValueError("访问文件与当前隧道域名不一致，请先完全重启")

    created = dt.datetime.now(dt.timezone.utc)
    expires = created + dt.timedelta(minutes=ttl_minutes)
    created_at, expires_at = created.isoformat(), expires.isoformat()
    batch_id = secrets.token_hex(16)
    code = _new_code()
    with store.transaction() as conn:
        conn.execute(
            """UPDATE access_codes SET revoked_at=?
               WHERE username=? AND used_at IS NULL AND revoked_at IS NULL""",
            (created_at, username),
        )
        conn.execute(
            "INSERT INTO access_codes VALUES(?,?,?,?,?,NULL,NULL)",
            (_code_hash(code, secret), username, batch_id, created_at, expires_at),
        )
    store.audit("local-admin", "access_code_refreshed", username,
                {"batch_id": batch_id, "expires_at": expires_at})

    line_pattern = re.compile(rf"^{re.escape(username)}：[A-Z2-9]{{4}}(?:-[A-Z2-9]{{4}}){{3}}$", re.M)
    new_line = f"{username}：{code}"
    if line_pattern.search(text):
        text = line_pattern.sub(new_line, text, count=1)
    else:
        text = text.rstrip("\n") + "\n" + new_line + "\n"
    path.write_text(text, encoding="utf-8")
    return {"username": username, "code": code, "batch_id": batch_id,
            "created_at": created_at, "expires_at": expires_at,
            "path": path, "url": normalized_url}


def consume(code: str, *, store: Store, secret: str) -> str | None:
    normalized = normalize_code(code)
    if not CODE_PATTERN.fullmatch(normalized) or not secret:
        return None
    code_hash = _code_hash(normalized, secret)
    now = utcnow()
    with store.transaction() as conn:
        row = conn.execute(
            "SELECT username,expires_at,used_at,revoked_at FROM access_codes WHERE code_hash=?",
            (code_hash,),
        ).fetchone()
        if row is None or row["used_at"] or row["revoked_at"] or row["expires_at"] <= now:
            return None
        cursor = conn.execute(
            """UPDATE access_codes SET used_at=?
               WHERE code_hash=? AND used_at IS NULL AND revoked_at IS NULL AND expires_at>?""",
            (now, code_hash, now),
        )
        if cursor.rowcount != 1:
            return None
        return str(row["username"])


def main(argv=None, *, store: Store | None = None, secret: str | None = None,
         root: Path | None = None) -> int:
    """Issue a local batch without exposing plaintext codes in console logs."""
    import argparse
    from . import config

    parser = argparse.ArgumentParser(description="签发四把一次性成员访问密钥")
    parser.add_argument("--url", required=True, help="当前 HTTPS 公网访问地址")
    parser.add_argument("--ttl-minutes", type=int, default=5 * 24 * 60,
                        help="可选的限时分钟数；默认与上限均为 7200 分钟（5 天）")
    args = parser.parse_args(argv)
    if secret is None and not config.setting("SPARK_SESSION_SECRET"):
        print("请先在 .env 中配置持久化的 SPARK_SESSION_SECRET；未签发访问密钥。")
        return 1
    issued = issue_batch(
        args.url, store=store or Store(),
        secret=config.SESSION_SECRET if secret is None else secret,
        root=config.DATA_DIR if root is None else root,
        ttl_minutes=args.ttl_minutes,
    )
    print(f"访问域名与四把一次性密钥已写入：{issued['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
