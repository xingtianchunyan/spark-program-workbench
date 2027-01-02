"""Independent applicant requests. Reuse the original ballot for the primary
subject. Other subjects retain their own evidence and append-only submissions.
No advisory vote here may generate minutes, a payment or a publication.
"""
import json
import re
from . import (agenda_rounds, agenda_scan, execution_context, execution_scenes,
               forum_intake, forum_refresh, meeting_agenda, review_calendar as cal,
               review_materials, review_questions, payment_advice, review_amendments)
from .storage import ReviewConflict, checksum

PREFIX = "review_matters:"
KINDS = dict(progress="日常项目跟进", milestone="阶段交付评审", final="最终交付评审",
             payment="拨款申请", extension="延期申请", scope="范围调整", question="申请人问题")
DELIVERY = {"progress", "milestone", "final"}
CHOICES = {**execution_scenes.SCENES,
           "payment": ["同意拨款", "待补充说明", "暂缓拨款"],
           "extension": ["同意延期", "待补充说明", "不同意延期"],
           "scope": ["同意调整", "待补充说明", "不同意调整"],
           "question": ["回应问题", "待补充说明", "暂无沟通"]}


def _key(week, topic):
    return PREFIX + week + ":" + topic


def unfinished(conn, week):
    known = {k.split(":")[-1] for k, in conn.execute(
        "SELECT key FROM meta WHERE key GLOB ?", (_key(week, "*"),))}
    previous = cal.get(conn, cal.EVENT + cal.earlier(week))
    known.update(previous.get("keep", ()))
    # A second request can be detected before anyone clicks or votes on it.
    # Do not let a reply to the delivery consume the unanswered payment.
    for key, raw in conn.execute("SELECT key,value FROM meta WHERE key GLOB ?",
                                 ("execution_snapshot:*:" + week,)):
        snapshot = json.loads(raw)
        if any(r["kind"] == "payment" for r in _detected(snapshot)):
            known.add(key.split(":")[1])
    pending = set()
    for topic in known:
        snap = cal.get(conn, f"execution_snapshot:{topic}:{week}")
        if snap.get("terminal"):
            continue
        if any(r["kind"] == "payment" for r in _detected(snap)) or any(
               not row.get("merged_into") and not _handled(key, snap)
               for key, row in _read(conn, week, topic)["subjects"].items()):
            pending.add(topic)
    return pending


def freeze(conn, week, event):
    """Later captures of an edited post cannot change historical counts."""
    for name, raw in list(conn.execute("SELECT key,value FROM meta WHERE key GLOB ?",
                                       (_key(week, "*"),))):
        topic = name.split(":")[-1]
        if not cal.closed_for(event, topic):
            continue
        state = json.loads(raw)
        floors = _evidence(conn, topic, agenda_rounds.read(conn, topic, week))
        state["closed_digests"] = {
            key: _digest(conn, topic, week, row, floors)
            for key, row in state["subjects"].items() if row.get("revisions")}
        cal.put(conn, name, state)


def _request_status(key, execution):
    floor, kind = key.split("/")
    part = {"milestone": "review", "final": "review", "scope": "change", "extension": "change"}.get(kind, kind)
    for row in execution.get("review_items", ()):
        if str(row.get("floor")) == floor:
            return row.get("matters", {}).get(part)


def _handled(key, execution):
    return _request_status(key, execution) == "handled"


def _read(conn, week, topic):
    state = cal.get(conn, _key(week, topic))
    subjects = state.setdefault("subjects", {})
    # Follow a continuous handoff, not a title search. Store a pointer, never
    # copy old votes into the next period's active ballot list.
    prior = cal.earlier(week)
    while True:
        event = cal.get(conn, cal.EVENT + prior)
        if not cal.closed_for(event, topic) or topic not in event.get("keep", ()):
            break
        previous = cal.get(conn, _key(prior, topic)).get("subjects", {})
        for key, old in previous.items():
            if old.get("merged_into") or key in subjects:
                continue
            if _handled(key, cal.get(conn, f"execution_snapshot:{topic}:{prior}")):
                continue
            floor, kind = key.split("/")
            subjects[key] = dict(kind=kind, floor=int(floor), revisions=[], origin_week=prior)
        if previous:
            break
        prior = cal.earlier(prior)
    return state


def _history(conn, topic, key, saved):
    history = []
    prior = saved.get("origin_week")
    while prior:
        source = cal.get(conn, _key(prior, topic)).get("subjects", {}).get(key, {})
        history.extend(dict(row, origin_week=prior) for row in source.get("revisions", ()))
        next_week = source.get("origin_week")
        if next_week and next_week >= prior:
            break
        prior = next_week
    return history


def _hold(row, held):
    kind = row["kind"]
    return held.get((str(row["floor"]), "review" if kind in ("milestone", "final") else kind))


def _digest(conn, topic, week, row, floors, *, held=None):
    if held is None:
        held = review_amendments.restrictions(conn, topic, week)
    if _hold(row, held):
        return None
    key = str(row["floor"])
    raw = floors.get(key)
    if not raw or row["kind"] not in ("milestone", "final"):
        return raw
    latest = forum_intake.read(conn, topic).get("review", {})
    if latest.get("materials", {}).get(key) == raw:
        return latest.get("delivery", {}).get(key) or raw
    info = agenda_rounds.read(conn, topic, week)
    return info.get("execution_impact", {}).get(key, {}).get("delivery") or raw


def _evidence(conn, topic, info):
    """Only applicant floors from adopted material or the newer complete capture."""
    source = forum_intake.read(conn, topic)
    panel = cal.get(conn, "panel_posts:" + topic)
    latest = source.get("review", {}).get("materials")
    if latest is not None and not review_materials._newer(panel.get("at"), source.get("observed_at")):
        return latest
    return info.get("execution_materials") or {}


def _subject(kind, floor):
    return dict(id=f"{floor}/{kind}", kind=kind, floor=floor, label=KINDS[kind])


def _detected(execution):
    """One post can require independent decisions. Preserve handled parts."""
    for row in execution.get("review_items", []):
        if row.get("status") in ("handled", "reference"):
            continue
        floor = int(row["floor"])
        for subject, status in row.get("matters", {}).items():
            if status == "handled":
                continue
            if subject == "review":
                kind = "final" if row["scene"] == "final" else "milestone"
            elif subject == "change":
                kind = "extension" if re.search(r"延期|延长|extension|extend", row["summary"], re.I) else "scope"
            else:
                kind = subject
            if kind in KINDS:
                yield _subject(kind, floor)


def _issued(state, execution, info):
    primary = _subject(execution["scene"], int(execution.get("request_floor") or info.get("floor") or 0))
    primary["primary"] = True
    rows = {primary["id"]: primary}
    for row in _detected(execution):
        rows.setdefault(row["id"], row)
    for key, saved in state["subjects"].items():
        if saved.get("merged_into"):
            if key != primary["id"]:
                rows.pop(key, None)
            continue
        rows.setdefault(key, _subject(saved["kind"], saved["floor"]))
    return rows


def _reviewers(saved, digest):
    latest = {v["username"]: v for v in saved.get("revisions", [])}
    return [dict(r, needs_review=not digest or digest != r["digest"])
            for r in latest.values()]


def _merged(state, target):
    rows = []
    for saved in state["subjects"].values():
        if saved.get("merged_into") == target:
            rows.extend(dict(r, original_kind=saved["kind"], merged_at=saved["merged_at"], needs_review=True)
                        for r in _reviewers(saved, None))
    return rows


def _current(conn, week, topic, now, info, execution):
    current = meeting_agenda.week_start(now)
    owner = cal.input_routes(conn, current, now).get(topic, {}).get("week", current)
    return (week == owner and info.get("bucket") == "in_progress" and not execution.get("terminal")
            and not info.get("closed") and not info.get("prior_publication")
            and not cal.live_week(conn, "") and not cal.closed_for(cal.get(conn, cal.EVENT + week), topic))


def view(conn, topic, week, info, execution, actor, liaison, now, *, voter):
    state = _read(conn, week, topic)
    floors = _evidence(conn, topic, info)
    held = review_amendments.restrictions(conn, topic, week, execution)
    writable = _current(conn, week, topic, now, info, execution)
    voter = voter and actor in meeting_agenda.VOTING_MEMBERS
    rows = _issued(state, execution, info)
    dirty = review_materials.status(conn, topic, week)
    failed = bool(dirty["pending"] and not dirty["complete"])
    corrections = (review_questions.controls(conn, topic, week, execution, state["subjects"], floors)
                   if writable and (voter or liaison) and not dirty["pending"] else [])
    version = checksum([actor, topic, week, info["token"], floors, state, list(rows), corrections])
    for key, row in rows.items():
        saved = state["subjects"].get(key, {})
        if saved.get("merged_into"):
            saved = {}
        digest = (state["closed_digests"].get(key) if "closed_digests" in state
                  else _digest(conn, topic, week, row, floors, held=held))
        opinions = _reviewers(saved, digest)
        merged = _merged(state, key)
        linked = [other for other, sibling in rows.items() if other != key
                  and row["floor"] == sibling["floor"] and {row["kind"], sibling["kind"]} <= DELIVERY]
        primary = row.get("primary", False)
        revisions = saved.get("revisions", [])
        handled = _handled(key, execution)
        row.update(primary=primary, choices=CHOICES[row["kind"]], disputed=bool(linked),
                   history=[dict(r, needs_review=False) for r in revisions
                            if not any(r["version"] == v["version"] for v in opinions)],
                   read_only=not writable or not digest or handled,
                   merge_targets=[] if primary else linked, merged_reviews=merged,
                   hint="已记录对应回复，仅供查阅" if handled else "" if digest else "原材料暂不可核实，请检查楼层",
                   items=opinions)
        if not primary and "closed_digests" not in state and _hold(row, held):
            row["hint"] = _hold(row, held)
        if (not primary and not row["hint"] and row["kind"] in ("milestone", "final")
                and f"{row['floor']}/payment" in rows
                and any(r["decision"] and r["needs_review"] for r in opinions)):
            row["hint"] = "请对照原文版本，核对同楼交付内容与金额用途，再分别确认交付和拨款意见"
        row["history"].extend(_history(conn, topic, key, saved))
        for source, entry in state["subjects"].items():
            if entry.get("merged_into") == key:
                row["history"].extend(dict(r, original_kind=entry["kind"]) for r in entry["revisions"]
                                      if not any(r["version"] == v["version"] for v in merged))
                row["history"].extend(_history(conn, topic, source, entry))
        if primary:
            # A newly adopted round may now refer to a member-proposed matter.
            # Neither those earlier votes nor a coordinator's merge casts a vote.
            merged.extend(dict(r, needs_review=True) for r in opinions)
            row["items"] = meeting_agenda.opinion_items(info["items"])
        bases = info.get("opinion_bases", {}) if primary else {}
        effective = {r["username"]: bases.get(r["username"], {}).get(
                         "decision_at", r.get("decision_at", r["updated_at"])) for r in row["items"]
                     if r.get("decision") and not r.get("needs_review")}
        for r in merged:
            r["needs_review"] = (effective.get(r["username"], "") <= r.get("merged_at", r["updated_at"]))
        if not primary and merged:
            row["items"] = opinions + merged
            row["merged_reviews"] = []
        own = [r for r in saved.get("revisions", ()) if r["username"] == actor]
        row["version"] = checksum([actor, topic, week, key, primary, digest, own, linked, merged])
        votes = {}
        if not primary:
            valid = [r for r in opinions if r["decision"] and not r["needs_review"]
                     and r["username"] in meeting_agenda.VOTING_MEMBERS]
            for r in valid:
                votes[r["decision"]] = votes.get(r["decision"], 0) + 1
            if row["kind"] == "payment":
                row.update(payment_advice.summary(valid))
        row["votes"] = votes
    return dict(version=version, items=list(rows.values()), floors=sorted(map(int, floors), reverse=True),
                question_corrections=corrections,
                kinds=KINDS, can_vote=writable and voter and not failed,
                can_comment=writable and (voter or liaison) and not failed,
                can_discover=writable and voter and week == meeting_agenda.week_start(now),
                can_propose=writable and voter and not failed, can_merge=writable and liaison and not failed,
                hint="仅作事项评审，按楼层分别记录。归并意见需本人确认，不自动计票或生成决议。")


def _load(store, conn, topic, week, actor, liaison, data, now):
    info = store.agenda_context(topic, week, connection=conn)
    if info.get("bucket") != "in_progress":
        raise ReviewConflict("项目已不在在研评审中，请刷新")
    cal.assert_open(conn, week, now, topic=topic)
    execution = execution_context.describe(conn, topic, week)
    projected = view(conn, topic, week, info, execution, actor, liaison, now,
                     voter=actor in meeting_agenda.VOTING_MEMBERS)
    action = data["action"]
    if action == "propose" and data["kind"] == "question" and any(
            item.get("floor") == str(data["floor"]) and item.get("resolution") == review_questions.DISMISSED
            for item in execution.get("review_items", ())):
        raise ReviewConflict("该楼层的问题已标记为误报，请先撤销误报标记")
    if action in review_questions.ACTIONS:
        if (projected["version"] != data["version"] or not any(
                c["floor"] == data["floor"] and c["action"] == action for c in projected["question_corrections"])):
            raise ReviewConflict("问题或材料已变化，请刷新后核对")
        return execution, info
    if not projected[dict(discover="can_discover", propose="can_propose",
                          merge="can_merge", vote="can_comment")[action]]:
        raise ReviewConflict("评审归属、材料或会议状态已变化，请核对后再提交")
    rows = {r["id"]: r for r in projected["items"]}
    selected = rows.get(data.get("id"))
    if action in ("merge", "vote") and (not selected or selected["primary"] or selected["read_only"]):
        raise ReviewConflict("事项已变化，请从对应的评审入口提交")
    expected = selected["version"] if action == "vote" else projected["version"]
    if data["version"] != expected:
        raise ReviewConflict("本人意见、楼层材料或评审事项有更新，请刷新后核对")
    return rows, _evidence(conn, topic, info)


def _discover(store, topic, week, actor, data, fetch, clock):
    """Read one known topic. Never change a peer's selected subject or votes."""
    if not forum_refresh.claim("manual"):
        raise ReviewConflict("正在采集，请稍后重试")
    try:
        with store.read_snapshot() as conn:
            _load(store, conn, topic, week, actor, False, data, clock())
            post, bucket, token = review_materials._target(store, conn, topic, week, clock())
        try:
            source = fetch(topic)
        except Exception:
            raise ReviewConflict("获取 Talk 主题失败，请重试") from None
        stamp = clock()
        try:
            agenda_scan._prepare(post, source, stamp, bucket)
            with store.transaction() as conn:
                _load(store, conn, topic, week, actor, False, data, clock())
                if (post, bucket, token) != review_materials._target(store, conn, topic, week, clock()):
                    raise ReviewConflict("采集期间评审内容变化，请刷新")
                forum_intake.capture(store, post, source, stamp, connection=conn)
                store.audit_in(conn, actor, "review_matter_discovered", topic, dict(week=week))
        except (agenda_scan._KeepOriginal, forum_intake.IntakeError) as exc:
            raise ReviewConflict("无法确认申请人材料，" + str(exc)) from None
    finally:
        forum_refresh.release()


def submit(store, topic, week, actor, liaison, data, *, voter, fetch, clock):
    from . import review_references
    action = data.get("action")
    change = review_references.patch(data, actor in meeting_agenda.VOTING_MEMBERS or liaison)
    note_only = action == "vote" and "decision" not in data
    if note_only and payment_advice.FIELDS.intersection(data):
        raise ValueError("仅修改留言时请勿同时更改建议金额")
    fields = dict(discover=set(), propose={"kind", "floor"}, vote={"id", "note"},
                  merge={"id", "target"})
    if not note_only:
        fields["vote"].add("decision")
    if change is not None:
        fields["vote"].update(change)
    fields.update({name: {"floor"} for name in review_questions.ACTIONS})
    if payment_advice.FIELDS.intersection(data):
        fields["vote"].update(payment_advice.FIELDS)
    if (not isinstance(action, str) or action not in fields
            or set(data) != {"topic_id", "week", "action", "version"} | fields[action]
            or any(not isinstance(v, str) for k, v in data.items() if k != "floor" and k not in review_references.FIELDS)):
        raise ValueError("请核对事项、楼层和版本")
    voter = voter and actor in meeting_agenda.VOTING_MEMBERS
    if action in review_questions.ACTIONS:
        if not (voter or liaison):
            raise PermissionError("请使用委员会评审身份")
        if type(data["floor"]) is not int or data["floor"] <= 1:
            raise ValueError("请指定申请人问题所在楼层")
        with store.transaction() as conn:
            now = clock()
            execution, info = _load(store, conn, topic, week, actor, liaison, data, now)
            review_questions.correct(store, conn, topic, week, actor, now, data, execution, info)
        return
    if ((action in ("discover", "propose") and not voter)
            or (action == "merge" and not liaison)
            or (action == "vote" and not voter and (
                not liaison or data.get("decision") or "suggested_amount" in data))):
        raise PermissionError("请使用本人有权限的评审身份")
    if action == "discover":
        return _discover(store, topic, week, actor, data, fetch, clock)
    with store.transaction() as conn:
        now = clock()
        rows, floors = _load(store, conn, topic, week, actor, liaison, data, now)
        state = _read(conn, week, topic)
        subjects = state["subjects"]
        if action == "propose":
            floor, kind = data["floor"], data["kind"]
            if type(floor) is not int or str(floor) not in floors or kind not in KINDS:
                raise ValueError("请选择已核实的申请人楼层及事项")
            row = _subject(kind, floor)
            if row["id"] in subjects or row["id"] in rows:
                raise ReviewConflict("该事项已存在或已归并，请刷新")
        else:
            row = rows[data["id"]]
        key = row["id"]
        saved = subjects.setdefault(key, dict(kind=row["kind"], floor=row["floor"],
                                               created_at=now, created_by=actor, revisions=[]))
        digest = _digest(conn, topic, week, row, floors)
        if not digest:
            raise ReviewConflict("依据楼层已变化，不能提交")
        if action == "merge":
            target = data["target"]
            if target not in row["merge_targets"] or rows[target]["read_only"]:
                raise ReviewConflict("仅能归并同楼层有分歧的交付事项，拨款需独立处理")
            if any(s.get("merged_into") == key for s in subjects.values()):
                raise ReviewConflict("请先核对已经归并的意见，不可连续转移")
            other = rows[target]
            if subjects.get(target, {}).get("merged_into"):
                raise ReviewConflict("目标事项已归并，请刷新核对")
            subjects.setdefault(target, dict(kind=other["kind"], floor=other["floor"],
                                             created_at=now, created_by=actor, revisions=[]))
            saved.update(merged_into=target, merged_by=actor, merged_at=now)
        if action == "vote":
            decision, note = data.get("decision", ""), data["note"].strip()
            if (len(data["note"]) > meeting_agenda.OPINION_LIMIT or not (decision or note)
                    or (decision and decision not in row["choices"])):
                raise ValueError("请核对本事项的意见和表态")
            if note_only:
                # Preserve only this member's own original ballot. Editing a note
                # must not approve changed evidence, an inherited vote or a merge.
                prior = next((r for r in reversed(saved["revisions"]) if r["username"] == actor), {})
                decision = prior.get("decision", "")
                digest = prior.get("digest", digest)
                amounts = {k: prior[k] for k in payment_advice.FIELDS if k in prior}
            else:
                amounts = payment_advice.fields(data, row, actor)
            revision = dict(username=actor, decision=decision, note=note, **amounts,
                            updated_at=now, digest=digest, version=data["version"])
            if note_only and decision:
                revision["decision_at"] = prior.get("decision_at", prior["updated_at"])
            info = agenda_rounds.read(conn, topic, week)
            review_references.save(conn, topic, week, actor, info, key, revision, change)
            saved["revisions"].append(revision)
            if decision and not note_only:
                from . import review_thread
                review_thread.remember(conn, topic, week, actor, key, now)
        cal.put(conn, _key(week, topic), state)
        store.audit_in(conn, actor, "review_matter_" + action, topic,
                       dict(week=week, subject=key, target=data.get("target", "")))


def include_period(period, items, matters):
    """Count people once even when several subjects in a week need review."""
    history = [r for old in period["period_reviews"] for r in old["items"]]
    participants = {r["username"] for r in [*items, *history] if not r.get("origin_week")}
    pending = set(period["pending_reviewers"])
    for subject in matters["items"]:
        for row in subject["items"] + subject["merged_reviews"] + subject["history"]:
            if not row.get("origin_week"):
                participants.add(row["username"])
                if row.get("needs_review") and row.get("decision") and not subject.get("read_only"):
                    pending.add(row["username"])
    period.update(period_reviewers=len(participants), pending_reviewers=sorted(pending))


def pending_members(conn, topic, week, info, execution, *, progress=None, by_subject=None):
    """Group open subjects into one existing project task per member."""
    pending = set()
    if (execution.get("terminal") or info.get("closed") or info.get("prior_publication")
            or cal.closed_for(cal.get(conn, cal.EVENT + week), topic)):
        return pending
    if review_materials.suspended(conn, topic, week):
        pending.update(meeting_agenda.VOTING_MEMBERS)
    state = _read(conn, week, topic)
    # The first voter must see a detected request before any subject is saved.
    # A question is for follow-up. It does not require three additional votes.
    if not state["subjects"] and not execution.get("review_items"):
        return pending
    floors = _evidence(conn, topic, info)
    held = review_amendments.restrictions(conn, topic, week, execution)
    for key, row in _issued(state, execution, info).items():
        if row.get("primary") or row["kind"] == "question":
            continue
        if _request_status(key, execution) in ("handled", "waiting"):
            continue
        if _hold(row, held):
            continue
        digest = _digest(conn, topic, week, row, floors, held=held)
        saved = state["subjects"].get(key, {})
        voted = {r["username"] for r in _reviewers(saved, digest) if r["decision"] and not r["needs_review"]}
        missing = meeting_agenda.VOTING_MEMBERS - voted
        pending.update(missing)
        if by_subject is not None:
            by_subject[key] = sorted(missing)
        if progress is not None and missing:
            total = len(meeting_agenda.VOTING_MEMBERS)
            progress.append(f"#{row['floor']} {row['label']} {total-len(missing)}/{total}")
    return pending
