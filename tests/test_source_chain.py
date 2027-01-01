"""Deterministic fault injection. SPARK_CHAIN_ARCHIVE also replays real public receipts."""
from copy import deepcopy
import os
import unittest

from spark_web import chain
from tools import source_chain as sc

MAIN = sc.TREASURY
MULTI = chain.decode_address(MAIN)["code_hash"]
SINGLE = chain.SHORT_CODE_HASHES[0][0]
A, B, USER, OTHER = [chain.encode_address(code, "type", "0x" + byte * 20)
                     for byte, code in (("11", MULTI), ("22", MULTI), ("33", SINGLE), ("44", SINGLE))]
PARENT, DEPOSIT, FUNDING, ONE, TWO = ["0x" + c*64 for c in "abcde"]
CKB = 10**8


def tx_url(tx):
    return sc.BASE + "transactions/" + tx


def listing(w, page=1):
    return sc.BASE + f"address_transactions/{w}?page={page}&page_size=50"


class ChainSource(unittest.TestCase):
    def setUp(self):
        self.data = {sc.TIP: {"data": [{"attributes": {"number": "100"}}]}}
        self.requests = []
        self.rows = {}
        self.add(PARENT, 1, [], [(OTHER, 1201)])
        self.add(DEPOSIT, 2, [(PARENT, 0)], [(MAIN, 1200)])
        self.add(FUNDING, 3, [(DEPOSIT, 0)], [(A, 500), (B, 300), (MAIN, 398)])
        self.add(ONE, 4, [(FUNDING, 0)], [(USER, 300), (MAIN, 199)])
        self.add(TWO, 5, [(FUNDING, 1)], [(USER, 200), (B, 99)])
        for wallet, ids, balance, live in ((MAIN, [ONE, FUNDING, DEPOSIT], 597, 2),
                                           (A, [ONE, FUNDING], 0, 0), (B, [TWO, FUNDING], 99, 1)):
            self.data[listing(wallet)] = dict(data=[dict(attributes=deepcopy(self.rows[h])) for h in ids],
                meta=dict(total=len(ids), total_pages=1, page_size=50))
            account = dict(address_hash=wallet, balance=str(balance*CKB), live_cells_count=str(live),
                           transactions_count=str(len(ids)), udt_accounts=[])
            self.data[sc.BASE + "addresses/" + wallet] = {"data": [{"attributes": account}]}

    def add(self, tx, block, inputs, outputs):
        source = []
        for h, idx in inputs:
            cell = self.rows[h]["display_outputs"][idx]
            cell["consumed_tx_hash"] = tx
            source.append(deepcopy(cell))
        target = [dict(address_hash=owner, capacity=str(n*CKB), cell_type="normal", type_script="",
                       cell_index=str(i), generated_tx_hash=tx) for i, (owner, n) in enumerate(outputs)]
        fee = sum(int(c["capacity"]) for c in source) - sum(int(c["capacity"]) for c in target)
        row = self.rows[tx] = dict(block_number=str(block), transaction_hash=tx, tx_status="committed",
                                   transaction_fee=str(fee), display_inputs=source, display_outputs=target)
        self.data[tx_url(tx)] = dict(data=dict(attributes=row))

    def fetch(self, url):
        self.requests.append(url)
        if url not in self.data:
            raise ValueError("missing")
        return self.data[url]

    def test_discovery_and_shared_payee_never_establish_ownership(self):
        report = sc.collect(self.fetch)
        self.assertEqual(report["issues"], [])
        self.assertEqual(report, sc.collect(self.fetch, workers=2))
        self.assertEqual(set(report["wallets"]), {MAIN, A, B})
        self.assertNotIn(listing(USER), self.requests)
        self.assertTrue(report["summary"]["complete_within_scope"])
        self.assertFalse(report["posting_allowed"])
        self.assertEqual(report["wallets"][A]["flows"]["refund_out"]["ckb"], "199")
        self.assertEqual(report["wallets"][MAIN]["flows"]["change"]["ckb"], "398")
        for tx in (ONE, TWO):
            cell = report["transactions"][tx]["outputs"][0]
            self.assertEqual(cell["kind"], "external")
            self.assertEqual(cell["address"], USER)
        self.assertTrue(sc.collect(self.fetch, [USER])["issues"])
        self.assertNotIn(listing(USER), self.requests)

    def test_truncated_treasury_listing_cannot_exclude_a_wallet_silently(self):
        self.data[listing(MAIN)]["data"][1]["attributes"]["display_outputs"].pop(1)
        report = sc.collect(self.fetch)
        self.assertIn(B, next(i for i in report["issues"]
                              if i["code"] == "treasury_index_mismatch")["missing_wallets"])

    def test_missing_outflow_is_visible_even_if_index_and_balance_appear_consistent(self):
        self.rows[ONE]["display_outputs"][1]["consumed_tx_hash"] = "0x" + "7"*64
        report = sc.collect(self.fetch)
        self.assertEqual(report["issues"][0]["code"], "spend_history_mismatch")

    def test_missing_parent_invalidates_the_spend(self):
        del self.data[tx_url(PARENT)]
        result = sc.collect(self.fetch)
        self.assertFalse(result["summary"]["complete_within_scope"])
        self.assertEqual(result["transactions"][DEPOSIT]["outputs"][0]["kind"], "ambiguous")
        self.assertNotIn("flows", result["wallets"][MAIN])

    def test_incomplete_page_repetition_and_limits(self):
        self.assertTrue(sc.collect(self.fetch, max_wallets=1)["issues"])
        self.assertTrue(sc.collect(self.fetch, max_transactions=1)["issues"])
        self.data[listing(B)]["data"][0] = deepcopy(self.data[listing(B)]["data"][1])
        self.assertTrue(sc.collect(self.fetch)["issues"])
        del self.data[sc.TIP]
        self.assertEqual(sc.collect(self.fetch)["issues"][0]["code"], "missing_block_ceiling")

    def test_mismatched_live_accounts_and_late_data(self):
        self.data[sc.BASE+"addresses/"+A]["data"][0]["attributes"]["balance"] = "1"
        self.assertFalse(sc.collect(self.fetch)["wallets"][A]["verified"])
        self.rows[ONE]["block_number"] = "101"
        self.assertNotIn(ONE, sc.collect(self.fetch)["transactions"])
        self.rows[TWO]["display_outputs"][1]["type_script"] = {"fake": "USDI"}
        self.assertNotIn(TWO, sc.collect(self.fetch)["transactions"])

    def test_no_aliasing_between_public_links_and_treasury(self):
        report = sc.collect(self.fetch)
        old = deepcopy(report)
        missing = "0x" + "7"*64
        evidence = sc.verify_links(self.fetch, [ONE, ONE, missing], report)
        self.assertEqual(evidence["in_address_index"], [ONE])
        self.assertTrue(evidence["issues"])
        self.assertEqual(report, old)
        with self.assertRaises(ValueError):
            sc.verify_links(self.fetch, ["../not-a-hash"], report)

    def test_discover_only_publicly_connected_context_before_loading_a_backup(self):
        bridge, left, right, link, sibling = ["0x"+c*64 for c in "12345"]
        self.add(bridge, 6, [(ONE, 0)], [(USER, 200), (USER, 99)])
        self.add(left, 7, [(bridge, 0)], [(USER, 199)])
        self.add(right, 7, [(TWO, 0)], [(USER, 150), (USER, 49)])
        self.add(link, 8, [(left, 0), (right, 0)], [(OTHER, 348)])
        self.add(sibling, 9, [(bridge, 1), (right, 1)], [(OTHER, 147)])
        report = sc.collect(self.fetch)
        self.assertFalse(report["issues"])
        self.assertNotIn(tx_url(bridge), self.requests)
        extra = report["forum_links"] = sc.verify_links(self.fetch, [link], report)
        self.assertFalse(extra["issues"])
        self.assertEqual(set(extra["linked_only"]), {link})
        self.assertEqual(set(extra["context_only"]), {bridge, sibling})
        self.assertNotIn(listing(USER), self.requests)
        self.assertTrue(sc.verify_links(self.fetch, [link], report, limit=1)["issues"])

        # Test backup intentionally excludes the unrelated intermediate spend.
        hashes = list(report["transactions"]) + [link, bridge]
        old = [sc._transaction(self.data[tx_url(h)], h, 100) for h in hashes]
        previous = [dict(cell, network="ckb", block=int(self.rows[cell["tx_hash"]]["block_number"]))
                    for row in old for cell in row["inputs"] if cell["tx_hash"] not in hashes]
        observations = {w: dict(record["observed"], hashes=record["hashes"])
                        for w, record in report["wallets"].items()}
        snapshot = dict(schema="spark.ckb-history.v1", treasury=MAIN, wallets=[A, B],
                        recipients=[], transactions=old, previous_outputs=previous,
                        observations=observations, claims=[])
        comparison = sc.compare_history(report, snapshot)
        self.assertEqual(comparison["identical"], 4)
        self.assertEqual(comparison["identical_all"], 6)
        self.assertEqual(comparison["matched_via_context"], 1)
        self.assertEqual(comparison["matched_via_forum"], 1)
        self.assertEqual(comparison["only_context"], [sibling])
        self.assertEqual(comparison["without_public_support"], [])
        extra["context_only"][bridge]["issues"].append("invalid_parent")
        self.assertEqual(sc.compare_history(report, snapshot)["without_public_support"], [bridge])
        extra["linked_only"][link]["fee_shannons"] += 1
        self.assertEqual(sc.compare_history(report, snapshot)["changed"], [link])

    def test_etherscan_fails_closed(self):
        with self.assertRaises(ValueError):
            sc.verify_usdt(b"<html>USDT 600</html>", ONE)


class PublicReplay(unittest.TestCase):
    # The mandatory offline fixture run below uses a public input archive.
    # Fault cases above remain runnable in a clean CI checkout.
    if os.getenv("SPARK_CHAIN_ARCHIVE"):
        def test_complete_address_scope_and_ethereum_logs(self):
            from tools.source_archive import Archive
            archive = Archive(os.environ["SPARK_CHAIN_ARCHIVE"], offline=True)
            result = sc.collect(archive.fetch)
            self.assertEqual(result["issues"], [])
            self.assertEqual(result, sc.collect(archive.fetch, workers=2))
            self.assertGreaterEqual(result["summary"]["verified_wallets"], 31)
            self.assertGreaterEqual(result["summary"]["indexed_transactions"], 146)
            # Committee posts #10212 and #10385 cite transactions outside the
            # wallet index. Their connected context is not counted as payments.
            links = ["0x26ea40585bb2fc5e0b918940d7a14760180f73efcd21cb455a83943198dbf724",
                     "0xb4b061630b7e214c4a26676c83a9ce8e6eb5a82587c282b33968bf6d7549b870"]
            linked = sc.verify_links(archive.fetch, links, result)
            self.assertEqual(linked["issues"], [])
            self.assertEqual(len(linked["context_only"]), 3)
            self.assertEqual(len(linked["linked_only"]), 2)
            tx = "0x1cf778603707f58c8f785d1a61c4f29243c01c61c18386470ca48e401a87ade5"
            raw = archive.read("https://etherscan.io/tx/" + tx)
            rows = sc.verify_usdt(raw, tx)
            self.assertEqual([(r["block"], r["index"], r["value"]) for r in rows], [(25630543, 7, "600")])
            with self.assertRaises(ValueError):
                sc.verify_usdt(raw.replace(b"600000000</span>", b"600000001</span>"), tx)
