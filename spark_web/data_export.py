"""Export a portable snapshot of persistent workbench data."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

_DATA_FILES = (
    "spark_task_data.json",
    "spark_project_cache.json",
    "project_tracking.json",
    "spark_pre_review_reference.json",
    "chain_scan_cache.json",
    "project_wallets.json",
    "notion_workspace.json",
    "notion_preview.json",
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
        snapshot.commit()
        snapshot.execute("VACUUM")


def _write_file(archive: ZipFile, path: Path, name: str) -> None:
    if path.suffix.lower() != ".json":
        archive.write(path, name)
        return
    clean = _without_credentials(json.loads(path.read_text(encoding="utf-8-sig")))
    archive.writestr(name, json.dumps(clean, ensure_ascii=False, indent=2) + "\n")


def _write_tree(archive: ZipFile, root: Path, prefix: str, suffixes: set[str]) -> None:
    if not root.is_dir() or root.is_symlink():
        return
    root = root.resolve()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if (path.suffix.lower() in suffixes and not any(part.startswith(".") for part in relative.parts)
                and path.is_file() and path.resolve() == path):
            _write_file(archive, path, f"{prefix}/{relative.as_posix()}")


@contextmanager
def build_archive(database: Path, data_dir: Path, knowledge_dir: Path):
    """Build the archive on disk, keeping it available for the duration of the download."""
    now = dt.datetime.now(dt.timezone.utc)
    filename = f"spark-workbench-data-{now:%Y%m%d-%H%M%SZ}.zip"
    with tempfile.TemporaryDirectory(prefix="spark-data-export-") as temporary:
        root = Path(temporary)
        snapshot = root / "spark_workbench.db"
        _snapshot_database(database, snapshot)
        path = root / filename
        with ZipFile(path, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            archive.write(snapshot, "state/spark_workbench.db")
            for name in _DATA_FILES:
                source = data_dir / name
                if source.is_file() and not source.is_symlink():
                    _write_file(archive, source, f"state/{name}")
            _write_tree(archive, data_dir / "meetings", "meetings", _MEETING_SUFFIXES)
            _write_tree(archive, knowledge_dir, "knowledge", {".md", ".json"})
            archive.writestr("manifest.json", json.dumps({
                "format": "spark-workbench-data-export-v1",
                "exported_at": now.isoformat(),
                "files": archive.namelist(),
                "excluded": ["environment and runtime secrets", "account credentials", "sessions", "access codes"],
            }, indent=2) + "\n")
        yield path
