"""Committee-only project history, projected inside the caller's read transaction.

Keep source rows intact. A decision, a vote, a reply, a grant notice and a draft
approval are different events. No free-form body, private note, basis JSON,
account ID, link supplied by a user or audit payload goes into this view.
"""
from collections import Counter, defaultdict
from datetime import datetime
import json
import re

from . import (agenda_rounds, business_records, execution_decisions, forum_intake, legacy,
               meeting_agenda, meeting_drafts, notice_scope, review_materials,
               review_matters, review_publication, weekly_minutes)
from .storage import checksum, PRE_REVIEW_META_PREFIX

_ACTORS = meeting_agenda.VOTING_MEMBERS | {"xingtianchunyan"}
_CHOICES = (set(meeting_agenda.OPINION_GROUP) | execution_decisions.FUNDING |
            {item for choices in review_matters.CHOICES.values() for item in choices} |
            {"有条件通过", "反馈", "完成", "关闭", "待定论", "因超时关停", "直接上会", "建议优化", "直接拒绝"})
_PHASE = {"in_progress": "在研", "pending": "待补件", "submitted": "新提案", "pre_review": "预审"}


def _date(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:[ T][0-9:.+Z-]+)?", value):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return value
        except ValueError:
            pass
    return ""


def _number(value):
    return int(value) if re.fullmatch("[1-9][0-9]{0,8}", str(value)) else None


def _json(raw):
    try:
        data = json.loads(raw or "{}")
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError, RecursionError):
        return {}


def _choice(value):
    return value if isinstance(value, str) and value in _CHOICES else "原记录待核对"


def _opinions(saved):
    """Keep the original choices when a later edit replaced an active ballot."""
    rows = []
    for item in saved.get("items") or ():
        name = item.get("username") if isinstance(item, dict) else None
        if isinstance(name, str) and name in _ACTORS:
            vote = item.get("decision") if name in meeting_agenda.VOTING_MEMBERS else ""
            rows.append(dict(actor=name, at=_date(item.get("updated_at")), decision=_choice(vote) if vote else ""))
    return rows


class _History:
    def __init__(self, conn, topic):
        self.conn, self.topic = conn, topic
        self.rows = {}
        self.rounds = {}
        self.ballots = {}
        self.decisions = defaultdict(list)
        self.pre = {}
        self.bindings = None

    def reviewer(self, login):
        # Draft annotations store a local login. A matching screen name alone
        # does not prove who submitted one, even when it resembles a Talk name.
        if self.bindings is None:
            accounts = [(name, (talk or "").strip().removeprefix("@").casefold(), enabled)
                        for name, talk, enabled in self.conn.execute("SELECT username,forum_username,enabled FROM users")]
            counts = Counter(talk for _, talk, _ in accounts)
            self.bindings = {name: talk for name, talk, enabled in accounts
                             if enabled and counts[talk] == 1 and talk in _ACTORS}
        actor = self.bindings.get(login)
        return {"actor": actor} if actor else {"warning": "账号与委员绑定待核实"}

    def add(self, kind, key, source, title, detail, *, at="", week="", actor="", floor=None,
            number="", version="", related=(), warning="", **fields):
        uid = f"reviews/{self.topic}/{kind}/" + checksum(key)[:24]
        if uid in self.rows:
            raise ValueError("项目历史记录标识重复，请核对原始数据")
        event = dict(id=uid, kind=kind, source=source, title=title, detail=detail, at=_date(at),
                     related=list(dict.fromkeys(r for r in related if r)), **fields)
        if _date(week) and len(week) == 10:
            event["week"] = week
        if isinstance(actor, str) and actor in _ACTORS:
            event["actor"] = actor
        if _number(floor):
            event["floor"] = int(floor)
        if _number(number):
            event["round"] = str(number)
        if isinstance(version, str) and re.fullmatch("[0-9a-f]{64}", version):
            event["material_version"] = version
        if warning:
            event["warning"] = warning
        self.rows[uid] = event
        return uid

    def primary(self):
        conn, topic = self.conn, self.topic
        physical = {(r["week"], r["username"], r["updated_at"]): dict(r)
                    for r in conn.execute("SELECT * FROM meeting_opinions WHERE topic_id=?", (topic,))}
        for week, raw in conn.execute("SELECT week,data FROM agenda_rounds WHERE topic_id=? ORDER BY week", (topic,)):
            info = json.loads(raw)
            current, votes, _ = agenda_rounds.context(conn, topic, week, info)
            suspended = review_materials.suspended(conn, topic, week)
            for seat in [*current.get("past", ()), current]:
                past = seat is not current
                n = str(seat["number"])
                label = _PHASE.get(seat.get("bucket"), "评审")
                title = "评审轮次归档" if past else "评审轮次"
                rid = self.add("round", [week, n], "agenda_rounds", title, label, week=week, number=n,
                               at=seat.get("ended" if past else "since"), floor=seat.get("floor"), historical=past)
                self.rounds[week, n] = rid
                items = seat.get("items", []) if past else votes
                links = []
                for item in items:
                    original = item.get("origin_week") or item.get("submitted_week") or week
                    if original != week:
                        continue  # Cross-week projection, not an additional submission.
                    name, at = item["username"], item["updated_at"]
                    physical.pop((week, name, at), None)
                    basis = seat.get("opinion_bases", {}).get(name) or {}
                    links.append(self.opinion(item, week, n, rid, basis, past, suspended and not past))
                snapshot = meeting_agenda.opinion_snapshot(week, items)
                if snapshot and links:
                    key = (week, snapshot["fingerprint"])
                    self.ballots[key] = [] if key in self.ballots else links
        for (week, name, at), item in physical.items():
            # A legacy or reconciled source ballot may not own a current seat.
            self.opinion(item, week, "", None, {}, True, False)

    def opinion(self, item, week, number, rid, basis, past, suspended):
        actor, at = item["username"], item["updated_at"]
        choice = _choice(item["decision"]) if item.get("decision") else ""
        warning = []
        if not rid:
            warning.append("原轮次或跨周归属待核实")
        if not basis.get("version"):
            warning.append("原评审材料待核实")
        if suspended:
            warning.append("材料有变化，待本人复核")
        return self.add("opinion", [week, number, actor, at], "agenda_rounds" if past and rid else "meeting_opinions",
                        "历史委员意见" if past else "委员意见", choice or "仅留言", week=week, number=number,
                        actor=actor, at=at, floor=basis.get("request_floor") or basis.get("floor"),
                        version=basis.get("version"), related=[rid], historical=past, decision=choice,
                        warning="，".join(warning))

    def matters(self):
        conn, topic = self.conn, self.topic
        issued = {}
        for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
                                     (review_matters.PREFIX+"????-??-??:"+topic,)):
            week = key.split(":")[1]
            data = json.loads(raw)
            floors = review_matters._evidence(conn, topic, agenda_rounds.read(conn, topic, week))
            subjects = data["subjects"]
            ids = {}
            for sid, row in subjects.items():
                kind, floor = row["kind"], row["floor"]
                if kind not in review_matters.KINDS or sid != f"{floor}/{kind}" or not _number(floor):
                    raise ValueError("评审事项与楼层不一致")
                origin = row.get("origin_week")
                source = issued.get((origin, sid))
                uid = self.add("matter", [week, sid], "meta", "独立评审事项", review_matters.KINDS[kind],
                               week=week, floor=floor, actor=row.get("created_by"), at=row.get("created_at"),
                               related=[source], warning="原期事项待核实" if origin and not source else "",
                               matter_kind=kind, historical=bool(row.get("merged_into")))
                ids[sid] = issued[week, sid] = uid
                digest = (data["closed_digests"].get(sid) if "closed_digests" in data
                          else review_matters._digest(conn, topic, week, row, floors))
                latest = {r["username"]: r for r in row["revisions"]}
                for i, rev in enumerate(row["revisions"]):
                    past = latest[rev["username"]] is not rev or bool(row.get("merged_into"))
                    changed = not digest or rev.get("digest") != digest
                    choice = _choice(rev["decision"]) if rev.get("decision") else ""
                    self.add("opinion", [week, sid, i], "meta", "独立事项意见", choice or "仅留言",
                             week=week, actor=rev["username"], at=rev["updated_at"], floor=floor,
                             version=rev.get("digest"), matter_kind=kind, decision=choice, related=[uid],
                             historical=past, warning="材料变化，待本人复核" if changed and not past else "")
            for sid, row in subjects.items():
                target = row.get("merged_into")
                if target:
                    self.add("merge", [week, sid, target], "meta", "事项归并", "原意见保留，归并不代投",
                             week=week, actor=row.get("merged_by"), at=row.get("merged_at"), floor=row["floor"],
                             related=[ids[sid], ids.get(target)], warning="" if target in ids else "目标事项待核实")
        # A payment and an acceptance request can share a floor before anyone
        # votes. Use the stored snapshot only, never reclassify older evidence.
        for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key",
                                     (f"execution_snapshot:{topic}:????-??-??",)):
            week = key.split(":")[-1]
            snapshot = json.loads(raw)
            for row in review_matters._detected(snapshot):
                sid = row["id"]
                if (week, sid) not in issued and _number(row["floor"]):
                    issued[week, sid] = self.add("matter", [week, sid], "meta", "系统识别事项", row["label"],
                                                 week=week, floor=row["floor"], matter_kind=row["kind"],
                                                 detected=True, warning="采集时识别，待委员核实")

    def minutes(self, meetings, active):
        topic = self.topic
        for key, raw in self.conn.execute("SELECT key,value FROM meta WHERE key=? OR key GLOB ? ORDER BY key",
                                          (PRE_REVIEW_META_PREFIX+topic, PRE_REVIEW_META_PREFIX+"????-??-??:"+topic)):
            doc = json.loads(raw)
            if str(doc.get("topic_id")) == topic:
                uid = self.add("minutes", key, "meta", "项目预审", _choice(doc.get("decision") or doc.get("outcome")),
                               at=doc.get("created_at"), week=doc.get("week"), actor=doc.get("created_by"))
                if doc.get("id"):
                    self.pre[doc["id"]] = uid
        for m in meetings:
            if m.get("automatic"):
                continue
            week = business_records.date_week(m.get("date"))
            for i, res in enumerate(m.get("resolutions", [])):
                if business_records.meeting_topic(res) != topic:
                    continue
                mid = str(m.get("id") or "")
                n = business_records.round_number(res.get("round"))
                uid = self.add("decision" if res.get("decision") else "minutes", [mid, i, m.get("date")],
                               "decision_store", "会议决议" if res.get("decision") else "会议记录",
                               _choice(res.get("decision")), week=week, at=m.get("date"),
                               floor=res.get("request_floor"), version=res.get("request_hash"), number=n,
                               row_digest=checksum(res), meeting_key=checksum(m.get("id")),
                               related=[self.rounds.get((week, n))], warning="" if _number(n) else "原轮次待核实")
                if mid and res.get("decision"):
                    self.decisions[mid, i].append((res, uid))
        records = list(self.conn.execute("SELECT * FROM async_minutes WHERE topic_id=? ORDER BY id", (topic,)))
        last = {r["week"]: r["id"] for r in records}
        for r in records:
            week = r["week"]
            saved = json.loads(r["opinions"])
            res = saved.get("resolution") or {}
            mismatch = bool(res and business_records.meeting_topic(res) != topic)
            if mismatch:
                res = {}
            n = business_records.round_number(res.get("round"))
            live = bool(res and last[week] == r["id"] and res in active.get(week, ()))
            choice = _choice(res.get("decision") or r["outcome"]) if r["outcome"] else (
                "未形成结论" if saved.get("items") else "原统计已撤回")
            links = self.ballots.get((week, r["fingerprint"]), []) if (
                not mismatch and saved.get("fingerprint") == r["fingerprint"]) else []
            uid = self.add("decision" if live else "minutes", r["id"], "async_minutes",
                           "异步决议" if live else "历史纪要快照", choice, at=r["at"], week=week, number=n,
                           actor="" if mismatch else saved.get("confirmed_by"), historical=not live,
                           opinion_snapshot=[] if mismatch else _opinions(saved),
                           floor=res.get("request_floor"), version=res.get("request_hash"),
                           related=[self.rounds.get((week, n)), *links],
                           warning="决议所属项目待核实" if mismatch else "")
            if res:
                self.decisions["async-"+week, None].append((res, uid))

    def drafts(self):
        for draft in self.conn.execute("SELECT * FROM review_drafts WHERE topic_id=? ORDER BY id", (self.topic,)):
            self.draft(dict(draft))
        if not self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_draft_archive'").fetchone():
            return
        for record in self.conn.execute("SELECT * FROM review_draft_archive WHERE topic_id=? ORDER BY draft_id", (self.topic,)):
            archive = json.loads(record["snapshot_json"])
            draft, = archive["review_drafts"]
            if draft["id"] != record["draft_id"] or draft["topic_id"] != self.topic:
                raise ValueError("归档草稿与项目不符")
            self.draft(draft, archive)

    def draft_links(self, draft, basis):
        """Never infer a link from a matching title, week or decision direction."""
        week = draft.get("reply_week")
        res = basis.get("resolution")
        mid = str(basis.get("meeting_id") or "")
        if mid or res:
            i = basis.get("resolution_index")
            if isinstance(res, dict) and mid and business_records.meeting_topic(res) == self.topic:
                fp = basis.get("resolution_fingerprint")
                valid = not fp or (type(i) is int and fp == meeting_drafts.resolution_fingerprint(mid, i, res))
                # Automatic rows can shift index after a different topic changes.
                if mid == "async-" + str(week):
                    i = None
                elif type(i) is not int:
                    valid = False
                links = [uid for doc, uid in self.decisions.get((mid, i), ())
                         if valid and doc == res and self.rows[uid].get("week") == week]
                if len(links) == 1:
                    return links, "决议回复", ""
            return [], "决议回复", "决议版本、主题或归属待核实"
        pre = basis.get("pre_review_decision")
        if isinstance(pre, dict) and isinstance(pre.get("id"), (str, int)) and pre["id"] in self.pre:
            return [self.pre[pre["id"]]], "预审回复", ""
        if notice_scope.standalone(basis):
            return [], "独立回复", ""
        if notice_scope.first_notice(basis, draft.get("draft_content", "")):
            return [], "首笔资助通知", ""
        op = basis.get("committee_opinions")
        if isinstance(op, dict) and op.get("week") == week and isinstance(op.get("fingerprint"), str):
            links = self.ballots.get((week, op["fingerprint"]))
            if links:
                return links, "委员意见回复", ""
        return [], "回复草稿", "原起草依据待核实"

    def draft(self, draft, archive=None):
        did, week = draft["id"], draft.get("reply_week")

        def rows(table):
            if archive is not None:
                items = archive.get(table, [])
                if any(r["draft_id"] != did for r in items):
                    raise ValueError("归档草稿与审阅记录不一致")
                return items
            return [dict(r) for r in self.conn.execute(f"SELECT * FROM {table} WHERE draft_id=? ORDER BY rowid", (did,))]

        versions = []
        for r in rows("review_draft_versions"):
            prior = _json(r["snapshot_json"])
            if prior.get("topic_id") != self.topic or prior.get("id") != did:
                raise ValueError("草稿历史版本与原项目不一致")
            versions.append((prior, r["revision"], prior.get("reviews", []), prior.get("comments", [])))
        versions.append((draft, "", rows("review_draft_reviews"), rows("review_draft_comments")))
        for doc, rev, reviews, comments in versions:
            historical = bool(rev or archive is not None)
            basis = _json(doc.get("basis_json"))
            links, detail, warning = self.draft_links(doc, basis)
            source = ("review_draft_archive" if archive is not None else
                      "review_draft_versions" if rev else "review_drafts")
            title = "历史草稿版本" if rev else "归档草稿" if historical else "回复草稿"
            linked = self.rows[links[0]] if links and self.rows[links[0]]["kind"] == "decision" else {}
            uid = self.add("draft", [did, rev], source, title, detail, week=doc.get("reply_week"),
                           at=doc.get("review_started_at") or doc.get("created_at"),
                           number=linked.get("round"), floor=linked.get("floor"),
                           related=links, warning=warning, draft_id=did, historical=historical)
            for r in reviews:
                if r["draft_id"] != did:
                    raise ValueError("草稿审阅归属不一致")
                title = {"reviewed": "已审阅", "endorsed": "附议"}.get(r.get("decision"), "待审阅")
                if r.get("approved_at"):
                    title = "同意草稿" if not r.get("decision") else title + " · 同意草稿"
                self.add("review", [did, rev, r["username"]], source if historical else "review_draft_reviews",
                         "草稿核稿", title, week=week, draft_id=did, historical=historical,
                         at=r.get("updated_at"), related=[uid], **self.reviewer(r["username"]))
            for c in comments:
                if c["draft_id"] != did:
                    raise ValueError("草稿批注归属不一致")
                self.add("comment", [did, rev, c["id"]], source if historical else "review_draft_comments",
                         "草稿批注", "已删除" if c.get("deleted_at") else "委员会批注", week=week,
                         draft_id=did, historical=historical, at=c["created_at"], related=[uid], **self.reviewer(c["author"]))
            if not rev and (doc.get("published_post_id") or doc.get("published_floor")):
                self.reply(doc, uid, historical)

    def reply(self, draft, uid, historical):
        floor = _number(draft.get("published_floor"))
        post = draft.get("published_post_id")
        valid = bool(floor and floor >= 2 and type(post) is int and post > 0)
        if draft.get("published_url"):
            try:
                valid = valid and review_publication.reply_coordinates(draft["published_url"]) == (self.topic, floor)
            except ValueError:
                valid = False
        observed = forum_intake.read(self.conn, self.topic).get("posts", {}).get(str(floor))
        if observed:
            valid = valid and not observed.get("restricted") and observed.get("post_id") == post
        elif not draft.get("published_url"):
            valid = False
        self.add("reply", [draft["id"], post], "review_draft_archive" if historical else "review_drafts",
                 "公开回复" if valid else "回复关联待核实", "已记录发布楼层" if valid else "请核对原帖",
                 week=draft.get("reply_week"), at=draft.get("published_at"), draft_id=draft["id"],
                 actor=(observed or {}).get("username") if valid else "",
                 historical=historical, related=[uid], warning="" if valid else "回复楼层与原始记录不一致或不可见",
                 **(dict(floor=floor, post_id=post) if valid else {}))


def events(conn, topic, *, meetings=None, active=None):
    """Build the timeline only. Never perform a vote, migration or network request."""
    if not isinstance(topic, str) or not re.fullmatch("[1-9][0-9]{0,14}", topic):
        raise ValueError("请指定有效主题号")
    history = _History(conn, topic)
    history.primary()
    history.matters()
    history.minutes(legacy.decision_meetings(conn) if meetings is None else meetings,
                    weekly_minutes.by_week(conn) if active is None else active)
    history.drafts()
    return list(history.rows.values())
