"""Run independent unittest modules with disposable state. Fail on skips."""
import argparse
import concurrent.futures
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
    "live_meeting", "review_queue_identity",
)


# These historical suites explicitly exercise retired adapters or mocked
# upstream jobs. Only their isolated subprocess can enable the fixture.
ARCHIVE_FIXTURES = frozenset({
    "test_agenda_scan", "test_chain", "test_committee_contract_scan",
    "test_forum_refresh", "test_notion_confirmation", "test_notion_preview",
    "test_notion_proxy", "test_refresh", "test_review_materials",
    "test_weekly_coverage", "test_weekly_sync", "test_workflows",
})


def run(path, *, detached=False):
    with tempfile.TemporaryDirectory() as temp:
        env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT", "HOME", "USERPROFILE")
               if k in os.environ}
        env.update(SPARK_DATA_DIR=temp, PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=os.pathsep.join(map(str, (ROOT, ROOT / "tests"))))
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
    args = parser.parse_args()
    if args.detached:
        modules = [ROOT / "tests" / f"test_{name}.py" for name in DETACHED]
    else:
        modules = sorted((ROOT / "tests").glob("test_*.py"))
        if not modules:
            raise SystemExit("No tests discovered")
        modules.append(ROOT / "tests/architecture_checks.py")
    total = failures = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for name, count, error in pool.map(partial(run, detached=args.detached), modules):
            total += count
            failures += bool(error)
            print("FAIL" if error else "PASS", name, count, flush=True)
            if error:
                print(error, flush=True)
    print(f"{total} tests, {len(modules)} modules, {failures} failed or incomplete")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
