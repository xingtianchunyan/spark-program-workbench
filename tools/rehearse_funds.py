"""Only operate on disposable, verified copies. Print aggregate differences, never source rows."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.check_upgrade import copy_backup, snapshot, compare, DB, FILES


def migrate(store, state, inputs, *, interrupt=False):
    from spark_web import ledger_import, fund_ledger

    def read(name):
        path = inputs / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing input: " + name)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            raise ValueError("Expected array: " + name)
        return data

    wallets = read("local-wallets.json") if (inputs / "local-wallets.json").exists() else []
    capture_path, registry_path = inputs/"capture.json", inputs/"registry.json"
    tracking = json.loads((state / "project_tracking.json").read_text(encoding="utf-8-sig"))
    preview = dispositions = None
    if any(p.exists() or p.is_symlink() for p in (capture_path, registry_path, inputs/"dispositions.json",
                                                   inputs/"receipts.json")):
        from tools.check_fund_increment import read_batch
        from spark_web import fund_review
        current = read_batch(inputs, {str(t["topic_id"]): t for t in tracking["projects"]})
        registry, dispositions, preview = current["registry"], current["dispositions"], current["preview"]
        # Review-only mappings never become authority for formal postings.
        # Any independently approved local wallet must agree with this evidence.
        from spark_web import ledger_proof, payment_guard
        for approved in wallets:
            for row in registry["projects"]:
                same = payment_guard.round_id(row["topic_id"]) == payment_guard.round_id(approved["topic_id"])
                a = ledger_proof.canonical_address("mainnet", approved["wallet"])
                b = ledger_proof.canonical_address("mainnet", row["wallet"])
                if same != (a == b):
                    raise ValueError("Conflicting wallet evidence")
    if (inputs / "rows.json").exists() or (inputs / "tables.json").exists():
        rows, tables = read("rows.json"), read("tables.json")
    elif wallets or preview is not None:
        rows = tables = None
    else:
        raise ValueError("No source set")
    links = read("link-candidates.json") if (inputs / "link-candidates.json").exists() else []
    with store.transaction() as db:
        records = ledger_import.build(db, tracking, rows, tables, links, wallets)
        if preview is not None:
            fund_review.add_decision_checks(preview, records)
            records.extend(fund_review.sources(preview, registry, dispositions=dispositions))
            records.sort(key=lambda row: row["ref"])
        if interrupt:
            db.execute("""CREATE TEMP TRIGGER simulate_ledger_failure BEFORE INSERT ON audit_events
                WHEN NEW.action='fund_ledger_import' BEGIN SELECT RAISE(ABORT,'interrupted import'); END""")
        fund_ledger.stage(db, records, "offline-rehearsal")
        fund_ledger.validate(db)
        saved = fund_ledger.facts(db)
        if saved != records:
            raise ValueError("Source evidence not reproduced")
    report = ledger_import.reconcile(saved)
    if preview is not None:
        from collections import Counter
        report["reviews"] = dict(projects=len(preview["projects"]), batch=preview["batch"],
                                 alerts=dict(Counter(i["code"] for i in preview["issues"])))
        if current["verified"]:
            report["reviews"]["verified_outputs_only"] = len(current["verified"])
    return report


def check_change(state, before, after):
    # Verify original rows individually, including all previous audit records.
    added = {"fund_events_v1", "fund_sources_v1"}
    allowed = added | {"sqlite_master","sqlite_sequence","audit_events"}
    if set(after)-set(before) != added or set(before)-set(after):
        raise ValueError("Unexpected table set")
    compare({k:v for k,v in before.items() if k not in allowed},
            {k:v for k,v in after.items() if k not in allowed}, "non-ledger changes")
    if after["audit_events"][0] != before["audit_events"][0]+1 or after["fund_events_v1"][0] != 1:
        raise ValueError("Unexpected ledger events")


def _business(db):
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
        return {table:list(conn.execute("SELECT * FROM "+table+" ORDER BY rowid")) for table in
                ("tasks","projects","review_drafts","review_draft_reviews","review_draft_versions",
                 "sync_jobs","sync_steps","external_records","meeting_opinions","async_minutes",
                 "agenda_rounds","audit_events","fund_events_v1","fund_sources_v1")}


def run(backup, inputs, review_copy=None):
    # The caller never supplies a writable database. Optional export uses the sanitized restore workflow.
    backup, inputs = backup.resolve(strict=True), inputs.resolve(strict=True)
    if review_copy is not None:
        review_copy = review_copy.absolute()
        if (review_copy.exists() or review_copy.is_symlink() or not review_copy.parent.is_dir()
                or any(review_copy.resolve().is_relative_to(base) for base in (backup, inputs, ROOT))):
            raise ValueError("Expected a new private directory outside the inputs and checkout")
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        state = folder/"copy"
        state.mkdir()
        copy_backup(backup, state)
        raw = snapshot(state)
        os.environ.update(SPARK_DATA_DIR=str(state), SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0", HOME=temp)
        from spark_web import backups, config, decision_store, fund_ledger, storage, legacy
        if config.DATA_DIR != state or storage.DB_PATH != state/DB or legacy.DATA_PATH != state/FILES[0]:
            raise RuntimeError("Rehearsal requires an isolated process")
        store = storage.Store()
        legacy.recover_meeting_journal(store)
        decision_store.initialize(store)
        before = snapshot(state)
        # Independent upgrade checks verify the exact version-zero metadata.
        from tools.check_upgrade import expect_decision_baseline
        oracle = folder/"oracle"
        oracle.mkdir()
        copy_backup(backup,oracle)
        expect_decision_baseline(oracle)
        compare(before,snapshot(oracle),"decision baseline")
        try:
            migrate(store,state,inputs,interrupt=True)
        except sqlite3.IntegrityError as exc:
            if "interrupted import" not in str(exc):
                raise
        else:
            raise RuntimeError("Failed to exercise abort")
        compare(before,snapshot(state),"rollback")
        report = migrate(store,state,inputs)
        after = snapshot(state)
        check_change(state,before,after)
        with store.read_snapshot() as db, closing(sqlite3.connect((oracle/DB).as_uri()+"?mode=ro",uri=True)) as old:
            for ordering in ("SELECT * FROM audit_events ORDER BY id", "SELECT * FROM sqlite_sequence ORDER BY name"):
                original = list(old.execute(ordering))
                current = list(map(tuple, db.execute(ordering)))
                if "audit_events ORDER" in ordering:
                    if current[:-1] != original:
                        raise ValueError("An original audit record changed")
                elif [(k,n+int(k=="audit_events")) for k,n in original] != current:
                    raise ValueError("Unexpected sequences")
            existing = set(old.execute("SELECT type,name,sql FROM sqlite_master"))
            actual = set(map(tuple,db.execute("SELECT type,name,sql FROM sqlite_master")))
            if not existing.issubset(actual) or any(not any(t in name for t in ("fund_sources_v1","fund_events_v1"))
                                                     for _,name,_ in actual-existing):
                raise ValueError("Unexpected schema change")
        again = storage.Store()
        decision_store.initialize(again)
        if report != migrate(again,state,inputs):
            raise ValueError("Repeated import changed the report")
        compare(after,snapshot(state),"repeat after restart")
        expected = _business(state/DB)
        with backups.snapshot(store,state,state/"knowledge") as archive:
            for i in (1,2):
                target = folder/f"restored-{i}"
                backups.inspect_archive(archive,target)
                if _business(target/DB) != expected:
                    raise ValueError("Business data changed after recovery")
                fund_ledger.validate_file(target/DB)
                if "SPARK_NOTION_MODE=off" not in (target/".env").read_text().splitlines():
                    raise ValueError("Restored integrations enabled")
            if review_copy is not None:
                backups.inspect_archive(archive,review_copy)
        compare(after,snapshot(state),"export changed source")
        # Re-read the source using the same verified-copy checks, never opening the original database.
        fallback = folder/"fallback"
        fallback.mkdir()
        copy_backup(backup,fallback)
        compare(raw,snapshot(fallback),"restore original")
        report.update(rollback=True, repeat_unchanged=True, restores=2, restored_tables=len(expected),
                      source_unchanged=True, rows=after["fund_sources_v1"][0],
                      additional_audits=1, ledger_events=1)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup",type=Path)
    parser.add_argument("inputs",type=Path)
    parser.add_argument("--review-copy",type=Path,help="Optionally restore the sanitized rehearsal to a new private directory")
    args = parser.parse_args()

    def offline(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
            raise RuntimeError("Unexpected external action")
    sys.addaudithook(offline)
    print(json.dumps(run(args.backup, args.inputs, args.review_copy),ensure_ascii=True,sort_keys=True,indent=2))
