"""Rehearse project history migration and restore on temporary offline copies only."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import check_upgrade as upgrade, migrate_history as migration


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_events(topic, view):
    """An edge must resolve within one topic, including after restoration."""
    require(view["topic_id"] == topic and view["revision"], "项目身份或版本不匹配")
    events = view["events"]
    ids = {e["id"] for e in events}
    require(len(ids) == len(events) and all(isinstance(i, str) and i for i in ids), "重复或空白事件编号")
    for e in events:
        require(e["kind"] and e["source"] and e["title"] and {"at", "detail"} <= e.keys(), "事件缺少原始依据")
        links = e.get("related", [])
        require(isinstance(links, list) and len(set(links)) == len(links) and
                set(links) <= ids - {e["id"]}, "存在跨项目、重复或悬空的事件关联")


def _sources(db):
    """Count original records independently of the new projection."""
    from spark_web import meeting_agenda, storage
    original = defaultdict(Counter)
    # Authentication is deliberately absent in a restored business archive.
    # Resolve the source logins before checking the effects of that omission.
    owners = defaultdict(list)
    actors = meeting_agenda.VOTING_MEMBERS | {"xingtianchunyan"}
    for login, talk, enabled in db.execute("SELECT username,forum_username,enabled FROM users"):
        name = (talk or "").strip().removeprefix("@").casefold()
        if name in actors:
            owners[name].append(login if enabled else None)
    bindings = {names[0]: actor for actor, names in owners.items() if len(names) == 1 and names[0]}
    notes = {}

    def annotations(topic, revision, reviews, comments):
        for kind, entries, owner, key in (("review", reviews, "username", "username"),
                                          ("comment", comments, "author", "id")):
            original[topic][kind] += len(entries)
            for entry in entries:
                draft = [entry["draft_id"], revision]
                uid = f"reviews/{topic}/{kind}/" + storage.checksum([*draft, entry[key]])[:24]
                require(uid not in notes, "核稿或批注来源重复")
                notes[uid] = (f"reviews/{topic}/draft/" + storage.checksum(draft)[:24], bindings.get(entry[owner]))

    for topic, data in db.execute("SELECT topic_id,data FROM agenda_rounds"):
        original[topic]["round"] += 1 + len(json.loads(data).get("past", []))
    for table, kind in (("async_minutes", "async"), ("meeting_opinions", "opinion")):
        for topic, count in db.execute(f"SELECT topic_id,count(*) FROM {table} GROUP BY topic_id"):
            original[topic][kind] += count
    def count(topic, tables):
        records = original[topic]
        records["draft"] += len(tables["review_drafts"]) + len(tables["review_draft_versions"])
        records["reply"] += sum(bool(d.get("published_post_id") or d.get("published_floor"))
                                for d in tables["review_drafts"])
        annotations(topic, "", tables["review_draft_reviews"], tables["review_draft_comments"])
        for version in tables["review_draft_versions"]:
            prev = json.loads(version["snapshot_json"])
            annotations(topic, version["revision"], prev.get("reviews", []), prev.get("comments", []))

    for row in db.execute("SELECT * FROM review_drafts"):
        tables = {"review_drafts": [dict(row)]}
        for table in ("review_draft_versions", "review_draft_reviews", "review_draft_comments"):
            tables[table] = list(db.execute(f"SELECT * FROM {table} WHERE draft_id=?", (row["id"],)))
        count(row["topic_id"], tables)
    for topic, raw in db.execute("SELECT topic_id,snapshot_json FROM review_draft_archive"):
        count(topic, json.loads(raw))
    for topic, body in db.execute("SELECT topic,body FROM fund_sources_v1 WHERE kind='decision' AND topic!=''"):
        original[topic]["approval"] += bool(json.loads(body).get("eligible"))
    for (body,) in db.execute("SELECT body FROM fund_events_v1 WHERE action='receipt'"):
        original[json.loads(body)["topic"]]["proof"] += 1
    return original, notes


def _expected_restore(row, notes):
    """Verify every actor and revision before projecting the loss of the users table."""
    from spark_web.storage import checksum
    warning = "账号与委员绑定待核实"
    data = dict(row)
    require(data.pop("revision") == checksum(data), "项目档案版本与内容不一致")
    events = []
    for event in data["events"]:
        if event["kind"] in ("review", "comment"):
            require(event["id"] in notes, "核稿或批注缺失原始记录")
            draft, actor = notes.pop(event["id"])
            require(draft in event["related"], "核稿或批注与草稿版本不符")
            if actor:
                require(event.get("actor") == actor and "warning" not in event, "核稿或批注账号不符")
                event = dict(event, warning=warning)
                del event["actor"]
            else:
                require("actor" not in event and event.get("warning") == warning, "未绑定账号被误认或未提示")
        events.append(event)
    data["events"] = events
    return dict(data, revision=checksum(data))


def _check_history(row, expected):
    # A candidate URL or matching name on an unassigned page must not allocate it.
    history = row["history"]
    for key in ("project_pages", "child_pages", "attachments"):
        require(history[key] == expected[key], "历史资料归属或附件计数错误")
    for key in ("hint_count", "posts_checked", "source_floors", "complete"):
        require(row["contact"][key] == expected["contact"][key], "联系人来源与归档不符")


def inspect_views(state):
    """Build the whole index once per snapshot. Do not print private data."""
    from spark_web import history_query, project_lifecycle, storage
    tracking = json.loads((state / "project_tracking.json").read_text(encoding="utf-8-sig"))
    with closing(sqlite3.connect((state / upgrade.DB).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        rows, _ = history_query._projects(db, "", "all")
        history = {row["topic_id"]: row for row in rows}
        original, notes = _sources(db)
        bound = sum(bool(actor) for _, actor in notes.values())
        catalog = project_lifecycle.Catalog(db, tracking=tracking)
        topics = catalog.topics()
        require(len(topics) == len(set(topics)) and (history.keys() | original.keys()) <= set(topics),
                "项目被重复收录或遗漏")
        totals, versions, sanitized = Counter(), {}, {}
        for topic in topics:
            row = catalog.build(topic)
            check_events(topic, row)
            if topic in history:
                _check_history(row, history[topic])
            kinds = Counter(e["kind"] for e in row["events"])
            expected = original[topic]
            for key in ("round", "draft", "reply", "review", "comment", "approval", "proof"):
                require(kinds[key] == expected[key], "项目来源数量不符 " + key)
            require(kinds["opinion"] >= expected["opinion"] and
                    sum(e["source"] == "async_minutes" for e in row["events"]) == expected["async"],
                    "原评审意见或异步纪要有遗漏")
            by_id = {e["id"]: e for e in row["events"]}
            for e in row["events"]:
                if e["kind"] in ("review", "comment", "reply"):
                    drafts = [by_id[k] for k in e["related"] if by_id[k]["kind"] == "draft"]
                    require(len(drafts) == 1 and drafts[0]["draft_id"] == e["draft_id"], "草稿关联错误")
            totals.update(kinds)
            versions[topic] = storage.checksum(row)
            sanitized[topic] = storage.checksum(_expected_restore(row, notes))
        require(not notes, "原始核稿或批注未出现在档案内")
    return dict(topics=len(topics), counts=dict(totals), digest=storage.checksum(versions),
                restored_digest=storage.checksum(sanitized), bound_annotations=bound)


def check_restore(state, restored):
    """Compare business tables, including audit history, with the sanitized export."""
    from spark_web import data_export
    before, after = upgrade.snapshot(state), upgrade.snapshot(restored)
    require(before.keys() == after.keys(), "恢复后数据表或项目资料不完整")
    removed = {"sessions", "wallet_guest_sessions", "users", "access_codes", "ai_clients", "ai_tokens",
               "ai_requests", "ai_grants", "ai_proposals", "live_meeting", "live_meeting_busy"}
    for key in before:
        if key in removed:
            require(after[key][0] == 0, "不应恢复认证信息或实时会议")
        elif key in upgrade.FILES:
            source = json.loads((state / key).read_text(encoding="utf-8-sig"))
            actual = json.loads((restored / key).read_text(encoding="utf-8-sig"))
            require(data_export._without_credentials(source) == actual, "恢复后业务文件有变化 " + key)
        elif key not in {"sqlite_master", "meta"}:
            require(before[key] == after[key], "恢复后表记录有变化 " + key)

    def metadata(folder):
        with closing(sqlite3.connect((folder / upgrade.DB).as_uri() + "?mode=ro", uri=True)) as db:
            return dict(db.execute("SELECT key,value FROM meta"))

    expected = metadata(state)
    for key in ("local_backup_enabled", "local_backup_result", "local_backup_files"):
        expected.pop(key, None)
    expected.setdefault("legacy_imported_v1", "restored")
    require(expected == metadata(restored), "恢复后评审或决议元数据改变")


def run(args, root):
    # Reuse the verified import, pinned source, second import and archive checks.
    # Host paths are never supplied as a Store data directory.
    state, oracle, restored = (root / n for n in ("state", "before", "restored"))
    state.mkdir()
    oracle.mkdir()
    upgrade.copy_backup(args.backup.resolve(), oracle)
    upgrade.expect_decision_baseline(oracle)
    original = upgrade.snapshot(oracle)
    result = migration.run(args, state)
    from spark_web import backups, storage
    migrated = upgrade.snapshot(state)
    for name in original.keys() - {"sqlite_master", "sqlite_sequence", "audit_events"}:
        require(original[name] == migrated[name], "旧业务数据在启动或导入期间发生变化 " + name)
    first = inspect_views(state)
    upgrade.compare(migrated, upgrade.snapshot(state), "read-only lifecycle")
    store = storage.Store(state / upgrade.DB)
    with backups.snapshot(store, state, state / "knowledge") as archive:
        backups.inspect_archive(archive, restored)
    check_restore(state, restored)
    actual = inspect_views(restored)
    require(dict(first, digest=first["restored_digest"], bound_annotations=0) == actual,
            "恢复后项目主档案或关联发生变化")
    upgrade.compare(migrated, upgrade.snapshot(state), "snapshot")
    return dict(lifecycle=first, original_tables=len(original.keys() - set(upgrade.FILES) - {"sqlite_master"}),
                history_index=result["index"], ledger_sources=result["ledger_sources"],
                original_audits=result["original_audits"], retry=result["retry"], restored=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("backup", type=Path, help="Checkpointed offline state directory")
    p.add_argument("package", type=Path, help="Verified spark.history.v1 package")
    p.add_argument("--sha256", required=True)
    p.set_defaults(incomplete=False)
    args = p.parse_args()
    sys.addaudithook(migration.offline)
    with tempfile.TemporaryDirectory(prefix="spark-lifecycle-") as temp:
        os.environ.update(HOME=temp, SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0")
        print(json.dumps(run(args, Path(temp).resolve()), sort_keys=True))
