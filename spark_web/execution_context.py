"""Connect observed forum events and locked grants to a single active round."""
import re

from . import agenda_rounds, execution_decisions, execution_scenes


_TALK_FLOOR = re.compile(
    r"https?://talk\.nervos\.org/t/(?:[^/\s?#]+/)?([0-9]{1,15})/([0-9]{1,15})(?![a-z0-9_-])", re.I)


def _unverified_link(conn, topic, basis, note):
    """An explicit link can prompt a check, not adopt a post or retarget a vote."""
    floors = [n for key, n in _TALK_FLOOR.findall(note) if key == str(topic) and basis and int(n) > basis]
    if not floors:
        return
    from . import forum_intake
    posts = forum_intake.read(conn, topic).get("posts", {})
    owner = posts.get("1", {}).get("username", "").casefold()
    for floor in floors:
        # A verified committee reply or community comment is not a new applicant submission.
        author = posts.get(floor, {}).get("username", "").casefold()
        if not owner or not author or author == owner:
            return floor


def _target_warning(info, signal):
    """A changed suggestion cannot establish which post an existing ballot reviewed."""
    targets = info.get("execution_targets", {})
    current = signal.get("request_floor", "")
    for member in info.get("execution_ballots", {}):
        if member in targets:
            if targets[member] != current:
                return "本轮事项楼层已变化，请核对此前意见对应的原帖"
        elif current and signal.get("review_items"):
            return "本轮有旧版意见未记录对应楼层，请核对后再确认决议"
    return ""


def describe(conn, topic, week, *, meetings=None, overview=None, current_week=None):
    from . import execution_signals, execution_funds
    info = agenda_rounds.read(conn, topic, week)
    signal = execution_signals.describe(conn, topic, week, meetings=meetings) or {}
    # A current view may point back to a reconciled, already published round.
    # Its frozen snapshot predates the reply. Only a live terminal decision can
    # supersede that signal, never the original round, ballots or grant ledger.
    if (current_week and current_week > week and not signal.get("terminal")
            and agenda_rounds.closed(conn, topic, week, info)):
        live = execution_signals.describe(conn, topic, current_week, meetings=meetings) or {}
        if live.get("terminal"):
            signal = live
    suggested = signal.get("scene") or "progress"
    manual = info.get("execution_override")
    scene = manual or info.get("execution_scene") or suggested
    if overview is None:
        funds = execution_funds.snapshot(conn, topic, week=week, round_number=str(info.get("number", 1)),
                                          meetings=meetings)
    else:
        # Read-only proposal details include this round. Editors still use the pre-round snapshot.
        funds = {k: overview[k] for k in ("grant_usd", "grant_ckb", "grant_source", "paid_ckb",
                                          "reserved_ckb", "funding_evidence", "warning")}
        if overview["incomplete"]:
            funds.update(paid_ckb="", reserved_ckb="")
    notices = funds.pop("funding_evidence", "")
    result = dict(reason="", request_floor="", request_summary="", recommendation="", reminder_level="gentle",
                  needs_reply=False, waiting=False, checklist="", follow_up="")
    result.update(signal)
    result.update(funds)
    if notices:
        result["evidence"] = "\n".join(filter(None, [notices, result.get("evidence")]))
    result.update(scene=scene, suggested_scene=suggested, manual=bool(manual), partial_settlement=True,
                  has_evidence=bool(signal or manual or info.get("execution_scene")),
                  scenes=execution_scenes.SCENES, choices=execution_scenes.SCENES[scene],
                  warning=" · ".join(filter(None, [signal.get("warning"), funds.get("warning"),
                                                   _target_warning(info, signal)])))
    # The generic warning also controls grant editing. Keep this ballot check separate.
    if scene == "progress" and suggested in ("final", "milestone") and result.get("request_floor"):
        kind = "最终" if suggested == "final" else "阶段"
        result["reminder_conflict"] = f"第 {result['request_floor']} 楼有{kind}验收申请，与日常催更不一致，请核对评审事项"
    # Keep the saved review scene for history, without reopening a published final decision.
    if signal.get("terminal"):
        result.update(quiet=True, needs_reply=False, waiting=False, recommendation="")
    elif scene != suggested:
        result.update(recommendation="", needs_reply=scene != "progress", waiting=False)
    if not manual and not info.get("execution_scene") and any(
            item.get("decision") and not item.get("review_scene")
            for item in agenda_rounds.effective(conn, topic, week)):
        result["legacy"] = True
    return result


def with_request(row, context):
    result = dict(row)
    floor = result.get("request_floor")
    if floor and str(floor) == str(context.get("request_floor")) and context.get("request_hash"):
        result["request_hash"] = context["request_hash"]
    elif not floor or str(floor) != str(context.get("request_floor")):
        result.pop("request_hash", None)
    return result


def primary_request(context):
    """Never copy a mixed list of other floors into one decision or draft."""
    fields = {key: context[key] for key in ("request_floor", "request_hash", "request_summary") if context.get(key)}
    if context.get("primary_summary"):
        fields["request_summary"] = context["primary_summary"]
    return fields


def set_scene(conn, topic, week, info, scene, actor, now, *, asynchronous=False):
    from . import review_reconcile
    review_reconcile.guard(conn, topic, week, resolution=True)
    if info.get("bucket") != "in_progress" or not isinstance(scene, str) or scene not in execution_scenes.SCENES:
        raise ValueError("请选择进行中项目的评审事项")
    old = describe(conn, topic, week)
    if old["scene"] != scene or old.get("legacy"):
        review_reconcile.guard(conn, topic, week, archive=True)
        role = "联络员" if asynchronous else "主持人"
        reason = role + "调整评审事项：" + {"progress": "日常跟进", "milestone": "阶段评审", "final": "最终评审"}[scene]
        agenda_rounds.archive(conn, topic, week, info, now, reason)
    info.update(execution_override=scene, execution_scene=scene, execution_host=actor)
    agenda_rounds.write(conn, topic, week, info)
    return info["number"]


def vote(conn, topic, week, info, username, decision, scene, budget, budget_basis="", *, note=""):
    from .storage import ReviewConflict
    if not isinstance(scene, str) or not isinstance(budget, str):
        raise ValueError("请核对本次事项和金额")
    if budget_basis != "" and (decision != "部分通过并结项" or not budget or
                               budget_basis not in ("total", "cut", "add") or
                               (budget_basis != "add" and budget.strip().endswith(("%", "％")))):
        raise ValueError("请核对部分结项建议的金额口径，只能按本次补发填写比例")
    if not scene:
        if decision in execution_scenes.BALLOTS or budget:
            raise ValueError("请选择本次评审事项")
        if decision and info.get("execution_scene"):
            raise ReviewConflict("已切换到执行评审，请刷新或更新扩展后重新表决")
        return
    if info.get("bucket") != "in_progress" or scene not in execution_scenes.SCENES:
        raise ValueError("当前项目不支持该评审事项")
    current = describe(conn, topic, week)
    if current.get("legacy"):
        raise ReviewConflict("本轮已有旧版表态，请由主持人确认评审事项后重新表决")
    if scene != current["scene"]:
        raise ReviewConflict("评审事项已变化，请刷新后再提交")
    if budget or decision in (*execution_scenes.SETTLEMENT, "关停并部分拨款"):
        from . import review_amendments
        held = review_amendments.restrictions(conn, topic, week, current)
        floor = current.get("request_floor")
        if reason := held.get((floor, "payment")):
            # A combined delivery may stay on its original floor. A new
            # approval must still explicitly bind to the revised payment.
            rows = {int(r["floor"]): r for r in current.get("review_items", ())}
            target, = review_amendments.successors([int(floor)], rows)
            if ((str(target), "payment") in held or rows.get(target, {}).get("matters", {}).get("payment") != "open"):
                raise ReviewConflict(reason + "，请按最新请款核对拨款意见")
    if scene == "progress" and decision == "提醒更新":
        if conflict := current.get("reminder_conflict"):
            raise ReviewConflict(conflict + "。未提交，原表态保留。")
        basis = info.get("floor")
        if floor := _unverified_link(conn, topic, basis, note):
            raise ReviewConflict(f"评审依据为第 {basis} 楼，意见引用第 {floor} 楼。"
                                 "请先检查本项目更新并核对评审事项。未提交，原表态保留。")
    if decision and decision not in execution_scenes.SCENES[scene]:
        raise ValueError("表态与本次评审事项不一致")
    if budget and (decision not in ("通过评审", "关停并部分拨款", "部分通过并结项")
                   or not execution_decisions.valid_funding(budget)):
        raise ValueError("仅拨款建议可填写立项总额比例或美元金额")
    # Unanimous async answers bypass the host form. Bind them to the same
    # applicant post so that a later edit is caught by the draft planner.
    info.setdefault("execution_targets", {})[username] = current.get("request_floor", "")
    if scene == "progress":
        info["execution_request"] = primary_request(current)
        info["execution_ambiguous"] = len(current.get("requests") or []) > 1 or bool(_target_warning(info, current))
    info["execution_reminder"] = current.get("reminder_level") or "gentle"
    info["execution_scene"] = scene
    ballot = dict(review_scene=scene, budget=budget.strip())
    if budget_basis:
        ballot["budget_basis"] = budget_basis
    info.setdefault("execution_ballots", {})[username] = ballot
    agenda_rounds.write(conn, topic, week, info)
