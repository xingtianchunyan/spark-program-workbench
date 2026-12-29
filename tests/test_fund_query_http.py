"""Read-only committee fund queries over loopback and a temporary SQLite store."""
import json
import unittest
from unittest.mock import patch

import test_fund_review_http as http
import test_history_reconciliation as fixture
from spark_web import fund_ledger, fund_review, server


OVERVIEW = "/api/funds/overview"
ALERTS = "/api/funds/alerts"
PATHS = (OVERVIEW, ALERTS)


class FundQueryHTTP(unittest.TestCase):
    def setUp(self):
        self.http = http.ReviewHTTP()
        self.addCleanup(self.http.doCleanups)
        self.http.setUp()
        self.addCleanup(self.http.tearDown)
        self.http.read.side_effect = self.http.actual_read

    def call(self, path, **kwargs):
        with patch.object(http, "PATH", path):
            return self.http.call(**kwargs)

    def stage(self):
        case = fixture.CaptureCheck()
        case.setUp()
        case.sample["references"] = [dict(tx_hash=fixture.NEXT, id="use", network="ckb",
                                          kind="usage", asset="CKB", amount="90")]
        registry = dict(projects=[dict(topic_id="1", wallet=fixture.A, reviewer="fixture",
                                       source="private-source", source_digest="a"*64)])
        preview = fund_review.prepare(case.sample, registry, {"1": {"current_status": "Closure"}})
        with self.http.store.transaction() as conn:
            revision = fund_ledger.stage(conn, list(fund_review.sources(preview, registry)), "fixture")
        self.http.expected_events.append("fund_ledger_import")
        return revision, {item["code"]: item["issue_id"] for item in preview["issues"]}

    def test_committee_only_no_import_and_no_write(self):
        for path in PATHS:
            for member in server.legacy.COMMITTEE_MEMBERS:
                status, data = self.call(path, member=member)
                self.assertEqual(status, 200, data)
                self.assertEqual((data["state"], data["revision"], data["items"]), ("not_imported", "", []))
            for member in (None, "guest", "visitor", "switched", "readonly"):
                with self.subTest(path=path, member=member):
                    self.assertEqual(self.call(path, member=member)[0], 403 if member == "readonly" else 401)
            self.assertEqual(self.call(path, payload=http.PAYLOAD)[0], 405)
        self.http.record.assert_not_called()

    def test_bad_queries_do_not_fall_back_to_whole_batch(self):
        for path in PATHS:
            for suffix in (";extra", "?unknown=1", "?limit=0", "?limit=1&limit=2", "?offset=-1",
                           "?offset=x", "?topic_id=01", "?topic_id=1&topic_id=2", "?revision=bad"):
                with self.subTest(path=path, suffix=suffix):
                    self.assertEqual(self.call(path + suffix)[0], 400)
        for suffix in ("?status=paid", "?code=unknown_code", "?status=open&status=all"):
            self.assertEqual(self.call(ALERTS + suffix)[0], 400)

    def test_review_transitions_update_counts_and_invalidate_old_pages(self):
        first, ids = self.stage()
        revision = first
        for action, code in (("confirm", "amount_difference"), ("dispute", "closed_with_balance")):
            result = self.http.actual_record(self.http.store, actor="fixture", revision=revision,
                                             issue_id=ids[code], action=action,
                                             reason="private-reason", evidence="private-evidence")
            self.http.expected_events.append("fund_ledger_review")
            revision = result["revision"]
        for path in PATHS:
            self.assertEqual(self.call(path + "?revision=" + first)[0], 409)
            status, data = self.call(path + "?revision=" + revision)
            self.assertEqual(status, 200, data)
            self.assertEqual(data["revision"], revision)
            for text in ("private-", fixture.A, fixture.USER):
                self.assertNotIn(text, json.dumps(data))
            if path == ALERTS:
                self.assertEqual(data["total"], 2)
                self.assertCountEqual([i["issue_id"] for i in data["items"]],
                                      [ids["closed_with_balance"], ids["missing_history_reference"]])
        status, all_items = self.call(ALERTS + "?status=all")
        self.assertEqual(status, 200)
        self.assertEqual(all_items["total"], 3)
        for state in ("open", "disputed", "confirmed"):
            self.assertEqual(all_items["counts"][state], 1)
        self.assertCountEqual([i["issue_id"] for i in all_items["items"]], ids.values())

    def test_recovery_and_corruption_fail_closed(self):
        with patch.object(server, "_RECOVERY_REQUIRED", True):
            for path in PATHS:
                self.assertEqual(self.call(path)[0], 503)
        self.stage()
        with self.http.store.transaction() as conn:
            conn.execute("UPDATE fund_sources_v1 SET body='{}' WHERE kind='review_batch'")
        for path in PATHS:
            status, data = self.call(path)
            self.assertEqual(status, 503)
            self.assertTrue(data["recovery_required"])
            self.assertNotIn("items", data)
