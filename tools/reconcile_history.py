"""Check a local mainnet observation file. No network access, account or ledger writes."""
import argparse
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from spark_web.history_reconciliation import audit_capture
from spark_web import fund_review


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(name):
    raise ValueError("invalid_json_number")


def load_object(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid_local_input")
    result = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique,
                        parse_constant=_reject_constant)
    if not isinstance(result, dict):
        raise ValueError("expected_object")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--registry", type=Path, help="Optional reviewed wallet registry")
    args = parser.parse_args()
    try:
        doc = load_object(args.capture)
        if args.registry:
            audit = fund_review.prepare(doc, load_object(args.registry))
            review = bool(audit["issues"])
        else:
            audit = audit_capture(doc)
            review = bool(audit["first_payment_discrepancies"] or audit["reference_differences"]
                          or audit["alerts"])
        audit.update(policy=fund_review.policy(), posting_allowed=False)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        print("Invalid or unavailable evidence:", error, file=sys.stderr)
        return 2
    print(json.dumps(audit, sort_keys=True, indent=2))
    return 1 if review else 0


if __name__ == "__main__":
    sys.exit(main())
