"""Weekly records. Keep async decisions separate from manually edited resolutions."""
from collections import defaultdict
from contextlib import nullcontext
import hashlib
import json
import re

from . import agenda_rounds, agenda_status, live_meeting, notice_scope, topic_titles, weekly_minutes, weekly_roster, settlement
from . import config, pending_timeout
from .execution_decisions import FUNDING, INTERIM, REPLY_FIELDS, reply_options_key
from .execution_scenes import SETTLEMENT
from .meeting_agenda import opinion_snapshot, week_start, VOTING_MEMBERS
from .meeting_drafts import NO_REPLY, _topic_id
from .review_basis import clean_basis_markers

RECONCILE_WARNING = "跨周补评涉及原决议或草稿，请先在「跨周评审归并」中复核"
RECONCILE_CONFIRM = "跨周补评已形成多数，请核对原期决议"
RECONCILE_MATERIAL = "原期新增材料待评审"


def snapshot(conn, topic, week):
    rows = agenda_rounds.effective(conn,topic,week)
    return opinion_snapshot(week, rows)


def record(conn, topic, week, at, title="", basis=None):
    """Append on actual changes, in the same transaction as the vote or draft."""
    from . import review_reconcile
    # A merged majority is evidence for the host, not a new resolution.
    # Only explicit confirmation can create or replace one on the owner.
    if (week, topic) in review_reconcile.links(conn):
        return
    info = agenda_rounds.read(conn, topic, week)
    title = info.get("title") or title
    previous = weekly_minutes.latest(conn, topic, week)
    context = (basis or {}).get("draft_context") or {}
    formal = (context.get("committee_opinions") or {}).get("formal_review")
    if not (previous or title or formal):
        return
    current = snapshot(conn, topic, week)
    if not current or all(i.get("origin_week") for i in current["items"]):
        return
    earlier = json.loads(previous["opinions"]) if previous else {}
    saved = (earlier.get("resolution") or {}).get("decision")
    if earlier.get("confirmed_by") or saved == "反馈":
        # A new ballot must not silently replace an explicitly confirmed
        # amount or wording, even when all votes now point the same way.
        if previous["fingerprint"] == current["fingerprint"]:
            return
        # A receipt holds no committee verdict. Later opinions can still
        # establish one, and the previous receipt stays in the history.
        if saved != INTERIM and info and not info.get("warning"):
            info["warning"] = "委员意见已更新，请重新核对已确认的决议"
            agenda_rounds.write(conn, topic, week, info)
    outcome = current["decision"] if current["confirmed_majority"] else ""
    if formal:
        outcome = context["committee_opinions"]["decision"]
    summary = clean_basis_markers(context.get("minutes_summary") or "")
    resolution = None if live_meeting.pending(conn, topic, week) else weekly_minutes.automatic(topic, info, current)
    if resolution and outcome == current["decision"]:
        current["resolution"] = resolution
        outcome = resolution["decision"]
        summary = summary or resolution["note"]
    elif info and outcome and not formal:
        current["requires_discussion"] = True
        summary = "仅记录委员表态方向，待会议核对具体结论。"
    if previous and previous["fingerprint"] == current["fingerprint"]:
        # A previously pending ballot can become an automatic resolution on
        # sync. Its earlier "待会议核对" text belongs only in the old snapshot.
        if earlier.get("resolution") == current.get("resolution") and (
                not formal or previous["outcome"] == outcome and (not summary or previous["summary"] == summary)):
            return
    if not outcome and not previous:
        return
    conn.execute("""INSERT INTO async_minutes
        (topic_id,week,title,at,fingerprint,outcome,summary,opinions) VALUES(?,?,?,?,?,?,?,?)""",
        (topic, week, title or (previous["title"] if previous else topic), at, current["fingerprint"],
         outcome, summary, json.dumps(current, ensure_ascii=False)))


def take_minutes(plan, content):
    """Only explicitly delimited internal notes may be archived. Never publish a broken block."""
    if not re.search(r"\[+\s*/?\s*minutes\b", content, re.I):
        return content
    if not (plan.get("writing") or {}).get("archive"):
        raise ValueError("意外的内部纪要标记，未保存到草稿")
    match = re.search(r"(?is)\[\[minutes\]\](.*?)\[\[/minutes\]\]", content)
    if not match:
        raise ValueError("内部纪要标记不完整，未保存到草稿")
    body = (content[:match.start()] + content[match.end():]).strip()
    if not body or re.search(r"\[+\s*/?\s*minutes\b", body, re.I):
        raise ValueError("纪要与公开回复未正确分隔")
    note = clean_basis_markers(match[1]).strip()
    if note:
        plan["draft_basis"]["draft_context"]["minutes_summary"] = note[:1200]
    return body


def meeting_topic(resolution):
    return _topic_id(resolution.get("main_post_url"))


def round_number(value):
    """Match older 'R1' and '第 1 轮' entries without collapsing named rounds."""
    text = str(value or "").strip()
    match = re.fullmatch(r"(?:R(?:ound)?|第)?\s*0*([1-9][0-9]*)\s*轮?", text, re.I)
    return match[1] if match else text


def date_week(value):
    try:
        return week_start(str(value))
    except (ValueError, TypeError, OverflowError):
        return ""


def decision_fields(res):
    # Links, titles and presentation edits do not change the actual resolution.
    fields = tuple(" ".join(str(res.get(k) or "").split()) for k in ("decision","round","budget","note"))
    # Preserve earlier acknowledgement hashes when a record has no reply options.
    return fields + tuple(pair for pair in reply_options_key(res) if pair[0] != "internal_note")


def decision_drafts(record):
    """Keep the complete audit history but scope decision gates to this round."""
    return [d for d in record.get("drafts", ())
            if not d.get("first_notice") and not d.get("standalone") and not d.get("prior_round")]


def liaison_followup(record, *, closed=False):
    """A coordination reminder is neither a ballot nor a decision to send a reply."""
    if record.get("continuation_week"):
        return {}
    if record.get("reconcile_required") and not closed:
        return dict(followup_required=True, followup_deferred=False,
                    followup_floor=record.get("current_floor"), followup_reason=RECONCILE_WARNING)
    if (closed or record.get("terminal_stage") or record.get("prior_publication")
            or record.get("earlier_request") or decision_drafts(record) or record.get("live_pending")):
        return {}
    if record.get("pending_timeout") and record.get("timeout_task") in record.get("tasks", ()):
        return dict(followup_required=True, followup_deferred=False, followup_kind="pending_timeout",
                    followup_floor=record["pending_timeout"]["request_floor"],
                    followup_reason=record["agenda_label"])
    for reason in (RECONCILE_CONFIRM, RECONCILE_MATERIAL):
        if reason in record.get("tasks", ()):
            return dict(followup_required=True, followup_deferred=False,
                        followup_floor=record.get("current_floor"), followup_reason=reason)
    pending_update = (record.get("phase") == "pending" and record.get("new_floors")
                      and "核对申请人新增回复" in record.get("tasks", ())
                      and not record.get("formal") and not record.get("weekly_resolution"))
    onboarding = (record.get("agenda_label") == "立项跟进" and record.get("review_optional")
                  and "核对申请人新增回复" in record.get("tasks", ())
                  and not record.get("formal") and not record.get("weekly_resolution"))
    if not (pending_update or onboarding or record.get("needs_reply")):
        return {}
    # Preserve the original request as evidence. Navigation must land on the
    # newest applicant update, even if it answers an older payment request.
    floors = [record.get("current_floor"), (record.get("execution") or {}).get("request_floor"),
              *(record.get("new_floors") or [])]
    floor = max((int(f) for f in floors if re.fullmatch(r"[1-9][0-9]{0,8}", str(f))), default=None)
    return dict(followup_required=True, followup_deferred=bool(record.get("deferred")),
                followup_floor=floor, followup_reason="需回复" if record.get("needs_reply") else
                ("立项跟进" if onboarding else "申请人新回复"))


def project(store, meetings, pre_reviews=(), tracking=None, *, connection=None, board=None, current_week=None):
    """One read snapshot, no writes on page load. Historical records need no data rewrite."""
    from . import committee_agenda, execution_context, publication_coverage, publication_work
    stages = committee_agenda.stages((board or {}).get("classified") or {})

    groups = {}
    def group(week, topic, title=""):
        key = (week, str(topic))
        if key not in groups:
            groups[key] = dict(week=week, topic_id=str(topic), title="", history=[], drafts=[],
                               publications=[], alerts=[], tasks=[], formal=[], outcome="", votes={})
        row = groups[key]
        row["title"] = row["title"] or topic_titles.usable_title(title, topic)
        return row

    titles = {(p["week"], str(p["topic_id"])): p.get("title") for p in pre_reviews}
    by_week = defaultdict(list)
    formal_resolutions = defaultdict(list)
    independent = set()
    resolutions = {}
    meetings[:] = [m for m in meetings if not m.get("automatic")]
    for meeting in meetings:
        meeting.pop("async_entries", None)
        week = date_week(meeting.get("date"))
        if not week:
            continue
        by_week[week].append(meeting)
        for index, res in enumerate(meeting.get("resolutions") or []):
            topic = meeting_topic(res)
            if not topic:
                continue
            row = group(week, topic, res.get("project"))
            row["formal"].append(dict(date=meeting["date"], outcome=res.get("decision"), note=res.get("note"),
                                      budget=res.get("budget"), meeting_id=meeting["id"],
                                      **{k: res[k] for k in REPLY_FIELDS if res.get(k)}))
            if not meeting.get("supplement_week"):
                independent.add((week, topic))
            formal_resolutions[week, topic].append(res)
            resolutions[(str(meeting["id"]), index)] = decision_fields(res)
    with (nullcontext(connection) if connection is not None else store.read_snapshot()) as conn:
        from . import review_calendar, review_reconcile
        links = review_reconcile.links(conn)
        routes = review_calendar.routes(conn, current_week) if current_week else {}
        sessions = {k[len(review_calendar.EVENT):]: review_calendar.session_summary(json.loads(v))
                    for k, v in conn.execute("SELECT key,value FROM meta WHERE key GLOB 'committee_event:*'")}
        manual_times = {k[len("minutes_saved:"):]: v for k, v in
                        conn.execute("SELECT key,value FROM meta WHERE key GLOB 'minutes_saved:*'")}
        generated = {}
        published = agenda_rounds.publication_index(conn)
        slots, order, waiting = weekly_roster.read(conn, board, current_week)
        for when, entries in weekly_minutes.by_week(conn, published=published).items():
            generated[when] = weekly_minutes.build(when, entries)
            meetings.append(generated[when])
            by_week[when].append(generated[when])
            for res in entries:
                row = group(when, meeting_topic(res), res["project"])
                row["weekly_resolution"] = res
        done = {r["key"] for r in conn.execute("SELECT key FROM meta WHERE key GLOB 'record_done:*'")}
        opinions = defaultdict(list)
        for r in conn.execute("SELECT * FROM meeting_opinions ORDER BY username"):
            item = dict(r)
            opinions[(item.pop("week"), item.pop("topic_id"))].append(item)
        deferred, boundaries = {}, {}
        previous = defaultdict(dict)
        recent_materials = {}
        for when, topic in titles:
            previous[topic][when] = dict(bucket="pre_review")
        for cycle in conn.execute("SELECT * FROM agenda_rounds"):
            key = (cycle["week"],cycle["topic_id"])
            info, post = agenda_rounds.project_carry(json.loads(cycle["data"]), key[0], published.get(key[1], ()))
            if key[0] > recent_materials.get(key[1], ("",))[0]:
                material = publication_work.materials(info)
                if material:
                    recent_materials[key[1]] = (key[0], material)
            link = links.get(key)
            effective = (agenda_rounds.effective(conn, key[1], key[0]) if link
                         else agenda_rounds.merge(info, opinions.get(key, [])))
            if post:
                boundaries[key] = post
            prior = agenda_rounds.inactive_publication(info, key[0], post, effective)
            revision = hashlib.sha256(cycle["data"].encode()).hexdigest()
            if info["bucket"] in weekly_roster.RECURRING:
                slots.setdefault(key, {}).update(phase=info["bucket"], title=info["title"], round_number=info["number"],
                                                 current_floor=info.get("floor"), agenda_revision=revision)
            elif key in groups:
                # A linked import can be on the pre-review panel even before
                # anyone votes. Keep the original document's round labels.
                groups[key]["phase"] = info["bucket"]
            previous[key[1]][key[0]] = dict(bucket=info["bucket"], number=info["number"],
                                             handled_posts=info.get("handled_posts", ()))
            if "deferred_fingerprint" in info:
                deferred[key] = info["deferred_fingerprint"]
            if link or prior or effective or info.get("since") or info["past"] or info.get("warning") or info.get("pre_week"):
                row = group(*key,info["title"])
                if link:
                    if key[0] == link["owner"]:
                        row.update(reconciled_week=link["later"], reconcile_required=link["review_required"])
                        if link.get("mode") == "late_round":
                            row.update(reconcile_mode="late_round", material_at=link["material_at"])
                        if link["review_required"]:
                            row["alerts"].append(RECONCILE_WARNING)
                    else:
                        row["continuation_week"] = link["owner"]
                # A separate manual meeting is independent of the automatic carry.
                if prior and key not in independent:
                    row["prior_publication"] = prior
                row.update(phase=info["bucket"],current_floor=info.get("floor"),past_rounds=info["past"],round_number=info["number"],
                           pre_week=info.get("pre_week",""),warning=info.get("warning",""),
                           since=info.get("since",""), agenda_revision=revision)
                if info.get("separate_since"):
                    row["separate_since"] = info["separate_since"]
                opinions[key] = effective
                if (info.get("carried_resolution") and not info.get("warning") and effective
                        and all(i.get("origin_week") for i in effective)):
                    row["origin_week"] = info["parent"]
                    row["carried_resolution"] = info["carried_resolution"]
        for r in conn.execute("SELECT * FROM async_minutes ORDER BY id"):
            previous[r["topic_id"]].setdefault(r["week"], dict(bucket="pre_review"))
            row = group(r["week"], r["topic_id"], r["title"])
            if row.get("continuation_week"):
                # The stored snapshots still belong to their source week, but
                # must not resurface as another active decision on the pointer.
                continue
            if row.get("separate_since") and r["at"] < row["separate_since"]:
                continue
            if row.get("reconcile_mode") == "late_round" and r["at"] < row["since"]:
                # Earlier votes are still visible in past_rounds. Do not use
                # their cached tally or discussion flag for the new material.
                continue
            saved = json.loads(r["opinions"])
            row["requires_discussion"] = bool(saved.get("requires_discussion"))
            row["saved_opinion_fingerprint"] = r["fingerprint"]
            row["confirmed_by"] = saved.get("confirmed_by", "")
            row["confirmed_at"] = r["at"] if row["confirmed_by"] else ""
            row["history"].append(dict(at=r["at"], outcome=r["outcome"], summary=clean_basis_markers(r["summary"] or ""),
                                       opinions=saved["items"]))
            if saved.get("confirmed_by"):
                res = saved.get("resolution") or {}
                row["history"][-1].update(confirmed_by=saved["confirmed_by"], budget=res.get("budget", ""),
                                          **{k: res[k] for k in REPLY_FIELDS if res.get(k)})
            post = boundaries.get((r["week"], r["topic_id"]))
            # Keep an obsolete tally in the immutable history, never as the active outcome.
            row["outcome"] = "" if weekly_minutes.uses_published_votes(saved, post) else r["outcome"]
        latest, outcomes = {}, {}
        for key, items in opinions.items():
            op = opinion_snapshot(key[0], items)
            if not op:
                continue
            outcomes[key] = op["decision"] if op["confirmed_majority"] else ""
            latest[key] = op["fingerprint"]
            row = group(*key, titles.get(key))
            row.update(votes=op["votes"], leaning_votes=op["leaning_votes"], opinions=op["items"],
                       majority=outcomes[key], opinion_fingerprint=op["fingerprint"],
                       deferred=deferred.get(key) == op["fingerprint"])
            if links.get(key, {}).get("reviewed_fingerprint") == op["fingerprint"]:
                row["reconciled_opinions_confirmed"] = True
            if key in titles and not row.get("round_number"):
                row["legacy_pre_review"] = True
            if row.get("carried_resolution") and not row["history"]:
                prior = row["carried_resolution"]
                row["outcome"] = row["carried_outcome"] = prior["decision"]
                detail = " · ".join(filter(None, [prior.get("budget") and prior["budget"]+" USD", prior.get("note")]))
                row["history"].append(dict(at=max(i["updated_at"] for i in items),
                    outcome=prior["decision"], opinions=op["items"],
                    summary=f"沿用 {row['origin_week']} 周决议" + (" · "+detail if detail else "")))
            if ((key in titles or row.get("phase")) and any(not i.get("origin_week") for i in items)
                    and op["confirmed_majority"] and not row["history"] and not row.get("reconciled_week")):
                row["outcome"] = op["decision"]
                row["history"].append(dict(at=max(i["updated_at"] for i in items),
                                           outcome=op["decision"], opinions=op["items"], summary=""))
            from . import review_materials
            if (not row.get("confirmed_by") and not row.get("formal") and
                    review_materials.suspended(conn, key[1], key[0])):
                row.update(outcome="", majority="", votes={}, leaning_votes={}, requires_discussion=True,
                           warning="申请人材料有变化，原意见待复核")
                outcomes[key] = ""
        pending = defaultdict(list)
        for c in conn.execute("""SELECT draft_id,id,updated_at,handled_at FROM review_draft_comments
                WHERE deleted_at IS NULL AND applied_text IS NULL AND superseded_by IS NULL
                AND COALESCE(disposition,'') NOT IN ('不采纳','已被替代')"""):
            pending[c["draft_id"]].append(tuple(c))
        completed = defaultdict(set)
        for r in conn.execute("""SELECT r.draft_id,lower(CASE WHEN u.username IS NULL THEN r.username
                ELSE u.forum_username END) AS member FROM review_draft_reviews r
                LEFT JOIN users u ON u.username=r.username WHERE r.decision IS NOT NULL"""):
            if r["member"] in VOTING_MEMBERS:
                completed[r["draft_id"]].add(r["member"])
        requests = defaultdict(list)
        coverage = defaultdict(list)
        for draft in conn.execute("""SELECT id,topic_id,title,reply_week,reply_number,basis_json,template,publication_anchor,
                published_post_id,published_floor,published_at,publish_on,decision_ack,edited_at,created_at,draft_content,
                round_base IS NOT NULL AND round_base<>draft_content AS modified FROM review_drafts ORDER BY id"""):
            topic, week = draft["topic_id"], draft["reply_week"]
            if not topic.isdigit() or not week:
                continue
            row = group(week, topic, draft["title"])
            try:
                basis = json.loads(draft["basis_json"] or "{}")
            except ValueError:
                basis = {}
            if not isinstance(basis, dict):
                basis = {}
            first = notice_scope.first_notice(draft["basis_json"], draft["draft_content"],
                                              topic=topic, floor=draft["published_floor"])
            standalone = not first and notice_scope.standalone(basis)
            handled = previous[topic].get(week, {}).get("handled_posts", ())
            prior_round = draft["published_post_id"] in handled
            # A standalone receipt may have been composed while opinions existed.
            # A later vote does not make that receipt a stale decision reply.
            op = {} if first else basis.get("committee_opinions") or {}
            ctx = basis.get("draft_context") or {}
            formal = (ctx.get("committee_opinions") or {}).get("formal_review")
            if formal and not row["history"] and op and row.get("phase","pre_review")=="pre_review":
                old = ctx["committee_opinions"]["decision"]
                row["history"].append(dict(at=max((i.get("updated_at","") for i in op["items"]),default=""),
                                           outcome=old, summary=clean_basis_markers(ctx.get("minutes_summary") or ""), opinions=op["items"]))
                row["outcome"] = old if op.get("fingerprint") == latest.get((week,topic)) else ""
            reasons, notices = [], []
            outcome = outcomes.get((week, topic), "")
            original = op.get("decision") or (ctx.get("committee_opinions") or {}).get("decision")
            if op and op.get("fingerprint") != latest.get((week,topic)):
                if outcome and outcome == original:
                    notices.append("评审意见有更新，决议方向未变")
                else:
                    reasons.append("评审决议已变化")
            linked = None
            if basis.get("resolution") and basis.get("meeting_id"):
                key = (str(basis["meeting_id"]), basis.get("resolution_index"))
                # Other topics may be withdrawn and shift a weekly list index.
                if key[0] == "async-" + week:
                    res = row.get("weekly_resolution")
                    linked = decision_fields(res) if res else None
                else:
                    linked = resolutions.get(key)
                if linked != decision_fields(basis["resolution"]):
                    reasons.append("会议决议已变化")
            automatic = basis.get("meeting_id") == "async-" + week
            active_round = round_number((basis.get("resolution") or {}).get("round") or row.get("round_number"))
            formal_state = [decision_fields(dict(f, round="")) for f in formal_resolutions[week, topic]
                            if not active_round or round_number(f.get("round")) in ("", active_round)] if formal or automatic else []
            if any(f[0] != original or any(f[2:]) for f in formal_state):
                reasons.append("已有正式会议记录，请核对")
            floor = draft["published_floor"]
            stamp = hashlib.sha256(json.dumps([outcome if op else None,linked,formal_state]).encode()).hexdigest()
            if not first and not floor and draft["publication_anchor"]:
                material_week, material = recent_materials.get(topic, ("", ""))
                material = material if material_week >= week else ""
                # An independent reply still needs to surface a changed applicant post.
                fingerprint = "" if standalone else latest.get((week, topic), "")
                notices.extend(publication_work.changes(draft["publication_anchor"], fingerprint, material,
                                                        already_compared=standalone or bool(op)))
                stamp += ":" + hashlib.sha256(json.dumps([fingerprint, material]).encode()).hexdigest()
            if draft["decision_ack"] and not first:
                # Once published, later applicant updates belong to subsequent reviews.
                ack = draft["decision_ack"].partition(":")[0] if floor else draft["decision_ack"]
                reasons = [] if ack == stamp else ["决议与本轮提交时不一致"]
                if ack == stamp:
                    notices = []
            # A previous draft acknowledgement cannot discharge a separate
            # cross-week decision review. Unrelated replies do not use that decision.
            if not first and not standalone and not floor and row.get("reconcile_required"):
                reasons.append(RECONCILE_WARNING)
            if not floor and (draft["template"] == "立项 · 因超时关停" or
                              (basis.get("resolution") or {}).get("decision") == "因超时关停"):
                from .pending_timeout import check_draft
                if warning := check_draft(conn, topic, basis.get("resolution") or {}):
                    reasons.append(warning)
            if first:
                reasons, notices = [], []
            if reasons:
                row["alerts"].append("回复 #{} · {}{}".format(draft["reply_number"],"、".join(reasons),
                                     "，已发布请检查是否需更正" if floor else "，发布前请复核"))
            comments = pending[draft["id"]]
            entry = dict(id=draft["id"], created_at=draft["created_at"], number=draft["reply_number"], floor=floor, reasons=reasons,
                         publish_on=draft["publish_on"], published_at=draft["published_at"],
                         notices=notices, decision_stamp=stamp, count=len(completed[draft["id"]]),
                         modified=bool(draft["modified"]), unresolved=len(comments),
                         activity=hashlib.sha256(str((comments,draft["edited_at"])).encode()).hexdigest())
            if basis.get("notice_format") in ("short", "report"):
                entry["notice_format"] = basis["notice_format"]
            if first:
                entry["first_notice"] = first
            elif standalone:
                entry["standalone"] = True
            elif prior_round:
                entry["prior_round"] = True
            receipt = basis.get("resolution") or {}
            if receipt.get("review_scene") and receipt.get("request_floor"):
                requests[topic, str(receipt["request_floor"])].append(
                    dict(week=week, digest=receipt.get("request_hash"), decision=receipt.get("decision"),
                         published=bool(floor), number=draft["reply_number"]))
            row["drafts"].append(entry)
            if floor:
                if not first and not standalone and not prior_round and (row["formal"] or row.get("weekly_resolution")):
                    coverage[week, topic].append(publication_coverage.evidence(
                        floor, draft["draft_content"], basis, linked))
                actual = date_week(draft["published_at"]) or week
                pub = dict(floor=floor, date=draft["published_at"], reply_week=week)
                if first:
                    pub["first_notice"] = True
                elif standalone:
                    pub["standalone"] = True
                elif prior_round:
                    pub["prior_round"] = True
                row["publications"].append(pub)
                if actual != week:
                    group(actual, topic, draft["title"])["publications"].append(pub)
        for (week, topic), card in slots.items():
            row = group(week, topic, card["title"])
            if card.get("terminal_stage") and (week != current_week or topic not in stages):
                row["terminal_stage"] = card["terminal_stage"]
            if not row.get("round_number") and "round_number" in card:
                row.update({key: value for key, value in card.items() if key != "title"})
            if not row.get("round_number"):
                # Board refresh may precede the first agenda sync. Keep a stable
                # memo key without manufacturing a ballot or opening a live round.
                row["phase"] = card["phase"]
                if not row["formal"]:
                    row["round_number"] = weekly_roster.initial_number(
                        week, card["phase"], previous[topic], published.get(topic, ()))
            if row["phase"] in weekly_roster.RECURRING:
                row["roster"] = True
                if deferred.get((week, topic)) == "" and not row.get("opinion_fingerprint"):
                    row["deferred"] = True
                floor = waiting.get((week, topic), 0)
                if row.get("reconcile_mode") == "late_round" and (row["reconciled_week"], topic) in links:
                    floor = waiting.get((row["reconciled_week"], topic), floor)
                if (row["phase"] == "in_progress" and floor and not any(
                        post["reply_week"] <= week and post["floor"] >= floor
                        for post in published.get(topic, ()))):
                    row["needs_reply"] = True
        for key, rank in order.items():
            if key in groups:
                groups[key]["agenda_order"] = rank
        # Only the uncompleted items on the host's queue are awaiting a live decision.
        live = conn.execute("SELECT week,payload FROM live_meeting").fetchone()
        if live:
            session = json.loads(live["payload"])
            for card in session["queue"][len(session["completed"]):]:
                row = groups.get((live["week"], card["topic_id"]))
                if row:
                    row["live_pending"] = True
        # Only the active week can follow live evidence or the latest ledger.
        # Older minutes display their own recorded terms and decision only.
        for (when, topic), row in groups.items():
            if sessions.get(when):
                row["session_summary"] = sessions[when]
            if row["formal"] and (saved_time := manual_times.get(when+":"+topic)):
                row["manual_saved_at"] = saved_time
            if when == current_week and stages.get(topic) in ("rejection", "completion", "closure"):
                # Keep this week's original seat and notes even after a label change.
                row["terminal_stage"] = stages[topic]
            elif when == current_week and topic in stages:
                row.pop("terminal_stage", None)
            if notices := coverage.get((when, topic)):
                warning = publication_coverage.warning(row, formal_resolutions.get((when, topic)), notices)
                if warning:
                    row["publication_warning"] = warning
                    row["alerts"].append(warning)
            target = routes.get(topic, {}).get("week", current_week)
            if when == current_week and target != when and not row["formal"]:
                row["continuation_week"] = target
            if row.get("continuation_week"):
                continue
            if row.get("phase") == "in_progress" and when == target:
                evidence = execution_context.describe(conn, topic, when, meetings=meetings, current_week=current_week)
                row["execution"] = evidence
                if evidence.get("has_evidence"):
                    row["needs_reply"] = bool(evidence.get("needs_reply"))
            effective = when == current_week or (when == target and row.get("phase") == "pending")
            if effective and row.get("phase") in weekly_roster.RECURRING and not row.get("terminal_stage"):
                info = agenda_rounds.read(conn, topic, when) or dict(bucket=row["phase"])
                row.update(agenda_status.describe(conn, topic, when, info, row.get("opinions"),
                                                  execution=row.get("execution"), meetings=meetings))
                if row["phase"] == "pending" and when == target:
                    data = pending_timeout.read(conn, topic)
                    if data.get("state") == "overdue":
                        row["pending_timeout"] = data
                        if row["agenda_label"] != "超时关停已记录" and not decision_drafts(row):
                            row["timeout_task"] = row["agenda_label"]
                            row["tasks"].append(row["timeout_task"])
            # Permit a human correction on the original, unpublished row only.
            # Keep reminders on one active review period.
            if (when != target and row["formal"] and row.get("phase") == "pending"
                    and stages.get(topic, "pending") == "pending" and not decision_drafts(row)):
                data = pending_timeout.read(conn, topic)
                if data.get("state") == "overdue" and when >= date_week(data["due_at"]):
                    row.update(pending_timeout=data, agenda_hint=pending_timeout.hint(data),
                               agenda_label="超时 · 原决议待核对")
            originals = formal_resolutions.get((when, topic)) or [row.get("weekly_resolution") or {}]
            if not decision_drafts(row):
                for original in originals:
                    if original.get("decision") == pending_timeout.DECISION:
                        reason = pending_timeout.check_draft(conn, topic, original)
                        if reason or stages.get(topic, "pending") != "pending":
                            row["timeout_invalid"] = reason or "项目已不在 Pending，请核对原关停决议"
                            row["alerts"].append(row["timeout_invalid"])
                            break
            # A new Wednesday alone does not justify another reply to the same
            # request. Compare exact floors and content when available. An
            # interim receipt or a request for evidence may lead to a verdict.
            evidence = row.get("execution") or {}
            decisions = row["formal"] or [row.get("weekly_resolution") or {}]
            for item in decisions:
                if not item.get("review_scene") and not evidence.get("request_floor"):
                    continue
                target = item.get("request_floor") or evidence.get("request_floor")
                digest = item.get("request_hash") or evidence.get("request_hash")
                outcome = item.get("outcome") or item.get("decision")
                for prev in reversed(requests.get((topic, str(target)), ())):
                    if prev["week"] >= when or (digest and prev["digest"] and digest != prev["digest"]):
                        continue
                    if (prev["published"] and not outcome or
                            prev["decision"] in (INTERIM, "待补充说明") and outcome and outcome != prev["decision"]):
                        continue
                    row["earlier_request"] = prev
                    break
        floors = {r["topic_id"]:json.loads(r["floors"]) for r in conn.execute("SELECT * FROM applicant_floors")}
        topic_titles.fill(groups.values(), conn, board=board, meetings=meetings, pre_reviews=pre_reviews, tracking=tracking)
    last = {}
    for row in groups.values():
        topic = row["topic_id"]
        for pub in row["publications"]:
            if topic not in last or (pub["floor"], row["week"]) > (last[topic][0],last[topic][1]["week"]):
                last[topic] = (pub["floor"], row)
    for topic, (floor, row) in last.items():
        row["new_floors"] = [n for n in floors.get(topic,[]) if n > floor]
    for row in groups.values():
        row["title"] = row["title"] or "#" + row["topic_id"]
        if row["history"]:
            if not row["outcome"] and not row.get("past_rounds"):
                row["alerts"].append("原决议已失效，待复核")
            if row.get("requires_discussion") and not row["formal"]:
                row["alerts"].append("本轮表态待会议确认")
            if row.get("phase") != "in_progress" and not row.get("origin_week") and not row.get("weekly_resolution") and row["outcome"] == "通过" and any(re.search(r"条件|预算|比例|分期|金额", i["note"])
                                               for i in row.get("opinions", [])):
                row["alerts"].append("请核对资助条件及预算，表态不代表付款")
            row["summary"] = row["history"][-1]["summary"]
            if not by_week[row["week"]] or row.get("origin_week") and row["week"] not in generated:
                auto = weekly_minutes.build(row["week"], [])
                meetings.append(auto)
                by_week[row["week"]].append(auto)
                generated[row["week"]] = auto
            target = generated.get(row["week"]) or next((m for m in by_week[row["week"]] if any(meeting_topic(r)==row["topic_id"]
                           for r in (m.get("resolutions") or []))), by_week[row["week"]][0])
            target.setdefault("async_entries", []).append(row)
        # Do not generate retrospective follow-ups from imported meeting minutes.
        active = row["week"] >= "2026-12-09"
        if row.get("reconcile_required"):
            row["tasks"] = ["复核跨周评审"]
            row["needs_reply"] = False
            continue
        if row["alerts"] and (active or row["drafts"]):
            row["tasks"].append("复核决议与回复")
        if row.get("new_floors"):
            row["tasks"].append("核对申请人新增回复")
        for item in (row["formal"] if active else []):
            note = str(item["note"] or "")
            if item["outcome"] == "完成":
                row["tasks"].append("核对结项记录及 Notion")
            if (item["outcome"] in ("", None, "反馈") and not item.get("funding_action")
                    and re.search(r"(批准|同意|安排).{0,12}(拨付|打款|支付|拨款)", note)
                    and not re.search("已付|已打款|已支付|暂不|不同意", note)):
                row["tasks"].append("跟进付款并核对交易")
            if re.search(r"(请|要求|等待).{0,12}(提交|补充|提供)", note) and not row.get("new_floors"):
                row["tasks"].append("跟踪申请人补充材料")
        decisions = row["formal"] or [row.get("weekly_resolution") or {}]
        outcomes = {item.get("outcome") or item.get("decision") for item in decisions}
        # Follow the recorded outcome, not a phrase quoted from a previous week.
        structured = any(f.get("review_scene") for f in decisions)
        no_reply = "暂无沟通" in outcomes or any(not f.get("review_scene") and
                    NO_REPLY.search(str(f.get("note") or "")) for f in decisions)
        funds = bool(outcomes & FUNDING) or any(
            f.get("funding_action") in ("all", "approve") and f.get("payout_ckb") not in (None, "", "0")
            and not settlement.recorded(dict(f, decision=f.get("outcome") or f.get("decision")))
            for f in decisions)
        if active and funds and not row.get("prior_publication") and "跟进付款并核对交易" not in row["tasks"]:
            row["tasks"].append("跟进付款并核对交易")
        evidence = row.get("execution") or {}
        if active and not row.get("prior_publication"):
            if outcomes.intersection(SETTLEMENT):
                row["tasks"].append("核对结项记录及 Notion")
            if structured and any(str(name).startswith("关停") for name in outcomes):
                row["tasks"].append("核对关停记录及 Notion")
            if ("待补充说明" in outcomes or evidence.get("waiting") and evidence.get("request_floor")
                    and not structured) and not row.get("new_floors"):
                row["tasks"].append("跟踪申请人补充材料")
        if row.get("phase") == "in_progress" and any(not o.get("origin_week") for o in row.get("opinions", [])):
            row["needs_reply"] = True
        if (not structured and evidence.get("has_evidence") and not row.get("opinions")
                and (evidence.get("quiet") or evidence.get("waiting"))):
            row.pop("needs_reply", None)
        drafted = decision_drafts(row)
        if (no_reply or drafted or row.get("prior_publication") or row.get("earlier_request")
                or row.get("terminal_stage") or evidence.get("terminal")):
            row.pop("needs_reply", None)
        if (active and not row.get("prior_publication") and not row.get("timeout_invalid") and (row["formal"] or
                not row.get("origin_week") and row["outcome"] and not row.get("requires_discussion")
                and not row.get("warning") and not row.get("deferred") and
                (row.get("phase") != "in_progress" or row.get("weekly_resolution")))
                and not drafted and not row.get("earlier_request") and not no_reply):
            row["tasks"].append("起草阶段性回复" if INTERIM in outcomes else "起草正式回复")
        elif (row.get("reconciled_week") and (row.get("majority") or row.get("reconcile_mode") == "late_round")
              and not row.get("deferred")
              and not row["formal"] and not row.get("weekly_resolution") and not drafted
              and not row.get("earlier_request") and not row.get("prior_publication") and not row.get("terminal_stage")):
            row["tasks"].append(RECONCILE_CONFIRM if row.get("majority") else RECONCILE_MATERIAL)
        elif active and row.get("needs_reply"):
            row["tasks"].append("核对并回复申请人")
        for draft in row["drafts"]:
            if draft["floor"]:
                continue
            label = "回复 #"+str(draft["number"])
            if draft["unresolved"]:
                row["tasks"].append(f"{label} · {draft['unresolved']} 条批注待处理")
            if draft["modified"]:
                row["tasks"].append(label+" · 修改待提交新一轮审阅")
    projects = {str(p.get("topic_id")):p for p in (tracking or {}).get("projects",[]) if isinstance(p,dict)}
    for row in groups.values():
        info = projects.get(row["topic_id"], {})
        row["project"] = {k: info[k] for k in ("current_status","proposed_amount","actual_amount",
                          "proposed_amount_source","actual_amount_source") if info.get(k) not in (None,"")}
        row["tasks"] = list(dict.fromkeys(row["tasks"]))
        row["task_keys"] = {}
        for task in row["tasks"]:
            payload = [row["topic_id"],row["week"],task,row["formal"],row.get("new_floors"),
                       latest.get((row["week"],row["topic_id"])),row["drafts"]]
            if row.get("timeout_task") == task:
                payload = [row["topic_id"], row["pending_timeout"]["key"], task]
            key = "record_done:" + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            if key not in done:
                # Historical completion keys include the original wording. Change
                # only the displayed label so switching modes never reopens work.
                label = task if config.NOTION_ENABLED else task.removesuffix("及 Notion")
                row["task_keys"][label] = key
        row["tasks"] = list(row["task_keys"])
        if row.get("continuation_week"):
            row.update(needs_reply=False, followup_required=False, tasks=[], task_keys={})
        elif row.get("reconcile_required") or row["week"] == routes.get(row["topic_id"], {}).get("week", current_week):
            row.update(liaison_followup(row))
    return sorted(groups.values(), key=lambda x:x["week"], reverse=True)
