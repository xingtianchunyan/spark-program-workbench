"""Run independent unittest modules with disposable state. Fail on skips."""
import argparse
import concurrent.futures
import json
from functools import partial
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


# This additional profile verifies the standalone runtime and its compatibility
# with existing committee workflows. Always run the complete default suite too.
DETACHED = (
    "independent_continuity", "fund_ledger", "ledger_proof", "ledger_import",
    "fund_delta", "fund_dispositions", "fund_increment", "execution_receipts",
    "history_reconciliation", "history_store", "fund_registry", "fund_review", "fund_review_http",
    "fund_query", "fund_query_http",
    "standalone_core", "standalone_launcher", "standalone_tasks", "tracking_review_http",
    "terminal_followup", "execution_minutes_v230", "detached_runtime", "notion_off_scan", "forum_intake", "decision_store",
    "decision_audit", "backup_recovery", "mcp_timeline", "committee_contract",
    "committee_payment_followup", "meeting_demo", "review_publication",
    "meeting_integrity", "minutes_authority", "personal_ai", "committee_tasks_frontend",
    "personal_ai_routing", "ai_connections", "ai_providers_ui", "ai_settings_permissions", "ai_transport",
    "live_meeting", "review_queue_identity", "review_compare_ui", "review_references_ui", "review_reader_ui",
    "cellcat_replay", "ballot_provenance", "week_material_baseline", "safe_material_refresh",
    "matters_replay", "matter_note_integration", "history_drafts", "review_topic_refresh", "review_matters_ui", "payment_advice",
    "question_marks", "request_context", "review_cutover", "opinion_budget",
    "opinion_editor_ui", "opinion_draft_safety_ui", "review_pilot",
    "review_focus", "review_thread", "review_evidence",
    "reference_text", "review_references", "review_cross_week",
)


# These historical suites explicitly exercise retired adapters or mocked
# upstream jobs. Only their isolated subprocess can enable the fixture.
ARCHIVE_FIXTURES = frozenset({
    "test_agenda_scan", "test_chain", "test_committee_contract_scan",
    "test_forum_refresh", "test_notion_confirmation", "test_notion_preview",
    "test_notion_proxy", "test_refresh", "test_review_materials",
    "test_weekly_coverage", "test_weekly_sync", "test_workflows",
})


_REPLAY = {"ai_transport", "ai_connections", "ai_providers_ui", "history_drafts", "personal_ai",
    "cellcat_replay", "ballot_provenance", "week_material_baseline", "safe_material_refresh",
    "matters_replay", "matter_note_integration", "review_topic_refresh", "review_matters_ui", "payment_advice",
    "question_marks", "request_context", "review_cutover", "opinion_budget",
    "opinion_editor_ui", "opinion_draft_safety_ui", "review_pilot",
    "review_focus", "review_thread", "review_evidence",
    "reference_text", "review_references", "review_cross_week",
}


def _windows(public_sources, folder):
    """Pin the material available at each simulated review. Never read later replies as earlier evidence."""
    from tools import source_archive, source_talk
    archive = source_archive.Archive(public_sources / "talk", offline=True)
    env = {}
    for name, topic, floor in (("CELLCAT", 11308, 23), ("TRANFR", 10644, 30),
                               ("SAIL", 10562, 34), ("PAYMOD", 11421, 7), ("SEEDSONG", 10997, 21)):
        data = source_talk.collect(archive.fetch, topic)
        posts = [p for p in data["post_stream"]["posts"] if p["post_number"] <= floor]
        if data["issues"] or not posts or posts[-1]["post_number"] != floor:
            raise ValueError(f"missing or inconsistent public material for {topic}/{floor}")
        window = dict(id=topic, highest_post_number=floor, posts_count=len(posts),
                      post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        path = folder / f"{topic}.json"
        path.write_text(json.dumps(window, ensure_ascii=False), encoding="utf-8")
        env[f"SPARK_{name}_TOPIC"] = str(path)
    return env


def run(path, *, detached=False, public_sources=None, windows=None):
    with tempfile.TemporaryDirectory() as temp:
        env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT", "HOME", "USERPROFILE")
               if k in os.environ}
        env.update(SPARK_DATA_DIR=temp, PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=os.pathsep.join(map(str, (ROOT, ROOT / "tests"))))
        if windows and path.stem.removeprefix("test_") in _REPLAY:
            env.update(windows)
        if path.stem == "test_review_evidence" and public_sources is not None:
            env["SPARK_PUBLIC_ARCHIVE"] = str(public_sources.resolve())
        if detached:
            env["SPARK_NOTION_MODE"] = "off"
        browser = os.getenv("SPARK_TEST_CHROMIUM") or shutil.which("chromium")
        if browser:
            env["SPARK_TEST_CHROMIUM"] = browser
        args = (["-I", "-B", str(path), str(ROOT)] if path.name == "architecture_checks.py"
                else ["-m", "unittest", path.stem])
        if not detached and path.stem in ARCHIVE_FIXTURES:
            args = [str(ROOT / "tests" / "offline_notion_fixtures.py"), path.stem]
        try:
            result = subprocess.run([sys.executable, *args], cwd=ROOT, env=env, timeout=360,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except subprocess.TimeoutExpired:
            return path.name, 0, "timeout"
        match = re.search(r"Ran (\d+) tests? in ", result.stdout)
        count = int(match[1]) if match else 0
        failed = result.returncode or not count or "skipped=" in result.stdout
        # One browser crash can cascade into many new_page errors. Keep the
        # first traceback as well as the unittest summary, without retrying.
        output = result.stdout
        if len(output) > 9000:
            output = output[:6000] + "\n... middle omitted ...\n" + output[-3000:]
        return path.name, count, (output or "empty output") if failed else ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--detached", action="store_true", help="Run the additional Notion-off profile")
    parser.add_argument("--public-sources", type=Path, help="Include frozen Talk captures in offline replays")
    parser.add_argument("--workers", choices=range(1,5), default=4, type=int)
    args = parser.parse_args()
    if args.detached:
        modules = [ROOT / "tests" / f"test_{name}.py" for name in DETACHED]
    else:
        modules = sorted((ROOT / "tests").glob("test_*.py"))
        if not modules:
            raise SystemExit("No tests discovered")
        modules.append(ROOT / "tests/architecture_checks.py")
    total = failures = 0
    with tempfile.TemporaryDirectory() as tmp, concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        windows = _windows(args.public_sources.resolve(), Path(tmp)) if args.public_sources else None
        suite = partial(run, detached=args.detached, public_sources=args.public_sources, windows=windows)
        for name, count, error in pool.map(suite, modules):
            total += count
            failures += bool(error)
            print("FAIL" if error else "PASS", name, count, flush=True)
            if error:
                print(error, flush=True)
    print(f"{total} tests, {len(modules)} modules, {failures} failed or incomplete")
    return int(bool(failures))


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
