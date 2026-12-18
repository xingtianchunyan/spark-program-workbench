"""Retire the old automatic pre-review queue without changing the original tasks."""
from __future__ import annotations

import json
import re


SCHEMA = """
CREATE TABLE IF NOT EXISTS pre_review_task_archive (
    task_id INTEGER PRIMARY KEY, snapshot TEXT NOT NULL, archived_at TEXT NOT NULL,
    restored_at TEXT, restored_by TEXT
);
CREATE VIEW IF NOT EXISTS active_tasks AS
    SELECT t.* FROM tasks t WHERE NOT EXISTS (
        SELECT 1 FROM pre_review_task_archive a WHERE a.task_id=t.id AND a.restored_at IS NULL
    );
"""


def is_legacy_review(task):
    # Earlier web and desktop generators used the same label, type and note.
    # Some notes were later edited. Match their original proposal-title format too.
    if (task.get("type") != "预审" or task.get("automation_step") or task.get("notion_step")
            or task.get("verification_gated") or task.get("pre_review_restored_at")):
        return False
    title = str(task.get("title") or "").strip()
    if not title.startswith("【预审】"):
        return False
    name = title.removeprefix("【预审】").strip()
    return bool(name and (
        "仅带Spark-Program标签，需要预审反馈" in (task.get("note") or "")
        or re.match(r"^(?:Title\s*[:：]\s*)?Spark Program\s*[|｜]\s*\S", name, re.I)
    ))


def migrate(conn, now, *, imported_only=False):
    # A restored entry remains in the ledger forever. Reboot, a concurrent MCP
    # startup, or a restored SQLite backup must never archive the same task again.
    candidates = conn.execute("""SELECT t.* FROM tasks t
        WHERE t.type='预审' AND (?=0 OR t.legacy_index IS NOT NULL) AND NOT EXISTS (
            SELECT 1 FROM pre_review_task_archive a WHERE a.task_id=t.id)""", (int(imported_only),)).fetchall()
    for row in candidates:
        task = dict(row)
        if not is_legacy_review(task):
            continue
        conn.execute("INSERT INTO pre_review_task_archive(task_id,snapshot,archived_at) VALUES(?,?,?)",
                     (task["id"], json.dumps(task, ensure_ascii=False), now))
        conn.execute("""INSERT INTO audit_events(actor,action,target,details_json,created_at)
                        VALUES('system','pre_review_task_archived',?,'{}',?)""", (str(task["id"]), now))


def archived(conn):
    return [dict(json.loads(r["snapshot"]), archived_at=r["archived_at"]) for r in conn.execute(
        """SELECT snapshot,archived_at FROM pre_review_task_archive
            WHERE restored_at IS NULL ORDER BY archived_at DESC,task_id DESC""")]


def restore(conn, task_id, actor, now):
    # Make the existing task visible again, never overwrite it from the snapshot.
    change = conn.execute("""UPDATE pre_review_task_archive SET restored_at=?,restored_by=?
        WHERE task_id=? AND restored_at IS NULL AND EXISTS (SELECT 1 FROM tasks WHERE id=?)""",
                          (now, actor, task_id, task_id))
    if not change.rowcount:
        raise KeyError("未找到归档任务或任务已恢复")
    conn.execute("""INSERT INTO audit_events(actor,action,target,details_json,created_at)
                    VALUES(?,'pre_review_task_restored',?,'{}',?)""", (actor, str(task_id), now))
