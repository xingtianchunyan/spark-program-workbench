"""Export a portable snapshot of persistent workbench data."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

_DATA_FILES = (
    "spark_task_data.json",
    "spark_project_cache.json",
    "project_tracking.json",
    "spark_pre_review_reference.json",
    "chain_scan_cache.json",
    "project_wallets.json",
    "spark_program_knowledge_base.md",
    "pre_review_analysis_last.md",
)
_MEETING_SUFFIXES = {
    ".md", ".txt", ".json", ".csv", ".docx", ".pdf", ".jpg", ".jpeg", ".png", ".webp",
    ".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm", ".mp4",
}
_SECRET_FIELDS = {
    "ai_api_key", "kimi_api_key", "api_key", "nervos_username", "nervos_password",
    "talk_password", "password", "password_hash", "notion_token", "hf_token",
    "session_secret", "csrf_token", "token_hash", "access_code",
    "spark_ai_api_key", "spark_kimi_api_key", "spark_session_secret", "spark_ckb_wallet_bindings",
}


def _without_credentials(value):
    if isinstance(value, dict):
        return {key: _without_credentials(item) for key, item in value.items()
                if key.casefold().replace("-", "_") not in _SECRET_FIELDS}
    if isinstance(value, list):
        return [_without_credentials(item) for item in value]
    return value


def _snapshot_database(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as live, \
            closing(sqlite3.connect(target)) as snapshot:
        live.backup(snapshot)
        snapshot.execute("PRAGMA journal_mode=DELETE")
        snapshot.execute("PRAGMA secure_delete=ON")
        tables = {row[0] for row in snapshot.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("sessions", "wallet_guest_sessions", "access_codes", "users",
                      "ai_clients", "ai_tokens", "ai_requests", "ai_grants", "ai_proposals"):
            if table in tables:
                snapshot.execute(f"DELETE FROM {table}")
        if "meta" in tables:
            snapshot.execute("DELETE FROM meta WHERE key IN ('local_backup_enabled','local_backup_result','local_backup_files')")
        snapshot.commit()
        snapshot.execute("VACUUM")



def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for chunk in iter(lambda: src.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _capture_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.suffix.lower() == ".json":
        data = _without_credentials(json.loads(source.read_text(encoding="utf-8-sig")))
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        shutil.copyfile(source, target)


def _capture_tree(source, target, suffixes):
    if not source.is_dir() or source.is_symlink():
        return
    source = source.resolve()
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if (path.suffix.lower() in suffixes and not any(part.startswith(".") for part in relative.parts)
                and path.is_file() and path.resolve() == path):
            _capture_file(path, target / relative)


def database_summary(path, *, require_schema=True):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("备份数据库完整性检查未通过")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        keys = ("projects", "tasks", "review_drafts", "review_draft_comments", "review_draft_versions",
                "review_draft_reviews", "review_draft_archive", "meeting_opinions", "async_minutes",
                "audit_events", "sync_jobs", "sync_steps", "external_records", "meta", "live_meeting", "live_meeting_busy")
        if require_schema and not set(keys).issubset(tables):
            raise ValueError("备份中缺少必要的工作台数据表")
        for table in ("sessions", "wallet_guest_sessions", "access_codes", "users",
                      "ai_clients", "ai_tokens", "ai_requests", "ai_grants", "ai_proposals"):
            if table in tables and conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise ValueError("备份中不应包含登录数据")
        counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in keys if t in tables}
        ddl = conn.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name").fetchall()
        return {"rows": counts, "schema_sha256": hashlib.sha256(json.dumps(ddl).encode()).hexdigest()}


def check_state(folder):
    from . import legacy
    from . import decision_store, fund_ledger, history_store
    fund_ledger.validate_file(folder / "spark_workbench.db")
    history_store.validate_file(folder / "spark_workbench.db")
    data = legacy.read_task_data(folder / "spark_task_data.json")
    decision_store.validate_file(folder / "spark_workbench.db", data.get("meetings", []), history=True)
    tracking = folder / "project_tracking.json"
    if tracking.exists():
        value = json.loads(tracking.read_text(encoding="utf-8"))
        rows = value.get("projects") if isinstance(value, dict) else None
        if (not isinstance(rows, list) or
                len({str(r["topic_id"]) for r in rows if isinstance(r, dict) and r.get("topic_id")}) != len(rows)):
            raise ValueError("项目跟踪缓存中的项目编号缺失或重复，无法验证备份")


@contextmanager
def build_archive(database: Path, data_dir: Path, knowledge_dir: Path, *, freeze=nullcontext):
    """Hold the write barrier only for capture, never for compression or download."""
    from .config import BUILD_VERSION
    with tempfile.TemporaryDirectory(prefix="spark-data-export-") as temporary:
        root = Path(temporary) / "capture"
        (root / "state").mkdir(parents=True)
        snapshot = root / "state" / "spark_workbench.db"
        with freeze():
            now = dt.datetime.now(dt.timezone.utc)
            if (data_dir / ".spark_task_data.json.meeting-pending").exists():
                raise ValueError("纪要保存尚未完成，请先恢复纪要再备份")
            _snapshot_database(database, snapshot)
            for name in _DATA_FILES:
                source = data_dir / name
                if source.is_file() and not source.is_symlink():
                    _capture_file(source, root / "state" / name)
            _capture_tree(data_dir / "meetings", root / "meetings", _MEETING_SUFFIXES)
            _capture_tree(knowledge_dir, root / "knowledge", {".md", ".json"})
        summary = database_summary(snapshot, require_schema=freeze is not nullcontext)
        check_state(root / "state")
        target = Path(temporary) / f"spark-workbench-data-{now:%Y%m%d-%H%M%SZ}.zip"
        hashes = {}
        with ZipFile(target, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    name = path.relative_to(root).as_posix()
                    hashes[name] = digest(path)
                    archive.write(path, name)
            archive.writestr("manifest.json", json.dumps({
                "format": "spark-workbench-data-export-v2", "build": BUILD_VERSION,
                "exported_at": now.isoformat(), "database": summary, "sha256": hashes,
                "files": archive.namelist(),
                "excluded": ["environment and runtime secrets", "account credentials", "sessions", "access codes"],
            }, indent=2) + "\n")
        with ZipFile(target) as archive:
            if archive.testzip() is not None:
                raise ValueError("备份压缩包校验失败")
        yield target
