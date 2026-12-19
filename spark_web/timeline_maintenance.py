"""Bounded offline repairs for two independently audited timeline snapshots.

Only the Railway startup job runs this, before the web and MCP processes.
The read-only projection uses eligibility(); it cannot invoke the job.
"""
from copy import deepcopy
import json
import os
import re
import stat
import sys
import tempfile

from . import project_tracking as tracking, tracking_review as review


FIELD = "actual_completion"
ACTOR = "system:timeline-2371"
# Public committee replies checked against the original classifier. The first
# match populated the field. v2.36.0 took the UTC date directly from the post.
REPLIES = {
    "10653": [(4, "2026-09-02"), (9, "2026-09-18")],
    "10807": [(2, "2026-10-10"), (33, "2026-12-04"), (40, "2026-12-13"), (43, "2026-12-17")],
    "10997": [(2, "2026-10-20")],
    "11041": [(20, "2026-12-17")],
    "11218": [(11, "2026-12-17")],
    "11396": [(6, "2026-12-17")],
    "11421": [(3, "2026-12-17")],
    "11446": [(3, "2026-12-17")],
}


def eligibility(row, board_status: str) -> str:
    expected = REPLIES.get(str(row.get("topic_id")))
    if not expected:
        return ""
    if row.get("current_status") != "In-Progress" or board_status != "In-Progress":
        return "status_changed"
    if row.get(FIELD) != expected[0][1]:
        return "value_changed"
    for name in ("date_sources", "date_reviews", "import_candidates"):
        values = row.get(name, {})
        if not isinstance(values, dict) or FIELD in values:
            return "protected"
    history = row.get("date_review_log", [])
    if not isinstance(history, list) or any(
            not isinstance(item, dict) or item.get("field") == FIELD for item in history):
        return "protected"
    if any(k in row for k in ("evidence_revision", "evidence_complete", "date_evidence")):
        return "evidence_changed"
    stages = row.get("stages")
    if not isinstance(stages, list):
        return "missing_stages"
    matches = []
    for event in stages:
        if not isinstance(event, dict) or event.get("disputed"):
            return "stage_conflict"
        if event.get("status") == "Completion":
            matches.append((event.get("post_number"), event.get("date")))
        elif event.get("status") not in ("Submitted", "Pending", "In-Progress"):
            return "stage_conflict"
    return "eligible" if matches == expected else "stage_mismatch"


def _require(condition):
    if not condition:
        raise ValueError("Timeline correction precondition failed")


def _unique(pairs):
    result = dict(pairs)
    _require(len(pairs) == len(result))
    return result


def _prepare(state, statuses):
    """Use the website's audited decision logic on a copy. Verify the entire diff."""
    from . import legacy

    board = legacy.load_cache()
    result = deepcopy(state)
    rows = result["projects"]
    by_id = {str(row["topic_id"]): row for row in rows if row.get("topic_id")}
    _require(len(rows) == len(by_id) == 141)
    _require(all(eligibility(by_id[topic], statuses.get(topic)) == "eligible" for topic in REPLIES))
    for topic, replies in REPLIES.items():
        floor = replies[0][0]
        meaning = {"10807": "待定", "11041": "交付未通过评审"}.get(topic, "立项通过")
        data = dict(field=FIELD, topic_id=topic, action="manual", value="",
                    reason=f"旧规则将{meaning}误判为结项，经核对清空。https://talk.nervos.org/t/{topic}/{floor}",
                    version=review._key([by_id[topic], statuses[topic]]))
        review.apply_decision(result, data, ACTOR, board)
    # Removing just the permitted delta must reproduce the input, including
    # unrelated projects, prior history, other fields and their provenance.
    restored = deepcopy(result)
    for key in ("updated_at", "last_reviewed_at"):
        restored.pop(key)
        if key in state:
            restored[key] = state[key]
    for old, row in zip(state["projects"], restored["projects"], strict=True):
        topic = str(old["topic_id"])
        if topic not in REPLIES:
            continue
        event = row["date_review_log"][-1]
        _require(event["field"] == FIELD and event["user"] == ACTOR and event["before"] == old[FIELD]
                 and event["after"] == row[FIELD] == "" and review._can_undo(row, event, statuses[topic]))
        row[FIELD] = old[FIELD]
        row["date_review_log"].pop()
        for key in ("date_sources", "date_reviews"):
            row[key].pop(FIELD)
        for key in ("date_review_log", "date_sources", "date_reviews"):
            if key not in old:
                _require(not row.pop(key))
    _require(review._key(restored) == review._key(state))
    return result


def prepare_history(state, statuses):
    """Audit all selected fields and rehearse undo before a single atomic replace."""
    from . import legacy, timeline_history as history

    actor = "system:timeline-2372"
    board = legacy.load_cache()
    _require(statuses == tracking._board_posts(board)[1])
    result = deepcopy(state)
    rows = result["projects"]
    index = {str(r["topic_id"]): r for r in rows if r.get("topic_id")}
    _require(len(rows) == len(index) == 141 and len(history.TARGETS) == 81)
    changes = []
    for topic in history.TARGETS:
        row = index[topic]
        stage = statuses.get(topic, "")
        _require(history.check(row, stage) == "eligible")
        for field, value, reason in history.plan(topic):
            before = row[field]
            _require(before and before != value)
            review.apply_decision(result, dict(topic_id=topic, field=field, value=value, action="manual",
                                  version=review._key([row, stage]), reason=reason), actor, board)
            event = row["date_review_log"][-1]
            _require(event["user"] == actor and event["action"] == "manual" and event["field"] == field
                     and event["before"] == before and event["after"] == row[field] == value
                     and event["reason"] == reason and review._can_undo(row, event, stage))
            changes.append((topic, field, event["id"]))
    _require(len(changes) == len(set((t, f) for t, f, _ in changes)) == 86)
    _require(not any(r.get(FIELD) and (r.get("current_status") != "Completion" or
                     (r.get("start_date") or "") > r[FIELD]) for r in rows))
    # Exercise the real optimistic locks in reverse order, including for a
    # second field on the same record. Restore audit-only keys for comparison.
    restored = deepcopy(result)
    by_id = {str(r["topic_id"]): r for r in restored["projects"]}
    for topic, field, event_id in reversed(changes):
        row = by_id[topic]
        review.apply_decision(restored, dict(topic_id=topic, field=field, action="undo",
                              history_id=event_id, version=review._key([row, statuses.get(topic, "")])),
                              actor, board)
    for key in ("updated_at", "last_reviewed_at"):
        restored.pop(key)
        if key in state:
            restored[key] = state[key]
    for before, row in zip(state["projects"], restored["projects"], strict=True):
        if str(before["topic_id"]) not in history.TARGETS:
            continue
        _require(len(row.pop("date_review_log")) == 2 * len(list(history.plan(str(before["topic_id"])))))
        if "date_review_log" in before:
            row["date_review_log"] = []
        for key in ("date_sources", "date_reviews"):
            _require(row[key] == {})
            if key not in before:
                row.pop(key)
    _require(review._key(restored) == review._key(state))
    return result


def _read(path):
    with open(path, "rb", opener=lambda name, flags: os.open(
            name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        _require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode))
        return stream.read()


def _replace_checked(path, backup: bytes, version: str, *, history=False):
    from .mcp_timeline import board_statuses, snapshot_version

    original = _read(path)
    state = json.loads(original, object_pairs_hook=_unique)
    _require(review._key(state) == review._key(json.loads(backup, object_pairs_hook=_unique)))
    statuses = board_statuses()
    _require(snapshot_version(state, statuses) == version)
    updated = prepare_history(state, statuses) if history else _prepare(state, statuses)
    raw = json.dumps(updated, indent=2, ensure_ascii=False, allow_nan=False).encode()
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        pending = os.path.join(tmp, "timeline.json")
        with open(pending, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        _require(_read(pending) == raw and board_statuses() == statuses and _read(path) == original)
        os.replace(pending, path)
    _require(_read(path) == raw)


def correct(backup: bytes, version: str, *, history=False):
    # Linux deployment only. Lock the directory, which survives replacement
    # of the file. The regular writer is not started until this job exits.
    import fcntl

    _require(re.fullmatch("[0-9a-f]{64}", version))
    path = tracking.PROJECT_TRACKING_PATH
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _replace_checked(path, backup, version, history=history)
        os.fsync(directory)
    finally:
        os.close(directory)


def main():
    version = os.environ.get("SPARK_TIMELINE_FIX_2371")
    selected = os.environ.get("SPARK_TIMELINE_FIX_2372")
    if selected and version:
        return 1
    if not version and not selected:
        return 0
    label = "v2.37.2" if selected else "v2.37.1"
    try:
        correct(sys.stdin.buffer.read(), selected or version, history=bool(selected))
    except Exception:
        # Never include private snapshot bytes, file paths or row details in logs.
        print(f"Skipped timeline correction {label}", flush=True)
        return 1
    print(f"Verified timeline correction {label} ({86 if selected else 8} fields)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
