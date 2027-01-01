"""Rebuildable committee timeline. Exact topic ownership, no data migration on GET."""
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
import json
import re
from urllib.parse import parse_qsl

from . import (business_records, forum_intake, fund_ledger, history_query, history_store,
               legacy, lifecycle_reviews, mcp_history, mcp_tools, project_tracking, weekly_minutes)
from .storage import checksum, PRE_REVIEW_META_PREFIX

TOPIC = re.compile("[1-9][0-9]{0,14}")
VERSION = re.compile("[a-f0-9]{64}")
BEIJING = timezone(timedelta(hours=8))
LABELS = {"pre_review": "预审", "submitted": "已提交", "pending": "待补件",
          "in_progress": "在研", "completion": "已完成", "rejection": "已拒绝", "closure": "已关闭"}
TALK = "https://talk.nervos.org/t/"


class Unknown(LookupError):
    pass


def query(conn, raw):
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True, max_num_fields=2, errors="strict")
        args = dict(pairs)
        if (len(raw) > 180 or len(args) != len(pairs) or set(args) - {"topic_id", "revision"}
                or not TOPIC.fullmatch(args.get("topic_id", ""))
                or ("revision" in args and not VERSION.fullmatch(args["revision"]))):
            raise ValueError
    except ValueError:
        raise history_query.Invalid("请指定有效的项目主题号和版本") from None
    item = build(conn, args["topic_id"])
    if args.get("revision", item["revision"]) != item["revision"]:
        raise history_query.Conflict("项目档案已变化，请重新读取")
    return item


def _date(at):
    if isinstance(at, str) and re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ][0-9:.+Z-]+)?", at):
        try:
            ts = datetime.fromisoformat(at.replace("Z", "+00:00"))
            return ts if ts.tzinfo else ts.replace(tzinfo=BEIJING)
        except ValueError:
            pass
    return None


def _stage(value):
    return LABELS.get(str(value).lower().replace("-", "_"), "")


def _event(topic, kind, key, source, title, detail="", *, at="", **attrs):
    return dict(id=f"project/{topic}/{kind}/" + checksum(key)[:24], kind=kind, source=source,
                title=title, detail=detail, at=at if _date(at) else "", **attrs)


def _check_post(post):
    if not isinstance(post, dict) or post.get("revision") != checksum({k: v for k, v in post.items() if k != "revision"}):
        raise ValueError("原帖版本与归档内容不一致")


def _posts(conn, topic, warnings):
    """Never substitute a stored previous body for currently withheld content."""
    latest = forum_intake.read(conn, topic)
    failed = conn.execute("SELECT 1 FROM meta WHERE key=?", (forum_intake.REVIEW_FAILURE + topic,)).fetchone()
    if failed:
        warnings.append("最近采集未通过校验，以下为最后可核实的材料。")
    rows, blocked = [], set()
    if latest:
        if latest["topic_id"] != topic:
            raise ValueError("主题归属异常")
        posts = latest["posts"]
        forum_intake.validate_snapshot(latest)
        if latest.get("gaps"):
            warnings.append("公开索引已核对，存在未公开返回的楼号，未推断其内容或删除原因。")
        observed = latest["observed_at"]
        for n, post in posts.items():
            _check_post(post)
            floor = int(n)
            if post["restricted"]:
                blocked.add(floor)
                continue
            rows.append(_event(topic, "proposal" if floor == 1 else "post", floor, "forum_intake",
                               "提案原帖" if floor == 1 else "论坛跟帖", at=post["created_at"], floor=floor,
                               actor=mcp_tools.clean(post["username"]), version=post["revision"],
                               post_id=post["post_id"], updated_at=post["updated_at"], observed_at=observed))
        for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
                                     (f"forum_prior:{topic}:*",)):
            _, _, n, digest = key.split(":")
            original = json.loads(raw)
            old = original["post"]
            _check_post(old)
            if int(n) in blocked or old["restricted"]:
                continue
            if old["post_id"] != posts[n]["post_id"] or old["revision"] != digest:
                raise ValueError("原文版本归属异常")
            rows.append(_event(topic, "post_revision", [n, digest], "forum_prior", "原楼历史版本",
                               "保留原依据", at=old["updated_at"], observed_at=original["observed_at"],
                               post_id=old["post_id"], floor=int(n), version=digest))
        if blocked:
            warnings.append("含不可见楼层，不展示原文和历史内容。")
        complete = not blocked and not failed
    else:
        meta, snapshot = mcp_history.load(conn, topic)
        observed = meta["as_of"]
        complete = meta["complete"] and not meta["stale"] and not failed
        if meta.get("warning"):
            warnings.append(meta["warning"])
        for n, post in snapshot.items():
            rows.append(_event(topic, "proposal" if n == 1 else "post", n, meta["source"],
                               "提案原帖" if n == 1 else "论坛跟帖", at=post["at"], floor=n,
                               version=post["version"], observed_at=observed, updated_at=post["updated_at"]))
    summary = dict(complete=complete, observed_at=observed, restricted=len(blocked))
    if latest.get("gaps"):
        summary.update(gaps=latest["gaps"], highest=latest["highest"], visible_count=latest["visible_count"])
    return rows, summary, blocked


def _evidence(conn, tid, records, audit, events):
    """Only posted receipts have accounting meaning. Preserve voids and stale evidence."""
    snapshot = fund_ledger.snapshot(conn, tid)
    decisions = defaultdict(list)
    for event in events:
        if event["kind"] == "decision":
            decisions[event.get("meeting_key"), event.get("row_digest")].append(event["id"])
    approvals = {}
    for row in snapshot["approvals"]:
        ref = row["ref"]
        if ref not in records:
            continue  # another topic in a shared funding round
        body = records[ref]["body"]
        ids = decisions[checksum(body["meeting_id"]), body["row_digest"]]
        linked = row["current"] and len(ids) == 1
        event = _event(tid, "approval", ref, "fund_sources_v1", "拨款决议依据",
                       str(row["amount"]) + " CKB", week=row["week"], round=row["round"],
                       related=ids if linked else [], warning="" if linked else "决议版本待核实")
        approvals[ref] = event["id"]
        events.append(event)
    active = {p["id"]: p for p in snapshot["proofs"]}
    voids = {v["body"]["target"]: v for v in audit if v["action"] == "void"}
    names = {"funding": "项目多签转入", "refund": "退回主钱包", "payout": "实际发放"}
    for entry in audit:
        data = entry["body"]
        if entry["action"] != "receipt" or data["topic"] != tid:
            continue
        uid = entry["id"]
        proof = data["proof"]
        linked = approvals.get(data["decision_ref"])
        warning = ("已撤销" if uid in voids else "依据待核实" if
                   not linked or active.get(uid, {}).get("stale", True) else "")
        event = _event(tid, "proof", uid, "fund_events_v1", names[proof["kind"]],
                       str(proof["amount"]) + " " + proof["asset"], warning=warning, at=entry["at"],
                       tx=proof["tx_hash"], output=proof["output_index"], category=proof["kind"],
                       related=[linked] if linked else [])
        events.append(event)
        if uid in voids:
            events.append(_event(tid, "void", uid, "fund_events_v1", "凭证已撤销",
                                 "保留原记录，不计入已付", at=voids[uid]["at"], related=[event["id"]]))
    # A report and a notice may reference the same transaction output. Keep
    # distinct mentions, but group by network + outpoint only when known.
    refs = defaultdict(list)
    for ref, item in records.items():
        if item["kind"] in ("notice_output", "archive_output"):
            data = item["body"]
            key = (data["network"], data["tx"], data["index"]) if data["index"] is not None else (ref,)
            refs[key].append(data)
    for key, group in refs.items():
        first = group[0]
        floors = sorted({r["floor"] for r in group if str(r.get("talk_topic", tid)) == tid
                         and type(r.get("floor")) is int and r["floor"] > 0})
        matched = all(r.get("matched") and (r["asset"], r["amount"]) == (first["asset"], first["amount"])
                      for r in group)
        events.append(_event(tid, "reference", key, "fund_sources_v1", "历史交易引用",
                             "、".join(f"第 {n} 楼" for n in floors) or "历史凭证",
                             tx=first["tx"], output=first["index"], references=len(group),
                             warning="来源已核对，不重复计入发放" if matched else "历史依据待核实",
                             **({"floor": floors[0]} if floors else {})))
    return dict(state=snapshot["state"], group=snapshot["group"], revision=snapshot["revision"],
                review=snapshot["review"], scope="funding_round")


class Catalog:
    """One read transaction, one version of each source, reusable during restore checks."""
    def __init__(self, conn, *, tracking=None):
        if not conn.in_transaction:
            raise ValueError("必须使用事务快照")
        self.conn = conn
        self.meetings = legacy.decision_meetings(conn)
        self.active = weekly_minutes.by_week(conn)
        from .stage_consistency import Checks
        board = legacy.load_cache() or {}
        self.checks = Checks(conn, self.meetings, project_tracking._board_posts(board)[1] if board else {},
                             active=self.active)
        self.projects = {t: (name, stage) for t, name, stage in conn.execute(
            "SELECT topic_id,title,lifecycle FROM projects")}
        source = project_tracking.load() if tracking is None else tracking
        self.tracking = {str(r["topic_id"]): r for r in source.get("projects", [])}
        if len(self.tracking) != len(source.get("projects", [])):
            raise ValueError("项目跟踪编号重复")
        self.tracking_error = bool(source.get("import_errors"))
        self.ledger = fund_ledger.validate(conn)
        self.history = history_store.validate(conn, ledger=self.ledger)
        self.archives, self.facts, self.original = {}, defaultdict(dict), {}
        if self.history:
            archived, _ = history_query._projects(conn, "", "all")
            self.archives = {r["topic_id"]: r for r in archived}
            self.original = {topic: json.loads(raw) for topic, raw in conn.execute(
                "SELECT topic,payload FROM history_sources_v1 WHERE kind='tracking'")}
        if self.ledger:
            for r in fund_ledger.facts(conn):
                if r["topic"]:
                    self.facts[r["topic"]][r["ref"]] = r
            for event in self.ledger:
                event["at"] = conn.execute("SELECT created_at FROM audit_events WHERE id=?",
                                           (event["audit_id"],)).fetchone()[0]
        self.known = set(self.tracking) | set(self.projects) | set(self.archives) | set(self.facts)
        tables = ["agenda_rounds", "meeting_opinions", "async_minutes", "review_drafts"]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_draft_archive'").fetchone():
            tables.append("review_draft_archive")
        for table in tables:
            self.known.update(r[0] for r in conn.execute(f"SELECT DISTINCT topic_id FROM {table}"))
        for meeting in self.meetings:
            self.known.update(business_records.meeting_topic(r) for r in meeting.get("resolutions", []))
        for key, in conn.execute("SELECT key FROM meta WHERE key LIKE '%:%'"):
            if key.startswith("execution_snapshot:"):
                self.known.add(key.split(":")[1])
            if key.startswith(("forum_intake:", "mcp_thread:", "review_matters:", PRE_REVIEW_META_PREFIX)):
                self.known.add(key.split(":")[-1])

    def topics(self):
        return sorted((t for t in self.known if isinstance(t, str) and TOPIC.fullmatch(t)), key=int)

    def build(self, topic):
        if not self.conn.in_transaction:
            raise ValueError("档案事务已结束")
        if not isinstance(topic, str) or not TOPIC.fullmatch(topic) or topic not in self.known:
            raise Unknown("未找到该项目档案")
        name, stage = self.projects.get(topic, ("", ""))
        original = self.original.get(topic, {})
        row = self.tracking.get(topic, original)
        stage, tracked = _stage(stage), _stage(row.get("current_status"))
        warnings = []
        if self.tracking_error:
            warnings.append("项目跟踪资料存在读取异常，请核对来源。")
        check = self.checks.check(topic, row)
        warnings.extend(check["reasons"])
        events, forum, blocked = _posts(self.conn, topic, warnings)
        events.extend(lifecycle_reviews.events(self.conn, topic, meetings=self.meetings, active=self.active))
        stages = {}
        for key, source in (("history_sources_v1", original), ("project_tracking", row)):
            for item in source.get("stages") or []:
                floor = item.get("post_number")
                label = _stage(item.get("status")) or "历史阶段待核实"
                at = item.get("date") or ""
                entry = _event(topic, "stage", [floor, label, at], key, "阶段记录", label, at=at,
                               warning="存在更正或条件，待核对" if item.get("disputed") or item.get("conditional") else "")
                if type(floor) is int and floor > 0:
                    entry["floor"] = floor
                stages[entry["id"]] = entry
        events.extend(stages.values())
        archive = self.archives.get(topic, {})
        history = {k: archive.get(k) for k in ("project_pages", "child_pages", "attachments")}
        history["state"] = "ready" if archive else "unassigned" if self.history else "not_imported"
        if archive:
            events.append(_event(topic, "history", topic, "history_sources_v1", "历史资料",
                                 f'{archive["project_pages"]} 个项目页 · {archive["child_pages"]} 个子页 · {archive["attachments"]} 个附件'))
        contact = archive.get("contact") or dict(state="unknown", complete=False, hint_count=None, source_floors=[])
        ledger = _evidence(self.conn, topic, self.facts.get(topic, {}), self.ledger, events)
        by_floor = {e["floor"]: e["id"] for e in events if e["kind"] in ("post", "proposal")}
        revised = {e["floor"] for e in events if e["kind"] == "post_revision"}
        for event in events:
            floor = event.get("floor")
            # A floor URL is a location, not proof of the version a member saw.
            if floor in by_floor and floor not in revised and event["id"] != by_floor[floor]:
                event["related"] = list(dict.fromkeys([*event.get("related", []), by_floor[floor]]))
            if floor and floor not in blocked:
                event["url"] = f"{TALK}{topic}/{floor}"
        ids = {e["id"] for e in events}
        if len(ids) != len(events) or any(not set(e.get("related", [])) <= ids for e in events):
            raise ValueError("档案关联缺失或重复")
        events.sort(key=lambda e: (_date(e["at"]) or datetime.min.replace(tzinfo=timezone.utc), e["id"]), reverse=True)
        data = dict(schema="spark.project.lifecycle.v1", topic_id=topic, proposal_url=TALK + topic + "/1",
                    name=history_query._title(mcp_tools.clean(row.get("name") or name)) or "#" + topic,
                    stage=check["effective"] if check["related"] else _stage(check["effective"]) or "待核实",
                    stage_check=check, board_stage=_stage(check["board"]) or stage, tracked_stage=tracked,
                    forum=forum, history=history, contact=contact, ledger=ledger, events=events,
                    counts=dict(Counter(e["kind"] for e in events)), warnings=warnings)
        data["revision"] = checksum(data)
        return data


def topics(conn):
    return Catalog(conn).topics()


def build(conn, topic):
    return Catalog(conn).build(topic)
