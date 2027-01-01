from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import hmac
import json
import re
import secrets
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import agenda_rounds, mcp_access, live_meeting, notice_scope, payment_edits, settlement, voice_vocabulary, task_archive
from .config import DATA_PATH, DB_PATH, NOTION_ENABLED
from .meeting_agenda import week_start, VOTING_MEMBERS
from .review_basis import clean_basis_markers, refresh_evidence_status
from . import draft_archive, publication_work


PRE_REVIEW_META_PREFIX = "pre_review_decision:"

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects (
  topic_id TEXT PRIMARY KEY, title TEXT NOT NULL, source_url TEXT NOT NULL,
  lifecycle TEXT NOT NULL, notion_page_id TEXT, last_forum_post_number INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT, legacy_index INTEGER, topic_id TEXT,
  title TEXT NOT NULL, type TEXT NOT NULL DEFAULT '', project TEXT NOT NULL DEFAULT '',
  deadline TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '',
  done INTEGER NOT NULL DEFAULT 0, automation_step TEXT, verification_gated INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, completed_at TEXT,
  UNIQUE(topic_id, automation_step)
);
CREATE TABLE IF NOT EXISTS sync_jobs (
  idempotency_key TEXT PRIMARY KEY, topic_id TEXT NOT NULL, workflow TEXT NOT NULL,
  status TEXT NOT NULL, payload_json TEXT, last_error TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_steps (
  idempotency_key TEXT NOT NULL, step TEXT NOT NULL, status TEXT NOT NULL,
  attempt_count INTEGER NOT NULL DEFAULT 0, remote_ids_json TEXT NOT NULL DEFAULT '[]',
  checksum TEXT, last_error TEXT, verified_at TEXT,
  PRIMARY KEY(idempotency_key, step),
  FOREIGN KEY(idempotency_key) REFERENCES sync_jobs(idempotency_key)
);
CREATE TABLE IF NOT EXISTS external_records (
  system TEXT NOT NULL, object_type TEXT NOT NULL, natural_key TEXT NOT NULL,
  remote_id TEXT NOT NULL, checksum TEXT, created_at TEXT NOT NULL,
  PRIMARY KEY(system, object_type, natural_key)
);
CREATE TABLE IF NOT EXISTS audit_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
  target TEXT NOT NULL, details_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
  username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, role TEXT NOT NULL,
  forum_username TEXT, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, username TEXT NOT NULL, csrf_token TEXT NOT NULL,
  expires_at TEXT NOT NULL, created_at TEXT NOT NULL,
  FOREIGN KEY(username) REFERENCES users(username)
);
CREATE TABLE IF NOT EXISTS wallet_guest_sessions (
  token_hash TEXT PRIMARY KEY, csrf_token TEXT NOT NULL, expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wallet_guest_sessions_expiry ON wallet_guest_sessions(expires_at);
CREATE TABLE IF NOT EXISTS access_codes (
  code_hash TEXT PRIMARY KEY,
  username TEXT NOT NULL,
  batch_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_at TEXT,
  revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_access_codes_batch ON access_codes(batch_id);
CREATE TABLE IF NOT EXISTS async_minutes (
  id INTEGER PRIMARY KEY, topic_id TEXT NOT NULL, week TEXT NOT NULL, title TEXT NOT NULL,
  at TEXT NOT NULL, fingerprint TEXT NOT NULL, outcome TEXT NOT NULL, summary TEXT NOT NULL, opinions TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_async_week ON async_minutes(topic_id,week,id);
CREATE TABLE IF NOT EXISTS applicant_floors(topic_id TEXT PRIMARY KEY, floors TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meeting_opinions (
  topic_id TEXT NOT NULL,
  week TEXT NOT NULL,
  username TEXT NOT NULL,
  decision TEXT NOT NULL,
  note TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(topic_id, week, username)
);
CREATE TABLE IF NOT EXISTS review_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  topic_id TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  source_url TEXT NOT NULL DEFAULT '',
  template TEXT NOT NULL DEFAULT '',
  draft_content TEXT NOT NULL,
  analysis TEXT NOT NULL DEFAULT '',
  basis_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL,
  reviewed_at TEXT, reviewed_by TEXT
);
CREATE TABLE IF NOT EXISTS review_draft_versions (
  draft_id INTEGER NOT NULL, revision TEXT NOT NULL, snapshot_json TEXT NOT NULL,
  saved_at TEXT NOT NULL, PRIMARY KEY(draft_id, revision)
);
CREATE TABLE IF NOT EXISTS review_draft_sequences (
  topic_id TEXT NOT NULL, week TEXT NOT NULL, last_number INTEGER NOT NULL,
  PRIMARY KEY(topic_id, week)
);
CREATE TABLE IF NOT EXISTS review_draft_comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  draft_id INTEGER NOT NULL REFERENCES review_drafts(id),
  start_offset INTEGER, end_offset INTEGER,
  quote TEXT NOT NULL, body TEXT NOT NULL, author TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_by TEXT, updated_at TEXT, deleted_by TEXT, deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS review_draft_comments_draft ON review_draft_comments(draft_id);
CREATE TABLE IF NOT EXISTS review_draft_reviews (
  draft_id INTEGER NOT NULL REFERENCES review_drafts(id) ON DELETE CASCADE,
  username TEXT NOT NULL,
  decision TEXT,
  target_username TEXT,
  pending_since TEXT,
  reviewed_at TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(draft_id, username)
);
CREATE INDEX IF NOT EXISTS review_draft_reviews_draft ON review_draft_reviews(draft_id);
CREATE TABLE IF NOT EXISTS review_phrase_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_username TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL,
  shared INTEGER NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 1,
  updated_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS review_phrase_notes_owner ON review_phrase_notes(owner_username);
CREATE TABLE IF NOT EXISTS review_phrase_settings (
  username TEXT PRIMARY KEY,
  share_all INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
"""


class ReviewConflict(Exception):
    pass


class PhraseConflict(Exception):
    pass


def review_text(content: str) -> str:
    return content.replace("\r\n", "\n").replace("\r", "\n")


def comment_body(body, kind):
    if kind not in ("replace", "rewrite", "note"):
        raise ValueError("请选择直接替换、按说明改写或仅讨论")
    limit = 100_000 if kind == "replace" else 4_000
    if not isinstance(body, str) or not body.strip() or len(body) > limit:
        raise ValueError(f"批注内容须为 1–{limit:,} 个字符")
    # Preserve deliberate indentation and Markdown line breaks in verbatim suggestions.
    return review_text(body) if kind == "replace" else body.strip()


def _other_completion_format(previous, current):
    return (bool(current.get("meeting_id")) and current.get("resolution_index") is not None
            and {previous.get("notice_format"), current["notice_format"]} == {"short", "report"}
            and all(previous.get(k) == current.get(k) for k in ("meeting_id", "resolution_index", "resolution"))
            and (previous.get("draft_context") or {}).get("settlement_receipt")
            == (current.get("draft_context") or {}).get("settlement_receipt"))


def _visible_draft(content, comments=()):
    """Display old drafts without rewriting signed-off text or mutating any review row."""
    raw = review_text(content)
    removed = []
    text = clean_basis_markers(raw, removed=removed)
    if not comments:
        return text

    def offset(pos):
        return pos - sum(min(pos, end) - start for start, end in removed if start < pos)

    for note in comments:
        start, end = note.get("start_offset"), note.get("end_offset")
        quote = note.get("quote") or ""
        # The original quote survives a body edit for auditing, even after its markup is gone.
        note["quote"] = clean_basis_markers(quote)
        if not removed or not isinstance(start, int) or not isinstance(end, int):
            continue
        left, right = offset(start), offset(end)
        excerpt = text[left:right]
        # Stored quotes may predate cleanup, or have been created against the clean view.
        if excerpt.strip() and quote in (raw[start:end], excerpt):
            note.update(start_offset=left, end_offset=right, quote=excerpt)
        else:
            note.update(start_offset=None, end_offset=None)
    return text


def _stored_selection(raw, start, end):
    """Map new selections back to the unchanged legacy text. Boundaries exclude markup."""
    removed = []
    clean_basis_markers(review_text(raw), removed=removed)
    for left, right in removed:
        if left <= start:
            start += right - left
        if left < end:
            end += right - left
    return start, end


def _review_revision(row) -> str:
    # Include the exact receipt and a monotonic version so link → unlink →
    # relink, even at the same floor and timestamp, invalidates the old page.
    return checksum([row["id"], _visible_draft(row["draft_content"]), row["created_at"], row["edited_at"],
                     row["published_post_id"], row["published_floor"], row["publication_revision"]])


def _review_anchor(before: str, after: str, start: int, end: int, prefix: int, suffix: int):
    if end <= prefix:
        return start, end
    if start >= len(before) - suffix:
        shift = len(after) - len(before)
        return start + shift, end + shift
    # A moved quote can be reattached only when its location is unambiguous in both versions.
    quote = before[start:end]
    index = after.find(quote)
    if quote and index >= 0 and before.find(quote) == before.rfind(quote) and index == after.rfind(quote):
        return index, index + len(quote)
    return None, None


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def checksum(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def weekly_span(update_key: str) -> tuple[int, int]:
    """Read both the original post-N keys and the scanner's posts-A-B keys."""
    match = re.fullmatch(r"post-([1-9]\d{0,8})|posts-([1-9]\d{0,8})-([1-9]\d{0,8})", str(update_key))
    if match:
        first, last = int(match[1] or match[2]), int(match[1] or match[3])
        if first <= last and last >= 2:
            return first, last
    raise ValueError("周报标识须为 post-N 或 posts-A-B，并指向具体回帖")


REVIEW_DECISIONS = {"reviewed", "endorsed"}
REVIEW_WINDOW = dt.timedelta(days=7)


def _review_time(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def review_progress(row, own, now: str | None = None):
    """Project one person's action and deadline, without treating approval as a review."""
    # Agreeing with the wording can create an otherwise empty reviewer row.
    # Only a personal reopen supersedes the start of the current round.
    pending_since = (own or {}).get("pending_since") or row["review_started_at"] or row["created_at"]
    due_at = (_review_time(pending_since) + REVIEW_WINDOW).isoformat()
    if own and own.get("decision"):
        my_review = {key: own.get(key) for key in ("decision", "target_username", "reviewed_at")}
        my_review["automatic"] = False
        viewer_status = "reviewed"
    elif _review_time(due_at) <= _review_time(now or utcnow()):
        my_review = {"decision": "expired", "target_username": None,
                     "reviewed_at": due_at, "automatic": True}
        viewer_status = "reviewed"
    else:
        my_review = None
        viewer_status = "pending"
    return pending_since, due_at, my_review, viewer_status


def _review_view(row, reviews, username: str, now: str | None = None, *, include_basis: bool = True) -> dict:
    from .draft_situations import review_category, review_topic_bucket

    own = next((dict(review) for review in reviews if review["username"] == username), None)
    pending_since, due_at, my_review, viewer_status = review_progress(row, own, now)
    other_reviews = sorted(
        ({key: review[key] for key in ("username", "decision", "target_username", "reviewed_at")}
         for review in map(dict, reviews)
         if review["username"] != username and review["decision"]),
        key=lambda review: (review["reviewed_at"] or "", review["username"]),
    )
    try:
        basis = json.loads(row["basis_json"] if "basis_json" in row.keys() else "{}")
    except (TypeError, ValueError):
        basis = {}
    if not isinstance(basis, dict):
        basis = {}
    document = dict(row)
    document.pop("basis_json", None)
    document.pop("publication_anchor", None)
    document.update(publication_work.dates(document, now))
    if document.get("published_post_id"):
        viewer_status = "published"
    approvals = [{"username": r["username"], "approved_at": r["approved_at"]}
                 for r in reviews if r["approved_at"]]
    return {**document, "approvals": approvals, "my_approval": (own or {}).get("approved_at"),
            "status": viewer_status, "viewer_status": viewer_status,
            "my_review": my_review, "other_reviews": other_reviews,
            "reviewed_at": my_review["reviewed_at"] if my_review else None,
            "reviewed_by": username if my_review else None,
            "pending_since": pending_since, "review_due_at": due_at, "basis": basis if include_basis else {},
            "topic_bucket": review_topic_bucket(basis.get("current_tags")),
            "reply_category": review_category(basis, document.get("template") or "")}


# Existing drafts without a stored sender remain eligible for the first re-draft.
_SAME_DRAFT_SIGNER = """CASE WHEN json_valid(d.basis_json)
    THEN COALESCE(json_extract(d.basis_json, '$.draft_context.signer.account'), '') ELSE '' END IN ('', ?)"""
_SAME_OPINION_WEEK = """COALESCE(CASE WHEN json_valid(d.basis_json)
    THEN json_extract(d.basis_json, '$.committee_opinions.week') END, '') = ?"""


def _task_view(task: dict) -> dict:
    """Keep legacy contact metadata out of detached lists, edits and audit responses."""
    if not NOTION_ENABLED and task.get("automation_step") == "contacts":
        return dict(task, link="", type="项目联络")
    return task


class Store:
    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        if not NOTION_ENABLED:
            # This connection alone hides retired integration-only tasks. The
            # durable view, history, task IDs and original done flags stay intact.
            conn.execute("""CREATE TEMP VIEW active_tasks AS SELECT * FROM main.active_tasks
                            WHERE COALESCE(automation_step,'') NOT IN ('dashboard','fund_pool','project_list')""")
        return conn

    def _init(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA + task_archive.SCHEMA + draft_archive.SCHEMA + agenda_rounds.SCHEMA +
                               mcp_access.SCHEMA + live_meeting.SCHEMA + voice_vocabulary.SCHEMA)
            conn.execute("BEGIN IMMEDIATE")
            draft_columns = {row["name"] for row in conn.execute("PRAGMA table_info(review_drafts)")}
            if "edited_at" not in draft_columns:
                conn.execute("ALTER TABLE review_drafts ADD COLUMN edited_at TEXT")
            if "basis_json" not in draft_columns:
                conn.execute("ALTER TABLE review_drafts ADD COLUMN basis_json TEXT NOT NULL DEFAULT '{}'")
            for column, sql_type in {
                "round_base": "TEXT", "decision_ack": "TEXT",
                "reply_week": "TEXT", "reply_number": "INTEGER", "review_started_at": "TEXT", "published_post_id": "INTEGER",
                "published_floor": "INTEGER", "published_url": "TEXT", "published_at": "TEXT",
                "published_by": "TEXT", "publication_candidates": "TEXT",
                "publish_on": "TEXT", "publication_linked_at": "TEXT", "publication_anchor": "TEXT",
                "ignored_publication_id": "INTEGER",
                "publication_revision": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if column not in draft_columns:
                    conn.execute(f"ALTER TABLE review_drafts ADD COLUMN {column} {sql_type}")
            conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS review_drafts_reply_number
                ON review_drafts(topic_id, reply_week, reply_number)""")
            conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS review_drafts_published_post
                ON review_drafts(published_post_id) WHERE published_post_id IS NOT NULL""")
            for row in conn.execute("""SELECT id,topic_id,created_at,basis_json FROM review_drafts
                                       WHERE reply_week IS NULL ORDER BY created_at,id""").fetchall():
                try:
                    basis = json.loads(row["basis_json"]) or {}
                    week = week_start(basis.get("meeting_date") or
                                      (basis.get("committee_opinions") or {}).get("week") or row["created_at"])
                except (AttributeError, TypeError, ValueError):
                    week = week_start(row["created_at"])
                number = self._next_reply_number(conn, row["topic_id"], week)
                conn.execute("UPDATE review_drafts SET reply_week=?,reply_number=? WHERE id=?",
                             (week, number, row["id"]))
            if not any(r["name"] == "approved_at" for r in conn.execute("PRAGMA table_info(review_draft_reviews)")):
                conn.execute("ALTER TABLE review_draft_reviews ADD COLUMN approved_at TEXT")
                # Old approvals completed the review. Preserve both facts independently,
                # but don't carry an old approval onto text edited afterwards.
                conn.execute("""UPDATE review_draft_reviews SET decision='reviewed',
                    approved_at=CASE WHEN reviewed_at >= COALESCE(
                        (SELECT edited_at FROM review_drafts WHERE id=draft_id),'') THEN reviewed_at END
                    WHERE decision='approved'""")
            comment_columns = {row["name"] for row in conn.execute("PRAGMA table_info(review_draft_comments)")}
            for column in ("disposition","handled_by","handled_at","updated_by", "updated_at", "deleted_by", "deleted_at",
                           "applied_text", "applied_quote", "applied_kind", "applied_instruction",
                           "legacy_handled_by", "legacy_handled_at"):
                if column not in comment_columns:
                    conn.execute(f"ALTER TABLE review_draft_comments ADD COLUMN {column} TEXT")
            for column, sql_type in (("kind", "TEXT NOT NULL DEFAULT 'note'"),
                                     ("applied_manually", "INTEGER"), ("superseded_by", "INTEGER")):
                if column not in comment_columns:
                    conn.execute(f"ALTER TABLE review_draft_comments ADD COLUMN {column} {sql_type}")
            conn.execute("""INSERT OR IGNORE INTO review_draft_reviews
                (draft_id,username,decision,target_username,pending_since,reviewed_at,updated_at)
                SELECT id,COALESCE(NULLIF(TRIM(reviewed_by),''),'legacy'),'reviewed',NULL,NULL,
                       COALESCE(reviewed_at,created_at),COALESCE(reviewed_at,created_at)
                FROM review_drafts WHERE status='reviewed'""")
            conn.commit()
        finally:
            conn.close()
        self.import_legacy_once()
        with self.transaction() as conn:
            # Only tasks present at upgrade can originate from the retired generator.
            now = utcnow()
            if conn.execute("INSERT OR IGNORE INTO meta VALUES('pre_review_task_archive_v1',?)", (now,)).rowcount:
                task_archive.migrate(conn, now)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def import_legacy_once(self) -> None:
        if not DATA_PATH.exists():
            return
        with self.transaction() as conn:
            if conn.execute("SELECT 1 FROM meta WHERE key='legacy_imported_v1'").fetchone():
                return
            from . import legacy
            try:
                with legacy._LOCK:
                    data = legacy.read_task_data(DATA_PATH)
            except legacy.DataFileError:
                # Keep health and recovery guidance available. Never mark the damaged source imported.
                return
            backup = DATA_PATH.with_name("spark_task_data.before_web.json")
            if not backup.exists():
                shutil.copy2(DATA_PATH, backup)
            for index, task in enumerate(data.get("tasks", [])):
                inserted = conn.execute(
                    """INSERT OR IGNORE INTO tasks
                    (legacy_index, topic_id, title, type, project, deadline, note, link, done,
                     automation_step, verification_gated, created_at, completed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (index, str(task.get("nervos_topic_id", "")) or None, task.get("title", ""),
                     task.get("type", ""), task.get("project", ""), task.get("deadline", ""),
                     task.get("note", ""), task.get("link", ""), int(bool(task.get("done"))),
                     task.get("automation_step"), int(task.get("automation_step") in {"project_list", "fund_pool"}),
                     task.get("created", "") or utcnow(), task.get("completed_at"))
                )
                if inserted.rowcount and task.get("pre_review_restored_at"):
                    row = conn.execute("SELECT * FROM tasks WHERE id=?", (inserted.lastrowid,)).fetchone()
                    conn.execute("""INSERT INTO pre_review_task_archive
                        (task_id,snapshot,archived_at,restored_at,restored_by) VALUES(?,?,?,?,?)""",
                        (inserted.lastrowid, json.dumps(dict(row), ensure_ascii=False),
                         task.get("pre_review_archived_at") or task["pre_review_restored_at"],
                         task["pre_review_restored_at"], "legacy_import"))
            for topic_id, job in data.get("notion_sync_jobs", {}).items():
                key = job.get("idempotency_key") or f"nervos:{topic_id}:in-progress:v1"
                project_page_ids = job.get("steps", {}).get("project_list", {}).get("notion_page_ids", [])
                conn.execute("""INSERT OR IGNORE INTO projects
                    (topic_id,title,source_url,lifecycle,notion_page_id,last_forum_post_number,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (str(topic_id), job.get("project", ""), job.get("topic_url", ""), "in_progress",
                     project_page_ids[0] if project_page_ids else None, 0, utcnow(), utcnow()))
                conn.execute(
                    "INSERT OR IGNORE INTO sync_jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (key, topic_id, "in_progress", job.get("status", "queued"), None, None,
                     job.get("created_at") or utcnow(), job.get("core_verified_at") or utcnow()))
                for step, state in job.get("steps", {}).items():
                    conn.execute(
                        """INSERT OR REPLACE INTO sync_steps
                        (idempotency_key, step, status, attempt_count, remote_ids_json, verified_at)
                        VALUES (?, ?, ?, 0, ?, ?)""",
                        (key, step, state.get("status", "pending"),
                         json.dumps(state.get("notion_page_ids", [])), state.get("verified_at"))
                    )
            if conn.execute("SELECT 1 FROM meta WHERE key='pre_review_task_archive_v1'").fetchone():
                # A desktop JSON file can arrive after a first empty startup.
                task_archive.migrate(conn, utcnow(), imported_only=True)
            conn.execute("INSERT INTO meta VALUES ('legacy_imported_v1', ?)", (utcnow(),))

    @contextmanager
    def read_snapshot(self):
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            yield conn
        finally:
            conn.close()

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        conn = self._connect()
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def meeting_opinions(self, topic_id: str, week: str) -> list[dict]:
        with self.read_snapshot() as conn:
            return agenda_rounds.effective(conn,topic_id,week)

    def agenda_context(self, topic, week, *, connection=None):
        if connection is None:
            with self.read_snapshot() as conn:
                return self.agenda_context(topic, week, connection=conn)
        info = agenda_rounds.read(connection, topic, week)
        current, rows, prior = agenda_rounds.context(connection, topic, week, info)
        posts = agenda_rounds.publications(connection, topic, week)
        return {**current, "prior_publication": prior, "closed": agenda_rounds.closes_round(posts, info),
                "token": checksum([info, rows, posts]), "items": rows}

    def restart_agenda(self, topic, week, token, actor):
        from . import review_reconcile, review_calendar
        with self.transaction() as conn:
            review_calendar.assert_open(conn, week)
            review_reconcile.guard(conn, topic, week, archive=True)
            info = agenda_rounds.read(conn,topic,week)
            posts = agenda_rounds.publications(conn,topic,week)
            if not info or token != checksum([info,agenda_rounds.effective(conn,topic,week),posts]):
                raise ReviewConflict("评审已更新，请刷新后再操作")
            agenda_rounds.archive(conn,topic,week,info,utcnow(),"重新评审")
            info.update(handled_posts=posts,restarted_by=actor)
            agenda_rounds.write(conn,topic,week,info)
            self.audit_in(conn, actor, "agenda_round_started", topic, {"week": week})

    def meeting_opinion_weeks(self) -> list[str]:
        with self.read_snapshot() as conn:
            weeks = {r[0] for r in conn.execute("SELECT DISTINCT week FROM meeting_opinions")}
            published = agenda_rounds.publication_index(conn)
            for topic, week, data in conn.execute("""SELECT topic_id,week,data FROM agenda_rounds
                    WHERE json_array_length(data,'$.inherited')>0"""):
                if week not in weeks and agenda_rounds.project_carry(
                        json.loads(data), week, published.get(topic, ()))[0]["inherited"]:
                    weeks.add(week)
            return sorted(weeks, reverse=True)

    def weekly_meeting_opinions(self, week: str) -> dict:
        from .meeting_agenda import opinion_snapshot

        with self.read_snapshot() as conn:
            return {topic: snapshot for topic,rows in agenda_rounds.weekly(conn,week).items()
                    if (snapshot := opinion_snapshot(week,rows))
                    and not agenda_rounds.closed(conn,topic,week,agenda_rounds.read(conn,topic,week))}

    def save_meeting_opinion(self, topic_id: str, week: str, username: str, decision: str | None, note: str,
                             *, agenda_title: str = "", round_number=None, guard=None, review_scene="", budget="",
                             budget_basis="", audit_vote=False, references=None) -> str:
        from .business_records import record
        from .meeting_agenda import OPINION_GROUP
        note_only = decision is None
        with self.transaction() as conn:
            if guard:
                guard(conn)
            from . import review_reconcile, review_materials, review_calendar
            review_calendar.assert_open(conn, week, topic=topic_id)
            review_reconcile.guard(conn,topic_id,week)
            review_materials.guard(conn, topic_id, week)
            info = agenda_rounds.read(conn,topic_id,week)
            if round_number is not None and round_number != info.get("number",1):
                raise ReviewConflict("评审轮次已变化，请刷新意见")
            if info and agenda_rounds.closed(conn,topic_id,week,info):
                raise ReviewConflict("已发布，请先开启新一轮评审")
            from . import review_references
            stamp = utcnow()
            if decision is None:
                if review_scene or budget or budget_basis:
                    raise ValueError("仅修改留言时请勿同时更改评审事项或金额")
            else:
                from .execution_context import vote
                vote(conn, topic_id, week, info, username, decision, review_scene, budget, budget_basis, note=note)
                if not review_scene and username in info.get("execution_ballots", {}):
                    info["execution_ballots"].pop(username)
                    info.get("execution_targets", {}).pop(username, None)
                    agenda_rounds.write(conn, topic_id, week, info)
            prior = agenda_rounds.record_basis(conn, topic_id, week, info, username, note_only) or {}
            if note_only:
                decision = prior.get("decision", "")
            # Keep the current week's physical submission distinct from a carried vote.
            submitted = "" if prior.get("origin_week") else decision
            opinion = dict(username=username, decision=decision, note=note, updated_at=stamp,
                           **info.get("execution_ballots", {}).get(username, {}))
            review_references.save(conn, topic_id, week, username, info, None, opinion, references)
            if info and decision and not note_only:
                from . import review_thread
                target = info.get("execution_targets", {}).get(username)
                subject = review_thread.primary(info, target, review_scene)
                review_thread.remember(conn, topic_id, week, username, subject, stamp)
            conn.execute("""INSERT INTO meeting_opinions VALUES(?,?,?,?,?,?)
                          ON CONFLICT(topic_id, week, username) DO UPDATE
                          SET decision=excluded.decision, note=excluded.note, updated_at=excluded.updated_at""",
                         (topic_id, week, username, submitted, note, stamp))
            review_reconcile.changed_vote(conn,topic_id,week)
            record(conn, topic_id, week, utcnow(), agenda_title)
            # MCP confirmations already record their own grant-scoped event in guard().
            if audit_vote:
                self.audit_in(conn, username, "meeting_opinion_saved", topic_id, {
                    "week": week, "number": round_number, "decision": submitted,
                    "counted_as": OPINION_GROUP.get(submitted, ""), "note_only": note_only})
            return decision

    def review_regeneration_guard(self, topic_id: str, template: str, signer_account: str = "",
                                  opinion_week: str = "") -> dict:
        """Describe whether generation replaces an untouched draft or creates a protected duplicate."""
        key = (topic_id, template, signer_account, opinion_week)
        existing = self.query(f"""SELECT d.id FROM review_drafts d WHERE d.topic_id=? AND d.template=?
                              AND {_SAME_DRAFT_SIGNER} AND {_SAME_OPINION_WEEK}""", key)
        if not existing:
            return {"selected": True, "requires_confirmation": False, "warnings": []}
        replaceable = self.query(f"""SELECT d.id FROM review_drafts d
            WHERE d.topic_id=? AND d.template=? AND {_SAME_DRAFT_SIGNER} AND {_SAME_OPINION_WEEK}
            AND d.status='pending' AND d.published_post_id IS NULL AND d.edited_at IS NULL
            AND NOT EXISTS (SELECT 1 FROM review_draft_comments c WHERE c.draft_id=d.id)
            AND NOT EXISTS (SELECT 1 FROM review_draft_reviews r
                            WHERE r.draft_id=d.id AND (r.decision IS NOT NULL OR r.approved_at IS NOT NULL))
            ORDER BY d.id DESC LIMIT 1""", key)
        if replaceable:
            return {"selected": True, "requires_confirmation": False,
                    "warnings": ["将替换同 Topic 与模板下未修改、未批注、未审阅的待审稿"]}
        return {"selected": False, "requires_confirmation": True,
                "warnings": ["已有同 Topic 与模板的人工修改、批注或审阅记录；确认后新建草稿并保留原稿"]}

    @staticmethod
    def _next_reply_number(conn, topic_id: str, week: str) -> int:
        return conn.execute("""INSERT INTO review_draft_sequences VALUES (?,?,1)
            ON CONFLICT(topic_id,week) DO UPDATE SET last_number=last_number+1
            RETURNING last_number""", (topic_id, week)).fetchone()[0]

    def draft_generation_choices(self, topic_id: str, week: str, actor: str, *,
                                 completion_history: bool = False, standalone: bool = False,
                                 manual_destination: bool = False) -> list[dict]:
        """Manual destinations span weeks. Only the completion history includes published posts."""
        from .meeting_drafts import protected_source, resolution_fingerprint

        conn = self._connect()
        try:
            conn.execute("BEGIN")
            choices = []
            for row in conn.execute("""SELECT id,basis_json FROM review_drafts WHERE topic_id=?
                    AND (? OR ((? OR reply_week=?) AND published_post_id IS NULL))
                    ORDER BY reply_week DESC,reply_number""", (topic_id, completion_history, manual_destination, week)):
                if completion_history:
                    raw = json.loads(row["basis_json"] or "{}")
                    if raw.get("notice_format") not in ("short", "report") or not settlement.applicable(raw.get("resolution")):
                        continue
                value = self._review_document(conn, row["id"], actor)
                choice = {key: value[key] for key in ("id", "reply_number", "created_at", "revision", "status")}
                basis = value.get("basis") or {}
                if manual_destination:
                    choice.update(week=value["reply_week"], template=value["template"],
                                  meeting_id=basis.get("meeting_id"), notice_format=basis.get("notice_format"),
                                  standalone=notice_scope.standalone(basis), round_token=value["round_token"],
                                  decision=(basis.get("resolution") or {}).get("decision"))
                elif (standalone and protected_source(basis)) or (not standalone and notice_scope.standalone(basis)):
                    continue
                elif standalone:
                    choice["round_token"] = value["round_token"]
                if notice_scope.first_notice(basis, value["draft_content"]):
                    choice["first_notice"] = True
                context = basis.get("draft_context") or {}
                signer = context.get("signer") or {}
                closing = (context.get("materials") or {}).get("closing")
                if signer.get("account") and (context.get("kind") != "report" or
                                              closing and value["draft_content"].rstrip().endswith(closing)):
                    choice["signer"] = {field: signer.get(field) for field in ("account", "name")}
                if basis.get("notice_format") in ("short", "report") and settlement.applicable(basis.get("resolution")):
                    meeting_id, index = basis.get("meeting_id"), basis.get("resolution_index")
                    choice.update(notice_format=basis["notice_format"], meeting_id=meeting_id,
                                  resolution_index=index, round_token=value["round_token"],
                                  resolution_fingerprint=resolution_fingerprint(meeting_id, index, basis["resolution"]))
                    if completion_history:
                        choice.update(week=value["reply_week"], meeting_title=basis.get("meeting_title"),
                                      decision=basis["resolution"]["decision"],
                                      opinion_fingerprint=(basis.get("committee_opinions") or {}).get("fingerprint", ""))
                choices.append(choice)
            return choices
        finally:
            conn.close()

    def draft_generation_target(self, topic_id: str, week: str | None, draft_id: int, revision: str) -> dict:
        draft = self.review_document(draft_id)
        if (draft["topic_id"] != topic_id or (week is not None and draft["reply_week"] != week) or draft["published_post_id"]
                or draft["revision"] != revision):
            raise ReviewConflict("所选草稿已变更、已发布或不属于该项目与周次，请重新选择")
        return draft

    @staticmethod
    def _payment_notice_retry(conn, topic, week, receipts, body, target_id):
        """A retry can reuse a pristine identical notice, never overwrite a reviewed receipt."""
        retry = None
        for row in conn.execute("""SELECT id,basis_json,draft_content,reply_week,published_post_id,
                                         status,edited_at FROM review_drafts WHERE topic_id=?""", (topic,)):
            if row["id"] == target_id or receipts.isdisjoint(
                    payment_edits.receipt_keys(row["basis_json"], row["draft_content"])):
                continue
            if (retry is None and target_id is None and not row["published_post_id"] and row["status"] == "pending"
                    and not row["edited_at"] and row["reply_week"] == week and row["draft_content"] == body
                    and not conn.execute("""SELECT 1 FROM review_draft_comments WHERE draft_id=?
                        UNION ALL SELECT 1 FROM review_draft_reviews WHERE draft_id=?
                        AND (decision IS NOT NULL OR approved_at IS NOT NULL) LIMIT 1""",
                        (row["id"], row["id"])).fetchone()):
                retry = row["id"]
                continue
            raise ReviewConflict("该交易已有首款或后续打款通知，请在审阅队列中核对原记录")
        return retry

    def save_review_draft(self, topic_id: str, title: str, source_url: str, template: str,
                          content: str, analysis: str = "", basis: dict | None = None,
                          replace_untouched: bool = True, *, reply_week: str = "",
                          target_id: int | None = None, target_revision: str = "", target_round_token: str = "",
                          minutes_guard=None, manual_new=False) -> int:
        """AI regeneration may replace untouched drafts; manual saves can always insert."""
        content = _visible_draft(content)
        if not content.strip():
            raise ValueError("没有可保存的草稿正文，请核对后再试")
        basis = basis or {}
        basis_json = json.dumps(basis, ensure_ascii=False, sort_keys=True)
        signer_account = ((basis.get("draft_context") or {}).get("signer") or {}).get("account", "")
        opinions = basis.get("committee_opinions") or {}
        week = opinions.get("week", "")
        now = utcnow()
        reply_week = reply_week or week_start(basis.get("meeting_date") or week or now)
        minutes_batch = bool(basis.get("minutes_batch") or minutes_guard)
        completion = (target_id is None and basis.get("notice_format") in ("short", "report")
                      and settlement.applicable(basis.get("resolution")))
        weekly = basis.get("meeting_id") == "async-" + reply_week
        automatic = weekly and target_id is None
        receipts = payment_edits.receipt_keys(basis, content)
        uses_round = weekly or basis.get("supplement_week") or opinions or (minutes_batch and not basis.get("meeting_id"))
        with self.transaction() as conn:
            if not notice_scope.outside_round(basis, content):
                from . import review_reconcile
                review_reconcile.guard(conn,topic_id,reply_week,resolution=True)
            payment_edits.validate(conn, topic_id, basis, content)
            # Publication can be matched while the model is running. Independent
            # imported resolutions and free-form drafts do not consume a carry.
            if uses_round and agenda_rounds.prior_publication(conn, topic_id, reply_week):
                raise ReviewConflict("此前评审已发布，请开启新一轮评审后再起草")
            if minutes_batch and target_id is not None:
                raise ReviewConflict("周纪要批量起草不能覆盖已有草稿")
            if automatic or minutes_batch or completion:
                # Check inside BEGIN IMMEDIATE. A live host and a second tab can
                # finish requests for the same topic at the same time.
                replace_untouched = False
                # Only an explicit, independent request can add the other format
                # for exactly the same decision. A weekly batch never adds a second draft.
                existing = [raw for _, raw in agenda_rounds.decision_drafts(conn, reply_week, topic_id)]
                intentional = (manual_new and not minutes_batch and not agenda_rounds.publications(conn, topic_id, reply_week))
                if existing and not intentional and not (completion and not minutes_batch and len(existing) == 1
                                     and _other_completion_format(json.loads(existing[0] or "{}"), basis)):
                    raise ReviewConflict("该项目本周已有草稿，请在审阅队列中核对")
                if live_meeting.pending(conn, topic_id, reply_week):
                    raise ReviewConflict("该项目尚未完成会议评审，请等待主持人确认")
            if minutes_guard is not None:
                minutes_guard(conn)
            anchor = publication_work.capture(conn, topic_id, reply_week)
            proof = (basis.get("draft_context") or {}).get("settlement_receipt")
            if proof:
                from . import execution_funds
                source = basis.get("resolution") or {}
                if proof != settlement.receipt(source):
                    raise ReviewConflict("结项付款凭据已变化，请核对后重新起草")
                execution_funds.validate_snapshot(conn, topic_id, source, week=reply_week)
            if automatic or (weekly and target_id is not None and settlement.applicable(basis.get("resolution"))):
                from . import weekly_minutes
                entries = weekly_minutes.resolutions(conn, reply_week)
                if not basis.get("resolution") or basis["resolution"] not in entries:
                    raise ReviewConflict("本周决议已更新，请重新读取后起草")
            if opinions:
                from .meeting_agenda import opinion_snapshot

                rows = agenda_rounds.effective(conn,topic_id,week)
                if agenda_rounds.closed(conn,topic_id,week,agenda_rounds.read(conn,topic_id,week)):
                    raise ReviewConflict("本轮已发布，请重新核对意见")
                current_opinions = opinion_snapshot(week, rows)
                if not current_opinions or current_opinions["fingerprint"] != opinions["fingerprint"]:
                    raise ReviewConflict("会前意见已更新，请重新读取后起草")
                if (basis.get("draft_context", {}).get("committee_opinions") or {}).get("formal_review"):
                    from .business_records import record
                    record(conn, topic_id, week, now, title, basis)
            decision = basis.get("pre_review_decision")
            if decision:
                current = conn.execute("SELECT value FROM meta WHERE key=?",
                                       (PRE_REVIEW_META_PREFIX + decision.get("storage_id", topic_id),)).fetchone()
                if not current or json.loads(current["value"])["id"] != decision["id"]:
                    raise ReviewConflict("预审决议已变更，请从上会项目重新打开")
            if receipts:
                replace_untouched = False
                retry = self._payment_notice_retry(conn, topic_id, reply_week, receipts, content, target_id)
                if retry is not None:
                    return retry
            if target_id is not None:
                row = conn.execute("SELECT * FROM review_drafts WHERE id=?", (target_id,)).fetchone()
                if (not row or row["topic_id"] != topic_id or row["reply_week"] != reply_week
                        or row["published_post_id"] or _review_revision(row) != target_revision):
                    raise ReviewConflict("所选草稿已变更或已发布，请重新选择")
                if target_round_token and self._review_document(conn, target_id)["round_token"] != target_round_token:
                    raise ReviewConflict("起草期间审阅或批注发生变化，请刷新后再核对")
                if basis.get("standalone"):
                    from .meeting_drafts import protected_source
                    if protected_source(json.loads(row["basis_json"] or "{}")):
                        raise ReviewConflict("该草稿已有评审或决议依据，请新建不关联的单帖")
                if (bool(receipts) != bool(payment_edits.receipt_keys(row["basis_json"], row["draft_content"]))
                        or bool(notice_scope.first_notice(basis, content)) != bool(
                            notice_scope.first_notice(row["basis_json"], row["draft_content"]))):
                    raise ReviewConflict("首款通知、后续打款通知与其他回复须分别起草，请选择新建回复")
                self._archive_round(conn, row, now)
                conn.execute("""UPDATE review_drafts SET title=?,source_url=?,template=?,draft_content=?,
                    analysis=?,basis_json=?,round_base=NULL,decision_ack=NULL,status='pending',edited_at=?,reviewed_at=NULL,reviewed_by=NULL,
                    publication_candidates=NULL,ignored_publication_id=NULL,review_started_at=?,publication_anchor=? WHERE id=?""",
                    (title, source_url, template, content, analysis, basis_json, now, now, anchor, target_id))
                return target_id
            existing = None
            if replace_untouched:
                existing = conn.execute(f"""SELECT d.id,d.basis_json,d.draft_content FROM review_drafts d
                    WHERE d.topic_id=? AND d.template=? AND {_SAME_DRAFT_SIGNER} AND {_SAME_OPINION_WEEK}
                    AND d.status='pending' AND d.published_post_id IS NULL AND d.edited_at IS NULL
                    AND NOT EXISTS (SELECT 1 FROM review_draft_comments c WHERE c.draft_id=d.id)
                    AND NOT EXISTS (SELECT 1 FROM review_draft_reviews r
                                    WHERE r.draft_id=d.id AND (r.decision IS NOT NULL OR r.approved_at IS NOT NULL))
                    ORDER BY d.id DESC LIMIT 1""", (topic_id, template, signer_account, week)).fetchone()
            if existing and not payment_edits.receipt_keys(existing["basis_json"], existing["draft_content"]):
                conn.execute("""UPDATE review_drafts SET title=?, source_url=?, draft_content=?,
                             analysis=?, basis_json=?, created_at=?, publication_anchor=? WHERE id=?""",
                             (title, source_url, content, analysis, basis_json, utcnow(), anchor, existing["id"]))
                return int(existing["id"])
            cursor = conn.execute("""INSERT INTO review_drafts
                (topic_id,title,source_url,template,draft_content,analysis,basis_json,status,created_at,reply_week,reply_number,publication_anchor)
                VALUES (?,?,?,?,?,?,?,'pending',?,?,?,?)""",
                (topic_id, title, source_url, template, content, analysis, basis_json, now, reply_week,
                 self._next_reply_number(conn, topic_id, reply_week), anchor))
            return int(cursor.lastrowid)

    def plan_draft_publication(self, draft_id, actor, revision, previous, date):
        """Changing a reminder neither edits the draft nor resets reviews."""
        day = publication_work.plan_day(date)
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
            if (not row or row["published_post_id"] or revision != _review_revision(row)
                    or (row["publish_on"] or "") != previous):
                raise ReviewConflict("草稿、计划日期或发布状态已变更，请重新打开")
            conn.execute("UPDATE review_drafts SET publish_on=? WHERE id=?", (day, draft_id))
            return self._review_document(conn, draft_id, actor)

    def publication_drafts(self) -> list[dict]:
        rows = self.query("""SELECT d.*, EXISTS (SELECT 1 FROM review_draft_reviews r
            WHERE r.draft_id=d.id AND r.decision IS NOT NULL AND
            (d.round_base IS NULL OR d.round_base=d.draft_content OR r.reviewed_at>=d.edited_at)) AS explicitly_reviewed
            FROM review_drafts d WHERE d.published_post_id IS NULL ORDER BY d.topic_id,d.id""")

        for row in rows:
            row["draft_content"] = _visible_draft(row["draft_content"])
        return rows

    @staticmethod
    def _publication_round(conn, document, *, automatic):
        """A correction belongs to the draft's original agenda, not a newer round."""
        from .business_records import round_number
        if notice_scope.outside_round(document["basis"], document["draft_content"]):
            return {}, False
        info = agenda_rounds.read(conn, document["topic_id"], document["reply_week"])
        if document["published_post_id"] in info.get("handled_posts", ()):
            return info, True
        # Legacy drafts may lack a numeric round. An explicit restart still
        # gives an unambiguous boundary for drafts that already existed.
        if info.get("since"):
            created, since = _review_time(document["created_at"]), _review_time(info["since"])
            if created < since:
                return info, True
            if automatic and created == since:
                raise ReviewConflict("无法判定草稿所属轮次，请手动核对")
        source = document["basis"].get("resolution")
        number = round_number(source.get("round")) if isinstance(source, dict) else ""
        if number and info.get("number") and number != str(info["number"]):
            if automatic:
                raise ReviewConflict("决议轮次与本轮不同，请手动核对")
            # Preserve the meaning of imported, freely named rounds. Only a
            # strictly earlier numeric round proves this is a historical link.
            if number.isdecimal() and int(number) < info["number"]:
                return info, True
        return info, False

    @staticmethod
    def _check_automatic_link(conn, document, post, scan_versions):
        if document["published_post_id"] or document["ignored_publication_id"]:
            raise ReviewConflict("发布关联已人工调整，请手动核对楼层")
        # An insert, restoration or edit during the network request can turn
        # a previously unique match into an ambiguous one.
        pending = conn.execute("""SELECT * FROM review_drafts
            WHERE topic_id=? AND published_post_id IS NULL""", (document["topic_id"],))
        if not scan_versions or any(scan_versions.get(r["id"]) != _review_revision(r) for r in pending):
            raise ReviewConflict("本帖的待发布草稿已变化，请重新核对发布楼层")
        reviews = conn.execute("""SELECT reviewed_at FROM review_draft_reviews
            WHERE draft_id=? AND decision IS NOT NULL""", (document["id"],))
        try:
            posted = _review_time(post["created_at"])
            started = max(_review_time(document[k]) for k in ("created_at", "edited_at", "review_started_at")
                          if document[k])
            reviewed = any(started <= _review_time(r[0]) <= posted for r in reviews if r[0])
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            reviewed = False
        if not reviewed:
            raise ReviewConflict("发帖时间与当前版本的审阅时间不一致，请手动核对")

    def set_draft_publication(self, draft_id: int, revision: str, actor: str,
                              post: dict | None, *, automatic: bool = False, scan_versions=None) -> dict:
        with self.transaction() as conn:
            document = self._review_document(conn, draft_id, actor)
            if document["revision"] != revision:
                raise ReviewConflict("草稿或原发布楼层已变更，请重新打开核对")
            agenda, prior_round = self._publication_round(conn, document, automatic=automatic)
            if automatic and prior_round:
                raise ReviewConflict("已开启新一轮评审，请手动核对旧稿对应的楼层")
            if post is None:
                if not document["published_post_id"]:
                    raise ReviewConflict("此草稿没有发布关联")
                conn.execute("""UPDATE review_drafts SET published_post_id=NULL,published_floor=NULL,
                    published_url=NULL,published_at=NULL,published_by=NULL,publication_candidates=NULL,publication_linked_at=NULL,
                    ignored_publication_id=?,publication_revision=publication_revision+1 WHERE id=?""",
                    (document["published_post_id"], draft_id))
            else:
                if automatic:
                    self._check_automatic_link(conn, document, post, scan_versions)
                elif document["viewer_status"] not in {"reviewed", "published"}:
                    raise ReviewConflict("请先完成草稿审阅")
                try:
                    payment_edits.validate(conn, document["topic_id"], document["basis"], document["draft_content"],
                                           public=post.get("_payment_fields"))
                except ValueError as exc:
                    raise ReviewConflict(str(exc)) from exc
                used = conn.execute("SELECT id FROM review_drafts WHERE published_post_id=? AND id<>?",
                                    (post["id"], draft_id)).fetchone()
                if used:
                    raise ReviewConflict("该楼层已关联另一份草稿")
                conn.execute("""UPDATE review_drafts SET published_post_id=?,published_floor=?,
                    published_url=?,published_at=?,publication_linked_at=?,published_by=?,publication_candidates=NULL,
                    ignored_publication_id=NULL,publication_revision=publication_revision+1 WHERE id=?""",
                    (post["id"], post["post_number"], post["url"], post.get("created_at") or None, utcnow(), actor, draft_id))
            if prior_round:
                handled = [pid for pid in agenda.get("handled_posts", ()) if pid != document["published_post_id"]]
                if post and post["id"] not in handled:
                    handled.append(post["id"])
                agenda_rounds.write(conn, document["topic_id"], document["reply_week"],
                                    dict(agenda, handled_posts=handled))
            self.audit_in(conn, actor, "review_publication_linked" if post else "review_publication_revoked",
                          str(draft_id), dict(previous_post_id=document["published_post_id"],
                                              post_id=(post or {}).get("id"), automatic=automatic))
            return self._review_document(conn, draft_id, actor)

    def save_publication_candidates(self, draft_id: int, revision: str, candidates: list[dict]) -> None:
        encoded = json.dumps(candidates)
        with self.transaction() as conn:
            draft = conn.execute("SELECT * FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
            # A scan with no matches must not invalidate open reviews by turning NULL into "[]".
            if (draft and not draft["published_post_id"] and _review_revision(draft) == revision
                    and (draft["publication_candidates"] or "[]") != encoded):
                conn.execute("UPDATE review_drafts SET publication_candidates=? WHERE id=?",
                             (encoded, draft_id))

    def review_drafts(self, status: str | None = None, username: str = "local-admin", *, connection=None) -> list[dict]:
        if status not in {None, "pending", "reviewed", "published"}:
            raise ValueError("无效的审阅队列状态")
        query = connection.execute if connection is not None else self.query
        rows = query("""SELECT id,topic_id,title,source_url,template,status,created_at,edited_at,reviewed_at,reviewed_by,
            publish_on,publication_linked_at,publication_candidates,
            basis_json,reply_week,reply_number,review_started_at,published_post_id,published_floor,published_url,published_at,published_by
            FROM review_drafts ORDER BY created_at,id""")
        reviews = query("SELECT * FROM review_draft_reviews ORDER BY reviewed_at,username")
        grouped = {}
        for review in reviews:
            grouped.setdefault(review["draft_id"], []).append(review)
        documents = [_review_view(row, grouped.get(row["id"], []), username, include_basis=False) for row in rows]
        if connection is None:
            for document in documents:
                document.pop("publication_candidates", None)
        return [document for document in documents if status is None or document["viewer_status"] == status]

    def review_draft(self, draft_id: int) -> dict | None:
        rows = self.query("SELECT * FROM review_drafts WHERE id=?", (draft_id,))
        if rows:
            rows[0]["draft_content"] = _visible_draft(rows[0]["draft_content"])
            return rows[0]
        return None

    @staticmethod
    def _review_document(conn, draft_id: int, username: str = "local-admin") -> dict:
        row = conn.execute("SELECT * FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
        if row is None:
            raise KeyError("草稿不存在")
        reviews = conn.execute("SELECT * FROM review_draft_reviews WHERE draft_id=? ORDER BY reviewed_at,username",
                               (draft_id,)).fetchall()
        comments = [dict(c) for c in conn.execute(
            "SELECT * FROM review_draft_comments WHERE draft_id=? ORDER BY id", (draft_id,))]
        text = _visible_draft(row["draft_content"], comments)
        base = _visible_draft(row["round_base"]) if row["round_base"] is not None else None
        history = []
        for version in conn.execute("SELECT * FROM review_draft_versions WHERE draft_id=? ORDER BY saved_at", (draft_id,)):
            old = json.loads(version["snapshot_json"])
            final = _visible_draft(old["draft_content"], old.get("comments", []))
            history.append(dict(content=_visible_draft(old["round_base"]) if old.get("round_base") else final,
                                final=final, comments=old.get("comments", []),
                                reviews=old.get("reviews", []), saved_at=version["saved_at"]))
        for i, version in enumerate(history):
            after = history[i+1]["content"] if i+1<len(history) else base or text
            version["diff"] = "\n".join(difflib.unified_diff(version["content"].splitlines(), after.splitlines(),
                                                        fromfile=f"V{i+1}", tofile=f"V{i+2}", lineterm=""))
        members = {u["username"]:u["forum_username"] for u in conn.execute("SELECT username,forum_username FROM users")}
        participants = sorted({name for r in reviews if r["decision"]
            if (name := (members.get(r["username"],r["username"]) or "").lower()) in VOTING_MEMBERS})
        doc = _review_view(row, reviews, username)
        context = doc["basis"].get("draft_context")
        refresh_evidence_status(context, text)
        if isinstance(context, dict) and isinstance(context.get("minutes_summary"), str):
            context["minutes_summary"] = clean_basis_markers(context["minutes_summary"])
        mapped = doc["basis"].get("paragraph_evidence")
        if isinstance(mapped, dict) and isinstance(mapped.get("paragraphs"), list):
            paragraphs = []
            for item in mapped["paragraphs"]:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    item["text"] = _visible_draft(item["text"]).strip()
                    if item["text"]:
                        paragraphs.append(item)
            mapped["paragraphs"] = paragraphs
        doc.update(draft_content=text, round_base=base, revision=_review_revision(row),
                   comments=comments, history=history, round_number=len(history)+1,
                   reviewers=participants, round_token=checksum([len(history), dict(row, draft_content=text),
                                                               comments, [dict(r) for r in reviews]]),
                   modified=base is not None and text != base)
        return doc

    @staticmethod
    def _archive_round(conn, row, now):
        key = (row["id"],)
        old = dict(row)
        for field, table in (("reviews","review_draft_reviews"),("comments","review_draft_comments")):
            old[field] = [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE draft_id=?", key)]
        conn.execute("INSERT INTO review_draft_versions VALUES (?,?,?,?)",
                     (row["id"], _review_revision(row), json.dumps(old, ensure_ascii=False), now))
        conn.execute("DELETE FROM review_draft_reviews WHERE draft_id=?",key)
        conn.execute("DELETE FROM review_draft_comments WHERE draft_id=?",key)

    @staticmethod
    def _keep_legacy_acceptance(conn, draft_id, comment_ids):
        """Preserve the original endorsement separately from the later edit or resolution."""
        conn.executemany("""UPDATE review_draft_comments SET legacy_handled_by=handled_by,
                         legacy_handled_at=handled_at WHERE draft_id=? AND id=?
                         AND disposition='已采纳' AND applied_text IS NULL
                         AND legacy_handled_at IS NULL AND legacy_handled_by IS NULL""",
                         [(draft_id, cid) for cid in comment_ids])

    def change_round(self, draft_id, token, actor, *, comment_id=None, disposition=None, decision_ack=None):
        with self.transaction() as conn:
            doc = self._review_document(conn, draft_id, actor)
            if doc["published_post_id"] or token != doc["round_token"]:
                raise ReviewConflict("草稿、审阅或批注已变化，请刷新后重试")
            now = utcnow()
            if comment_id is not None:
                if disposition not in ("已采纳","不采纳"):
                    raise ValueError("无效的处理结果")
                self._keep_legacy_acceptance(conn, draft_id, [comment_id])
                if not conn.execute("""UPDATE review_draft_comments SET disposition=?,handled_by=?,handled_at=?
                        WHERE id=? AND draft_id=? AND deleted_at IS NULL
                        AND applied_text IS NULL AND superseded_by IS NULL""",
                        (disposition,actor,now,comment_id,draft_id)).rowcount:
                    raise ReviewConflict("批注已变化")
            else:
                row = conn.execute("SELECT * FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
                self._archive_round(conn,row,now)
                conn.execute("""UPDATE review_drafts SET round_base=NULL,decision_ack=?,review_started_at=?,
                    status='pending',reviewed_by=NULL,reviewed_at=NULL,edited_at=?,publication_candidates=NULL
                    WHERE id=?""",(decision_ack,now,now,draft_id))
            return self._review_document(conn,draft_id,actor)

    def review_document(self, draft_id: int, username: str = "local-admin") -> dict:
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            return self._review_document(conn, draft_id, username)
        finally:
            conn.close()

    @staticmethod
    def _check_review_version(document: dict, revision: str | None) -> None:
        if document["viewer_status"] != "pending":
            raise ReviewConflict("你已完成此草稿的审阅；请先退回自己的待审队列，再修改或重复标记。")
        if revision is not None and revision != document["revision"]:
            raise ReviewConflict("草稿已被其他成员更新。请先保留本地改动，再关闭重开查看最新版。")

    def edit_review_draft(self, draft_id: int, revision: str, content: str,
                          actor: str = "local-admin", *, offer_manual=False,
                          manual_guard=None, round_token=None, replace_guard=None) -> dict:
        content = _visible_draft(content)
        if not content.strip() or len(content) > 100_000:
            raise ValueError("草稿正文须为 1–100,000 字符")
        with self.transaction() as conn:
            document = self._review_document(conn, draft_id, actor)
            if replace_guard is None:
                self._check_review_version(document, revision)
            if manual_guard is not None or replace_guard is not None:
                if (not revision or revision != document["revision"] or document["published_post_id"]
                        or round_token != document["round_token"]):
                    raise ReviewConflict("草稿、审阅或批注已变化。请先保留编辑内容，再重新打开核对。")
                (replace_guard or manual_guard)(conn, document)
            before = document["draft_content"]
            if content == before:
                return document
            saved = document.get("basis") or {}
            ctx = saved.get("draft_context") or {}
            if replace_guard is not None:
                # Archive the exact old round, including its original basis. A failed
                # validation rolls this back along with the rest of this transaction.
                original = conn.execute("SELECT * FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
                self._archive_round(conn, original, utcnow())
            if (saved.get("resolution") or {}).get("review_scene") or ctx.get("fixed_decision") or ctx.get("fixed_funding"):
                from .decision_guard import validate_edit
                try:
                    revised = validate_edit(document, content, human_edit=True)
                except ValueError as error:
                    if not offer_manual and manual_guard is None:
                        raise
                    from . import manual_text
                    prompt = manual_text.confirmation(document, content, replace=replace_guard is not None)
                    if not prompt:
                        raise
                    if manual_guard is None:
                        raise manual_text.ConfirmationRequired(error, prompt) from error
                    # Preserve the raw evidence, including the original protected text.
                    raw = conn.execute("SELECT basis_json FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
                    basis = json.loads(raw["basis_json"])
                    basis["manual_full_text"] = {"actor": actor, "at": utcnow()}
                    conn.execute("UPDATE review_drafts SET basis_json=? WHERE id=?",
                                 (json.dumps(basis, ensure_ascii=False, sort_keys=True), draft_id))
                else:
                    if revised and replace_guard is None:
                        self._save_review_decision(conn, draft_id, revised)
            if replace_guard is not None:
                now = utcnow()
                # Replacing prose cannot change a transfer, even when a regular
                # payment edit would allow a newly corroborated receipt.
                if payment_edits.validate(conn, document["topic_id"], saved, content,
                                          before=before, actor=actor, now=now):
                    raise ValueError("替换正文不能变更原稿的付款凭据，请核对后重试")
                conn.execute("""UPDATE review_drafts SET draft_content=?, edited_at=?, round_base=NULL,
                             decision_ack=NULL, status='pending', reviewed_by=NULL, reviewed_at=NULL,
                             review_started_at=?, publication_candidates=NULL, ignored_publication_id=NULL
                             WHERE id=?""", (content, now, now, draft_id))
                return self._review_document(conn, draft_id, actor)
            prefix = suffix = 0
            limit = min(len(before), len(content))
            while prefix < limit and before[prefix] == content[prefix]:
                prefix += 1
            while suffix < limit - prefix and before[-suffix-1] == content[-suffix-1]:
                suffix += 1
            self._save_review_text(conn, draft_id, content, utcnow(), actor)
            for comment in document["comments"]:
                if comment.get("deleted_at"):
                    continue
                start, end = comment["start_offset"], comment["end_offset"]
                if start is not None:
                    start, end = _review_anchor(before, content, start, end, prefix, suffix)
                # Persist detached positions too, or old marker offsets will point into the edited text.
                conn.execute("UPDATE review_draft_comments SET start_offset=?, end_offset=? WHERE id=?",
                             (start, end, comment["id"]))
            return self._review_document(conn, draft_id, actor)

    @staticmethod
    def _save_review_decision(conn, draft_id, revised):
        # Read the raw snapshot. Change the displayed decision and its references
        # only, never the resolution, transaction evidence or archived sources.
        raw = conn.execute("SELECT basis_json FROM review_drafts WHERE id=?", (draft_id,)).fetchone()
        basis = json.loads(raw["basis_json"])
        context = basis["draft_context"]
        previous = context["fixed_decision"]
        context["fixed_decision"] = revised
        references = {previous: revised}
        # Short notices are one protected block but indexed by paragraph.
        if previous.partition("\n\n")[1:] == revised.partition("\n\n")[1:]:
            references[previous.partition("\n\n")[0]] = revised.partition("\n\n")[0]
        for entry in (basis.get("paragraph_evidence") or {}).get("paragraphs", []):
            if entry.get("text") in references and any(
                    key == "D" or key.startswith("C") for key in entry.get("source_ids", [])):
                entry["text"] = references[entry["text"]]
        conn.execute("UPDATE review_drafts SET basis_json=? WHERE id=?",
                     (json.dumps(basis, ensure_ascii=False, sort_keys=True), draft_id))

    @staticmethod
    def _save_review_text(conn, draft_id, content, now, actor):
        # Both direct edits and accepted comments pass through here. Read the
        # latest basis, including any fixed decision edited in this transaction.
        row = conn.execute("SELECT topic_id,reply_week,basis_json,draft_content FROM review_drafts WHERE id=?",
                           (draft_id,)).fetchone()
        basis = payment_edits.load_basis(row["basis_json"])
        if payment_edits.validate(conn, row["topic_id"], basis, content,
                                  before=_visible_draft(row["draft_content"]), actor=actor, now=now):
            receipts = payment_edits.receipt_keys(basis, content)
            Store._payment_notice_retry(conn, row["topic_id"], row["reply_week"], receipts, content, draft_id)
            conn.execute("UPDATE review_drafts SET basis_json=? WHERE id=?",
                         (json.dumps(basis, ensure_ascii=False, sort_keys=True), draft_id))
        # Wording approvals apply to a particular text. Completed reviews belong to the round.
        conn.execute("""UPDATE review_drafts SET round_base=COALESCE(round_base,draft_content),
                     draft_content=?, edited_at=?, publication_candidates=NULL WHERE id=?""",
                     (content, now, draft_id))
        conn.execute("UPDATE review_draft_reviews SET approved_at=NULL WHERE draft_id=?", (draft_id,))

    def set_review_approval(self, draft_id: int, actor: str, revision: str, approved: bool,
                            *, round_token: str = "", guard=None) -> dict:
        """Express agreement with this wording without changing anyone's queue."""
        if type(approved) is not bool or not actor:
            raise ValueError("请明确选择是否同意当前草稿")
        with self.transaction() as conn:
            if guard:
                guard(conn)
            doc = self._review_document(conn, draft_id, actor)
            if doc["published_post_id"] or revision != doc["revision"] or (
                    guard is None and doc["round_token"] != round_token):
                raise ReviewConflict("草稿、审阅或批注已变化，请重新打开后再确认")
            if approved != bool(doc["my_approval"]):
                now = utcnow()
                conn.execute("""INSERT INTO review_draft_reviews (draft_id,username,approved_at,updated_at)
                    VALUES(?,?,?,?) ON CONFLICT(draft_id,username) DO UPDATE
                    SET approved_at=excluded.approved_at,updated_at=excluded.updated_at""",
                             (draft_id, actor, now if approved else None, now))
            return self._review_document(conn, draft_id, actor)

    @staticmethod
    def _withdraw_for_comment(conn, document, author, withdraw):
        if document["my_approval"]:
            if not withdraw:
                raise ReviewConflict("你已同意此稿，保存批注需同时撤回同意。请刷新后确认。")
            conn.execute("UPDATE review_draft_reviews SET approved_at=NULL,updated_at=? WHERE draft_id=? AND username=?",
                         (utcnow(), document["id"], author))

    def comment_on_review_draft(self, draft_id: int, revision: str, start: int, end: int,
                                body: str, author: str, *, guard=None, withdraw=False, kind="note") -> dict:
        body = comment_body(body, kind)
        with self.transaction() as conn:
            if guard:
                guard(conn)
            document = self._review_document(conn, draft_id, author)
            self._check_review_version(document, revision)
            self._withdraw_for_comment(conn, document, author, withdraw)
            text = document["draft_content"]
            if not 0 <= start < end <= len(text) or end - start > 100_000 or not text[start:end].strip():
                raise ValueError("请选择有效的草稿正文")
            raw = conn.execute("SELECT draft_content FROM review_drafts WHERE id=?", (draft_id,)).fetchone()[0]
            left, right = _stored_selection(raw, start, end) if raw != text else (start, end)
            conn.execute("""INSERT INTO review_draft_comments
                (draft_id,start_offset,end_offset,quote,body,author,created_at,kind) VALUES(?,?,?,?,?,?,?,?)""",
                         (draft_id, left, right, text[start:end], body, author, utcnow(), kind))
            return self._review_document(conn, draft_id, author)

    @staticmethod
    def _check_round_token(document: dict, round_token: str) -> None:
        # Text revisions alone do not change when comments or reviews change.
        if not round_token or round_token != document["round_token"]:
            raise ReviewConflict("草稿、批注或审阅记录已变化，或缺少最新版本。请先保留本地内容，再重新打开核对。")

    def _editable_comment(self, conn, draft_id: int, comment_id: int,
                          revision: str, actor: str, round_token: str) -> tuple[dict, dict]:
        document = self._review_document(conn, draft_id, actor)
        self._check_review_version(document, revision)
        comment = next((item for item in document["comments"] if item["id"] == comment_id), None)
        if comment is None:
            raise ReviewConflict("当前轮次没有这条批注，请重新打开核对。")
        if comment["deleted_at"]:
            raise ReviewConflict("批注已删除，不能再次修改。")
        if (comment["applied_text"] is not None or comment["superseded_by"] is not None
                or comment["disposition"] == "已采纳" or comment["legacy_handled_at"] is not None):
            raise ReviewConflict("这条批注已处理，请对最新正文重新批注。")
        if comment["author"] != actor:
            raise PermissionError("只能修改或删除自己添加的批注")
        self._check_round_token(document, round_token)
        return document, comment

    def update_review_comment(self, draft_id: int, comment_id: int, revision: str,
                              body: str, actor: str, *, round_token: str = "", withdraw=False, kind=None) -> dict:
        with self.transaction() as conn:
            document, comment = self._editable_comment(conn, draft_id, comment_id, revision, actor, round_token)
            if kind is None:
                kind = comment["kind"]
            body = comment_body(body, kind)
            self._withdraw_for_comment(conn, document, actor, withdraw)
            conn.execute("""UPDATE review_draft_comments
                SET body=?,kind=?,updated_by=?,updated_at=?,disposition=NULL,handled_at=NULL,handled_by=NULL WHERE id=?""",
                (body, kind, actor, utcnow(), comment_id))
            return self._review_document(conn, draft_id, actor)

    def delete_review_comment(self, draft_id: int, comment_id: int,
                              revision: str, actor: str, *, round_token: str = "") -> dict:
        with self.transaction() as conn:
            self._editable_comment(conn, draft_id, comment_id, revision, actor, round_token)
            conn.execute("""UPDATE review_draft_comments
                SET deleted_by=?,deleted_at=? WHERE id=?""", (actor, utcnow(), comment_id))
            return self._review_document(conn, draft_id, actor)

    def mark_review_draft(self, draft_id: int, reviewer: str, note: str = "",
                          revision: str | None = None, decision: str = "reviewed",
                          target_username: str | None = None, *, guard=None) -> dict:
        reviewer = reviewer.strip() or note.strip()
        if not reviewer:
            raise ValueError("缺少审阅人")
        if decision not in REVIEW_DECISIONS:
            raise ValueError("无效的审阅决定")
        if decision != "endorsed" and target_username is not None:
            raise ValueError("只有附议可以指定其他审阅人")
        with self.transaction() as conn:
            if guard:
                guard(conn)
            document = self._review_document(conn, draft_id, reviewer)
            self._check_review_version(document, revision)
            if decision == "endorsed":
                if not target_username or target_username == reviewer:
                    raise ValueError("附议对象必须是另一位已审阅成员")
                if not any(review["username"] == target_username for review in document["other_reviews"]):
                    raise ValueError("附议对象不存在或尚未完成审阅")
            now = utcnow()
            conn.execute("""INSERT INTO review_draft_reviews
                (draft_id,username,decision,target_username,pending_since,reviewed_at,updated_at)
                VALUES(?,?,?,?,NULL,?,?)
                ON CONFLICT(draft_id,username) DO UPDATE SET
                decision=excluded.decision,target_username=excluded.target_username,
                pending_since=NULL,reviewed_at=excluded.reviewed_at,updated_at=excluded.updated_at""",
                (draft_id, reviewer, decision, target_username, now, now))
            return self._review_document(conn, draft_id, reviewer)

    def reopen_review_draft(self, draft_id: int, reviewer: str = "local-admin", *, round_token: str = "") -> dict:
        if not reviewer.strip():
            raise ValueError("缺少审阅人")
        with self.transaction() as conn:
            document = self._review_document(conn, draft_id, reviewer)
            if document["published_post_id"]:
                raise ReviewConflict("请先撤销发布关联")
            self._check_round_token(document, round_token)
            if document["viewer_status"] != "reviewed":
                raise ReviewConflict("这份草稿已在你的待审队列中，请重新打开核对。")
            now = utcnow()
            conn.execute("""INSERT INTO review_draft_reviews
                (draft_id,username,decision,target_username,pending_since,reviewed_at,updated_at)
                VALUES(?, ?, NULL, NULL, ?, NULL, ?)
                ON CONFLICT(draft_id,username) DO UPDATE SET
                decision=NULL,target_username=NULL,pending_since=excluded.pending_since,
                reviewed_at=NULL,updated_at=excluded.updated_at""", (draft_id, reviewer, now, now))
            return self._review_document(conn, draft_id, reviewer)

    def delete_review_draft(self, draft_id: int, round_token: str = "", actor: str = "local-admin") -> None:
        with self.transaction() as conn:
            document = self._review_document(conn, draft_id, actor)
            if document["published_post_id"]:
                raise ReviewConflict("请先撤销发布关联")
            if not round_token or round_token != document["round_token"]:
                raise ReviewConflict("缺少最新版本，或草稿、批注及审阅记录已变化。请刷新后再移入回收站。")
            archive_id = draft_archive.archive(conn, draft_id, actor, utcnow())
            self.audit_in(conn, actor, "review_draft_archived", str(draft_id), {"archive_id": archive_id})

    def archived_review_drafts(self) -> list[dict]:
        return self.query("""SELECT archive_id,draft_id,topic_id,title,reply_week,reply_number,archived_at,archived_by
            FROM review_draft_archive ORDER BY archive_id DESC""")

    def restore_review_draft(self, draft_id: int, archive_id: int, actor: str) -> dict:
        with self.transaction() as conn:
            row = conn.execute("SELECT snapshot_json FROM review_draft_archive WHERE draft_id=? AND archive_id=?",
                               (draft_id, archive_id)).fetchone()
            if not row:
                raise ReviewConflict("该草稿已恢复或回收站记录已更新，请重新打开回收站")
            snapshot = json.loads(row["snapshot_json"])
            draft, = snapshot["review_drafts"]
            receipts = payment_edits.receipt_keys(draft["basis_json"], draft["draft_content"])
            if receipts:
                self._payment_notice_retry(conn, draft["topic_id"], draft["reply_week"], receipts,
                                           draft["draft_content"], draft_id)
            try:
                draft_archive.restore(conn, draft_id, archive_id, snapshot)
            except sqlite3.IntegrityError as exc:
                raise ReviewConflict("恢复会与现有记录冲突，原稿仍在回收站") from exc
            self.audit_in(conn, actor, "review_draft_restored", str(draft_id), {"archive_id": archive_id})
            return self._review_document(conn, draft_id, actor)

    @staticmethod
    def _phrase_dict(row) -> dict:
        value = dict(row)
        value["shared"] = bool(value["shared"])
        value["owner_share_all"] = bool(value.pop("owner_share_all", 0))
        value["share_scope"] = "shared" if value["shared"] else (
            "share_all" if value["owner_share_all"] else "private")
        return value

    @staticmethod
    def _phrase_row(conn, note_id: int):
        row = conn.execute("""SELECT n.*,COALESCE(s.share_all,0) AS owner_share_all
            FROM review_phrase_notes n
            LEFT JOIN review_phrase_settings s ON s.username=n.owner_username
            WHERE n.id=?""", (note_id,)).fetchone()
        if row is None:
            raise KeyError("句式便签不存在")
        return row

    @staticmethod
    def _phrase_can_edit(row, username: str) -> bool:
        return row["owner_username"] == username or bool(row["shared"] or row["owner_share_all"])

    @staticmethod
    def _check_phrase_revision(row, revision: int) -> None:
        if int(row["revision"]) != revision:
            raise PhraseConflict("句式便签已被其他成员更新。请先保留本地改动，再刷新查看最新版。")

    @staticmethod
    def _phrase_input(title: str | None, content: str) -> tuple[str, str]:
        if title is not None and not isinstance(title, str):
            raise ValueError("句式标题必须为文本")
        if not isinstance(content, str):
            raise ValueError("句式正文必须为文本")
        title = (title or "").strip()
        content = review_text(content).strip()
        if len(title) > 200:
            raise ValueError("句式标题不能超过 200 个字符")
        if not content or len(content) > 10000:
            raise ValueError("句式正文须为 1–10,000 字符")
        return title, content

    def create_review_phrase(self, owner: str, title: str | None, content: str) -> dict:
        owner = owner.strip()
        if not owner:
            raise ValueError("缺少便签所有者")
        title, content = self._phrase_input(title, content)
        now = utcnow()
        with self.transaction() as conn:
            cursor = conn.execute("""INSERT INTO review_phrase_notes
                (owner_username,title,content,shared,revision,updated_by,created_at,updated_at)
                VALUES(?,?,?,0,1,?,?,?)""", (owner, title, content, owner, now, now))
            return self._phrase_dict(self._phrase_row(conn, int(cursor.lastrowid)))

    def review_phrases(self, username: str) -> list[dict]:
        username = username.strip()
        if not username:
            raise ValueError("缺少当前用户")
        rows = self.query("""SELECT n.*,COALESCE(s.share_all,0) AS owner_share_all
            FROM review_phrase_notes n
            LEFT JOIN review_phrase_settings s ON s.username=n.owner_username
            WHERE n.owner_username=? OR n.shared=1 OR COALESCE(s.share_all,0)=1
            ORDER BY n.updated_at DESC,n.id DESC""", (username,))
        return [self._phrase_dict(row) for row in rows]

    def review_phrase_share_all(self, username: str) -> bool:
        rows = self.query("SELECT share_all FROM review_phrase_settings WHERE username=?", (username,))
        return bool(rows and rows[0]["share_all"])

    def update_review_phrase(self, note_id: int, revision: int, title: str | None,
                             content: str, actor: str) -> dict:
        title, content = self._phrase_input(title, content)
        with self.transaction() as conn:
            row = self._phrase_row(conn, note_id)
            if not self._phrase_can_edit(row, actor):
                raise PermissionError("不能修改其他成员的私有句式便签")
            self._check_phrase_revision(row, revision)
            if row["title"] == title and row["content"] == content:
                return self._phrase_dict(row)
            conn.execute("""UPDATE review_phrase_notes
                SET title=?,content=?,revision=revision+1,updated_by=?,updated_at=?
                WHERE id=? AND revision=?""",
                (title, content, actor, utcnow(), note_id, revision))
            return self._phrase_dict(self._phrase_row(conn, note_id))

    def set_review_phrase_shared(self, note_id: int, revision: int,
                                 shared: bool, actor: str) -> dict:
        with self.transaction() as conn:
            row = self._phrase_row(conn, note_id)
            if row["owner_username"] != actor:
                raise PermissionError("只有所有者能修改句式便签的公开状态")
            self._check_phrase_revision(row, revision)
            if bool(row["shared"]) != bool(shared):
                conn.execute("""UPDATE review_phrase_notes
                    SET shared=?,revision=revision+1,updated_by=?,updated_at=?
                    WHERE id=? AND revision=?""",
                    (int(bool(shared)), actor, utcnow(), note_id, revision))
            return self._phrase_dict(self._phrase_row(conn, note_id))

    def set_review_phrase_share_all(self, username: str, enabled: bool) -> bool:
        username = username.strip()
        if not username:
            raise ValueError("缺少当前用户")
        with self.transaction() as conn:
            conn.execute("""INSERT INTO review_phrase_settings(username,share_all,updated_at)
                VALUES(?,?,?)
                ON CONFLICT(username) DO UPDATE SET share_all=excluded.share_all,updated_at=excluded.updated_at""",
                (username, int(bool(enabled)), utcnow()))
        return bool(enabled)

    def delete_review_phrase(self, note_id: int, actor: str) -> None:
        with self.transaction() as conn:
            row = self._phrase_row(conn, note_id)
            if row["owner_username"] != actor:
                raise PermissionError("只有所有者能删除句式便签")
            conn.execute("DELETE FROM review_phrase_notes WHERE id=?", (note_id,))

    @staticmethod
    def audit_in(conn, actor: str, action: str, target: str, details: Any) -> None:
        conn.execute("INSERT INTO audit_events(actor,action,target,details_json,created_at) VALUES(?,?,?,?,?)",
                     (actor, action, target, json.dumps(details, ensure_ascii=False), utcnow()))

    def audit(self, actor: str, action: str, target: str, details: Any) -> None:
        with self.transaction() as conn:
            self.audit_in(conn, actor, action, target, details)

    def get_meta(self, key: str) -> str | None:
        rows = self.query("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0]["value"] if rows else None

    def set_meta(self, key: str, value: str) -> None:
        with self.transaction() as conn:
            conn.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, value))

    def upsert_project(self, topic_id: str, title: str, source_url: str, lifecycle: str,
                       post_number: int = 0) -> bool:
        now = utcnow()
        with self.transaction() as conn:
            exists = conn.execute("SELECT 1 FROM projects WHERE topic_id=?", (topic_id,)).fetchone()
            conn.execute("""INSERT INTO projects(topic_id,title,source_url,lifecycle,last_forum_post_number,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(topic_id) DO UPDATE SET
                title=excluded.title,source_url=excluded.source_url,lifecycle=excluded.lifecycle,updated_at=excluded.updated_at""",
                (topic_id, title, source_url, lifecycle, post_number, now, now))
            return not bool(exists)

    def create_workflow_tasks(self, topic_id: str, project: str, links: dict[str, str]) -> int:
        definitions = [
            ("更新dashboard", "dashboard", False, links.get("dashboard", "")),
            ("更新项目列表", "project_list", True, links.get("project_list", "")),
            ("更新资金池状态", "fund_pool", True, links.get("fund_pool", "")),
            ("更新Spark联系人列表", "contacts", False, links.get("contacts", "")),
        ]
        count = 0
        with self.transaction() as conn:
            for title, step, gated, link in definitions:
                before = conn.total_changes
                conn.execute("""INSERT OR IGNORE INTO tasks
                    (topic_id,title,type,project,link,done,automation_step,verification_gated,created_at)
                    VALUES(?,?,?,?,?,0,?,?,?)""",
                    (topic_id, title, "更新 Notion Dashboard", project, link, step, int(gated), utcnow()))
                count += conn.total_changes - before
        return count

    def create_task(self, value: dict) -> dict:
        if not NOTION_ENABLED and (value.get("automation_step") or value.get("verification_gated")):
            raise PermissionError("普通任务不能指定自动化步骤")
        now = utcnow()
        with self.transaction() as conn:
            cursor = conn.execute("""INSERT INTO tasks
                (topic_id,title,type,project,deadline,note,link,done,automation_step,
                 verification_gated,created_at,completed_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", (
                str(value.get("topic_id") or "") or None,
                str(value.get("title") or "未命名任务"), str(value.get("type") or ""),
                str(value.get("project") or ""), str(value.get("deadline") or ""),
                str(value.get("note") or ""), str(value.get("link") or ""),
                int(bool(value.get("done"))), value.get("automation_step"),
                int(bool(value.get("verification_gated"))), now,
                now if value.get("done") else None,
            ))
            task_id = cursor.lastrowid
        self.export_legacy_status()
        return self.query("SELECT * FROM tasks WHERE id=?", (task_id,))[0]

    def restore_pre_review_task(self, task_id: int, actor: str) -> None:
        with self.transaction() as conn:
            task_archive.restore(conn, task_id, actor, utcnow())
        self.export_legacy_status()

    def update_task(self, task_id: int, value: dict) -> dict:
        rows = self.query("SELECT * FROM active_tasks WHERE id=?", (task_id,))
        if not rows:
            raise KeyError("任务不存在")
        current = rows[0]
        if current["verification_gated"] and "done" in value and bool(value["done"]) != bool(current["done"]):
            raise PermissionError("该任务只能在 Notion 回读验证成功后自动完成")
        allowed = ("title", "type", "project", "deadline", "note", "link", "done")
        changes = {key: value[key] for key in allowed if key in value}
        if not NOTION_ENABLED and current["automation_step"] == "contacts":
            # The editor sends the whole form, including the display-only fields.
            changes.pop("type", None)
            changes.pop("link", None)
        if not changes:
            return _task_view(current)
        if "done" in changes:
            changes["done"] = int(bool(changes["done"]))
            changes["completed_at"] = utcnow() if changes["done"] else None
        columns = ",".join(f"{key}=?" for key in changes)
        with self.transaction() as conn:
            if not conn.execute(f"UPDATE tasks SET {columns} WHERE id IN (SELECT id FROM active_tasks WHERE id=?)",
                                (*changes.values(), task_id)).rowcount:
                raise KeyError("任务不存在或已归档")
        self.export_legacy_status()
        return _task_view(self.query("SELECT * FROM tasks WHERE id=?", (task_id,))[0])

    def delete_task(self, task_id: int) -> None:
        rows = self.query("SELECT * FROM active_tasks WHERE id=?", (task_id,))
        if not rows:
            raise KeyError("任务不存在")
        if rows[0]["verification_gated"]:
            raise PermissionError("Notion 自动化任务不能手动删除")
        with self.transaction() as conn:
            if not conn.execute("DELETE FROM tasks WHERE id IN (SELECT id FROM active_tasks WHERE id=?)",
                                (task_id,)).rowcount:
                raise KeyError("任务不存在或已归档")
        self.export_legacy_status()

    def audit_events(self, limit: int = 200) -> list[dict]:
        return self.query("SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (max(1, min(limit, 1000)),))

    def queue_job(self, topic_id: str, workflow: str, payload: dict | None = None, *,
                  status: str = "queued", message: str | None = None) -> str:
        suffix = ""
        if workflow == "weekly" and payload and payload.get("update_key"):
            suffix = ":" + str(payload["update_key"])
        key = f"nervos:{topic_id}:{workflow}{suffix}:v1"
        now = utcnow()
        steps = ({"in_progress": ["fund_pool", "project_list"],
                  "weekly": ["weekly_update"],
                  "completion": ["completion"],
                  "closure": ["completion"]})[workflow]
        with self.transaction() as conn:
            if workflow == "weekly":
                first, last = weekly_span((payload or {}).get("update_key"))
                exists = False
                for row in self.weekly_jobs(topic_id, conn):
                    if row["idempotency_key"] == key:
                        # Never overwrite a prior attempt's evidence with an incoming retry.
                        exists = bool(row["payload_json"])
                    elif first <= row["last"] and last >= row["first"]:
                        raise ValueError("该楼层已有周报作业，请核对原作业后重试")
                if exists:
                    return key
            conn.execute("""INSERT INTO sync_jobs(idempotency_key,topic_id,workflow,status,payload_json,created_at,updated_at,last_error)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(idempotency_key) DO UPDATE SET
                payload_json=COALESCE(excluded.payload_json,sync_jobs.payload_json),updated_at=excluded.updated_at""",
                (key, topic_id, workflow, status, json.dumps(payload, ensure_ascii=False) if payload else None, now, now, message))
            for step in steps:
                conn.execute("INSERT OR IGNORE INTO sync_steps(idempotency_key,step,status) VALUES(?,?,?)",
                             (key, step, "pending"))
        return key

    def weekly_jobs(self, topic_id: str, conn=None) -> list[dict]:
        sql = """SELECT j.*,s.status AS step_status,s.remote_ids_json,s.checksum,s.attempt_count,
                 s.verified_at,s.last_error AS step_error,
                 EXISTS(SELECT 1 FROM external_records e WHERE e.system='notion' AND e.object_type='weekly_update'
                     AND e.natural_key='topic:'||j.topic_id||':'||
                       json_extract(CASE WHEN json_valid(j.payload_json) THEN j.payload_json END,
                                    '$.update_key')) AS has_receipt
                 FROM sync_jobs j LEFT JOIN sync_steps s ON j.idempotency_key=s.idempotency_key
                 AND s.step='weekly_update' WHERE j.topic_id=? AND j.workflow='weekly'"""
        rows = ([dict(r) for r in conn.execute(sql, (topic_id,))] if conn is not None
                else self.query(sql, (topic_id,)))
        for row in rows:
            key = row["idempotency_key"].removeprefix(f"nervos:{topic_id}:weekly:").removesuffix(":v1")
            row["first"], row["last"] = weekly_span(key)
        return sorted(rows, key=lambda row: (row["first"], row["last"]))

    def complete_weekly_draft(self, job: dict, payload: dict) -> None:
        """Allow a reviewed no-progress placeholder to be completed once, before any remote attempt."""
        raw = json.dumps(payload, ensure_ascii=False)
        with self.transaction() as conn:
            result = conn.execute("""UPDATE sync_jobs SET status='queued',payload_json=?,updated_at=?,last_error=NULL
                WHERE idempotency_key=? AND payload_json=? AND status='needs_input'
                AND EXISTS(SELECT 1 FROM sync_steps s WHERE s.idempotency_key=sync_jobs.idempotency_key
                           AND s.step='weekly_update' AND s.status='pending' AND s.attempt_count=0)""",
                (raw, utcnow(), job["idempotency_key"], job["payload_json"]))
            if not result.rowcount:
                raise ValueError("周报已变更，请刷新后重新核对")
        job.update(status="queued", payload_json=raw)

    def _advance_weekly_cursor(self, conn, topic_id: str) -> None:
        pos = conn.execute("SELECT last_forum_post_number FROM projects WHERE topic_id=?",
                           (topic_id,)).fetchone()[0]
        jobs = self.weekly_jobs(topic_id, conn)
        high = 0
        for row in jobs:
            if row["first"] <= high and max(high, row["last"]) > pos:
                return
            high = max(high, row["last"])
        for row in jobs:
            if row["last"] <= pos:
                continue
            # Floor 1 is the proposal. Legacy "verified" by title alone is not evidence.
            if row["first"] > max(pos, 1) + 1:
                break
            if row["status"] != "ignored" and not (
                    row["status"] == row["step_status"] == "verified"
                    and row["checksum"] == checksum(["weekly-v2", json.loads(row["payload_json"])])):
                break
            pos = row["last"]
        conn.execute("UPDATE projects SET last_forum_post_number=?,updated_at=? WHERE topic_id=?",
                     (pos, utcnow(), topic_id))

    def weekly_step(self, job: dict, page_id: str, stage: str, *, child_id=None,
                    actor="system", error=None, conflict=False) -> None:
        """Commit create intent before POST. A late response must not undo a newer receipt."""
        key, topic_id = job["idempotency_key"], job["topic_id"]
        payload = json.loads(job["payload_json"])
        digest = checksum(["weekly-v2", payload])
        now = utcnow()
        verified = stage == "verified" and error is None
        with self.transaction() as conn:
            updated = conn.execute("""UPDATE sync_steps SET status=?,attempt_count=attempt_count+1,
                remote_ids_json=COALESCE(?,remote_ids_json),checksum=?,last_error=?,verified_at=?
                WHERE idempotency_key=? AND step='weekly_update' AND attempt_count=?
                AND EXISTS(SELECT 1 FROM sync_jobs j JOIN projects p USING(topic_id)
                  WHERE j.idempotency_key=? AND j.payload_json=? AND j.status!='ignored'
                  AND p.notion_page_id=?)""",
                (stage, json.dumps([child_id]) if child_id else None, digest, error, now if verified else None,
                 key, job["attempt_count"], key, job["payload_json"], page_id))
            if not updated.rowcount:
                raise ValueError("周报作业或项目页已变更，请刷新后核对")
            status = "verified" if verified else ("conflict" if conflict else "partial")
            conn.execute("UPDATE sync_jobs SET status=?,last_error=?,updated_at=? WHERE idempotency_key=?",
                         (status, error, now, key))
            if verified:
                natural_key = f"topic:{topic_id}:{payload['update_key']}"
                conn.execute("""INSERT INTO external_records(system,object_type,natural_key,remote_id,checksum,created_at)
                    VALUES('notion','weekly_update',?,?,?,?) ON CONFLICT(system,object_type,natural_key)
                    DO UPDATE SET remote_id=excluded.remote_id,checksum=excluded.checksum""",
                    (natural_key, child_id, digest, now))
                self._advance_weekly_cursor(conn, topic_id)
                self.audit_in(conn, actor, "notion_weekly_update_verified", key,
                              {"page_id": page_id, "child_page_id": child_id})
        job.update(step_status=stage, attempt_count=job["attempt_count"] + 1)

    def set_job_payload(self, key: str, payload: dict) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE sync_jobs SET payload_json=?,updated_at=? WHERE idempotency_key=?",
                         (json.dumps(payload, ensure_ascii=False), utcnow(), key))

    def set_job_status(self, key: str, status: str, error: str | None = None) -> None:
        with self.transaction() as conn:
            row = None
            if status == "ignored":
                row = conn.execute("""SELECT j.topic_id,j.status,s.status,s.attempt_count FROM sync_jobs j
                    LEFT JOIN sync_steps s ON j.idempotency_key=s.idempotency_key AND s.step='weekly_update'
                    WHERE j.idempotency_key=? AND j.workflow='weekly'""", (key,)).fetchone()
                if row:
                    weekly = self.weekly_jobs(row[0], conn)
                    selected = next(job for job in weekly if job["idempotency_key"] == key)
                    if any(job is not selected and job["first"] <= selected["last"]
                           and selected["first"] <= job["last"] for job in weekly):
                        raise ValueError("历史周报楼层重叠，不能跳过原作业")
                if row and tuple(row)[1:] != ("needs_input", "pending", 0):
                    raise ValueError("只允许忽略尚未尝试写入、等待人工核对的周报，请刷新后确认")
            conn.execute("UPDATE sync_jobs SET status=?,last_error=?,updated_at=? WHERE idempotency_key=?",
                         (status, error, utcnow(), key))
            if row:
                self._advance_weekly_cursor(conn, row[0])

    def set_step(self, key: str, step: str, status: str, remote_ids: list[str] | None = None,
                 error: str | None = None, value_checksum: str | None = None) -> None:
        now = utcnow()
        with self.transaction() as conn:
            conn.execute("""UPDATE sync_steps SET status=?,attempt_count=attempt_count+1,
                remote_ids_json=COALESCE(?,remote_ids_json),checksum=COALESCE(?,checksum),
                last_error=?,verified_at=? WHERE idempotency_key=? AND step=?""",
                (status, json.dumps(remote_ids) if remote_ids is not None else None, value_checksum,
                 error, now if status == "verified" else None, key, step))
            rows = conn.execute("SELECT status FROM sync_steps WHERE idempotency_key=?", (key,)).fetchall()
            job_status = "verified" if rows and all(r[0] == "verified" for r in rows) else (
                "conflict" if any(r[0] == "conflict" for r in rows) else "partial")
            conn.execute("UPDATE sync_jobs SET status=?,last_error=?,updated_at=? WHERE idempotency_key=?",
                         (job_status, error, now, key))
            job = conn.execute("SELECT topic_id,workflow FROM sync_jobs WHERE idempotency_key=?", (key,)).fetchone()
            if job and status == "verified":
                automation_step = step if step in {"project_list", "fund_pool"} else None
                if automation_step:
                    conn.execute("UPDATE tasks SET done=1,completed_at=? WHERE topic_id=? AND automation_step=?",
                                 (now, job[0], automation_step))
        self.export_legacy_status()

    def record_external(self, system: str, object_type: str, natural_key: str,
                        remote_id: str, value_checksum: str | None = None) -> None:
        with self.transaction() as conn:
            conn.execute("""INSERT INTO external_records(system,object_type,natural_key,remote_id,checksum,created_at)
                VALUES(?,?,?,?,?,?) ON CONFLICT(system,object_type,natural_key) DO UPDATE SET
                remote_id=excluded.remote_id,checksum=COALESCE(excluded.checksum,external_records.checksum)""",
                (system, object_type, natural_key, remote_id, value_checksum, utcnow()))

    def get_external(self, system: str, object_type: str, natural_key: str) -> dict | None:
        rows = self.query("SELECT * FROM external_records WHERE system=? AND object_type=? AND natural_key=?",
                          (system, object_type, natural_key))
        return rows[0] if rows else None

    def set_project_notion(self, topic_id: str, page_id: str) -> None:
        with self.transaction() as conn:
            conn.execute("UPDATE projects SET notion_page_id=?,updated_at=? WHERE topic_id=?",
                         (page_id, utcnow(), topic_id))

    def advance_forum_cursor(self, topic_id: str, post_number: int) -> None:
        with self.transaction() as conn:
            conn.execute("""UPDATE projects SET last_forum_post_number=MAX(last_forum_post_number,?),
                updated_at=? WHERE topic_id=?""", (post_number, utcnow(), topic_id))

    def export_legacy_status(self) -> None:
        """Mirror browser changes and verified steps to the legacy desktop JSON."""
        if not DATA_PATH.exists():
            return
        from . import legacy
        with self._lock, legacy._LOCK:
            data = legacy.read_task_data(DATA_PATH)
            legacy_tasks = data.get("tasks", [])
            mirrored_tasks = []
            for row in self.query("""SELECT t.*,a.archived_at,a.restored_at FROM tasks t
                                     LEFT JOIN pre_review_task_archive a ON t.id=a.task_id ORDER BY t.id"""):
                index = row.get("legacy_index")
                base = dict(legacy_tasks[index]) if isinstance(index, int) and 0 <= index < len(legacy_tasks) else {}
                base.update({
                    "title": row["title"], "type": row["type"], "project": row["project"],
                    "deadline": row["deadline"], "note": row["note"], "link": row["link"],
                    "done": bool(row["done"]), "created": row["created_at"],
                    "completed_at": row.get("completed_at"),
                })
                if row.get("topic_id"):
                    base["nervos_topic_id"] = row["topic_id"]
                if row.get("automation_step"):
                    base["automation_step"] = row["automation_step"]
                for field in ("archived_at", "restored_at"):
                    if row[field]:
                        base["pre_review_" + field] = row[field]
                    else:
                        base.pop("pre_review_" + field, None)
                mirrored_tasks.append(base)
            data["tasks"] = mirrored_tasks
            if not NOTION_ENABLED:
                legacy._atomic_json(DATA_PATH, data)
                return
            rows = self.query("""SELECT j.topic_id,s.step,s.status,s.remote_ids_json,s.verified_at
                FROM sync_jobs j JOIN sync_steps s USING(idempotency_key)
                WHERE s.step IN ('project_list','fund_pool')""")
            completed = set(str(x) for x in data.get("notion_tasks_created", []))
            jobs = data.setdefault("notion_sync_jobs", {})
            for row in rows:
                topic_id = str(row["topic_id"])
                job = jobs.setdefault(topic_id, {
                    "idempotency_key": f"nervos:{topic_id}:in-progress:v1",
                    "status": "queued", "steps": {}
                })
                state = job.setdefault("steps", {}).setdefault(row["step"], {})
                state.update({"status": row["status"],
                              "notion_page_ids": json.loads(row["remote_ids_json"] or "[]")})
                if row["verified_at"]:
                    state["verified_at"] = row["verified_at"]
                for task in data.get("tasks", []):
                    if (str(task.get("nervos_topic_id", "")) == topic_id and
                            task.get("automation_step") == row["step"] and row["status"] == "verified"):
                        task["done"] = True
                        task["completed_at"] = row["verified_at"]
                steps = job.get("steps", {})
                if all(steps.get(x, {}).get("status") == "verified" for x in ("project_list", "fund_pool")):
                    job["status"] = "core_verified"
                    completed.add(topic_id)
            data["notion_tasks_created"] = sorted(completed)
            legacy._atomic_json(DATA_PATH, data)

    def list_state(self) -> dict:
        with self.read_snapshot() as conn:
            tasks = [_task_view(dict(row)) for row in conn.execute(
                "SELECT * FROM active_tasks ORDER BY done, created_at DESC, id DESC")]
            archived_tasks = task_archive.archived(conn)
        if not NOTION_ENABLED:
            return {"tasks": tasks, "archived_tasks": archived_tasks, "jobs": [],
                    "projects": self.query("SELECT * FROM projects ORDER BY updated_at DESC")}
        jobs = self.query("SELECT * FROM sync_jobs ORDER BY updated_at DESC")
        steps = self.query("SELECT * FROM sync_steps ORDER BY idempotency_key, step")
        grouped: dict[str, list[dict]] = {}
        for step in steps:
            step["remote_ids"] = json.loads(step.pop("remote_ids_json") or "[]")
            grouped.setdefault(step["idempotency_key"], []).append(step)
        for job in jobs:
            job["steps"] = grouped.get(job["idempotency_key"], [])
            if job.get("payload_json"):
                job["payload"] = json.loads(job["payload_json"])
            job.pop("payload_json", None)
        return {"tasks": tasks, "archived_tasks": archived_tasks, "jobs": jobs,
                "projects": self.query("SELECT * FROM projects ORDER BY updated_at DESC")}

    @staticmethod
    def hash_password(password: str, salt: bytes | None = None) -> str:
        salt = salt or secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 240000)
        return f"pbkdf2_sha256$240000${salt.hex()}${digest.hex()}"

    @staticmethod
    def verify_password(password: str, encoded: str) -> bool:
        try:
            _, rounds, salt, expected = encoded.split("$", 3)
            actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
            return hmac.compare_digest(actual.hex(), expected)
        except Exception:
            return False
