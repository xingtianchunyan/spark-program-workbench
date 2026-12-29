"""Inventory references and optional offline backup counts. No network or app imports."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PATTERN = re.compile(
    r"notion|sync_jobs?|sync_steps?|external_records|sync_ai:|last_forum_post_number|"
    r"weekly_update|weekly_coverage|project_wallets|chain_scan_cache|/api/chain/|"
    r"fund_allocations|ongoing_projects|completed_projects|fund_pool|project_list|"
    r"automation_step|verification_gated|\.load_workspace_config|联系人列表", re.I)


def references(tree=None):
    if tree:
        paths = [name for name, _ in json.loads(tree.read_text(encoding="utf-8"))]
    else:
        paths = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=ROOT).decode().strip("\0").split("\0")
    hits, missing, binaries = {}, [], []
    for name in sorted(set(paths)):
        path = ROOT / name
        if not path.resolve().is_relative_to(ROOT) or path.is_symlink() or not path.is_file():
            missing.append(name)
            continue
        if path.suffix.lower() in {".ico", ".zip", ".7z", ".png", ".jpg"}:
            binaries.append(name)
            continue
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except UnicodeDecodeError:
            binaries.append(name)
            continue
        marks = [i for i, line in enumerate(lines, 1) if PATTERN.search(line)]
        if marks or "notion" in path.name.lower():
            hits[name] = marks
    return dict(reference_lines=hits, excluded_binary=binaries, unavailable=missing)


def offline_counts(state):
    """Only aggregate checks. Caller supplies an unmounted, trusted offline copy."""
    state = state.resolve(strict=True)
    db = state / "spark_workbench.db"
    for suffix in ("-wal", "-journal"):
        sidecar = state / (db.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("Expected an offline, checkpointed copy")
    if db.is_symlink() or not db.is_file():
        raise ValueError("Missing or linked database")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA query_only=ON")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")

        def count(clause):
            return conn.execute("SELECT COUNT(*) FROM " + clause).fetchone()[0]

        results = {
            "projects": count("projects"),
            "projects_with_page": count("projects WHERE coalesce(notion_page_id,'')!=''"),
            "tasks": count("tasks"),
            "open_tasks": count("tasks WHERE NOT done"),
            "open_tasks_gated": count("tasks WHERE NOT done AND verification_gated"),
            "open_by_step": {s: conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE NOT done AND automation_step=?", (s,)).fetchone()[0]
                for s in ("dashboard", "project_list", "fund_pool", "contacts")},
            "sync_jobs": count("sync_jobs"),
            "jobs_ready": count("sync_jobs WHERE status='ready'"),
            "jobs_by_workflow": {w: conn.execute(
                "SELECT COUNT(*) FROM sync_jobs WHERE workflow=?", (w,)).fetchone()[0]
                for w in ("weekly", "in_progress", "completion", "closure")},
            "sync_steps": count("sync_steps"),
            "steps_pending": count("sync_steps WHERE status='pending'"),
            "steps_with_remote_ids": count("sync_steps WHERE remote_ids_json NOT IN ('[]', '')"),
            "notion_receipts": count("external_records WHERE system='notion'"),
            "sync_ai_cache": count("meta WHERE key GLOB 'sync_ai:*'"),
        }
    for name in ("spark_task_data.json", "project_tracking.json", "project_wallets.json", "chain_scan_cache.json"):
        file = state / name
        if file.is_symlink():
            raise ValueError("Refusing linked input")
        if not file.is_file():
            results[name] = None
            continue
        data = json.loads(file.read_text(encoding="utf-8-sig"))
        if name == "project_tracking.json":
            sources = {"fund_allocations.amount", "ongoing_projects.total_funding",
                       "ongoing_projects.distributed", "completed_projects.funding_amount"}
            results[name] = {
                "rows": len(data["projects"]),
                "populated": {field: sum(bool(p.get(field)) for p in data["projects"])
                              for field in ("date_review_log", "repository_url", "demo_url",
                                            "manual_update_weekdays", "start_date", "planned_completion")},
                "known_amount_sources": dict(Counter(
                    s for p in data["projects"] for s in
                    (p.get("actual_amount_source"), p.get("proposed_amount_source")) if s in sources)),
            }
        elif name == "spark_task_data.json":
            results[name] = {k: len(data.get(k, [])) for k in
                             ("notion_sync_jobs", "notion_tasks_created", "notion_tasks_queued")}
        elif name == "project_wallets.json":
            results[name] = sum(not key.startswith("_") for key in data)
        else:
            results[name] = "present"
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", type=Path, help="Optional JSON list of [path, hash] instead of git ls-files")
    parser.add_argument("--state", type=Path, help="Optional offline data/state copy, never the live volume")
    args = parser.parse_args()
    result = references(args.tree)
    if args.state:
        result["snapshot_counts"] = offline_counts(args.state)
    print(json.dumps(result, indent=2, ensure_ascii=False))
