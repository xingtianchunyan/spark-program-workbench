"""T43. Compare lifecycle events and stages, without keeping a second readable history.

Freeze dependencies once per transaction, alongside project_lifecycle.Catalog.
Only the launcher owns these digests. No network, business write or new stage rules.
"""
from collections import Counter, defaultdict
import re

from . import payment_guard, project_lifecycle as lifecycle, project_tracking
from .storage import checksum


def _topic(value):
    if not isinstance(value, str) or not lifecycle.TOPIC.fullmatch(value):
        raise ValueError("无效的项目归属")
    return value


def _check_events(topic, events):
    ids, posts, versions = set(), {}, []
    for item in events:
        kind, key, floor = item["kind"], item["id"], item.get("floor")
        if (not re.fullmatch(rf"(?:project|reviews)/{topic}/{re.escape(kind)}/[0-9a-f]{{24}}", key)
                or key in ids):
            raise ValueError("时间线事件重复或归属错误")
        ids.add(key)
        if "url" in item and item["url"] != f"{lifecycle.TALK}{topic}/{floor}":
            raise ValueError("时间线来源链接与主题、楼层不符")
        if kind not in ("proposal", "post", "post_revision"):
            continue
        if type(floor) is not int or floor < 1 or not lifecycle.VERSION.fullmatch(item["version"]):
            raise ValueError("时间线原文版本缺失")
        if kind == "post_revision":
            versions.append(item)
            natural = [str(floor), item["version"]]
        else:
            if floor in posts or (floor == 1) != (kind == "proposal"):
                raise ValueError("时间线楼层重复或错误")
            posts[floor] = item
            natural = floor
        if key != f"project/{topic}/{kind}/" + checksum(natural)[:24]:
            raise ValueError("原文楼层或修订与事件不一致")
    owned = [p["post_id"] for p in posts.values() if p["source"] == "forum_intake"]
    if len(owned) != len(set(owned)) or any(type(pid) is not int or pid <= 0 for pid in owned):
        raise ValueError("帖子编号重复或错误")
    for row in versions:
        current = posts.get(row["floor"], {})
        if (current.get("source") != "forum_intake" or current["post_id"] != row["post_id"]
                or current["version"] == row["version"]):
            raise ValueError("原文版本与当前可见帖子不对应")
    for item in events:
        links = item.get("related", ())
        if len(links) != len(set(links)) or item["id"] in links or not set(links) <= ids:
            raise ValueError("时间线关联错绑或缺失")


def project(data):
    """A new observation alone must not count as a new business result.

    Compare the actual source revision, edits, prior observation times and
    all links. Only the current collection clock is accounted for by T40.
    """
    topic = _topic(data["topic_id"])
    events = data["events"]
    if (data["schema"] != "spark.project.lifecycle.v1" or data["proposal_url"] != lifecycle.TALK + topic + "/1"
            or data["revision"] != checksum({k: v for k, v in data.items() if k != "revision"})
            or data["counts"] != dict(Counter(e["kind"] for e in events))):
        raise ValueError("项目档案版本或事件数量不一致")
    _check_events(topic, events)
    timeline = {}
    for item in events:
        row = dict(item)
        if item["kind"] in ("proposal", "post"):
            row.pop("observed_at", None)
        timeline[checksum(["event", topic, item["id"]])] = checksum(row)
    header = {k: data[k] for k in ("schema", "topic_id", "name", "proposal_url", "history", "contact",
                                    "ledger", "counts")}
    header["forum"] = {k: v for k, v in data["forum"].items() if k != "observed_at"}
    header["order"] = [item["id"] for item in events]
    timeline[checksum(["catalog", topic])] = checksum(header)
    stage = {k: data[k] for k in ("stage", "stage_check", "board_stage", "tracked_stage", "warnings")}
    return dict(timeline=timeline, stage={checksum(["stage", topic]): checksum(stage)})


def _projects(tracking):
    seen = set()
    for row in tracking.get("projects", ()):
        topic = _topic(str(row["topic_id"]))
        if topic in seen:
            raise ValueError("重复的项目跟踪编号")
        seen.add(topic)
        yield topic, row


def corrections(tracking):
    """Compare original manual fields, including explicit clears not shown in Catalog."""
    fields = ("funding_overrides", "funding_log", "date_reviews", "date_review_log", "manual_update_weekdays")
    return {t: {checksum(["correction", t, k]): checksum(row[k]) for k in fields if k in row}
            for t, row in _projects(tracking)}


def dependencies(conn, tracking, board, meetings):
    """Build one dependency fingerprint per topic for the current read transaction.

    Imported manifests, identity bindings, calendars, meeting records and
    published draft evidence may cross project boundaries. A change to any
    shared input invalidates the batch. Never read secrets or login sessions.
    """
    if not conn.in_transaction:
        raise ValueError("需要固定的业务快照")
    parts = defaultdict(list)
    shared = [checksum(["lifecycle-inputs.v1", meetings, tracking.get("import_errors")])]
    for topic, row in _projects(tracking):
        parts[topic].append(checksum(["tracking", row]))
    fallback = set()
    if board:
        posts, stages = project_tracking._board_posts(board)
        fallback.update(posts)
        cached = board.get("topic_text_cache") or {}
        for topic in posts.keys() | stages.keys() | cached.keys():
            parts[str(topic)].append(checksum(["board", posts.get(topic), stages.get(topic), cached.get(topic)]))

    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("projects", "meeting_opinions", "agenda_rounds", "async_minutes", "tasks", "applicant_floors"):
        if table in tables:
            for row in conn.execute(f"SELECT topic_id,* FROM {table}"):
                parts[str(row[0])].append(checksum([table, tuple(row)]))
    for table in ("users", "review_drafts", "review_draft_archive", "review_draft_comments",
                  "review_draft_reviews", "review_draft_versions", "history_sources_v1",
                  "fund_sources_v1", "fund_events_v1", "audit_events"):
        if table not in tables:
            continue
        columns = "username,forum_username,enabled" if table == "users" else "*"
        where = " WHERE action GLOB 'fund_ledger_*' OR action='history_import_v1'" if table == "audit_events" else ""
        shared.append(checksum([table, sorted(checksum(tuple(r)) for r in
                                       conn.execute(f"SELECT {columns} FROM {table}{where}"))]))
    for key, raw in conn.execute("SELECT key,value FROM meta ORDER BY key"):
        name, *fields = key.split(":")
        if key == "mcp_board" or name in ("committee_event", "committee_continuation", "weekly_roster"):
            shared.append(checksum([key, raw]))
        elif name in ("forum_intake", "forum_prior", "review_fetch_failure", "panel_posts", "mcp_thread",
                      "execution_snapshot", "execution_history", "review_refs"):
            if not fields:
                raise ValueError("缺少来源归属")
            parts[fields[0]].append(checksum([key, raw]))
            if name in ("forum_intake", "mcp_thread"):
                fallback.discard(fields[0])
        elif name in ("review_matters", "review_pair", "pre_review_decision"):
            parts[fields[-1]].append(checksum([key, raw]))
    for topic in fallback:
        # mcp_history includes the board clock in fallback post versions.
        parts[topic].append(checksum(["board_fallback", board.get("last_update")]))
    # A changed recipient post can affect the ledger warning on *other*
    # linked topics. Recheck those topics, without sharing their event IDs.
    groups = defaultdict(list)
    for topic, values in parts.items():
        groups[payment_guard.round_id(topic)].append(checksum([topic, sorted(values)]))
    common = checksum(shared)
    return lambda topic: checksum([common, _topic(topic), sorted(groups.get(payment_guard.round_id(topic), ()))])


def inputs(conn, topic, tracking, board, meetings):
    return dependencies(conn, tracking, board, meetings)(topic)
