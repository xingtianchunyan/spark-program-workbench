"""Offline audit counts missing evidence explicitly and never executes payments."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import unittest

from tools import check_history_coverage as audit


class Coverage(unittest.TestCase):
    def test_distinct_outputs_and_unconfirmed_not_zero(self):
        first = dict(topic_id="7", tx_hash="x", output=0, unit="CKB", value="1.00000001", status="recipient")
        receipts = [first, dict(first, output=1), dict(first, output=2, topic_id="8", status="payer")]
        self.assertEqual(audit.totals(receipts), {"7": {"CKB": "2.00000002"}})
        with self.assertRaises(ValueError):
            audit.totals(receipts + [dict(first, topic_id="11")])

    def test_notion_has_no_automatic_authority_and_unmarked_units_stay_unknown(self):
        self.assertEqual(audit.money("900"), {})
        self.assertEqual(audit.money(r"\$700 USD (100% CKB, 697,834 CKB)"), {"USD": "700", "CKB": "697834"})
        self.assertEqual(audit.money("10 USDI + 6,743 CKB"), {"USDI": "10", "CKB": "6743"})
        self.assertEqual(audit.money("10 USD 20 USD"), {})
        self.assertEqual(audit.crosscheck(dict(total_funding={"CKB":"697834"}, distributed={"USD":"0"}),
                                          {"CKB":"697634"}, {}), ["total_funding_different_CKB",
                                                                  "distributed_not_comparable"])

    def test_missing_and_nonmatching_topics(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "11453.json").write_text(json.dumps({"id": 11421}), encoding="utf-8")
            result = audit.talk_inputs(root, datetime(2026, 12, 29, 16, tzinfo=timezone.utc))
            self.assertEqual(result["11453"]["status"], "invalid")
            self.assertEqual(result["11421"]["status"], "missing")
            self.assertEqual(len(result), 49)

    if os.getenv("SPARK_PUBLIC_DIR"):
        def test_current_public_sources(self):
            result = audit.talk_inputs(Path(os.environ["SPARK_PUBLIC_DIR"]),
                                       datetime(2026, 12, 29, 16, tzinfo=timezone.utc))
            self.assertEqual({i["status"] for i in result.values()}, {"checked"})
            self.assertEqual(sum(i["posts"] for i in result.values()), 821)
            self.assertEqual(sum(i["references"] for i in result.values()), 112)
