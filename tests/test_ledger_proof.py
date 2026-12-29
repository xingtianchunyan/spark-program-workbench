"""Synthetic committed RPC results. No chain, wallets or Notion clients are used."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from spark_web import chain, ledger_proof, storage


TX, PREV, BLOCK, OLDER = ("0x" + char * 64 for char in "abcd")
MAIN = dict(chain.decode_address(chain.MAIN_WALLET_ADDRESS), hash_type="type")
PROJECT = dict(MAIN, args="0x" + "22" * 20)
APPLICANT = dict(code_hash=chain.SHORT_CODE_HASHES[0][0], hash_type="type", args="0x" + "33" * 20)
OTHER = dict(APPLICANT, args="0x" + "44" * 20)
TOKEN = dict(code_hash="0x" + "77" * 32, hash_type="type", args="0x" + "66" * 32)
REGISTRY = {"USDI": {"network": "mainnet", "decimals": 6, "type": TOKEN}}
CKB = 100_000_000


def address(lock, hrp="ckb"):
    return chain.encode_address(**lock, hrp=hrp)


def rpc_result(tx_hash, block, outputs):
    cells = [dict(capacity=hex(amount), lock=dict(lock), type=None) for lock, amount in outputs]
    return {
        "tx_status": {"status": "committed", "block_number": hex(block),
                      "block_hash": BLOCK if tx_hash == TX else OLDER},
        "transaction": {"hash": tx_hash, "outputs": cells, "outputs_data": ["0x"] * len(cells)},
    }


def set_token(tx, index, units):
    tx["outputs"][index]["type"] = dict(TOKEN)
    tx["outputs_data"][index] = "0x" + units.to_bytes(16, "little").hex()


def evidence(source=PROJECT, target=APPLICANT):
    parent = rpc_result(PREV, 2, [(source, 600 * CKB), (source, 400 * CKB)])
    detail = rpc_result(TX, 3, [(target, 200 * CKB + 1), (source, 399 * CKB),
                               (target, 100 * CKB), (OTHER, 300 * CKB)])
    detail["transaction"]["inputs"] = [dict(previous_output=dict(tx_hash=PREV, index=hex(i))) for i in (0, 1)]
    return dict(network="mainnet", transaction=detail, parents={PREV: parent})


class ProofTests(unittest.TestCase):
    def setUp(self):
        self.bundle = evidence()
        self.tx = self.bundle["transaction"]["transaction"]
        self.parent = self.bundle["parents"][PREV]["transaction"]
        self.claim = dict(network="mainnet", tx_hash=TX, output_index=0, asset="CKB", amount="200.00000001",
                          sender=address(PROJECT), recipient=address(APPLICANT), kind="payout")
        self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("offline only")))

    def verify(self, **kw):
        return ledger_proof.verify(self.bundle, **dict(self.claim, **kw))

    def test_multi_output_selects_only_identified_cell_and_does_not_trust_labels(self):
        self.bundle["verified"] = True
        original = deepcopy(self.bundle)
        one = self.verify(tx_hash="0x" + TX[2:].upper())
        self.assertEqual(one["status"], "matched_offline")
        self.assertNotIn("verified", one)
        self.assertEqual(one["bundle_digest"], storage.checksum(original))
        self.assertEqual((one["units"], one["decimals"], one["fee_shannons"]), (200 * CKB + 1, 8, CKB - 1))
        self.assertEqual((one["block_hash"], one["block_number"], one["tx_hash"]), (BLOCK, 3, TX))
        two = self.verify(output_index=2, amount="100.00000")
        self.assertEqual((two["output_index"], two["amount"], two["units"]), (2, "100", 100 * CKB))
        self.assertEqual(two["fee_shannons"], one["fee_shannons"])
        self.assertEqual(self.bundle, original)
        with self.assertRaises(ValueError):
            self.verify(amount="300.00000001")
        with self.assertRaises(ValueError):
            self.verify(output_index=1, amount="399")
        with self.assertRaises(ValueError):
            self.verify(output_index=3, amount="300")
        self.tx["outputs"][1]["capacity"] = hex(399 * CKB + 1)
        self.assertNotEqual(one["bundle_digest"], self.verify()["bundle_digest"])

    def test_strict_decimal_index_network_and_hash(self):
        for amount in (None, True, 200.00000001, "0200.00000001", "200.000000010", "2e2", "-1", "0", " 200"):
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                self.verify(amount=amount)
        for index in (-1, 4, 0.0, False, "0", None):
            with self.subTest(index=index), self.assertRaises(ValueError):
                self.verify(output_index=index)
        for tx_hash in (TX[2:], "0x" + "0"*64, PREV, TX[:-1], None):
            with self.subTest(tx_hash=tx_hash), self.assertRaises(ValueError):
                self.verify(tx_hash=tx_hash)
        for kw in (dict(network="testnet"), dict(asset="USD"), dict(recipient=address(APPLICANT, "ckt")),
                   dict(sender=address(PROJECT)[:-1]), dict(kind="unknown")):
            with self.assertRaises(ValueError):
                self.verify(**kw)

    def test_short_and_full_addresses_match_whole_script_and_testnet_is_distinct(self):
        short = chain.bech32_encode("ckb", bytes.fromhex("0100" + "33" * 20), const=1)
        self.assertEqual(ledger_proof.canonical_address("mainnet", short), address(APPLICANT))
        self.assertEqual(self.verify(recipient=short)["recipient"], address(APPLICANT))
        self.tx["outputs"][0]["lock"]["hash_type"] = "data"
        with self.assertRaises(ValueError):
            self.verify()
        self.tx["outputs"][0]["lock"]["hash_type"] = 1
        self.bundle["network"] = "testnet"
        proof = self.verify(network="testnet", sender=address(PROJECT, "ckt"), recipient=address(APPLICANT, "ckt"))
        self.assertEqual(proof["network"], "testnet")

    def test_disallows_unconfirmed_mismatched_incomplete_or_double_spent_inputs(self):
        for action in (
                lambda b: b.update(parents={}),
                lambda b: b["transaction"]["tx_status"].update(status="pending"),
                lambda b: b["transaction"]["tx_status"].pop("block_hash"),
                lambda b: b["parents"][PREV]["tx_status"].update(status="rejected"),
                lambda b: b["parents"][PREV]["tx_status"].update(block_number="0x4"),
                lambda b: b["parents"][PREV]["transaction"].update(hash=TX),
                lambda b: self.parent["outputs"][0].update(lock=OTHER),
                lambda b: self.tx["inputs"][1]["previous_output"].update(index="0x0"),
                lambda b: self.tx["inputs"][0]["previous_output"].update(index="0x100000000"),
                lambda b: self.tx["inputs"][0]["previous_output"].update(tx_hash=TX),
                lambda b: self.tx["outputs_data"].pop(),
                lambda b: self.tx["outputs"][1].update(capacity=hex(400 * CKB)),
                lambda b: self.tx["outputs"][0].pop("type"),
                lambda b: self.tx["outputs"][0].update(type=TOKEN),
                lambda b: self.tx["outputs"][0]["lock"].pop("code_hash")):
            candidate = deepcopy(self.bundle)
            self.tx = candidate["transaction"]["transaction"]
            self.parent = candidate["parents"][PREV]["transaction"]
            action(candidate)
            with self.subTest(line=action.__code__.co_firstlineno), self.assertRaises(ValueError):
                ledger_proof.verify(candidate, **self.claim)

    def test_funding_refunds_and_change_are_not_applicant_receipts(self):
        for source, target, kind in ((MAIN, PROJECT, "funding"), (PROJECT, MAIN, "refund"),
                                     (PROJECT, PROJECT, None), (MAIN, APPLICANT, None),
                                     (APPLICANT, OTHER, None), (PROJECT, dict(PROJECT, args="0x"+"77"*20), None)):
            self.bundle = evidence(source, target)
            wallets = dict(sender=address(source), recipient=address(target))
            for expected in ("funding", "refund", "payout"):
                if expected == kind:
                    self.assertEqual(self.verify(kind=kind, **wallets)["kind"], kind)
                else:
                    with self.assertRaises(ValueError):
                        self.verify(kind=expected, **wallets)

    def test_token_exact_type_integer_and_precision_do_not_confuse_capacity_or_asset(self):
        units = (1 << 90) + 1
        set_token(self.parent, 0, units + 10)
        set_token(self.tx, 0, units)
        set_token(self.tx, 1, 10)
        whole, fraction = divmod(units, 10**6)
        kw = dict(asset="USDI", amount=f"{whole}.{fraction:06}", token_registry=REGISTRY)
        proof = self.verify(**kw)
        self.assertEqual((proof["units"], proof["decimals"], proof["asset_id"]), (units, 6, storage.checksum(TOKEN)))
        with self.assertRaises(ValueError):
            self.verify()
        for registry in (None, {}, {"USDI": dict(REGISTRY["USDI"], network="testnet")},
                         {"USDI": dict(REGISTRY["USDI"], decimals=False)},
                         {"USDI": dict(REGISTRY["USDI"], decimals=8)},
                         {"USDI": dict(REGISTRY["USDI"], type=dict(TOKEN, args="0x"))}):
            with self.assertRaises(ValueError):
                self.verify(**dict(kw, token_registry=registry))
        set_token(self.tx, 1, 9)
        with self.assertRaises(ValueError):
            self.verify(**kw)
        self.tx["outputs_data"][1] += "00"
        with self.assertRaises(ValueError):
            self.verify(**kw)

    def test_raw_rpc_envelope_and_bad_response(self):
        self.bundle["transaction"] = dict(jsonrpc="2.0", id=1, result=self.bundle["transaction"])
        self.assertEqual(self.verify()["tx_hash"], TX)
        self.bundle["transaction"]["error"] = {"code": -1}
        with self.assertRaises(ValueError):
            self.verify()
