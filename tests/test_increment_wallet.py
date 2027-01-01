"""T43: replay the archived chain or exercise the same collector with its offline CI fixture."""
from copy import deepcopy
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_source_chain as fixture
from spark_web import evidence_store, increment_wallet as subject
from spark_web.increment_journal import Journal
from spark_web.storage import checksum
from tools import source_archive, source_chain


MAIN = source_chain.TREASURY


def at(n):
    return f"2026-12-30T04:{n:02d}:00Z"


class WalletProgress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archive = os.getenv("SPARK_CHAIN_ARCHIVE")
        if archive:
            fetch = source_archive.Archive(Path(archive), offline=True).fetch
        else:
            sample = fixture.ChainSource()
            sample.setUp()
            fetch = sample.fetch
        cls.ledger = source_chain.collect(fetch)
        if cls.ledger["issues"] or not cls.ledger["summary"]["complete_within_scope"]:
            raise ValueError("need a complete baseline before local fault injection")
        cls.tx = cls.ledger["wallets"][MAIN]["hashes"][0]
        cls.other = next(a for a in cls.ledger["wallets"] if a != MAIN)

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.j = Journal(self.db)
        self.scope = ("chain", "ckb/" + checksum(MAIN))

    def check(self, ledger, seq=1, address=MAIN):
        return subject.wallet(self.j, address, ledger, seq, at(seq))

    def test_all_wallets_exact_outputs_no_plaintext_or_duplicate_work(self):
        digest = checksum(self.ledger)
        observed = {}
        for address, account in self.ledger["wallets"].items():
            result = self.check(self.ledger, address=address)
            self.assertEqual(result.status()["business"], "current")
            self.assertEqual(result.cursor, str(self.ledger["block_ceiling"]))
            actual = self.j.rows("chain", result.target)
            expected = {evidence_store.source_key("chain", "ckb", tx, str(c["index"]), c["asset"]): checksum(c)
                        for tx in account["hashes"] for c in self.ledger["transactions"][tx]["outputs"]}
            self.assertEqual(actual, expected)
            observed.update(actual)
        self.assertEqual(len(observed), sum(len(r["outputs"]) for r in self.ledger["transactions"].values()))
        count = self.db.total_changes
        with patch.object(subject, "_verify", side_effect=AssertionError("unexpected repeated verification")):
            self.check(self.ledger)
            self.assertEqual(self.db.total_changes, count)
            self.check(dict(self.ledger, block_ceiling=self.ledger["block_ceiling"] + 1), 2)
        self.assertEqual(checksum(self.ledger), digest)
        dump = "\n".join(self.db.iterdump())
        self.assertNotIn(MAIN, dump)
        self.assertNotIn(self.tx, dump)

    def test_bad_source_does_not_advance_or_erase_prior_complete_checkpoint(self):
        initial = self.check(self.ledger)
        saved = self.j.rows(*self.scope)
        row = self.ledger["transactions"][self.tx]
        ceiling = self.ledger["block_ceiling"]
        another = self.ledger["wallets"][MAIN]["hashes"][1]
        corrupt = [dict(network="eth"), dict(schema="old"), dict(wallets={}), dict(transactions={}),
                   dict(block_ceiling=None), dict(block_ceiling=True),
                   dict(wallets={MAIN: self.ledger["wallets"][self.other]})]
        for change in (dict(network="eth"), dict(tx_hash=another), dict(issues=["parent"]),
                       dict(block=ceiling + 2), dict(outputs=[]), dict(inputs=[]),
                       dict(status="needs_review"), dict(unverified_inputs=1), dict(next_transactions=[]),
                       dict(outputs=row["outputs"] * 2)):
            txs = dict(self.ledger["transactions"])
            txs[self.tx] = dict(row, **change)
            corrupt.append(dict(transactions=txs))
        for seq, changes in enumerate(corrupt, 2):
            ledger = dict(self.ledger, block_ceiling=ceiling + 1)
            ledger.update(changes)
            failed = self.check(ledger, seq)
            self.assertEqual(failed.failure.step, "collect")
            self.assertEqual((failed.cursor, failed.complete_at), (initial.cursor, initial.complete_at))
            self.assertEqual(failed.status()["business"], "stale")
            self.assertEqual(self.j.rows(*self.scope), saved)
            self.assertEqual(self.check(ledger, seq), failed)
        restored = self.check(self.ledger, seq + 1)
        self.assertEqual(restored.status()["business"], "current")
        self.assertEqual(restored.updated_at, initial.updated_at)
        self.assertEqual(self.j.status(*self.scope)["retries"], len(corrupt))

    def test_failed_wallet_does_not_block_independent_wallet(self):
        partial = deepcopy(self.ledger)
        partial["wallets"][self.other]["verified"] = False
        partial["issues"].append(dict(code="wallet_review", wallet=self.other))
        partial["summary"]["complete_within_scope"] = False
        failed = self.check(partial, address=self.other)
        self.assertIsNone(failed.cursor)
        self.assertEqual(failed.status()["business"], "unknown")
        self.assertEqual(self.check(partial).status()["business"], "current")
        self.assertEqual(self.check(self.ledger, 2, self.other).status()["business"], "current")

    def test_no_repricing_or_relabeling_by_preverified_flag(self):
        changed = deepcopy(self.ledger)
        changed["transactions"][self.tx]["outputs"][0]["kind"] = "payout"
        result = self.check(changed)
        self.assertEqual(result.failure.step, "verify")
        self.assertFalse(self.j.rows(*self.scope))
        self.assertEqual(self.check(self.ledger, 2).status()["business"], "current")
        altered = deepcopy(self.ledger)
        altered["transactions"][self.tx]["outputs"][0]["amount"] = "999999"
        self.assertEqual(self.check(altered, 3).failure.step, "collect")

    def test_balance_disagreement_keeps_old_result_and_retries(self):
        first = self.check(self.ledger)
        old = self.j.rows(*self.scope)
        changed = deepcopy(self.ledger)
        changed["wallets"][MAIN]["observed"]["capacity"] += 1
        fail = self.check(changed, 2)
        self.assertEqual(fail.failure.step, "verify")
        self.assertEqual(fail.status()["verification"], "stale")
        self.assertEqual(self.j.rows(*self.scope), old)
        corrected = self.check(self.ledger, 3)
        self.assertIsNone(corrected.failure)
        self.assertEqual(corrected.updated_at, first.updated_at)
        self.assertEqual(self.j.rows(*self.scope), old)

    def test_late_and_lower_ceiling_are_rejected(self):
        high = dict(self.ledger, block_ceiling=self.ledger["block_ceiling"] + 1)
        done = self.check(high, 2)
        with self.assertRaises(ValueError):
            self.check(dict(high, block_ceiling=1), 3)
        for seq in (1, 2, 3):
            with self.assertRaises(ValueError):
                self.check(self.ledger, seq)
            self.assertEqual(self.j.read(*self.scope), done)
