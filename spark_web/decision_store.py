"""Versioned manual decision documents. Only the existing recorder may append.

The SQLite transaction holds the audit event, the ordered manifest and changed
documents. The legacy JSON is a checked compatibility copy for portable exports.
No document is created for derived votes or a draft.
"""
from contextlib import closing
import json
import sqlite3

from . import legacy
from .storage import checksum

HEAD = "decision_head:v1"
REV = "decision_revision:v1:"
DOC = "decision_doc:v1:"
ACTIONS = {"weekly_minutes_edited", "meeting_created", "meeting_updated", "meeting_deleted",
           "meeting_linked", "meeting_posts_refreshed", "meetings_imported"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _require(condition):
    if not condition:
        raise legacy.DataFileError("决议版本、审计或兼容副本不一致，已停止写入。" + legacy._RECOVERY_HINT)


def _valid(meetings):
    from .data_export import _without_credentials
    _require(isinstance(meetings, list) and all(isinstance(m, dict) for m in meetings))
    _require(all(isinstance(m.get("resolutions", []), list)
                 and all(isinstance(r, dict) for r in m.get("resolutions", [])) for m in meetings))
    ids = [str(m["id"]).strip() for m in meetings
           if m.get("id") is not None and str(m["id"]).strip()]
    _require(len(ids) == len(set(ids)))
    _require(_without_credentials(meetings) == meetings)


def _get(conn, key):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _decode(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError) as exc:
        raise legacy.DataFileError("决议记录无法解析，请保留原件并核对备份") from exc


def _head(conn):
    raw = _get(conn, HEAD)
    if raw is None:
        _require(not conn.execute("SELECT 1 FROM meta WHERE key GLOB 'decision_revision:v1:*' "
                                  "OR key GLOB 'decision_doc:v1:*' LIMIT 1").fetchone())
        return None
    _require(isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 12)
    version = int(raw)
    _require(str(version) == raw and _get(conn, REV + str(version + 1)) is None)
    return version


def _read(conn, version):
    info = _decode(_get(conn, REV + str(version)))
    _require(isinstance(info, dict) and info.get("version") == version and
             isinstance(info.get("documents"), list) and all(isinstance(k, str) for k in info["documents"]))
    if version:
        prev = _decode(_get(conn, REV + str(version - 1)))
        _require(isinstance(prev, dict) and info.get("previous") == checksum(prev))
        _require(type(info.get("audit_id")) is int)
        audit = conn.execute("SELECT action,details_json FROM audit_events WHERE id=?",
                             (info.get("audit_id"),)).fetchone()
        _require(audit and audit[0] in ACTIONS)
        details = _decode(audit[1])
        _require(isinstance(details, dict) and details.get("decision_version") == version
                 and details.get("decision_digest") == info.get("digest"))
    else:
        _require(info.get("previous") == "" and info.get("audit_id") is None)
    meetings = []
    for digest in info["documents"]:
        item = _decode(_get(conn, DOC + digest))
        _require(checksum(item) == digest)
        meetings.append(item)
    _require(checksum(meetings) == info.get("digest"))
    return meetings


def read(conn):
    # An authorization-only MCP connection can have users but no workbench
    # tables. Let the caller use the checked file reader in that case.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
        return None
    version = _head(conn)
    return None if version is None else _read(conn, version)


def checked(conn, meetings, *, history=False):
    version = _head(conn)
    if version is None:
        return meetings
    if history:
        _require(conn.execute("SELECT COUNT(*) FROM meta WHERE key GLOB 'decision_revision:v1:*'").fetchone()[0]
                 == version + 1)
        for prior in range(version):
            _read(conn, prior)
    current = _read(conn, version)
    _require(checksum(current) == checksum(meetings))
    return current


def _append(conn, version, meetings, audit_id=None):
    _valid(meetings)
    documents = []
    for meeting in meetings:
        digest = checksum(meeting)
        documents.append(digest)
        value = encode(meeting)
        key = DOC + digest
        saved = _get(conn, key)
        if saved is None:
            conn.execute("INSERT INTO meta VALUES(?,?)", (key, value))
        else:
            _require(saved == value)
    previous = checksum(_decode(_get(conn, REV + str(version - 1)))) if version else ""
    info = dict(version=version, documents=documents, digest=checksum(meetings),
                previous=previous, audit_id=audit_id)
    conn.execute("INSERT INTO meta VALUES(?,?)", (REV + str(version), encode(info)))
    conn.execute("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (HEAD, str(version)))


def initialize(store):
    """Capture the existing JSON baseline once, after journal recovery, under both locks."""
    with store._lock, legacy._LOCK, store.transaction() as conn:
        data = legacy.read_task_data(legacy.DATA_PATH)
        meetings = data.get("meetings", [])
        if _head(conn) is None:
            if legacy.DATA_PATH.exists():
                _append(conn, 0, meetings)
        else:
            _require(legacy.DATA_PATH.exists())
            checked(conn, meetings, history=True)


def record(conn, before, after, start_audit):
    version = _head(conn)
    if version is None:
        _append(conn, 0, before)
        version = 0
    else:
        checked(conn, before)
    audits = [r for r in conn.execute("SELECT id, action, details_json FROM audit_events WHERE id>?",
                                       (start_audit,)) if r[1] in ACTIONS]
    _require(len(audits) == 1)
    event, _, raw = audits[0]
    details = _decode(raw)
    _require(isinstance(details, dict))
    details.update(decision_version=version + 1, decision_digest=checksum(after))
    conn.execute("UPDATE audit_events SET details_json=? WHERE id=?", (encode(details), event))
    _append(conn, version + 1, after, event)


def validate_file(database, meetings, *, history=False):
    """Read a single SQLite snapshot without opening or creating an absent DB."""
    if not database.is_file():
        return meetings
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
            return meetings
        return checked(conn, meetings, history=history)
