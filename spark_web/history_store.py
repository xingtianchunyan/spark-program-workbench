"""Frozen project, contact and financial sources in the workbench SQLite database.

An import is a baseline, never an instruction to settle, publish, edit a task or
replace current tracking. No network client or export to the public/guest API.
"""
import base64
from collections import Counter
from contextlib import closing
import hashlib
import json
import re
import sqlite3

from . import decision_store, fund_ledger, fund_review, ledger_import
from .data_export import _without_credentials
from .storage import Store, checksum

encode = decision_store.encode
require = fund_ledger.require
SCHEMA = "spark.history.v1"
TABLE = "history_sources_v1"
ACTION = "history_import_v1"
DDL = """CREATE TABLE history_sources_v1 (
    kind TEXT NOT NULL, source_id TEXT NOT NULL, parent TEXT NOT NULL,
    topic TEXT NOT NULL, payload TEXT NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(kind, source_id)) WITHOUT ROWID"""
MAX_BYTES = 64 * 1024 * 1024


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "归档 JSON 有重复字段")
    return obj


def read_package(path, expected):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_BYTES,
            "需要独立、限长的历史归档文件")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == expected, "历史归档文件与验收摘要不符")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    require(isinstance(obj, dict) and _without_credentials(obj) == obj, "历史归档不接受凭据字段")
    return obj


def _id(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value),
            "无效的历史来源编号")
    return value


def _record(kind, key, body, parent="", topic=""):
    require(isinstance(body, dict) and isinstance(parent, str) and isinstance(topic, str))
    raw = encode(body)
    return (kind, _id(key), parent, topic, raw, checksum(body))


def _validate_pages(pages, projects):
    by_id = {_id(row["id"]): row for row in pages}
    require(len(by_id) == len(pages), "项目页重复")
    require({k for k, p in by_id.items() if p["kind"] == "project"} == projects,
            "项目正文与项目表不一致")
    for key, item in by_id.items():
        parent, kind = item["parent_id"], item["kind"]
        require(kind in {"project", "progress", "index", "child"} and
                isinstance(item["body"], dict) and item["body"], "缺少项目资料")
        if kind == "child":
            seen = {key}
            while True:
                require(parent in by_id and parent not in seen, "子页缺少所属项目或形成循环")
                seen.add(parent)
                node = by_id[parent]
                if node["kind"] != "child":
                    require(node["kind"] in {"project", "progress"}, "无效的子页来源")
                    break
                parent = node["parent_id"]
        else:
            require(parent == "", "主记录的归属有冲突")
    return by_id


# Hints are private, attributed evidence. Do not turn third-party mentions into accounts.
_CHANNEL = re.compile(
    r"(?i)^\s*[-*#•\d. )]*\s*(?:my\s+|本人|我的)?"
    r"(?:contact(?:\s+(?:info(?:rmation)?|me))?|联系方式|联系我|邮箱|电子邮件|微信|"
    r"e-?mail|telegram|discord|tg|twitter|matrix|github(?:\s+(?:account|profile|username))?)"
    r"\s*[*_]*\s*[:：]\s*[*_]*\s*(\S.{0,158})\s*$")


def _contact_rows(directory, tracked):
    posts = directory["posts"]
    require(directory["count"] == len(tracked) and type(directory["count"]) is int and
            directory["post_count"] == len(posts), "公开联系人清单计数不符")
    # New proposals in the board may not have a tracking record yet.
    pending = directory.get("board_only", {})
    require(isinstance(pending, dict) and not set(pending).intersection(tracked)
            and all(re.fullmatch("[1-9][0-9]*", k) for k in pending))
    authors = {k: p["applicant"] for k, p in tracked.items()} | pending
    owners, seen = {}, set()
    for post in posts:
        topic, number, username = post["topic_id"], post["post_number"], post["username"]
        require(topic in authors and type(number) is int and number > 0 and (topic, number) not in seen
                and re.fullmatch(r"[\w.-]{1,100}", username)
                and post["url"] == f"https://talk.nervos.org/t/{topic}/{number}"
                and username.casefold() == authors[topic].strip().casefold(),
                "署名、主题、楼层或原帖地址不匹配")
        seen.add((topic, number))
        text = post["body"]
        require(isinstance(text, str) and post["body_available"] is bool(text)
                and type(post["complete"]) is bool and type(post["truncated"]) is bool
                and not (post["complete"] and (not text or post["truncated"])), "论坛原文标志错误")
        if number == 1:
            owners[topic] = username
        hints = []
        if post["complete"] and "contact_body" in post:
            for line in post["contact_body"].splitlines():
                if len(line) <= 200 and _CHANNEL.fullmatch(line) and line.strip() not in hints:
                    hints.append(line.strip())
        if number != 1 and not hints:
            # Retain attribution and evidence of checked replies without bulk copying their text.
            yield _record("talk_reply", f"{topic}-{number}", dict(
                digest=checksum(post), url=post["url"], username=username, complete=post["complete"],
                source=post["source"], as_of=post["as_of"]), "talk", topic)
        else:
            record = dict(source=post["source"], username=username, post_number=number,
                          url=post["url"], digest=checksum(post), body_available=bool(text),
                          complete=post["complete"], truncated=post["truncated"],
                          as_of=post["as_of"], unverified_hints=hints,
                          thread_complete=post.get("thread_complete") is True)
            kind = "talk_author" if number == 1 else "talk_hint"
            yield _record("board_" + kind if topic in pending else kind,
                          f"{topic}-{number}", record, "talk", topic)
    require(set(owners) == set(authors), "公开提案主帖缺失")
    yield _record("directory", "state", {k: v for k, v in directory.items() if k != "posts"})


def _documents(package, tracked, facts):
    rows, tables = package["rows"], package["tables"]
    require(all(isinstance(t["count"], int) and not isinstance(t["count"], bool) and t["count"] >= 0
                for t in tables))
    for kind in (*ledger_import.PAGES, "transactions", "fund_allocations"):
        primary = [t for t in tables if t["kind"] == kind]
        require(len(primary) == 1 and not primary[0]["parent_id"], "主表重复或缺失")
    topics = {r["ref"].removeprefix("notion/"): r["topic"] for r in facts if r["ref"].startswith("notion/")}
    projects = {r["row_id"] for r in rows if r["kind"] in ledger_import.PAGES}
    pages = _validate_pages(package["pages"], projects)
    def owner(key):
        while pages[key]["kind"] == "child":
            key = pages[key]["parent_id"]
        return topics.get(key, "")
    for t in tables:
        yield _record("table", t["source_id"], t, t["parent_id"])
    for row in rows:
        key = row["row_id"]
        require(isinstance(row["raw"], dict) and key in topics, "缺少历史原始记录")
        yield _record("row", key, row, row["source_id"], topics[key])
    for key, p in pages.items():
        parent = p["parent_id"]
        yield _record(p["kind"], key, p, parent, owner(key))
    attachments = set()
    for item in package["media"]:
        parent, ref = item["parent_id"], item["id"]
        require(parent in pages and ref.startswith("notion-file-block://") and
                ref in encode(pages[parent]["body"]) and ref not in attachments, "附件归属或编号异常")
        data = base64.b64decode(item["data"], validate=True)
        require(data and item["mime"], "附件为空")
        attachments.add(ref)
        yield _record("media", checksum(ref), item, parent, owner(parent))
    refs = set(re.findall(r'notion-file-block://[^"\s)<>\\]+', encode(package["pages"])))
    require(refs == attachments, "存在缺失或未引用的历史附件")
    directory = package["directory"]
    people = package["contacts"]
    progress = {key: p["body"]["row"]["申请人信息"] for key, p in pages.items()
                if p["kind"] == "progress" and p["body"]["row"].get("申请人信息")}
    private_count = 0
    for item in people:
        source, topic = item["body"]["source"], item["topic_id"]
        require(source in {"progress", "directory"} and item["body"].get("value"),
                "联系人缺少来源或原文")
        require(not topic or topic in tracked, "联系人关联了未知主题")
        if source == "progress":
            require(not topic and progress.pop(item["id"], None) == item["body"]["value"],
                    "旧进度表只保留待核的申请人线索")
        else:
            private_count += 1
        yield _record("contact", item["id"], item, source, topic)
    require(not progress, "旧进度表联系人线索缺失")
    state = directory["state"]
    require((state == "talk" and not private_count) or
            (state == "unavailable" and directory["count"] is None and not private_count) or
            (state == "verified" and type(directory["count"]) is int and
             directory["count"] == private_count and private_count > 0 and directory.get("source")),
            "联系人来源未核实或人数不符")
    if state == "talk":
        yield from _contact_rows(directory, tracked)
    else:
        yield _record("directory", "state", directory)
    yield _record("evidence", "chain", package["funds"])


def _manifest(entries):
    return checksum(sorted(entries))


def validate(conn, *, ledger=None):
    """Check both sides of the import and its audit event, even after restore."""
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()
    audits = conn.execute("SELECT target,details_json FROM audit_events WHERE action=?", (ACTION,)).fetchall()
    if not exists and not audits:
        return None
    require(exists and len(audits) == 1, "历史归档或审计记录缺失")
    target, details = audits[0]
    info = json.loads(details)
    ledger = fund_ledger.validate(conn) if ledger is None else ledger
    require(ledger and ledger[0]["id"] == info["ledger"], "历史归档与资金批次不匹配")
    # Keep only compact manifest entries, never all attachments and chain data at once.
    rows = []
    for kind, key, parent, topic, raw, digest in conn.execute(
            "SELECT kind,source_id,parent,topic,payload,digest FROM history_sources_v1"):
        # _record writes exactly the canonical UTF-8 JSON used by checksum().
        # Hash its bytes directly, including duplicate keys or whitespace changes.
        require(isinstance(raw, str) and hashlib.sha256(raw.encode("utf-8")).hexdigest() == digest,
                "历史记录校验失败")
        rows.append((kind, key, parent, topic, digest))
    require(Counter(r[0] for r in rows) == info["counts"] and _manifest(rows) == info["manifest"]
            and checksum(info) == target, "历史清单或来源归属已变化")
    return info


def validate_file(path):
    if not path.exists():
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('audit_events',?)", (TABLE,)).fetchone():
            validate(db)


def import_batch(store, tracking, package, actor, *, rehearsal=False, expected=None):
    """Called with the service stopped, or before the server accepts requests."""
    require(set(package) == {"schema", "tables", "rows", "pages", "contacts", "directory", "media", "funds"}
            and package["schema"] == SCHEMA and package == _without_credentials(package),
            "历史归档格式错误")
    require(rehearsal or package["directory"]["state"] in {"verified", "talk"}, "通讯录未核实，只能在副本演练")
    batch = checksum(package)
    with store.transaction() as conn:
        prior = validate(conn)
        if prior:
            require(prior["batch"] == batch and (not expected or expected == checksum(prior)), "不可覆盖已导入批次，请使用新副本")
            return prior
        require(not fund_ledger.validate(conn), "已有独立资金台账，禁止重建或覆盖")
        tracked = {str(p["topic_id"]): p for p in tracking["projects"]}
        require(tracked and decision_store.read(conn) is not None, "缺少项目或决议基线")
        records = ledger_import.build(conn, tracking, package["rows"], package["tables"])
        funds = package["funds"]
        require(set(funds) == {"capture", "registry", "dispositions"})
        preview = fund_review.prepare(funds["capture"], funds["registry"], tracked,
                                      dispositions=funds["dispositions"])
        fund_review.add_decision_checks(preview, records)
        records.extend(fund_review.sources(preview, funds["registry"], dispositions=funds["dispositions"]))
        rows = list(_documents(package, tracked, records))
        rows.extend(_record("tracking", key, p, topic=key) for key, p in tracked.items())
        rows.append(_record("tracking_meta", "root", {k:v for k,v in tracking.items() if k != "projects"}))
        # Existing task IDs are retained. A contact task is not a directory entry.
        for task in conn.execute("SELECT * FROM tasks WHERE automation_step='contacts'"):
            rows.append(_record("contact_task", str(task["id"]), dict(task), topic=str(task["topic_id"] or "")))
        ledger = fund_ledger.stage(conn, sorted(records, key=lambda x:x["ref"]), actor)
        conn.execute(DDL)
        conn.execute("CREATE INDEX history_topic_v1 ON history_sources_v1(topic,kind)")
        conn.executemany("INSERT INTO history_sources_v1 VALUES(?,?,?,?,?,?)", rows)
        manifest = _manifest((kind, key, parent, topic, digest) for kind, key, parent, topic, _, digest in rows)
        info = dict(batch=batch, manifest=manifest, ledger=ledger, counts=dict(Counter(r[0] for r in rows)),
                    directory=package["directory"]["state"],
                    unassigned=sum(r["kind"] == "project_page" and not r["topic"] for r in records))
        require(not expected or expected == checksum(info), "业务资料与演练结果不符，请重新核对副本")
        Store.audit_in(conn, actor, ACTION, checksum(info), info)
        require(validate(conn) == info)
    return info


def lookup(conn, topic, kind):
    """Private, per-project lookup. The caller controls access to the database."""
    require(re.fullmatch(r"[1-9][0-9]*", topic) and kind in
            {"tracking", "project", "child", "row", "contact_task", "talk_author", "talk_hint",
             "board_talk_author", "board_talk_hint"})
    # The payload digest alone cannot detect a page moved to another topic.
    require(conn.in_transaction, "请在同一只读快照中核对历史归属")
    if validate(conn) is None:
        return
    for raw, digest in conn.execute(
            "SELECT payload,digest FROM history_sources_v1 WHERE topic=? AND kind=? ORDER BY source_id",
            (topic, kind)):
        body = json.loads(raw)
        require(checksum(body) == digest)
        yield body


def main():
    """Explicit one-shot activation. No HTTP endpoint or automatic import on boot."""
    import argparse
    from pathlib import Path
    from . import config, legacy
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--accept", required=True, help="Result digest from tools/migrate_history.py")
    args = parser.parse_args()
    require(re.fullmatch("[a-f0-9]{64}", args.accept) and config.DB_PATH.is_file()
            and not config.NOTION_ENABLED, "必须使用验收过的摘要和已初始化的独立数据库")
    package = read_package(args.package, args.sha256)
    store = Store()
    with store.read_snapshot() as conn:
        decision_store.checked(conn, legacy.read_task_data(config.DATA_PATH).get("meetings", []), history=True)
    tracking = json.loads(config.PROJECT_TRACKING_PATH.read_text(encoding="utf-8-sig"))
    info = import_batch(store, tracking, package, "history-migration", expected=args.accept)
    print(encode(info))


if __name__ == "__main__":
    main()
