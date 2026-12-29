"""Read two private, complete local batches. No DB, networking, signing or postings."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from spark_web import fund_delta, fund_review
from spark_web.storage import checksum
from tools.reconcile_history import load_object


def _optional(folder, name):
    path = folder / name
    return load_object(path) if path.exists() or path.is_symlink() else None


def read_batch(folder, tracked=None):
    """Validate all supplied sources together, before exposing any partial result."""
    capture = load_object(folder / "capture.json")
    registry = load_object(folder / "registry.json")
    dispositions = _optional(folder, "dispositions.json")
    document = _optional(folder, "receipts.json")
    receipts = []
    if document is not None:
        if (set(document) != {"schema", "items"} or document["schema"] != "spark.execution-receipts.v1"
                or not isinstance(document["items"], list)):
            raise ValueError("invalid_receipts_document")
        receipts = document["items"]
    preview = fund_review.prepare(capture, registry, tracked, dispositions=dispositions,
                                  receipts=receipts or None)
    verified = preview.get("execution_outputs", [])
    return dict(capture=capture, registry=registry, dispositions=dispositions, receipts=receipts,
                verified=verified, preview=preview)


def _sources(batch):
    groups = {k: batch["registry"].get(k, []) for k in ("projects", "recipients", "advances")}
    groups["dispositions"] = (batch["dispositions"] or {}).get("items", [])
    groups["receipts"] = batch["receipts"]
    return {k: Counter(checksum(row) for row in rows) for k, rows in groups.items()}


def _issues(preview):
    # Issue IDs contain the batch digest. Compare the underlying evidence but
    # never carry user decisions, status or optimistic concurrency tokens forward.
    result = {}
    for issue in preview["issues"]:
        item = {k: v for k, v in issue.items() if k != "issue_id"}
        result[checksum(item)] = issue
    return result


def compare(previous, current):
    delta = fund_delta.compare_captures(previous["capture"], current["capture"])
    old, new = _sources(previous), _sources(current)
    additions = {}
    for field in old:
        if old[field] - new[field]:
            raise ValueError("missing_or_changed_" + field)
        additions[field] = sum((new[field] - old[field]).values())
    if delta["state"] == "unchanged" and any(additions.values()):
        delta["state"] = "evidence_only"
    before, after = _issues(previous["preview"]), _issues(current["preview"])
    changed = {}
    for topic, project in current["preview"]["projects"].items():
        prior = previous["preview"]["projects"].get(topic, {})
        fields = sorted(k for k in set(prior) | set(project) if prior.get(k) != project.get(k))
        if fields:
            changed[topic] = fields
    return dict(schema="spark.fund-increment.v1", state=delta["state"], chain=delta,
                added_sources=additions, changed_projects=changed,
                previous_batch=previous["preview"]["batch"], current_batch=current["preview"]["batch"],
                alerts=dict(remaining=len(after.keys() & before.keys()),
                            appeared=[after[k] for k in sorted(after.keys() - before.keys())],
                            no_longer_flagged=[before[k] for k in sorted(before.keys() - after.keys())],
                            current_counts=dict(Counter(x["code"] for x in after.values()))),
                execution_outputs=current["verified"], posting_allowed=False, payment_authorized=False,
                review_decisions_transferred=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    args = parser.parse_args()
    try:
        result = compare(read_batch(args.previous), read_batch(args.current))
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        print("Incompatible evidence:", error, file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return int(bool(result["alerts"]["current_counts"] or result["alerts"]["no_longer_flagged"]
                    or result["state"] != "unchanged"))


if __name__ == "__main__":
    sys.exit(main())
