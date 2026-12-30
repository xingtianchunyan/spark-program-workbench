"""One in-process forum scan shared by the board, timeline and timer.

Only completion metadata survives a restart. The timestamp of a successful
snapshot is stored with the snapshot itself, not inferred from a sync job.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading

BEIJING = dt.timezone(dt.timedelta(hours=8))
INTERVAL_SECONDS = 60
GAP_MINUTES = 120
START_HOUR, END_HOUR = 8, 20
_HISTORY = "forum_refresh_v1"
_LOCK = threading.Lock()
_active: dict = {}


def timestamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _instant(value):
    try:
        instant = dt.datetime.fromisoformat(value)
        return instant if instant.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def schedule(last_full_at, online, running, *, now=None):
    """Compute the same eligibility shown to the user and checked by the timer."""
    now = (now or dt.datetime.now(BEIJING)).astimezone(BEIJING)
    last = _instant(last_full_at)
    due = max(now, last.astimezone(BEIJING) + dt.timedelta(minutes=GAP_MINUTES)) if last else now
    if due.hour >= END_HOUR:
        due = (due + dt.timedelta(days=1)).replace(hour=0)
    if due.hour < START_HOUR:
        due = due.replace(hour=START_HOUR, minute=0, second=0, microsecond=0)
    if running:
        reason = "busy"
    elif not online:
        reason = "no_client"
    elif not START_HOUR <= now.hour < END_HOUR:
        reason = "outside_hours"
    elif due > now:
        reason = "cooldown"
    else:
        reason = "ready"
    return dict(timezone="Asia/Shanghai", start_hour=START_HOUR, end_hour=END_HOUR,
                min_gap_minutes=GAP_MINUTES, check_interval_seconds=INTERVAL_SECONDS,
                requires_client=True, client_online=online, eligible=reason == "ready",
                next_eligible_at="" if running else due.isoformat(timespec="seconds"), reason=reason)


def history(store):
    try:
        saved = json.loads(store.get_meta(_HISTORY) or "{}")
    except (TypeError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def claim(source):
    with _LOCK:
        if _active:
            return False
        _active.update(source=source, started_at=timestamp())
        return True


def running():
    with _LOCK:
        return bool(_active)


def release():
    with _LOCK:
        _active.clear()


def _intake_summary(result):
    """Compact scan notices only. Never persist post text, review reasons or upstream errors."""
    reviews, gaps = [], []
    for item in result.get("agenda_review", ()):
        topic = str(item["topic_id"])
        if re.fullmatch(r"[1-9][0-9]{0,17}", topic):
            row = dict(topic_id=topic)
            for key in ("before", "after"):
                floor = item.get(key)
                if type(floor) is int and 0 < floor < 10**15:
                    row[key] = floor
            reviews.append(row)
    for item in result["intake"]:
        topic = str(item["topic_id"])
        ranges = item.get("gaps")
        if ranges and re.fullmatch(r"[1-9][0-9]{0,17}", topic):
            sample = [[a, b] for a, b in ranges[:3] if type(a) is type(b) is int and 1 < a <= b < 10**15]
            gaps.append(dict(topic_id=topic, ranges=sample, count=len(ranges)))
    errors = result.get("errors", ())
    failed = []
    for error in errors:
        match = re.match(r"(?:论坛|agenda|项目) ([1-9][0-9]{0,17})(?=[:： ])", str(error))
        if match and match[1] not in failed:
            failed.append(match[1])
            if len(failed) == 3:
                break
    return dict(captured=len(result["intake"]), updated=len(result.get("agenda_updates", ())),
                review_count=len(reviews), reviews=reviews[:3], gap_count=len(gaps), gaps=gaps[:3],
                error_count=len(errors), error_topics=failed)


def status(store, board, online, *, finished=False, structured=False):
    with _LOCK:
        active = {} if finished else _active.copy()
    saved = history(store)
    has_snapshot = bool(board.get("classified")) and not board.get("errors")
    success = board.get("snapshot_at") or board.get("last_update")
    success = success if has_snapshot and _instant(success) else ""
    if structured:
        # Keep the last full scan visible even after a successful timeline-only refresh.
        # A 2.45 record may have no outcome flags. Do not infer them from a timestamp.
        full_at = saved.get("last_full_at")
        last = saved.get("last_scan") or {}
        full = saved.get("last_full_scan") or {}
        if not isinstance(last, dict) or last.get("started_at") != saved.get("started_at"):
            last = {}
        if not isinstance(full, dict) or full.get("finished_at") != full_at:
            full = {}
        source = saved.get("source")
        previous = saved.get("last_status") if source in ("manual", "scheduler") else None
        timer = schedule(full_at, online, bool(active))
        return dict(running=bool(active), has_snapshot=has_snapshot, snapshot_at=success or None,
                    last_source=source, last_status=saved.get("last_status") or "never",
                    snapshot_updated=last.get("snapshot_updated"),
                    last_full_at=full_at if _instant(full_at) else None,
                    last_full_status=full.get("status", previous),
                    last_full_snapshot_updated=full.get("snapshot_updated"),
                    schedule_reason=timer["reason"], next_eligible_at=timer["next_eligible_at"] or None,
                    client_online=timer["client_online"])
    full = saved.get("last_full_scan")
    summary = {}
    if (isinstance(full, dict) and _instant(full.get("finished_at")) and full.get("finished_at") == saved.get("last_full_at")
            and isinstance(full.get("intake_summary"), dict)):
        summary["last_intake"] = dict(full["intake_summary"], finished_at=full["finished_at"])
    return dict(running=bool(active), source=active.get("source", saved.get("source", "")),
                started_at=active.get("started_at", saved.get("started_at", "")),
                last_status=saved.get("last_status", "ok" if success else "never"),
                last_success_at=success, last_failure_at=saved.get("last_failure_at", ""),
                last_error=saved.get("last_error", ""), has_snapshot=has_snapshot,
                schedule=schedule(saved.get("last_full_at"), online, bool(active)), **summary)


def record(store, result):
    saved = history(store)
    # An old full scan may have only a status. Keep that known fact before a timeline run.
    if (saved.get("source") in ("manual", "scheduler") and _instant(saved.get("last_full_at"))
            and "last_full_scan" not in saved):
        saved["last_full_scan"] = dict(finished_at=saved["last_full_at"], status=saved.get("last_status"))
    with _LOCK:
        saved.update(_active)
    finished = timestamp()
    saved["last_status"] = result["status"]
    # Extend the existing completion record in the same write. No jobs, error text or payloads.
    updated = result.get("snapshot_updated")
    saved["last_scan"] = dict(started_at=saved.get("started_at"), snapshot_updated=updated)
    if saved["source"] != "timeline":
        saved["last_full_at"] = finished
        saved["last_full_scan"] = dict(finished_at=finished, status=result["status"], snapshot_updated=updated)
        if updated and isinstance(result.get("intake"), list):
            saved["last_full_scan"]["intake_summary"] = _intake_summary(result)
    if result["status"] != "ok":
        saved.update(last_failure_at=finished, last_error=result["message"])
    store.set_meta(_HISTORY, json.dumps(saved, ensure_ascii=False))


def scan_error(errors):
    """Keep raw exceptions, paths and third-party responses off the review panel."""
    text = " ".join(str(error) for error in errors)
    if "分页上限" in text:
        detail = "达到分页上限"
    elif "分页" in text:
        detail = "分页异常"
    elif re.search("timeout|timed out|超时", text, re.I):
        detail = "请求超时"
    elif "分区" in text or "category" in text:
        detail = "分区读取失败"
    elif "HTML" in text:
        detail = "收到网页而非帖子数据"
    else:
        detail = "来源异常"
    return f"论坛扫描不完整（{detail}），本次未替换快照，未触发同步。"
