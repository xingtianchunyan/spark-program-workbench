"""Funding summaries read a single frozen batch. No implied remittances."""
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlencode

from spark_web import fund_ledger, fund_query, fund_review, storage


TX = "0x" + "ab"*32


def example():
    def project(topic, name):
        return dict(ref="project/"+topic, kind="project", topic=topic, body=dict(name=name))

    def issue(n, topic, code):
        return dict(issue_id=f"{n:064x}", topic_id=topic, code=code, tx_hash=TX, index=n,
                    detail=dict(source_id="private-fixture"))

    flow = dict(ckb="20.00000001", usdi="4", count=3, token_capacity_ckb="142", private="secret")
    row = dict(wallet="secret", round_id="9863", grant_ckb="50", balance_ckb="30", reserve_ckb="1",
               paid=flow, advances=dict(flow, ckb="3"), historical_facts=[dict(source="secret")])
    preview = dict(batch=dict(registry_digest=storage.checksum({}), max_block=1234),
                   projects={"9731": row}, issues=[issue(1, "9863", "amount_difference"),
                                                  issue(2, "9731", "amount_difference"),
                                                  issue(3, "", "high_fee"), issue(4, "11", "external_deposit")])
    return [project("9731", "First"), project("9863", "同轮后续"), project("2", "Other"),
            *fund_review.sources(preview, {})]


class Query(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = storage.Store(tmp/"query.db")
        with self.store.transaction() as conn:
            self.rev = fund_ledger.stage(conn, example(), "tester")

    def query(self, raw="", *, alerts=False):
        with self.store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")
            return fund_query.query(conn, raw, alerts=alerts)

    def test_same_round_names_and_amounts(self):
        row = self.query("topic_id=9733")["items"][0]
        self.assertEqual(row["topic_ids"], ["9731", "9863"])
        self.assertEqual(row["counts"]["attention"], 2)
        for keyword in ("fIRSt", "同轮后续", "9731"):
            self.assertEqual(self.query(urlencode(dict(q=keyword)))["items"], [row])
        self.assertEqual(row["observed"]["paid"]["ckb"], "20.00000001")
        self.assertEqual(row["observed"]["paid"]["usdi"], "4")
        self.assertEqual(row["observed"]["advances"]["ckb"], "3")
        self.assertNotIn("secret", json.dumps(row))
        self.assertNotIn("available_ckb", row["observed"])
        self.assertIsNone(self.query("topic_id=2")["items"][0]["observed"])
        self.assertEqual(self.query("topic_id=999")["items"], [])

    def test_counts_global_unregistered_and_missing_data(self):
        all_rows = self.query()
        self.assertEqual((all_rows["total"], all_rows["observed_rounds"]), (3, 1))
        self.assertEqual(all_rows["counts"], self.query(alerts=True)["counts"])
        self.assertEqual(all_rows["unassigned"]["attention"], 1)
        self.assertEqual(self.query("scope=unassigned", alerts=True)["items"][0]["topic_id"], "")
        self.assertEqual(self.query("scope=assigned", alerts=True)["total"], 3)
        self.assertEqual(self.query("attention=yes")["counts"]["open"], 3)
        self.assertEqual(self.query("attention=no")["total"], 1)
        self.assertEqual(self.query("topic_id=11", alerts=True)["total"], 1)
        self.assertIsNone(self.query("topic_id=9863")["unassigned"])
        self.assertFalse(all_rows["policy"]["payment_authorized"] or all_rows["policy"]["posting_allowed"])

    def test_allocation_totals_are_per_round_filtered_and_page_independent(self):
        store = storage.Store(self.store.path.parent / "allocation.db")
        records = example()
        batch = next(r["body"] for r in records if r["kind"] == "review_batch")
        batch["unregistered_wallets"] = 2
        one = next(r["body"] for r in records if r["kind"] == "review_project")
        one.update(funding=dict(count=2, ckb="222400", usdi="600", token_capacity_ckb="142"),
                   refund=dict(count=2, ckb="177812.99983755", usdi="480", token_capacity_ckb="142"))
        records.append(dict(ref="review/project/2", kind="review_project", topic="2",
                            body=dict(funding=dict(count=2, ckb="0.00000001", usdi="0.000001"),
                                      refund=dict(count=2, ckb="1", usdi="121"))))
        with store.transaction() as conn:
            revision = fund_ledger.stage(conn, records, "tester")
        with store.read_snapshot() as conn:
            conn.execute("PRAGMA query_only=ON")

            def totals(raw):
                return fund_query.query(conn, raw, alerts=False)["allocation_totals"]

            all_rows = totals("limit=1")
            self.assertEqual(all_rows, dict(
                funding=dict(count=4, ckb="222400.00000001", usdi="600.000001"),
                refund=dict(count=4, ckb="177813.99983755", usdi="601"),
                net=dict(ckb="44586.00016246", usdi="-0.999999"),
                coverage=dict(filtered_rounds=3, included_rounds=2, batch_unregistered_wallets=2)))
            self.assertEqual(totals("limit=1&offset=2&revision=" + revision), all_rows)
            self.assertEqual(totals("topic_id=9733"), totals("q=first"))
            self.assertEqual(totals("attention=yes")["funding"], dict(ckb="222400", usdi="600", count=2))
            self.assertEqual(totals("attention=no")["net"], dict(ckb="-0.99999999", usdi="-120.999999"))
            self.assertIsNone(totals("topic_id=11"))
            self.assertIsNone(totals("q=no-match"))
            self.assertNotIn("allocation_totals", fund_query.query(conn, "", alerts=True))

    def test_allocation_totals_skip_incomplete_pairs_and_preserve_explicit_zero(self):
        self.assertIsNone(self.query()["allocation_totals"])  # paid alone is not funding
        empty = dict(count=0, ckb="0", usdi="0.000000")
        known = dict(observed=dict(funding=empty, refund=empty))
        value = dict(count=1, ckb="1000000000.00000001", usdi="0")
        invalid = [None, {}, "invalid", dict(count=1, ckb="2"), dict(value, ckb="1.000000001"),
                   dict(value, usdi="0.0000001"), dict(value, usdi=None), dict(value, ckb=0.2),
                   dict(value, ckb="1e5"), dict(value, ckb="-1"), dict(value, ckb="NaN"),
                   dict(value, count=True), dict(value, count=-1), dict(value, count=0)]
        rows = [dict(observed=dict(funding=value, refund=bad)) for bad in invalid]
        self.assertIsNone(fund_query._allocation_totals(rows, {}))
        subtotal = fund_query._allocation_totals(rows + [known], {})
        self.assertEqual(subtotal["funding"], dict(count=0, ckb="0", usdi="0"))
        self.assertEqual(subtotal["coverage"], dict(filtered_rounds=len(rows)+1, included_rounds=1,
                                                     batch_unregistered_wallets=None))

    def test_allocation_totals_do_not_round_large_values(self):
        row = dict(observed=dict(funding=dict(count=2, ckb="1000000000.00000001",
                                              usdi="99999999999999999999999999999.999999"),
                                 refund=dict(count=0, ckb="0", usdi="0")))
        result = fund_query._allocation_totals([row, row], {"unregistered_wallets": False})
        self.assertEqual(result["net"], dict(ckb="2000000000.00000002", usdi="199999999999999999999999999999.999998"))
        self.assertIsNone(result["coverage"]["batch_unregistered_wallets"])

    def test_distinct_alerts_per_output_and_stable_pages(self):
        whole = self.query("tx_hash=0x"+"AB"*32, alerts=True)
        self.assertEqual(whole["total"], 4)
        self.assertNotIn("private-fixture", json.dumps(whole))
        self.assertEqual(self.query("code=amount_difference&topic_id=9733", alerts=True)["total"], 2)
        for alerts in (True, False):
            page = self.query("limit=1", alerts=alerts)
            expected = self.query(alerts=alerts)
            found = []
            for _ in range(expected["total"]):
                found.extend(page["items"])
                self.assertEqual(page["counts"], expected["counts"])
                if page["next_offset"] is None:
                    break
                page = self.query(urlencode(dict(limit=1, revision=self.rev, offset=page["next_offset"])),
                                  alerts=alerts)
            self.assertIsNone(page["next_offset"])
            self.assertEqual(found, expected["items"])

    def test_dispute_confirm_reopen_and_stale_pages(self):
        rev = self.rev
        for action, count in (("dispute", 4), ("reopen", 4), ("confirm", 3), ("reopen", 4)):
            updated = fund_review.record(self.store, actor="tester", revision=rev,
                                         issue_id=f"{4:064x}", action=action, reason="test", evidence="check")
            with self.assertRaises(fund_review.Conflict):
                self.query("offset=1&revision="+rev, alerts=True)
            rev = updated["revision"]
            result = self.query(alerts=True)
            self.assertEqual(result["total"], count)
            self.assertEqual(result["counts"]["attention"], self.query()["counts"]["attention"])
            if action == "dispute":
                self.assertEqual(result["items"][0]["status"], "disputed")
            if action == "confirm":
                self.assertEqual(self.query("status=confirmed", alerts=True)["total"], 1)
        self.assertTrue(all(e["action"].startswith("fund_ledger_") for e in self.store.audit_events()))

    def test_reject_bad_filters_without_silent_fallback(self):
        for raw in ("limit=101", "q=%00", "topic_id=%AE", "q=%xy", "q="+("a"*81), "offset=1",
                    "tx_hash=broken", "scope=unassigned&topic_id=1", "q=hi&&limit=1", "q=x&q=y",
                    "topic_id=1&%74opic_id=1", "scope=all&status=", "status=paid", "limit=010"):
            with self.subTest(raw=raw), self.assertRaises(fund_review.Invalid):
                self.query(raw, alerts=True)
        for raw in ("attention=0", "status=all", "code=high_fee"):
            with self.assertRaises(fund_review.Invalid):
                self.query(raw)

    def test_not_imported_and_imported_without_findings_differ(self):
        for name, batch in (("legacy", False), ("empty", True)):
            store = storage.Store(self.store.path.parent / (name+".db"))
            if batch:
                with store.transaction() as conn:
                    fund_ledger.stage(conn, [dict(ref="review/batch", kind="review_batch", topic="",
                                                  body=dict(max_block=123))], "test")
            with store.read_snapshot() as conn:
                for alerts in (True, False):
                    data = fund_query.query(conn, "", alerts=alerts)
                    self.assertEqual(data["state"], "ready" if batch else "not_imported")
                    self.assertEqual(data["counts"] is None, not batch)
                    if not alerts:
                        self.assertIsNone(data["allocation_totals"])
                    if batch:
                        self.assertEqual(data["counts"]["open"], 0)
