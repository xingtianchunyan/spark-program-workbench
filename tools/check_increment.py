"""Check a detached incremental run against full recomputation. Offline, private input only."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import check_evidence_parallel as comparison, check_upgrade, evidence_business, source_archive


def _load(folder):
    from tools import check_public_sources, source_chain
    talk = source_archive.Archive(folder / "talk", offline=True)
    discovery, topics = check_public_sources.gather(talk)
    manifest = talk.manifest(used_only=True)
    if not topics or not manifest or not discovery["core"] or comparison._unexplained(discovery, talk.failures()):
        raise ValueError("missing public inputs")
    stamp = max(datetime.fromisoformat(m["captured_at"]) for m in manifest).isoformat()
    chain = source_archive.Archive(folder / "chain", offline=True)
    ledger = source_chain.collect(chain.fetch)
    if ledger["issues"] or not ledger["summary"]["complete_within_scope"] or not ledger["wallets"]:
        raise ValueError("incomplete chain scope")
    chain_end = max(datetime.fromisoformat(m["captured_at"]) for m in chain.manifest(used_only=True))
    return stamp, topics, ledger, dict(chain_end=chain_end.isoformat(), talk_manifest=source_archive.digest(json.dumps(manifest, sort_keys=True).encode()),
                                      chain_manifest=source_archive.digest(json.dumps(
                                          chain.manifest(used_only=True), sort_keys=True).encode()),
                                      unavailable=sorted(i["topic"] for i in discovery["issues"]))


def _copy(backup):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    with closing(sqlite3.connect((backup / check_upgrade.DB).as_uri() + "?mode=ro&immutable=1",
                                 uri=True)) as source, db:
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("PRAGMA query_only=ON")
        if source.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("damaged backup")
        evidence_business._copy(source, db)
        if source.execute("SELECT COUNT(*) FROM live_meeting").fetchone()[0]:
            raise ValueError("use a snapshot with no live session")
        db.execute("CREATE TABLE live_meeting(singleton INTEGER PRIMARY KEY,week TEXT,host_seen REAL,payload TEXT)")
        db.execute("CREATE TABLE users(username, forum_username, enabled)")
    return db


@contextmanager
def _context(backup):
    from spark_web import legacy, project_tracking
    def read(name):
        return source_archive.decode((backup / (name + ".json")).read_bytes())
    board, tracking = read("spark_project_cache"), read("project_tracking")
    meetings = read("spark_task_data")["meetings"]
    with (patch.object(legacy, "load_data", return_value={"meetings": meetings}),
          patch.object(legacy, "load_cache", return_value=board),
          patch.object(project_tracking, "load", return_value=tracking)):
        yield tracking, board


def _full(db, tracking):
    from spark_web import increment_timeline, increment_views, project_lifecycle
    from spark_web.storage import checksum
    catalog = project_lifecycle.Catalog(db, tracking=tracking)
    expected = {"decisions": set(), "replies": set(), "receipts": set()}
    groups = dict(timeline={}, stage={}, corrections={})
    warnings = 0
    for topic in catalog.topics():
        item = catalog.build(topic)
        warnings += int(item["stage_check"]["needs_review"])
        for event in item["events"]:
            kind = event["kind"]
            ref = checksum([topic, event["id"]])
            if kind in ("minutes", "decision"):
                expected["decisions"].add(ref)
            elif kind == "reply":
                expected["replies"].add(ref)
            elif kind in ("proof", "approval", "void", "reference"):
                expected["receipts"].add(ref)
        for name, rows in increment_timeline.project(item).items():
            increment_views.merge(groups[name], rows)
    for rows in increment_timeline.corrections(tracking).values():
        increment_views.merge(groups["corrections"], rows)
    return groups, warnings, expected


class Difference(ValueError):
    """Stop at the first failing group. Keep per-key differences for private review."""
    def __init__(self, scope, sections):
        super().__init__(scope)
        self.sections = sections


def compare(report, scope, old, new):
    if scope in report:
        raise ValueError("duplicate comparison")
    result = comparison.classify(scope, old, new)
    report[scope] = result
    if result["differences"]:
        raise Difference(scope, report)
    return True


def _intake(old, new, material, journal, tracking, topics, stamp, sections):
    from spark_web import evidence_store, forum_intake, increment_sources, increment_views
    tracked = {str(r["topic_id"]) for r in tracking["projects"]}
    if not tracked or tracked - topics.keys():
        raise ValueError("missing tracked inputs")
    evidence_store.init(material)
    failed = []
    for key, raw in topics.items():
        state = increment_sources.talk(journal, material, key, raw, 1, stamp)
        if state.status()["business"] != "current":
            failed.append(key)
    if failed:
        raise ValueError(f"unresolved forum inputs: {len(failed)}")
    records = evidence_store.records(material)
    # Two independent views: stock full capture on one side, materialized
    # revisions from the detached source DB on the other. Do not turn
    # discovered non-project threads into agenda entries.
    by_topic = {}
    for (key, n, _), post in records.items():
        by_topic.setdefault(key, {})[str(n)] = post
    with old, new, closing(sqlite3.connect(":memory:")) as scratch:
        scratch.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        for key, raw in topics.items():
            forum_intake.capture(None, {"id": key}, raw, stamp, connection=old if key in tracked else scratch)
            if key not in tracked:
                continue
            data = forum_intake.read(old, key)
            current = forum_intake.read(new, key)
            if current:
                # Guard previously accepted material and retain its actual
                # superseded revisions when upgrading a newer backup.
                forum_intake.capture(None, {"id": key}, raw, stamp, connection=new)
                current = forum_intake.read(new, key)
            rows = by_topic[key]
            observed = dict(topic_id=key, posts=rows, highest=max(map(int, rows)), observed_at=stamp,
                            review=forum_intake._review_evidence(raw, rows))
            if len(rows) != observed["highest"]:
                observed.update(visible_count=len(rows), gaps=forum_intake.gaps(rows))
            forum_intake.validate_snapshot(observed)
            if current and current != observed:
                raise ValueError("retained material conflict " + key)
            if not current:
                new.execute("INSERT INTO meta VALUES (?,?)", ("forum_intake:" + key, json.dumps(observed)))
                new.execute("DELETE FROM meta WHERE key=?", (forum_intake.REVIEW_FAILURE + key,))
            if data != observed:
                raise ValueError("forum review context mismatch " + key)
        baseline = comparison._legacy(old, tracked)
        baseline.update(comparison._legacy(scratch, topics.keys() - tracked))
        compare(sections, "posts", increment_views.source_rows(baseline), increment_views.source_rows(records))


def _chain(journal, ledger, stamp, sections):
    from spark_web import evidence_store, increment_wallet
    from spark_web.storage import checksum
    old, projected, cells = {}, {}, {}
    for tx, row in ledger["transactions"].items():
        for cell in row["outputs"]:
            key = evidence_store.source_key("chain", "ckb", tx, str(cell["index"]), cell["asset"])
            if key in old:
                raise ValueError("duplicate public output")
            old[key] = checksum(cell)
            cells[key] = checksum({k: cell[k] for k in ("address", "asset", "amount")})
    failed = 0
    for address in ledger["wallets"]:
        state = increment_wallet.wallet(journal, address, ledger, 1, stamp)
        if state.status()["business"] != "current":
            failed += 1
            continue
        for k, v in journal.rows(state.source, state.target).items():
            if projected.setdefault(k, v) != v:
                raise ValueError("inconsistent shared output")
    if failed or not old:
        raise ValueError("chain comparison failed")
    compare(sections, "outputs", old, projected)
    return cells


def _payment_coverage(ledger, labels, proofs, result):
    """Check the resolver against the original outputs even if both runs omit one."""
    from spark_web import evidence_store
    expected = {evidence_store.source_key("chain", "ckb", tx, str(cell["index"]), cell["asset"])
                for tx, row in ledger["transactions"].items() if row["source"] in labels
                for cell in row["outputs"] if cell["kind"] == "external"}
    paid, pending = set(result["paid"]), set(result["unresolved"])
    if set(proofs) != set(labels) or paid & pending or paid | pending != expected:
        raise ValueError("payment assignment does not cover the original external outputs")


def _anchors(batch, groups):
    # Independent expectations for the frozen public capture. An interrogative
    # and a future promise are review signals, never evidence of closeout.
    from spark_web import evidence_store
    from spark_web.storage import checksum
    if batch["talk_manifest"] == "93a901261478ad87d18a233ee346386f3c34258d7a991cee85072dd1298faf34":
        for topic, post in (("10562", "27108"), ("10098", "24910"), ("9995", "23000")):
            source = evidence_store.source_key("talk", topic, post)
            if checksum([source, "final"]) not in groups["requests"]:
                raise ValueError("missing known public review candidate " + topic)


def _payments(archive, ledger, labels, cells, journal, stamp, sections):
    from spark_web import increment_outcomes
    from tools import treasury_attribution
    # Use independent readers of the same frozen archive. Neither the labels
    # nor the treasury workbook can assert that a payment has been made.
    def resolve():
        reader = source_archive.Archive(archive / "talk", offline=True)
        verified = treasury_attribution.verify(ledger, labels, reader.fetch)
        used = reader.manifest(used_only=True)
        latest = max(datetime.fromisoformat(m["captured_at"]) for m in used)
        return verified, latest, source_archive.digest(json.dumps(used, sort_keys=True).encode())
    original, observed, manifest = resolve()
    old = increment_outcomes.payments(original, cells)
    _payment_coverage(ledger, labels, original, old)
    checked, end, digest = resolve()
    if end != observed or digest != manifest:
        raise ValueError("payment source changed between runs")
    stamp = max(datetime.fromisoformat(stamp), end).isoformat()
    new = increment_outcomes.payments(checked, cells, journal=journal, sequence=1, at=stamp)
    _payment_coverage(ledger, labels, checked, new)
    for area in old:
        compare(sections, area, old[area], new[area])
    return dict(Counter(p["status"] for p in checked.values())), stamp, manifest


def _tasks(old, new, journal, stamp, sections):
    from spark_web import increment_tasks, mcp_access
    weeks = [row[0] for row in old.execute("SELECT DISTINCT week FROM agenda_rounds ORDER BY week")]
    if not weeks or len(mcp_access.MEMBERS) != 4:
        raise ValueError("missing agenda / identity scope")
    for week in weeks:
        before = increment_tasks.full(old, week, stamp)
        after = increment_tasks.incremental(new, week, stamp, journal, 1)
        changes = journal.conn.total_changes
        replay = increment_tasks.incremental(new, week, stamp, journal, 1)
        if changes != journal.conn.total_changes or after != replay:
            raise ValueError("unstable personal snapshot")
        if not set(before) == set(after) == set(mcp_access.MEMBERS):
            raise ValueError("wrong review participants")
        for n, member in enumerate(sorted(before)):
            if not before[member]:
                raise ValueError("empty personal snapshot")
            compare(sections, f"tasks/{week}/{n}", before[member], after[member])


def rehearsal(backup, root, stamp, topics, ledger, batch, *, archive, labels):
    from spark_web import increment_outcomes
    from spark_web import increment_views
    from spark_web.increment_journal import Journal
    sections = {}
    with (_context(backup) as (tracking, board), closing(_copy(backup)) as old, closing(_copy(backup)) as new,
          closing(sqlite3.connect(root / "material.db")) as material,
          closing(sqlite3.connect(root / "progress.db")) as progress):
        journal = Journal(progress)
        cells = _chain(journal, ledger, batch["chain_end"], sections)
        _intake(old, new, material, journal, tracking, topics, stamp, sections)
        for conn in (old, new):
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
        full, warnings, expected = _full(old, tracking)
        result, failures, built = increment_views.timeline(new, tracking, board, journal, 1, stamp)
        for area in full:
            compare(sections, area, full[area], result[area])
        if failures or not built or any(s["differences"] for s in sections.values()):
            raise ValueError("timeline or stage check failed")
        changes = progress.total_changes
        replay, failed, touched = increment_views.timeline(new, tracking, board, journal, 1, stamp)
        if failed or touched or changes != progress.total_changes or replay != result:
            raise ValueError("repeat execution wrote new results")
        _tasks(old, new, journal, stamp, sections)
        baseline = increment_outcomes.outcomes(old, tracking, board, topics)
        review = {}
        projected = increment_outcomes.outcomes(new, tracking, board, topics, journal=journal, sequence=1,
                                                at=stamp, review=review)
        if any(set(projected[k]) != keys for k, keys in expected.items()):
            raise ValueError("incomplete comparison of lifecycle evidence")
        for area in baseline:
            compare(sections, area, baseline[area], projected[area])
        _anchors(batch, projected)
        attribution, payment_end, manifest = _payments(archive, ledger, labels, cells, journal,
                                                        batch["chain_end"], sections)
        batch.update(payment_end=payment_end, payment_manifest=manifest)
        changes = progress.total_changes
        again = increment_outcomes.outcomes(new, tracking, board, topics, journal=journal, sequence=1, at=stamp)
        if changes != progress.total_changes or again != projected:
            raise ValueError("unstable closeout projection")
    passed = not any(v["differences"] for v in sections.values())
    return dict(schema="spark.increment-check.v1", batch=batch, stamp=stamp, topics=len(topics),
                projects=len(built), stage_review=warnings, sections=sections, technical_pass=passed,
                wallets=len(ledger["wallets"]), ceiling=ledger["block_ceiling"], attribution=attribution,
                review=review, ledger_evidence_present=bool(projected["receipts"]),
                replacement_allowed=False, posting_allowed=False)


def main():
    from tools.migrate_history import offline
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("--expect-source", required=True)
    parser.add_argument("--reference-sha256", required=True)
    parser.add_argument("--private-output", required=True, type=Path)
    args = parser.parse_args()
    sys.addaudithook(offline)
    public, backup, dest = map(source_archive.private_path, (args.archive, args.backup, args.private_output))
    if (dest.exists() or dest.is_relative_to(public) or dest.is_relative_to(backup)
            or not dest.parent.is_dir() or (os.name != "nt" and dest.parent.stat().st_mode & 0o077)):
        parser.error("use a new file in a separate private directory")
    before = evidence_business._files(backup)
    with tempfile.TemporaryDirectory() as temp:
        os.environ.update(SPARK_DATA_DIR=temp, SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0")
        from tools import treasury_review
        raw = source_archive.private_path(args.reference).read_bytes()
        if source_archive.digest(raw) != args.reference_sha256:
            raise ValueError("unrecognized reference")
        labels = treasury_review._reference(source_archive.decode(raw), args.expect_source)
        stamp, topics, ledger, batch = _load(public)
        if not labels or set(labels) != set(ledger["wallets"]) - {treasury_review.MAIN}:
            raise ValueError("unmatched wallet list")
        batch.update(reference=args.reference_sha256, backup=evidence_business._digest(before))
        try:
            report = rehearsal(backup, Path(temp), stamp, topics, ledger, batch, archive=public, labels=labels)
        except Difference as error:
            report = dict(batch=batch, failed=error.args[0], sections=error.sections, technical_pass=False,
                          posting_allowed=False, replacement_allowed=False)
    if before != evidence_business._files(backup):
        raise ValueError("backup changed")
    source_archive.exclusive(dest, json.dumps(report, ensure_ascii=False, sort_keys=True).encode())
    print(json.dumps({k: v for k, v in report.items() if k != "sections"}, ensure_ascii=False))
    return int(not report["technical_pass"])


if __name__ == "__main__":
    sys.exit(main())
