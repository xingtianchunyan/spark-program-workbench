"""Run T39 on a frozen public archive and a private backup. No import into a live service."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import source_archive as archive

SAME, FOUND, CORRECTED, LOST, UNKNOWN = (
    "新旧一致", "新结果发现遗漏", "新结果纠正旧错误", "新结果丢失旧记录", "两者无法判断")


def classify(scope, old, new, *, corrections=()):
    """Never treat an unexplained overwrite as a correction. Bind reviewed corrections to both values."""
    from spark_web.storage import checksum
    counts = Counter()
    differences = []
    for key in sorted(old.keys() | new.keys()):
        prior = checksum(old[key]) if key in old else None
        now = checksum(new[key]) if key in new else None
        if prior == now:
            counts[SAME] += 1
            continue
        pin = checksum([scope, key, prior, now])
        if not prior:
            category, reason = FOUND, "候选新增，需核实来源"
        elif not now:
            category, reason = LOST, "未找到原记录"
        elif pin in corrections:
            category, reason = CORRECTED, "双方版本已逐项复核，保留原值"
        else:
            category, reason = UNKNOWN, "内容变化，尚未核实"
        differences.append(dict(category=category, scope=scope, key=checksum(key),
                                before=prior, after=now, comparison=pin, reason=reason))
        counts[category] += 1
    return dict(counts=dict(counts), differences=differences)


def _by_locator(items):
    # Compare by source identity first. A changed revision cannot conceal a deleted post.
    from spark_web.evidence_store import source_key
    result = {}
    for (topic, floor, revision), post in items.items():
        key = source_key("talk", topic, str(post["post_id"]))
        if key in result or post["revision"] != revision:
            raise ValueError("duplicate or conflicting source")
        result[key] = dict(topic=topic, floor=floor, revision=revision, post=post)
    return result


def _legacy(conn, topics):
    from spark_web import forum_intake
    return {(t, int(f), p["revision"]): p for t in topics
            for f, p in forum_intake.read(conn, t)["posts"].items()}


def _relations(conn, records, tracked, stamp):
    from spark_web import evidence_links as links, grant_history, payment_guard
    from spark_web.storage import checksum

    # Only established topic mappings can be used. A related thread or a
    # search result, even if it has a matching title, is not another project.
    registry = {t: (payment_guard.round_id(t), payment_guard.round_id(t)) for t in tracked}
    targets = {t: links.Target(*scope) for t, scope in registry.items()}
    index = links.Index(records, records, registry)
    rows = {}
    for (topic, floor, revision), item in records.items():
        if topic not in targets:
            continue
        ref = links.Reference(topic, floor, str(item["post_id"]), revision)
        edge = index.assess(targets[topic], ref, "source")
        rows[edge["id"]] = edge

    # Pinned references are compared with public *versions*. A matched
    # citation is not an approval of the grant amount or an applicant.
    approved = set()
    refs = []
    pending = 0
    for group, grant in grant_history.GRANTS.items():
        for pin in grant["refs"]:
            topic, floor = pin["topic_id"], pin["floor"]
            post = index.current.get((topic, floor))
            if not post or post["restricted"] or topic not in targets:
                pending += 1
                continue
            target = links.Target(group, group, requirement=checksum(pin))
            ref = links.Reference(topic, floor, str(pin["post_id"]), post["revision"])
            if post["digest"] == pin["digest"] and checksum(post["username"]) == pin["author_digest"]:
                approved.add(links.key(target, ref, "commitment"))
            refs.append((target, ref))
    index = links.Index(records, records, registry, approved)
    for target, ref in refs:
        edge = index.assess(target, ref, "commitment")
        rows[edge["id"]] = edge
    links.save(conn, rows.values(), stamp, index=index)
    links.save(conn, rows.values(), stamp, index=index)
    saved = {key: json.loads(body) for key, body in conn.execute("SELECT id,body FROM evidence_links")}
    return dict(associations=len(rows), by_status=dict(Counter(x["status"] for x in rows.values())),
                by_role=dict(Counter(x["role"] for x in rows.values())), unavailable_pins=pending,
                **classify("links", rows, saved))


def forum(topics, tracked, stamp):
    from spark_web import evidence_store, forum_intake
    from tools import source_facts
    with (closing(sqlite3.connect(":memory:")) as old,
          closing(sqlite3.connect(":memory:")) as new,
          closing(sqlite3.connect(":memory:")) as edges):
        old.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
        evidence_store.init(new)
        for key, source in topics.items():
            forum_intake.capture(None, dict(id=key), source, stamp, connection=old)
            evidence_store.capture(new, source, stamp)
        before = _legacy(old, topics)
        after = evidence_store.records(new)
        results = dict(storage=classify("forum", _by_locator(before), _by_locator(after)))
        # Independent public fact locators must match the old and new stores
        # even when the Discourse floor index has gaps or restricted rows.
        facts = source_facts.analyze(topics)
        refs = {}
        for f in facts["facts"]:
            if f["kind"] == "post":
                key = f["topic_id"], f["floor"]
                if key in refs:
                    raise ValueError("duplicate public fact")
                refs[key] = (int(f["post_id"]), f["digest"])
        derived = {(t, n): (p["post_id"], p["digest"]) for (t, n, _), p in after.items()
                   if not p["restricted"]}
        results["locators"] = classify("public", refs, derived)
        results["relations"] = _relations(edges, after, tracked, stamp)
        checkpoint = new.total_changes
        for source in topics.values():
            evidence_store.capture(new, source, stamp)
        if new.total_changes != checkpoint or after != evidence_store.records(new, history=True):
            raise ValueError("unexpected changes after a repeated batch")
        return results


def _unexplained(discovery, failures):
    """A preserved anonymous 404 is a coverage limit. An absent capture is a failed rehearsal."""
    from spark_web.forum import TALK_ORIGIN
    recorded = {f["url"] for f in failures if f["reason"] == "HTTP 404" and not f["recovered"]}
    return [i for i in discovery["issues"] if not (
        i["code"] == "invalid_topic_or_index" and i.get("reason") == "HTTP 404"
        and f'{TALK_ORIGIN}/t/{i.get("topic")}.json' in recorded)]


def run(public, backup):
    from tools import check_public_sources, evidence_business, source_chain
    from spark_web.evidence_store import source_key
    store = archive.Archive(public / "talk", offline=True)
    discovery, topics = check_public_sources.gather(store)
    manifest = store.manifest(used_only=True)
    if not topics or not manifest or not discovery["core"]:
        raise ValueError("missing public inputs")
    # The end of this capture batch is for comparing two disposable snapshots.
    # It is not a production cursor or an assertion that a member saw a post.
    stamp = max(datetime.fromisoformat(m["captured_at"]) for m in manifest).isoformat()
    from tools import check_upgrade
    check_upgrade._check_files(backup)
    package = archive.decode((backup / "project_tracking.json").read_bytes())
    tracked = [str(p["topic_id"]) for p in package["projects"]]
    if len(set(tracked)) != len(tracked) or not tracked:
        raise ValueError("empty or duplicate tracking scope")
    report = forum(topics, tracked, stamp)
    report["business"] = evidence_business.verify(backup, tracked)
    chain = archive.Archive(public / "chain", offline=True)
    ledger = source_chain.collect(chain.fetch)
    if not ledger["summary"]["complete_within_scope"] or ledger["issues"]:
        raise ValueError("chain coverage mismatch")
    outputs = [source_key("chain", "ckb", tx, str(c["index"]), c["asset"])
               for tx, row in ledger["transactions"].items() for c in row["outputs"]]
    if not outputs or len(set(outputs)) != ledger["summary"]["outputs"] or len(outputs) != len(set(outputs)):
        raise ValueError("ambiguous payment source")
    differences = [x for section in report.values() for x in section["differences"]]
    unavailable = sorted(set(tracked) - topics.keys())
    # Only already-missing evidence with equal digests may remain unresolved.
    blockers = [d for d in differences if not (d["category"] == UNKNOWN and d.get("before")
                                               and d["before"] == d.get("after"))]
    unexpected = _unexplained(discovery, store.failures())
    status = report["relations"]["by_status"]
    passed = (report["business"]["preserved"] and not blockers and not unavailable
              and not unexpected and not status.get("存在冲突"))
    return dict(schema="spark.evidence-parallel.v1", batch_end=stamp, discovery=discovery["summary"],
                public_issues=discovery["issues"], missing_tracked=unavailable,
                talk_manifest_digest=archive.digest(json.dumps(manifest, sort_keys=True).encode()),
                chain_outputs=len(outputs), chain_ceiling=ledger["block_ceiling"],
                differences_by_category=dict(Counter(x["category"] for x in differences)),
                technical_pass=passed, replacement_allowed=False,
                posting_allowed=False, sections=report)


def main():
    from tools.migrate_history import offline
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--private-output", required=True, type=Path)
    args = parser.parse_args()
    sys.addaudithook(offline)
    public, backup, dest = map(archive.private_path, (args.archive, args.backup, args.private_output))
    if (dest.exists() or dest.is_relative_to(public) or dest.is_relative_to(backup)
            or not dest.parent.is_dir() or (os.name != "nt" and dest.parent.stat().st_mode & 0o077)):
        parser.error("use a new file in a separate private directory")
    with tempfile.TemporaryDirectory() as root:
        os.environ.update(SPARK_DATA_DIR=root, SPARK_NOTION_MODE="off", SPARK_MCP_ENABLED="0")
        report = run(public, backup)
    archive.exclusive(dest, json.dumps(report, ensure_ascii=False, sort_keys=True).encode())
    print(json.dumps({k: v for k, v in report.items() if k not in ("sections", "public_issues")}, ensure_ascii=False))
    return int(not report["technical_pass"])


if __name__ == "__main__":
    sys.exit(main())
