"""Recoverable draft removal, always inside the caller's SQLite transaction.

Moving the entire record out of the active tables keeps the weekly agenda,
the review queue, publication scanner and MCP on the same set of drafts.
Sequence counters stay live, so new replies cannot reuse archived IDs.
"""
import json


SCHEMA = """
CREATE TABLE IF NOT EXISTS review_draft_archive (
    archive_id INTEGER PRIMARY KEY AUTOINCREMENT, draft_id INTEGER UNIQUE NOT NULL,
    topic_id TEXT NOT NULL, title TEXT NOT NULL, reply_week TEXT, reply_number INTEGER,
    archived_at TEXT NOT NULL, archived_by TEXT NOT NULL, snapshot_json TEXT NOT NULL
);
"""

_TABLES = (("review_drafts", "id"), ("review_draft_versions", "draft_id"),
           ("review_draft_comments", "draft_id"), ("review_draft_reviews", "draft_id"))


def archive(conn, draft_id, actor, now):
    snapshot = {table: [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE {key}=?", (draft_id,))]
                for table, key in _TABLES}
    draft, = snapshot["review_drafts"]
    result = conn.execute("""INSERT INTO review_draft_archive
        (draft_id,topic_id,title,reply_week,reply_number,archived_at,archived_by,snapshot_json)
        VALUES (?,?,?,?,?,?,?,?)""",
        (draft_id, draft["topic_id"], draft["title"], draft["reply_week"], draft["reply_number"],
         now, actor, json.dumps(snapshot, ensure_ascii=False)))
    for table, key in reversed(_TABLES):
        conn.execute(f"DELETE FROM {table} WHERE {key}=?", (draft_id,))
    return result.lastrowid


def restore(conn, draft_id, archive_id, snapshot):
    draft, = snapshot["review_drafts"]
    draft["publication_revision"] += 1  # Invalidate every form opened before deletion.
    for table, key in _TABLES:
        # Names come from our schema, never from the request or the JSON.
        columns = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]
        for row in snapshot[table]:
            if row[key] != draft_id or set(row) - set(columns):
                raise ValueError("归档记录与当前数据结构不一致，未恢复草稿")
            keys = [name for name in columns if name in row]
            params = ",".join("?" for _ in keys)
            conn.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({params})", [row[k] for k in keys])
    conn.execute("DELETE FROM review_draft_archive WHERE archive_id=?", (archive_id,))
