"""Offline migration rehearsal. Never operate on the input backup or a live directory."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import check_upgrade as upgrade


def offline(event, args):
    if event.startswith("socket.") or event in ("os.system", "subprocess.Popen"):
        raise RuntimeError("offline replay only")


def audit_rows(store):
    with store.read_snapshot() as db:
        return [tuple(row) for row in db.execute("SELECT * FROM audit_events ORDER BY id")]


def check_index(db, tracking, directory, report):
    """Compare the paged committee view with the inputs after restoring a backup."""
    from collections import Counter
    from spark_web import history_query, storage
    from spark_web.fund_ledger import require

    revision = storage.checksum(report)

    def collect(unassigned, key):
        rows = {}
        while True:
            page = history_query.query(db, f"limit=100&offset={len(rows)}&revision={revision}",
                                       unassigned=unassigned)
            require(page["state"] == "ready" and page["revision"] == revision)
            for row in page["items"]:
                require(row[key] not in rows, "历史分页出现重复条目")
                rows[row[key]] = row
            if page["next_offset"] is None:
                require(len(rows) == page["total"], "历史分页遗漏条目")
                return rows
            require(page["items"] and page["next_offset"] == len(rows))

    projects = collect(False, "topic_id")
    pages = collect(True, "page_id")
    tracked = {str(p["topic_id"]) for p in tracking["projects"]}
    require({t for t, p in projects.items() if p["scope"] == "tracked"} == tracked)
    require(len(pages) == report["unassigned"] and
            sum(p["project_pages"] for p in projects.values()) + len(pages) == report["counts"].get("project", 0),
            "项目归属或未归属页数异常")
    if directory["state"] == "talk":
        require(set(projects) - tracked == set(directory.get("board_only", {})))
        posts = Counter(p["topic_id"] for p in directory["posts"])
        require({t: p["contact"]["posts_checked"] for t, p in projects.items()} == posts,
                "申请人帖子数与归档不符")
    return dict(topics=len(projects), unassigned=len(pages),
                with_candidate=sum(p["candidate"] is not None for p in pages.values()))


def run(args, state):
    upgrade.copy_backup(args.backup.resolve(), state)
    os.environ.update(SPARK_DATA_DIR=str(state), SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0")
    from spark_web import backups, decision_store, history_store, legacy, storage
    from spark_web.fund_ledger import require
    require(storage.DB_PATH.resolve() == state / upgrade.DB)
    package = history_store.read_package(args.package, args.sha256)
    store = storage.Store()
    legacy.recover_meeting_journal(store)
    decision_store.initialize(store)
    tracking = json.loads((state / "project_tracking.json").read_text(encoding="utf-8-sig"))
    before, audit = upgrade.snapshot(state), audit_rows(store)
    new = {"history_sources_v1", "fund_events_v1", "fund_sources_v1"}
    require(not new.intersection(before), "源副本已有独立台账，不可覆盖")
    def activate():
        return history_store.import_batch(store, tracking, package, "history-migration", rehearsal=args.incomplete)
    report = activate()
    after, events = upgrade.snapshot(state), audit_rows(store)
    require(after.keys() - before.keys() == new and len(events) == len(audit) + 2 and
            events[:len(audit)] == audit, "原审计或数据表出现意外差异")
    for name in before.keys() - {"sqlite_master", "audit_events", "sqlite_sequence"}:
        require(before[name] == after[name], "原始数据有变化 " + name)
    require(activate() == report)
    upgrade.compare(after, upgrade.snapshot(state), "retry")
    with tempfile.TemporaryDirectory() as tmp, backups.snapshot(store, state, state / "knowledge") as archive:
        target = Path(tmp) / "restored"
        backups.inspect_archive(archive, target)
        with closing(sqlite3.connect((target / upgrade.DB).as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            require(history_store.validate(db) == report)
            index = check_index(db, tracking, package["directory"], report)
        restored = upgrade.snapshot(target)
        require(all(restored[name] == after[name] for name in new | {"audit_events"}))
    return dict(history=report, index=index, accept=None if args.incomplete else storage.checksum(report),
                ledger_sources=after["fund_sources_v1"][0],
                original_audits=len(audit), retry=True, restored=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("backup", type=Path)
    p.add_argument("package", type=Path)
    p.add_argument("--sha256", required=True)
    p.add_argument("--incomplete", action="store_true", help="Investigate missing sources on disposable copies only")
    args = p.parse_args()
    sys.addaudithook(offline)
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(run(args, Path(folder).resolve()), sort_keys=True))
