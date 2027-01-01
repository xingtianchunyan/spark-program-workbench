"""Keep the latest complete Talk observation separate from the adopted review basis.

A full scan may discover a newer post even when the agenda is locked. A
single-project refresh is an explicit, version-checked operation. It never
pulls another project's materials or runs a workflow.
"""
from . import (agenda_rounds, agenda_scan, async_scene, committee_agenda, execution_signals,
               forum_intake, forum_refresh, legacy, meeting_agenda, review_calendar as calendar,
               review_reconcile, weekly_roster)
from .storage import ReviewConflict, checksum
from . import review_impact, review_window

def record_failure(store, topic, stamp, reason):
    """Only pass local diagnostic strings here. Never persist exception bodies."""
    with store.transaction() as conn:
        calendar.put(conn, forum_intake.REVIEW_FAILURE + topic, dict(at=stamp, reason=reason))


def _newer(first, second):
    # Legacy panel caches sometimes carry a date without timezone. Those
    # markers may never displace a newer, complete forum observation.
    try:
        return bool(first) and (not second or agenda_scan._stamp(first) > agenda_scan._stamp(second))
    except (ValueError, TypeError, AttributeError):
        return False


def _comparison(conn, topic, week, info, bucket):
    """Look back one seat for evidence only. Never borrow votes or authority to submit."""
    if info.get("floor") or info.get("execution_materials") or info.get("applicant_materials"):
        return info
    if info.get("since") or info.get("past") or info.get("handled_posts"):
        return {}
    stage = bucket or info.get("bucket") or weekly_roster.snapshot(conn, week).get(
        "members", {}).get(topic, {}).get("phase")
    if stage not in agenda_rounds.BUCKETS or info.get("bucket", stage) != stage:
        return {}
    prior = calendar.earlier(week)
    old = agenda_rounds.read(conn, topic, prior)
    key = "execution_materials" if stage == "in_progress" else "applicant_materials"
    if (old.get("bucket") != stage or not old.get("floor") or not (old.get(key) or {}).get("1")
            or agenda_rounds.publications(conn, topic, prior) or agenda_rounds.publications(conn, topic, week)):
        return {}
    return old


def status(conn, topic, week, *, bucket=None):
    info = agenda_rounds.read(conn, topic, week)
    panel = calendar.get(conn, "panel_posts:" + topic)
    source = forum_intake.read(conn, topic)
    failure = calendar.get(conn, forum_intake.REVIEW_FAILURE + topic)
    basis = info.get("floor", 0)
    latest = basis
    observed = source.get("observed_at", "")
    changed = []
    evidence = source.get("review")
    reference = _comparison(conn, topic, week, info, bucket) if source or panel else info
    compared = reference.get("floor") or 0
    unbound = not (basis or info.get("execution_materials") or info.get("applicant_materials"))
    # A separate, explicit refresh of all known posts can be newer than the
    # stored board observation. Never report that older observation as new.
    if _newer(panel.get("at"), observed):
        observed = panel["at"]
        latest = panel.get("floor", basis)
        if compared and latest > compared:
            changed = [latest]
        if compared and latest == compared:
            for floor, key, field in ((1, "body", "body_hash"), (latest, "latest_hash", "latest_hash")):
                if (reference.get(key) and panel.get(field) and reference[key] != panel[field]
                        and floor not in changed):
                    changed.append(floor)
        # A newer panel timestamp does not prove that its two-post cache
        # includes all applicant requests in the last complete capture.
        if (compared and reference.get("bucket") == "in_progress" and evidence
                and evidence["latest"] > max(compared, latest)):
            extra = [int(n) for n in evidence["materials"] if int(n) > max(compared, latest)
                     and review_impact.requires_review(reference, evidence.get("impact", {}), [n])]
            if extra:
                changed = sorted(set(changed + extra))
                latest, observed = evidence["latest"], source["observed_at"]
    elif evidence is not None:
        latest = evidence["latest"]
        known = reference.get("execution_materials") or reference.get("applicant_materials")
        current = evidence["materials"]
        if isinstance(known, dict) and known:
            changed = sorted(int(n) for n in current.keys() | known.keys() if current.get(n) != known.get(n))
            if reference.get("bucket") == "in_progress" and evidence.get("impact"):
                changed = [n for n in changed if review_impact.requires_review(reference, evidence["impact"], [n])]
        elif compared:
            changed = sorted(int(n) for n in current if int(n) > compared)
        if compared and "1" not in current and 1 not in changed:
            changed.insert(0, 1)
    elif source:
        # Earlier snapshots did not include semantic hashes. A floor gap is
        # observable, but edits cannot be inferred from redacted excerpts.
        posts = source.get("posts", {})
        owner = posts.get("1", {}).get("username", "").casefold()
        if owner:
            latest = max(int(n) for n, p in posts.items() if p.get("username", "").casefold() == owner)
            if compared and latest > compared:
                changed = [latest]
    failed = bool(failure and not _newer(observed, failure["at"]))
    reason = ""
    if failed:
        reason = failure["reason"]
    elif changed:
        reason = "申请人材料有变化，请更新本项目并复核第 " + "、".join(map(str, changed)) + " 楼"
        if basis and reference.get("bucket") == "in_progress" and max(changed) > basis:
            reason = f"评审依据为第 {basis} 楼，" + reason
    elif unbound and (observed or source or panel or info.get("change") == "每周重新评审"):
        reason = "本期材料待同步，请先更新本项目材料"
    return dict(observed_at=observed, latest_floor=latest, basis_floor=basis, changed_floors=changed,
                pending=bool(reason), reason=reason, complete=bool(observed and not failed),
                awaiting_sync=bool(unbound and reason and not failed and not changed),
                version=checksum([topic, week, calendar.material(info), latest, changed, reason,
                                  evidence if changed else None]))


def guard(conn, topic, week):
    """Run inside the same SQLite write transaction as the opinion."""
    info = agenda_rounds.read(conn, topic, week)
    if info and info.get("bucket") not in agenda_rounds.BUCKETS:
        return
    state = status(conn, topic, week)
    if state["pending"]:
        raise ReviewConflict(state["reason"] + "。本次未提交，请保留输入。")


def suspended(conn, topic, week):
    """A later capture can suspend an automatic tally, never rewrite a past decision."""
    if not committee_agenda.TOPIC.fullmatch(str(topic)):
        return False
    event = calendar.get(conn, calendar.EVENT + week)
    if calendar.closed_for(event, topic):
        return topic in event.get("suspended", ())
    if conn.execute("SELECT 1 FROM agenda_rounds WHERE topic_id=? AND week>? LIMIT 1",
                    (topic, week)).fetchone():
        return False
    state = status(conn, topic, week)
    if not state["changed_floors"]:
        return False
    info = agenda_rounds.read(conn, topic, week)
    return bool(info and not agenda_rounds.closed(conn, topic, week, info))


def align_correction(conn, topic, week, info, card):
    """A manual correction before the late observation already opened a new seat.

    Reuse that empty seat only when the freshly detected scene agrees and
    nobody has submitted against the provisional evidence.
    """
    if (not info.get("execution_override") or "调整评审事项" not in info.get("change", "")
            or info.get("execution_ballots") or agenda_rounds.effective(conn, topic, week)):
        return
    signal = execution_signals.describe(conn, topic, week)
    if signal.get("scene") == info["execution_override"]:
        info.update(floor=card["latest_op_floor"], body=card["body_hash"], latest_hash=card["latest_hash"],
                    execution_materials=card["execution_materials"])
        agenda_rounds.write(conn, topic, week, info)


def _target(store, conn, topic, week, now):
    if meeting_agenda.week_start(now) != week:
        raise ReviewConflict("仅可更新当前材料周的项目，请核对补评归属")
    board = (legacy.load_cache() or {}).get("classified") or {}
    info = store.agenda_context(topic, week, connection=conn)
    stage = committee_agenda.stages(board).get(topic)
    # A cold roster may not have opened the current week yet.
    bucket = info.get("bucket") or stage or "pre_review"
    if bucket == "pre_review" and not stage:
        board = board.get("spark_program") or {}
    elif stage != bucket or bucket not in agenda_rounds.BUCKETS:
        raise ReviewConflict("项目阶段已变化，请刷新上会项目")
    post = next((row for row in board.get(bucket, []) if str(row.get("id")) == topic), None)
    roster = weekly_roster.snapshot(conn, week).get("members", {}).get(topic, {})
    if not post or roster.get("terminal_stage"):
        raise ReviewConflict("项目不在当前评审名册，请刷新上会项目")
    calendar.assert_open(conn, week, now, topic=topic)
    if calendar.live_week(conn, "") or calendar.get(conn, calendar.EVENT + week).get("status") == "finished":
        raise ReviewConflict("实时会议进行中或本期已结束，不能替换材料")
    pair = review_reconcile.links(conn).get((week, topic))
    # The original period retains the merged votes. Once it is closed,
    # the next period may inspect new evidence even before the first vote.
    if not (pair and pair["later"] == week and
            calendar.closed_for(calendar.get(conn, calendar.EVENT + pair["owner"]), topic)):
        review_reconcile.guard(conn, topic, week, archive=True)
    if calendar.input_routes(conn, week, now).get(topic, {}).get("week", week) != week:
        raise ReviewConflict("项目正在原期补评，请先核对评审归属")
    if info["closed"] or info.get("prior_publication"):
        raise ReviewConflict("该轮已发布，请先核对新申请并开启新一轮评审")
    if async_scene._has_resolution(conn, topic, week, info.get("number", 1), legacy.decision_meetings(conn), refresh=True):
        raise ReviewConflict("本轮已有决议，请先核对会议纪要")
    if next(agenda_rounds.decision_drafts(conn, week, topic), None):
        raise ReviewConflict("本轮已有回复草稿，请先核对审阅队列")
    from . import review_matters
    state = review_matters._read(conn, week, topic)
    return post, bucket, checksum([info["token"], state, calendar.get(conn, calendar.EVENT + week),
                                   forum_intake.read(conn, topic).get("posts", {})])


class _ReviewNeeded(Exception):
    """Exit the transaction without publishing a candidate observation."""


def _preview(topic, week, actor, snapshot, revision, floors, *, batch):
    """An inline excerpt, not an archive or a reusable token to read a post."""
    from . import mcp_access, review_thread
    if actor not in mcp_access.MEMBERS or not floors or snapshot["topic_id"] != topic:
        return None
    posts = snapshot["posts"]
    owner = posts.get("1", {}).get("username", "").casefold()
    if not owner or owner in mcp_access.MEMBERS:
        return None
    rows = []
    # A batch returns at most one short sample per seat. Recheck one topic
    # for the longer view. The client must discard it when the context changes.
    limit, size = (1, 512) if batch else (3, 4096)
    for n in sorted(set(floors), reverse=True):
        post = posts.get(str(n), {})
        if (post.get("restricted", True) or post.get("username", "").casefold() != owner
                or snapshot["review"]["materials"].get(str(n)) is None):
            continue
        row = review_thread._post(topic, n, post, owner)
        row.update(text=row["text"][:size], partial=len(row["text"]) > size)
        rows.append(row)
        if len(rows) == limit:
            break
    if not rows:
        return None
    return dict(topic_id=topic, week=week, check_version=revision, adopted=False, can_reference=False,
                observed_at=snapshot["observed_at"], text_format="redacted_plain_text",
                posts=rows, omitted=len(set(floors)) - len(rows))


def _affected(conn, topic, week, bucket, before, snapshot):
    # The delivery digest deliberately ignores some payment-only edits.
    # A committee refresh must check the unmasked applicant evidence too.
    prior = _comparison(conn, topic, week, before, bucket)
    known = prior.get("execution_materials") or prior.get("applicant_materials") or {}
    current = snapshot["review"]["materials"]
    if "1" in known:
        impact = snapshot["review"].get("impact", {})
        return sorted(int(n) for n in known.keys() | current.keys()
                      if known.get(n) != current.get(n)
                      and not (bucket == "in_progress" and n not in known and impact.get(n, {}).get("report")))
    # Without a complete reference, don't infer safety from the last floor.
    if (before.get("floor") or before.get("inherited") or before.get("past")
            or agenda_rounds.effective(conn, topic, week)
            or agenda_rounds.read(conn, topic, calendar.earlier(week))):
        return None
    return []


def _inspect(store, topic, week, actor, fetch, clock, *, check, version=None, batch=False):
    """Run the actual adoption in a transaction. Roll it back if confirmation is needed."""
    meeting_agenda.opinion_key(topic, week)
    with store.read_snapshot() as conn:
        target = _target(store, conn, topic, week, clock())
    post, bucket, _ = target
    try:
        source = fetch(topic)
    except Exception:
        reason = "获取 Talk 主题失败，请稍后重试"
        if not check:
            record_failure(store, topic, clock(), reason)
        raise ReviewConflict(reason) from None
    stamp = clock()
    try:
        try:
            data = agenda_scan._prepare(post, source, stamp, bucket)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise agenda_scan._KeepOriginal("论坛返回格式或时间无效") from None
        with store.transaction() as conn, legacy._LOCK:
            if target != _target(store, conn, topic, week, clock()):
                raise ReviewConflict("读取期间名册、轮次或委员意见变化，请刷新后重试")
            before = agenda_rounds.read(conn, topic, week)
            forum_intake.capture(store, post, source, stamp, connection=conn)
            snapshot = forum_intake.read(conn, topic)
            revision = checksum([topic, week, target, snapshot["posts"], snapshot["review"]])
            if version is not None and version != revision:
                raise ReviewConflict("评审或论坛材料已变化，请重新检查后再采用")
            floors = _affected(conn, topic, week, bucket, before, snapshot) if check else []
            review_window.begin_independent(conn, week, topic, stamp)
            agenda_scan._commit(conn, topic, week, agenda_rounds.read(conn, topic, week), data, explicit=True)
            result = status(conn, topic, week)
            after = agenda_rounds.read(conn, topic, week)
            protected = ("number", "warning", "past", "inherited", "execution_ballots",
                         "execution_targets", "opinion_bases")
            if check and (floors != [] or result["pending"] or
                          (before and any(before.get(k) != after.get(k) for k in protected))):
                raise _ReviewNeeded
            store.audit_in(conn, actor, "review_topic_refreshed", topic, dict(
                week=week, before=before.get("floor"), after=result["basis_floor"], version=result["version"]))
    except _ReviewNeeded:
        reason = "缺少可靠的材料参照" if floors is None else "更新可能影响评审"
        result = dict(outcome="review", version=revision, changed_floors=floors or [],
                      message=reason + "，原材料和计票保留，需联络员核对后采用")
        preview = _preview(topic, week, actor, snapshot, revision, floors, batch=batch)
        if preview:
            result["preview"] = preview
        return result, None
    except (agenda_scan._KeepOriginal, forum_intake.IntakeError) as exc:
        reason = "核对论坛材料失败，" + str(exc)
        if not check:
            record_failure(store, topic, stamp, reason)
        raise ReviewConflict(reason) from None
    if check:
        result = dict(outcome="updated", version=revision, changed_floors=[], message="材料已核对并同步")
    return result, data


def refresh(store, topic, week, actor, *, fetch, clock, check=False, version=None):
    """Fetch without holding a database lock. Publish only after a successful commit."""
    if not forum_refresh.claim("manual"):
        raise ReviewConflict("正在采集论坛材料，请稍后重试")
    try:
        result, data = _inspect(store, topic, week, actor, fetch, clock, check=check, version=version)
        if data:
            with legacy._LOCK:
                legacy.merge_scanned_topic(topic, *data)
        return result
    finally:
        forum_refresh.release()


def check_all(store, week, actor, *, fetch, clock, on_ready):
    """Apply the same check to each project. Unconfirmed sources never enter the shared cache."""
    if not forum_refresh.claim("meeting_items"):
        return dict(legacy.meeting_items_get(refresh_if_empty=False), status="busy", message="已有论坛任务正在运行")
    try:
        board = (legacy.load_cache() or {}).get("classified") or {}
        checks, accepted = {}, {}
        for _, post in legacy.meeting_sources(board):
            topic = str(post.get("id"))
            if not committee_agenda.TOPIC.fullmatch(topic) or topic in checks:
                continue
            try:
                result, data = _inspect(store, topic, week, actor, fetch, clock, check=True, batch=True)
            except ReviewConflict as exc:
                result, data = dict(outcome="failed", changed_floors=[], message=str(exc)), None
            checks[topic] = result
            if data:
                accepted[topic] = data
        failed = [k for k, v in checks.items() if v["outcome"] == "failed"]
        review = len(checks) - len(accepted) - len(failed)
        stamp = clock()
        if meeting_agenda.week_start(stamp) != week:
            raise ReviewConflict("检查期间已换周，请刷新当前评审期")
        state = "failed" if failed and len(failed) == len(checks) else "partial" if failed or review else "ok"
        message = f"已同步 {len(accepted)} 个项目，待联络员核对 {review} 个，未更新 {len(failed)} 个" if failed or review else ""
        if accepted:
            with legacy._LOCK:
                old = legacy.meeting_items_get(refresh_if_empty=False)
                if state == "ok" or not weekly_roster.current_agenda(week, old).get("updated_at"):
                    combined = _combine(accepted, stamp)
                    if state != "ok":
                        combined[0].update(status=state, message=message, last_success_at="")
                    legacy.publish_meeting_items(*combined)
                else:
                    for key, data in accepted.items():
                        legacy.merge_scanned_topic(key, *data, allow_insert=True)
            # Reconcile overlapping periods only against a complete, approved roster.
            if state == "ok":
                on_ready(combined[0])
        return dict(legacy.meeting_items_get(refresh_if_empty=False), checks=checks, status=state,
                    message=message, failed_topics=failed)
    finally:
        forum_refresh.release()


def _combine(accepted, stamp):
    items = {k: [] for k in agenda_rounds.BUCKETS}
    combined = dict(items=items, applicant_updates={}, pending_observations={}, author_floors={},
                    topic_at={k: data[0]["updated_at"] for k, data in accepted.items()},
                    updated_at=stamp, last_success_at=stamp, status="ok", message="", failed_topics=[])
    snapshots, observations, history = {}, {}, {}
    for refreshed, texts, events, posts in accepted.values():
        for group, rows in refreshed["items"].items():
            items[group].extend(rows)
        for key in ("applicant_updates", "pending_observations", "author_floors"):
            combined[key].update(refreshed[key])
        snapshots.update(texts)
        observations.update(events)
        history.update(posts)
    for rows in items.values():
        rows.sort(key=lambda row: row.get("last_op_time", ""))
    return combined, snapshots, observations, history
