"""Offline receipt validation, including failure cases that cannot be simulated on-chain."""
from collections import Counter
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_fund_registry as fixtures
from tools import public_receipts as receipts


def _cell(cell, tx):
    return dict(address_hash=cell["address"], capacity=str(cell["capacity"]), cell_type="normal",
                type_script="", cell_index=str(cell["index"]), generated_tx_hash=tx)


def _proof(row):
    return dict(data=dict(attributes=dict(transaction_hash=row["tx_hash"], tx_status="committed",
                    transaction_fee=str(row["fee_shannons"]), block_number=str(row["block"]),
                    display_inputs=[_cell(c, c["tx_hash"]) for c in row["inputs"]],
                    display_outputs=[_cell(c, row["tx_hash"]) for c in row["outputs"]])))


class Receipts(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        f = fixtures.FundRegistry()
        f.setUp()
        self.capture, self.registry = f.capture, f.registry
        self.capture["references"] = [dict(kind="receipt", id="receipt_1_10", network="ckb",
            tx_hash=fixtures.NEXT, index=0, amount="200", asset="CKB", block=15)]
        self.payment = dict(chain="ckb", tx_hash=fixtures.NEXT, index=0, unit="CKB", value="200", block=15)
        self.claims = [("1", self.payment)]
        self.enterContext(patch.object(receipts, "_archive", side_effect=lambda: iter(self.claims)))
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("network")))
        self.enterContext(patch("sqlite3.connect", side_effect=AssertionError("database")))
        self.parent = _proof(self.capture["transactions"][1])
        self.parent["data"]["attributes"]["display_outputs"][0]["consumed_tx_hash"] = fixtures.NEXT
        self.current = _proof(self.capture["transactions"][0])
        self.save()

    def save(self):
        for name, obj in [("registry", self.registry), ("capture", self.capture),
                          (fixtures.NEXT, self.current), (fixtures.TX, self.parent)]:
            (self.root / (name + ".json")).write_text(json.dumps(obj), encoding="utf8")

    def check(self, expected):
        before = {f: f.read_bytes() for f in self.root.iterdir() if not f.is_symlink()}
        rows = receipts.verify(self.root, self.root)
        self.assertEqual(before, {f: f.read_bytes() for f in self.root.iterdir() if not f.is_symlink()})
        self.assertEqual([r["status"] for r in rows], [expected])
        self.assertEqual(rows[0]["value"], "" if expected in ("unknown", "conflict") else "200")
        self.assertEqual(rows[0]["output"], 0)
        for secret in (fixtures.A, fixtures.USER, fixtures.MAIN, *fixtures.SOURCE.values()):
            self.assertNotIn(secret, json.dumps(rows))

    def test_one_first_disbursement_no_double_count_and_rounding(self):
        self.capture["claims"][0]["expected_shannons"] -= 40_000_000
        self.save()
        self.check("recipient")
        self.claims.clear()
        self.check("recipient")

    def test_unindexed_output_needs_an_explicit_supplement_and_current_recipient(self):
        self.capture["claims"].clear()
        self.capture["references"].clear()
        self.registry["recipients"] = [fixtures.recipient()]
        self.save()
        self.check("unknown")
        with patch.object(receipts, "_SUPPLEMENTS", {("1", fixtures.NEXT, 0): (15, "CKB", "200")}):
            self.check("recipient")
            self.registry["recipients"] = [fixtures.recipient(start=16)]
            self.save()
            self.check("unknown")
            self.registry["recipients"] = [fixtures.recipient(address=fixtures.OTHER)]
            self.save()
            self.check("conflict")
            self.registry["recipients"] = [fixtures.recipient()]
            self.payment["value"] = "201"
            self.save()
            self.check("conflict")

    def test_unattributed_is_not_received(self):
        self.capture["claims"].clear()
        self.save()
        self.check("payer")
        self.registry["recipients"] = [fixtures.recipient(start=16)]
        self.save()
        self.check("payer")
        self.registry["recipients"] = [fixtures.recipient(address=fixtures.OTHER)]
        self.save()
        self.check("conflict")
        self.registry["recipients"] = [fixtures.recipient()]
        self.save()
        self.check("recipient")

    def test_missing_capture_and_missing_public_files(self):
        for name in (fixtures.NEXT, fixtures.TX):
            (self.root / (name + ".json")).unlink()
            self.check("unknown")
            self.save()
        (self.root / "capture.json").unlink()
        with self.assertRaisesRegex(ValueError, "历史资金批次"):
            receipts.verify(self.root, self.root)

    def test_untrusted_local_files(self):
        path = self.root / (fixtures.NEXT + ".json")
        path.write_text('{"data":1,"data":2}', encoding="utf8")
        self.check("conflict")
        path.unlink()
        path.symlink_to(self.root / "registry.json")
        self.check("conflict")

    def test_duplicate_claim_or_reference_counts_once_and_blocks(self):
        self.claims.append(("2", self.payment))
        self.check("conflict")
        self.claims.pop()
        self.capture["references"].append(dict(self.capture["references"][0], id="receipt_1_11"))
        self.save()
        self.check("conflict")

    def test_spending_or_output_mismatch(self):
        base = deepcopy(self.current)
        for action in (
            lambda d: d.update(transaction_hash=fixtures.TX),
            lambda d: d.update(transaction_fee="0"),
            lambda d: d.update(tx_status="pending"),
            lambda d: d.update(block_number="18"),
            lambda d: d["display_inputs"][0].update(address_hash=fixtures.OTHER),
            lambda d: d["display_inputs"].append(d["display_inputs"][0]),
            lambda d: d["display_outputs"][0].update(address_hash=fixtures.OTHER),
            lambda d: d["display_outputs"][0].update(capacity="123"),
            lambda d: d["display_outputs"][0].update(cell_type="xudt_compatible"),
            lambda d: d["display_outputs"][0].update(type_script={}),
            lambda d: d["display_outputs"][1].update(cell_index="0"),
            lambda d: d["display_outputs"].pop(),
        ):
            with self.subTest(mutation=action):
                self.current = deepcopy(base)
                action(self.current["data"]["attributes"])
                self.save()
                self.check("conflict")

    def test_consumed_by_different_transaction(self):
        previous = self.parent["data"]["attributes"]
        previous["block_number"] = "13"
        self.save()
        self.check("conflict")
        previous["block_number"] = "14"
        previous["display_outputs"][0]["consumed_tx_hash"] = fixtures.EXTRA
        self.save()
        self.check("conflict")

    def test_advertised_asset_and_value_are_checked(self):
        self.capture["claims"].clear()
        for changes in (dict(unit="USDI"), dict(block=11), dict(value="0")):
            self.claims[:] = [("1", dict(self.payment, **changes))]
            self.save()
            self.check("conflict")

    def test_usdi_is_not_cell_capacity(self):
        original = dict(address=fixtures.USER, capacity=144*fixtures.CKB, amount="72", asset="USDI")
        info = dict(symbol="USDI", decimal="6", amount="72000000",
                    type_hash="0x7f3fba3fb8d6e000176f7e1ae22e8cd02841dec6a8341dc69aeef46387a20664")
        item = dict(address_hash=fixtures.SHORT, capacity=str(original["capacity"]), extra_info=info,
                    cell_type="xudt_compatible", type_script=receipts.history._USDI_TYPE)
        receipts._cell(item, original)
        for change in (dict(decimal="8"), dict(amount="144000000"), dict(type_hash=""), dict(symbol="USDT")):
            with self.assertRaises(ValueError):
                receipts._cell(dict(item, extra_info=dict(info, **change)), original)
        with self.assertRaises(ValueError):
            receipts._cell(dict(item, type_script=dict(item["type_script"], args="0x")), original)


if os.getenv("SPARK_PUBLIC_RECEIPTS") and os.getenv("SPARK_RECEIPT_BATCH"):
    class HistoricalSample(unittest.TestCase):
        def test_public_history_20261229(self):
            rows = receipts.verify(Path(os.environ["SPARK_PUBLIC_RECEIPTS"]), Path(os.environ["SPARK_RECEIPT_BATCH"]))
            self.assertEqual(Counter(x["status"] for x in rows), {"recipient": 44, "payer": 21})
            self.assertEqual(Counter(x["unit"] for x in rows), {"CKB": 53, "USDI": 11, "USDT": 1})
            self.assertEqual(len({(r["tx_hash"], r["output"]) for r in rows}), 65)
            for topic in ("11041", "11453"):
                evidence = receipts.RECEIPTS[topic]
                self.assertEqual([(r["topic_id"], r["status"], r["value"]) for r in rows
                                  if r["tx_hash"] == evidence["tx_hash"] and r["output"] == evidence["output_index"]],
                                 [(topic, "recipient", evidence["amount"])])
            for topic, values in {"10644": ["139527", "558107"], "10562": ["240964", "963856"],
                                  "11453": ["62016"], "11421": ["76923"]}.items():
                self.assertCountEqual([r["value"] for r in rows if r["topic_id"] == topic], values)
