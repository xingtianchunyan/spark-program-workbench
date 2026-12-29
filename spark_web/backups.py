"""Portable business backups. Restore only to a fresh, isolated directory."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import data_export

_LOCK = threading.Lock()
_WAKE = threading.Event()
_ZONE = dt.timezone(dt.timedelta(hours=8))
_NAME = re.compile(r"daily-\d{4}-\d{2}-\d{2}\.zip")


@contextmanager
def snapshot(store, data_dir, knowledge_dir):
    from . import legacy, project_tracking

    @contextmanager
    def freeze():
        # Tracking uses the same order before taking a read snapshot of SQLite.
        if not project_tracking._TRACKING_LOCK.acquire(timeout=5):
            raise ValueError("时间线正在同步，请稍后再备份")
        try:
            with store.transaction(), legacy._LOCK:
                yield
        finally:
            project_tracking._TRACKING_LOCK.release()

    with data_export.build_archive(store.path, data_dir, knowledge_dir, freeze=freeze) as archive:
        yield archive


def _destination(name):
    parts = name.split("/")
    if len(parts) < 2 or any(not p or p.startswith(".") or "\\" in p or ":" in p
                             or p.endswith((" ", ".")) or p != p.strip()
                             or re.fullmatch(r"(COM[1-9]|LPT[1-9]|PRN|AUX|CON|NUL)(\..*)?", p, re.I)
                             for p in parts):
        raise ValueError("备份路径无效")
    root, path = parts[0], Path(*parts[1:])
    if root == "state" and len(parts) == 2 and parts[1] in (*data_export._DATA_FILES, "spark_workbench.db"):
        return path
    if root == "meetings" and path.suffix.lower() in data_export._MEETING_SUFFIXES:
        return Path(name)
    if root == "knowledge" and path.suffix.lower() in {".md", ".json"}:
        return Path(name)
    raise ValueError("备份含非业务文件")


def _unpack(archive, target):
    with ZipFile(archive) as z:
        names = z.namelist()
        if len(set(names)) != len(names) or "manifest.json" not in names or len(names) > 50000:
            raise ValueError("备份清单缺失、重复或超出限制")
        if z.getinfo("manifest.json").file_size > 16 * 1024**2:
            raise ValueError("备份清单过大")
        manifest = json.loads(z.read("manifest.json"))
        if not isinstance(manifest, dict) or manifest.get("format") != "spark-workbench-data-export-v2":
            raise ValueError("需要含完整性清单的 v2 业务备份")
        hashes = manifest.get("sha256")
        if (not isinstance(hashes, dict) or set(hashes) != set(names) - {"manifest.json"}
                or set(hashes) != set(manifest.get("files", [])) or "state/spark_workbench.db" not in hashes):
            raise ValueError("清单与备份内容不一致")
        if sum(i.file_size for i in z.infolist()) > min(8 * 1024**3, shutil.disk_usage(target).free):
            raise ValueError("恢复空间不足或解压总量超过 8 GiB")
        seen = set()
        for name, digest in hashes.items():
            path = target / _destination(name)
            key = path.as_posix().casefold()
            if key in seen:
                raise ValueError("备份重名")
            seen.add(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as source, path.open("xb") as dest:
                shutil.copyfileobj(source, dest)
            if data_export.digest(path) != digest:
                raise ValueError("备份文件内容与校验值不符")
            if path.suffix.lower() == ".json":
                obj = json.loads(path.read_text(encoding="utf-8"))
                if obj != data_export._without_credentials(obj):
                    raise ValueError("备份 JSON 中含凭据字段")
    database = target / "spark_workbench.db"
    data_export.check_state(target)
    counts = data_export.database_summary(database)
    if counts != manifest.get("database"):
        raise ValueError("数据库结构或记录数与备份清单不符")
    return manifest


def inspect_archive(archive: Path, destination: Path | None = None):
    """Check every entry first. Do not boot services or replay external jobs."""
    if destination is not None:
        destination = destination.absolute()
        if destination.exists() or destination.is_symlink():
            raise ValueError("目标必须是全新的目录，不能覆盖已有文件夹")
        if not destination.parent.is_dir():
            raise ValueError("目标父目录不存在")
    with tempfile.TemporaryDirectory(prefix="spark-restore-", dir=destination.parent if destination else None) as tmp:
        target = Path(tmp) / "state"
        target.mkdir(mode=0o700)
        result = _unpack(archive, target)
        if destination:
            with closing(sqlite3.connect(target / "spark_workbench.db")) as conn:
                conn.execute("DELETE FROM live_meeting")
                conn.execute("DELETE FROM live_meeting_busy")
                conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES ('legacy_imported_v1','restored')")
                conn.commit()
            # A drill must not start external jobs, restore live sessions or replay legacy imports.
            (target / ".env").write_text(
                "SPARK_NOTION_MODE=off\nSPARK_NOTION_AUTO_EXECUTE=0\nSPARK_MCP_ENABLED=0\n", encoding="utf-8")
            if destination.exists() or destination.is_symlink():
                raise ValueError("目标目录已被占用")
            target.rename(destination)
        return result


def directory(data_dir):
    from .config import setting
    configured = setting("SPARK_BACKUP_DIR")
    if configured and not Path(configured).is_absolute():
        raise ValueError("SPARK_BACKUP_DIR 必须是绝对路径")
    return (Path(configured) if configured else data_dir / ".runtime") / "spark-daily-backups"


def status(store):
    try:
        value = json.loads(store.get_meta("local_backup_result") or "{}")
        if not isinstance(value, dict):
            raise ValueError("invalid status")
    except ValueError:
        value = {"error": "备份状态读取失败"}
    return {**value, "enabled": store.get_meta("local_backup_enabled") == "1"}


def configure(store, enabled, actor):
    if type(enabled) is not bool:
        raise ValueError("请选择是否开启每日业务备份")
    with store.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('local_backup_enabled',?)", (str(int(enabled)),))
        store.audit_in(conn, actor, "daily_backup_configured", "business", {"enabled": enabled})
    _WAKE.set()
    return status(store)


def daily(store, data_dir, knowledge_dir, *, now=None):
    if not _LOCK.acquire(blocking=False):
        return
    try:
        state = status(store)
        if not state["enabled"]:
            return
        clock = (now or dt.datetime.now(_ZONE)).astimezone(_ZONE)
        day = clock.date().isoformat()
        base = directory(data_dir)
        output = base / ("daily-" + day + ".zip")
        if state.get("last_day") == day and output.is_file():
            return
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        if base.is_symlink():
            raise ValueError("不能使用链接目录存放备份")
        # Never replace an existing file, even after restoring a prior database.
        created = False
        if output.exists():
            if output.is_symlink():
                raise ValueError("备份不能是链接")
            existing = inspect_archive(output)
            if dt.datetime.fromisoformat(existing["exported_at"]).astimezone(_ZONE).date().isoformat() != day:
                raise ValueError("备份日期不符")
        else:
            with snapshot(store, data_dir, knowledge_dir) as archive:
                with tempfile.TemporaryDirectory(dir=base) as tmp:
                    staged = Path(tmp) / "snapshot.zip"
                    with archive.open("rb") as reader, staged.open("xb") as writer:
                        shutil.copyfileobj(reader, writer)
                        writer.flush()
                        os.fsync(writer.fileno())
                    staged.chmod(0o600)
                    if data_export.digest(staged) != data_export.digest(archive):
                        raise ValueError("备份副本校验失败")
                    if os.name == "nt":
                        staged.rename(output)  # Windows rename refuses an existing target.
                    else:
                        os.link(staged, output)
                    created = True
        # Restrict rotation to entries this store recorded itself.
        known = json.loads(store.get_meta("local_backup_files") or "{}")
        if created:
            known[output.name] = data_export.digest(output)
        for old in sorted(known)[:-7]:
            path = base / old
            if (_NAME.fullmatch(old) and path.is_file() and not path.is_symlink()
                    and data_export.digest(path) == known[old]):
                path.unlink()
            del known[old]
        store.set_meta("local_backup_files", json.dumps(known))
        store.set_meta("local_backup_result",json.dumps({"last_day":day, "last_file":output.name}))
    except Exception as exc:
        try:
            data = status(store)
            data.pop("enabled", None)
            data["error"] = type(exc).__name__
            store.set_meta("local_backup_result",json.dumps(data))
        except Exception:
            import traceback
            traceback.print_exc()
    finally:
        _LOCK.release()


def run_schedule(store, data_dir, knowledge_root):
    while True:
        _WAKE.clear()
        daily(store, data_dir, knowledge_root())
        _WAKE.wait(600)


def main():
    parser = argparse.ArgumentParser(description="校验业务备份，可选恢复到全新目录，不连接外部服务")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--to", type=Path, help="全新的恢复目录，不指定时仅校验")
    args = parser.parse_args()
    try:
        info = inspect_archive(args.archive, args.to)
    except (OSError, ValueError, BadZipFile, sqlite3.Error, KeyError, TypeError, RuntimeError) as exc:
        parser.exit(1, f"未恢复：{exc}\n")
    print("恢复成功" if args.to else "校验通过", info["build"], info["exported_at"], info["database"]["rows"])


if __name__ == "__main__":
    main()
