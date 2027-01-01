"""Offline T39 business preservation check. Only aggregate counts and digests leave memory."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from tools import check_upgrade, source_archive

_TABLES = {
    "projects", "tasks", "audit_events", "async_minutes", "agenda_rounds", "meeting_opinions",
    "review_drafts", "review_draft_comments", "review_draft_reviews", "review_draft_versions",
    "review_draft_archive", "pre_review_task_archive", "applicant_floors", "meta",
    "history_sources_v1", "fund_sources_v1", "fund_events_v1",
}
_REQUIRED = {"projects", "tasks", "audit_events", "agenda_rounds", "meeting_opinions", "review_drafts", "meta"}
_META = ("execution_snapshot:", "execution_history:", "review_pair:", "review_matters:",
         "review_refs:", "review_thread_basis:", "review_thread_versions:", "panel_posts:", "mcp_thread:",
         "forum_intake:", "forum_prior:", "review_fetch_failure:", "committee_event:",
         "committee_continuation:", "pre_review_decision:", "minutes_saved:", "weekly_roster:",
         "review_question_marks:", "execution_settings:", "record_done:",
         "decision_head:", "decision_doc:", "decision_revision:", "pending_response:", "panel_agenda:")
_UNKNOWN = "两者无法判断"


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                             allow_nan=False).encode()).hexdigest()


def _files(folder):
    check_upgrade._check_files(folder)
    return {name: sha256((folder / name).read_bytes()).hexdigest()
            for name in (check_upgrade.DB, *check_upgrade.FILES)}


def _copy(source, target):
    """Copy business values only. Never execute input DDL, triggers, or copy auth tables."""
    tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")} & _TABLES
    if not _REQUIRED <= tables or len(tables & {"fund_sources_v1", "fund_events_v1"}) == 1:
        raise ValueError("业务表不完整")
    result = {}
    for name in sorted(tables):
        info = list(source.execute(f'PRAGMA table_info("{name}")'))
        columns = [r[1] for r in info]
        primary = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
        if not primary or not all(re.fullmatch(r"[a-zA-Z_]\w*", key) for key in columns):
            raise ValueError("业务表缺少稳定标识")
        names = ",".join(f'"{k}"' for k in columns)
        pk = ",".join(f'"{k}"' for k in primary)
        target.execute(f'CREATE TABLE "{name}" ({names}, PRIMARY KEY ({pk}))')
        values = ",".join("?" for _ in columns)
        query = f'SELECT {names} FROM "{name}"'
        args = ()
        if name == "meta":
            query += " WHERE key='panel_agenda' OR " + " OR ".join("key GLOB ?" for _ in _META)
            args = tuple(prefix + "*" for prefix in _META)
        target.executemany(f'INSERT INTO "{name}" VALUES ({values})', source.execute(query, args))
        result[name] = primary
    return result


def _put(result, scope, key, value):
    records = result.setdefault(scope, {})
    token = _digest([scope, key])
    if token in records:
        raise ValueError("业务自然键重复，不能自动合并")
    records[token] = _digest(value)


def _inventory(conn, tables, json_data):
    """Use the original key, including round and output where available. Never match by title."""
    result = {}
    for name, keys in tables.items():
        result[name] = {}
        for row in conn.execute(f'SELECT * FROM "{name}"'):
            _put(result, name, [row[k] for k in keys], dict(row))
    for project in json_data["projects"]:
        topic = str(project["topic_id"])
        _put(result, "tracking", topic, project)
        for k in ("funding_overrides", "date_reviews", "date_review_log", "manual_update_weekdays"):
            if project.get(k):
                _put(result, "corrections", [topic, k], project[k])
        for floor, note in (project.get("funding_notices") or {}).items():
            _put(result, "funding_notices", [topic, floor], note)
        for pos, payment in enumerate((project.get("payout_report") or {}).get("payments", [])):
            _put(result, "payouts", [topic, pos], payment)
    for pos, meeting in enumerate(json_data["meetings"]):
        key = meeting.get("id") or ["position", pos]
        _put(result, "minutes", key, meeting)
        for index, decision in enumerate(meeting.get("resolutions", [])):
            _put(result, "decisions", [key, index], decision)
            if decision.get("settlement_tx"):
                _put(result, "settlements", [key, index], decision)
    for index, task in enumerate(json_data["tasks"]):
        _put(result, "legacy_tasks", index, task)
    return result


def _review(rows):
    from spark_web import evidence_reviews
    out = {}
    for key, row in rows.items():
        _put(out, "review", key, evidence_reviews.common(row))
    return out.get("review", {})


def _summary(rows, differences, old, new):
    counts = dict(rounds=0, opinions=0, matters=0, missing_personal_version=0, pending_round=0)
    for key, row in rows.items():
        kind = row["kind"]
        if kind in ("opinion", "round", "matter"):
            counts[kind + "s"] += 1
        if kind != "opinion":
            continue
        reasons = []
        if not row.get("material_version"):
            counts["missing_personal_version"] += 1
            reasons.append("原个人材料版本待核实")
        if not row.get("related"):
            counts["pending_round"] += 1
            reasons.append("原轮次或跨周归属待核实")
        token = _digest(["review", key])
        if reasons and old[token] == new.get(token):
            # Missing evidence already absent on both sides is not a newly dropped row.
            value = _digest(old[token])
            differences.append(dict(category=_UNKNOWN, scope="review", key=_digest(token),
                                    before=value, after=value, reason="，".join(reasons)))
    return counts


def _compare(old, new):
    from tools.check_evidence_parallel import classify
    differences = []
    for scope in sorted(old.keys() | new.keys()):
        result = classify(scope, old.get(scope, {}), new.get(scope, {}))
        differences.extend(result["differences"])
    return differences


def _replay(db, rows):
    """Exercise rollback and idempotent re-insertion in the disposable digest store."""
    db.execute("CREATE TABLE manifest (scope, key, digest, PRIMARY KEY(scope,key))")
    data = [(scope, k, d) for scope, group in rows.items() for k, d in group.items()]
    insert = "INSERT INTO manifest VALUES (?,?,?) ON CONFLICT(scope,key) DO NOTHING"
    db.executemany(insert, data[:max(1, len(data)//2)])
    db.rollback()
    if db.execute("SELECT count(*) FROM manifest").fetchone()[0]:
        raise ValueError("中断后残留部分写入")
    for _ in range(2):
        with db:
            db.executemany(insert, data)
        actual = {scope: {} for scope in rows}
        for scope, k, d in db.execute("SELECT * FROM manifest"):
            actual[scope][k] = d
        if actual != rows:
            raise ValueError("重放后摘要不一致")
    return actual


def verify(backup: Path, topics: list[str]) -> dict:
    """Compare old and new business rows against one frozen, checkpointed state backup."""
    from spark_web import evidence_reviews
    folder = source_archive.private_path(backup)
    before = _files(folder)
    tracking = source_archive.decode((folder / "project_tracking.json").read_bytes())
    tasks = source_archive.decode((folder / "spark_task_data.json").read_bytes())
    # Select only local business arrays. Neither .env nor legacy connection settings are loaded.
    selections = dict(projects=tracking["projects"], meetings=tasks["meetings"], tasks=tasks["tasks"])
    uri = (folder / check_upgrade.DB).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(":memory:")) as old, \
            closing(sqlite3.connect(":memory:")) as new:
        for conn in (source, old, new):
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA trusted_schema=OFF")
        source.execute("PRAGMA query_only=ON")
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("业务数据库损坏")
        with old, new:
            tables = _copy(source, old)
            _copy(source, new)
            new.execute("CREATE TABLE snapshot(key PRIMARY KEY, value)")
            new.executemany("INSERT INTO snapshot VALUES (?,?)",
                            ((k, json.dumps(v, allow_nan=False)) for k, v in selections.items()))
        old.execute("PRAGMA query_only=ON")
        new.execute("PRAGMA query_only=ON")
        scope = set(map(str, topics)) | {str(p["topic_id"]) for p in selections["projects"]}
        for table in ("meeting_opinions", "agenda_rounds"):
            scope.update(str(row[0]) for row in old.execute(f"SELECT DISTINCT topic_id FROM {table}"))
        for key, in old.execute("SELECT key FROM meta"):
            if key.startswith("execution_snapshot:"):
                scope.add(key.split(":")[1])
            if key.startswith("review_matters:"):
                scope.add(key.split(":")[-1])
        ids = sorted(scope)
        baseline = _inventory(old, tables, selections)
        projected = _inventory(new, tables, {k: json.loads(v) for k, v in new.execute("SELECT * FROM snapshot")})
        legacy = evidence_reviews.legacy(old, ids)
        current = evidence_reviews.project(new, ids)
        baseline["review"] = _review(legacy)
        projected["review"] = _review(current)
    with closing(sqlite3.connect(":memory:")) as staging:
        restored = _replay(staging, projected)
    differences = _compare(baseline, restored)
    same = not differences
    summary = _summary(legacy, differences, baseline["review"], restored["review"])
    if before != _files(folder):
        raise ValueError("输入在核对期间发生变化")
    return dict(counts={k: len(v) for k, v in baseline.items()}, review_summary=summary,
                differences=differences, preserved=same, digest=_digest(baseline),
                projected_digest=_digest(restored), rollback=True, replay=True)
