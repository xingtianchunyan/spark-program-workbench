"""Offline RPC fixtures for the timeline's applicant receipts."""

import unittest
from copy import deepcopy
from unittest.mock import Mock, call

from spark_web import chain, tracking_chain


TX, PREV, OTHER = ("0x" + char * 64 for char in "abc")
CKB = 100_000_000
MAIN = dict(chain.decode_address(chain.MAIN_WALLET_ADDRESS), hash_type="type")
PAYER = dict(MAIN, args="0x" + "11" * 20)
APPLICANT = dict(code_hash=chain.SHORT_CODE_HASHES[0][0], hash_type="type", args="0x" + "22" * 20)
THIRD = dict(APPLICANT, args="0x" + "33" * 20)
SENDER = chain.encode_address(**PAYER)
RECIPIENT = chain.encode_address(**APPLICANT)


def ref(tx_hash, index):
    return {"previous_output": {"tx_hash": tx_hash, "index": hex(index)}}


def transaction(tx_hash, height, outputs, inputs=None):
    cells = [{"capacity": hex(amount), "lock": dict(lock), "type": None} for lock, amount in outputs]
    return {"tx_status": {"status": "committed", "block_number": hex(height)},
            "transaction": {"hash": tx_hash, "inputs": inputs or [], "outputs": cells,
                            "outputs_data": ["0x"] * len(cells)}}


class TrackingChainTests(unittest.TestCase):
    def setUp(self):
        self.data = {
            PREV: transaction(PREV, 99, [(PAYER, 600 * CKB), (PAYER, 400 * CKB)]),
            TX: transaction(TX, 102, [(APPLICANT, 200 * CKB + 1), (PAYER, 699 * CKB),
                                       (APPLICANT, 100 * CKB + 40_000_000)], [ref(PREV, 1), ref(PREV, 0)]),
        }
        self.rpc = Mock(spec=chain.ChainRPC)
        self.rpc.get_transaction.side_effect = self.data.get

    def verify(self, tx_hash=TX, recipient=RECIPIENT, sender=""):
        return tracking_chain.verify(self.rpc, tx_hash, recipient, sender)

    def test_sums_only_applicant_cells_omits_change_fees_and_addresses(self):
        short = chain.bech32_encode("ckb", bytes.fromhex("0100" + "22" * 20), const=1)
        self.data[TX]["transaction"]["outputs"][2]["lock"]["hash_type"] = 1
        self.assertEqual(self.verify(recipient=short, sender=SENDER),
                         {"amount": "300.40000001", "block": 102, "outputs": [0, 2]})
        self.assertEqual(self.rpc.get_transaction.call_args_list, [call(TX), call(PREV)])

    def test_different_parent_transactions_and_integer_format(self):
        self.data[OTHER] = transaction(OTHER, 101, [(PAYER, 400 * CKB)])
        self.data[TX] = transaction(TX, 102, [(APPLICANT, 999 * CKB)], [ref(OTHER, 0), ref(PREV, 0)])
        self.assertEqual(self.verify(), {"amount": "999", "block": 102, "outputs": [0]})
        self.assertEqual(self.rpc.get_transaction.call_args_list, [call(TX), call(OTHER), call(PREV)])
        self.data[OTHER]["transaction"]["outputs"][0]["lock"] = THIRD
        with self.assertRaises(ValueError):
            self.verify()

    def test_bad_hash_testnet_bad_checksum_and_multisig_deposit(self):
        for tx_hash in (None, "", "0x" + "0" * 64, TX[:-1], TX + "0", "0x" + "z" * 64):
            with self.subTest(tx_hash=tx_hash), self.assertRaises(ValueError):
                self.verify(tx_hash)
        for recipient, sender in (("", ""), (RECIPIENT[:-1], ""), (chain.encode_address(**APPLICANT, hrp="ckt"), ""),
                                  (RECIPIENT, chain.encode_address(**PAYER, hrp="ckt")),
                                  (chain.MAIN_WALLET_ADDRESS, ""), (SENDER, "")):
            with self.subTest(recipient=recipient, sender=sender), self.assertRaises(ValueError):
                self.verify(recipient=recipient, sender=sender)
        self.rpc.get_transaction.assert_not_called()

    def test_requires_matching_sender_and_single_distinct_applicant(self):
        for changes in ({"sender": chain.encode_address(**THIRD)}, {"recipient": chain.encode_address(**THIRD)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.verify(**changes)
        # All replacements have plausible capacities. Only their destination or owner changed.
        for tx_hash, idx, lock in ((PREV, 0, MAIN), (PREV, 1, APPLICANT), (PREV, 1, THIRD),
                                   (TX, 1, MAIN), (TX, 1, THIRD), (TX, 0, dict(APPLICANT, hash_type="data")),
                                   (TX, 2, dict(APPLICANT, code_hash="0x" + "44" * 32))):
            with self.subTest(tx_hash=tx_hash, idx=idx, lock=lock):
                original = deepcopy(self.data[tx_hash])
                self.data[tx_hash]["transaction"]["outputs"][idx]["lock"] = lock
                with self.assertRaises(ValueError):
                    self.verify()
                self.data[tx_hash] = original
        for payer in (MAIN, APPLICANT):
            self.data[PREV] = transaction(PREV, 99, [(payer, 600 * CKB), (payer, 400 * CKB)])
            with self.assertRaises(ValueError):
                self.verify()

    def test_rejects_only_change_and_overspending(self):
        for owner, amount in ((PAYER, 999 * CKB), (APPLICANT, 1000 * CKB + 1)):
            self.data[TX] = transaction(TX, 102, [(owner, amount)], [ref(PREV, 0), ref(PREV, 1)])
            with self.assertRaises(ValueError):
                self.verify()

    def test_checks_status_hash_and_block_of_transfer_and_parents(self):
        for tx_hash in (TX, PREV):
            for field, key, value in (("tx_status", "status", "pending"), ("tx_status", "block_number", None),
                                      ("transaction", "hash", OTHER), ("transaction", "outputs_data", [])):
                with self.subTest(tx_hash=tx_hash, key=key):
                    original = deepcopy(self.data[tx_hash])
                    self.data[tx_hash][field][key] = value
                    with self.assertRaises(ValueError):
                        self.verify()
                    self.data[tx_hash] = original
        self.data[PREV]["tx_status"]["block_number"] = hex(103)
        with self.assertRaises(ValueError):
            self.verify()
        del self.data[PREV]
        with self.assertRaises(ValueError):
            self.verify()
        self.rpc.get_transaction.side_effect = chain.ChainError("RPC timeout")
        with self.assertRaises(chain.ChainError):
            self.verify()

    def test_invalid_parent_recipient_or_change_cell_fails_whole_receipt(self):
        for tx_hash, idx in ((PREV, 1), (TX, 0), (TX, 1)):
            for field, value in (("type", {}), ("data", "0x00"), ("capacity", "0x0"),
                                 ("capacity", "-1"), ("capacity", True), ("capacity", hex(1 << 64)),
                                 ("lock", {}), ("lock", dict(APPLICANT, args="0x0"))):
                with self.subTest(tx_hash=tx_hash, index=idx, field=field, value=value):
                    original = deepcopy(self.data[tx_hash])
                    tx = self.data[tx_hash]["transaction"]
                    if field == "data":
                        tx["outputs_data"][idx] = value
                    else:
                        tx["outputs"][idx][field] = value
                    with self.assertRaises(ValueError):
                        self.verify()
                    self.data[tx_hash] = original

    def test_input_limit_duplicates_missing_bad_index_and_self_reference(self):
        tx = self.data[TX]["transaction"]
        tx["inputs"] = [ref(PREV, i) for i in range(tracking_chain.MAX_INPUTS + 1)]
        with self.assertRaises(ValueError):
            self.verify()
        self.rpc.get_transaction.assert_called_once_with(TX)
        for inputs in ([], [{}], [ref(TX, 0)], [ref(PREV, -1)], [ref(PREV, 2)], [ref(PREV, 0), ref(PREV, 0)]):
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                tx["inputs"] = inputs
                self.verify()

    def test_output_limit_and_missing_type_do_not_assume_plain_ckb(self):
        tx = self.data[TX]["transaction"]
        del tx["outputs"][0]["type"]
        with self.assertRaises(ValueError):
            self.verify()
        cells = [(APPLICANT, 100 * CKB)] * (tracking_chain.MAX_OUTPUTS + 1)
        self.data[TX] = transaction(TX, 102, cells, [ref(PREV, 0)])
        self.rpc.get_transaction.reset_mock()
        with self.assertRaises(ValueError):
            self.verify()
        self.rpc.get_transaction.assert_called_once_with(TX)
