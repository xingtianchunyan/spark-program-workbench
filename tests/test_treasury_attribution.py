"""Offline T35 regressions. Exercise faults by changing inputs, not history."""
import os
from copy import deepcopy
from pathlib import Path
import unittest

import test_source_chain as sample
from tools import source_archive, source_chain, treasury_attribution as ta


def _topic(body, *more, committee="hanssen"):
    recipient = (f"CKB wallet: {sample.USER}", *more)
    rows = [dict(id=7000+n, topic_id=22000, post_number=n, cooked=text,
                 username="writer", user_id=17, version=1, created_at="2022-12-01T00:00:00Z")
            for n, text in enumerate((*recipient, body), 1)]
    rows[-1].update(username=committee, user_id=31, created_at="2023-01-01T07:00:00Z")
    return dict(id=22000, title="Spark", posts_count=len(rows), highest_post_number=len(rows),
                post_stream=dict(posts=rows, stream=[r["id"] for r in rows]))


class Attribution(unittest.TestCase):
    def setUp(self):
        self.fake = sample.ChainSource()
        self.fake.setUp()
        for row in self.fake.rows.values():
            row["block_timestamp"] = "1672502400000"
        self.chain = source_chain.collect(self.fake.fetch)
        self.notice = "First installment 300 CKB has been paid. Transaction hash: " + sample.ONE
        self.label = {sample.A: dict(topic_id="22000", amount="300 CKB", name="X")}

    def check_post(self, topic):
        return ta.verify(self.chain, self.label, lambda url: topic)[sample.A]

    def test_sum_only_disclosed_outpoint_not_refund(self):
        result = self.check_post(_topic(self.notice))
        self.assertEqual(result["status"], "已核实")
        self.assertEqual(result["paid"], {"ckb": "300"})
        self.assertEqual(result["fees_ckb"], "1")
        self.assertEqual([p["output"] for p in result["payments"]], [0])
        self.assertTrue(result["paid_complete"])

    def test_no_authority_from_label_quote_late_edit_or_example(self):
        late = _topic(self.notice)
        late["post_stream"]["posts"][0].update(version=2, updated_at="2023-01-02T00:00:00Z")
        for t in (late, _topic("<blockquote>"+self.notice+"</blockquote>"),
                  _topic(self.notice, committee="viewer"), _topic("Example: "+self.notice)):
            with self.subTest():
                result = self.check_post(t)
                self.assertNotEqual(result["status"], "已核实")
                self.assertFalse(result["paid"])
        self.assertEqual(ta.verify(self.chain, self.label)[sample.A]["status"], "资料缺失")

    def test_conflicting_payer_and_other_round(self):
        self.assertEqual(self.check_post(_topic(self.notice.replace(sample.ONE, sample.TWO)))["status"],
                         "存在冲突")
        self.assertEqual(self.check_post(_topic(dict()))["status"], "资料缺失")
        wrong = _topic(self.notice)
        wrong["post_stream"]["posts"][0]["cooked"] = sample.OTHER
        self.assertEqual(self.check_post(wrong)["status"], "存在冲突")

    def test_ambiguous_addresses_are_not_last_writer_wins(self):
        result = self.check_post(_topic(self.notice, "Other address: "+sample.OTHER, "Address: "+sample.USER))
        self.assertNotEqual(result["status"], "已核实")
        self.assertTrue(result["payments"][0]["recipient_ambiguous"])
        self.assertFalse(result["paid"])

    def test_only_payer_known_and_repeated_notices_do_not_count_twice(self):
        topic = _topic(f"Project multisig {sample.A}\n{self.notice}")
        topic["post_stream"]["posts"][0]["cooked"] = "proposal"
        result = self.check_post(topic)
        self.assertEqual(result["status"], "已核实")
        self.assertFalse(result["paid"] or result["paid_complete"])
        self.assertEqual(self.check_post(_topic(self.notice+"\n"+self.notice))["paid"], {"ckb": "300"})

    def test_no_implicit_zero_or_stale_chain(self):
        wrong = deepcopy(self.chain)
        wrong["issues"].append("plain mismatch")
        with self.assertRaises(ValueError):
            ta.verify(wrong, self.label)
        missing = _topic(self.notice)
        missing["post_stream"]["stream"].append(8100)
        self.assertEqual(self.check_post(missing)["status"], "资料缺失")


if os.getenv("SPARK_CHAIN_ARCHIVE") and (Path(os.environ["SPARK_CHAIN_ARCHIVE"]).parent / "talk").is_dir():
    class PublicAttribution(unittest.TestCase):
        def test_equal_receipts_swapped_and_tranfr(self):
            folder = Path(os.environ["SPARK_CHAIN_ARCHIVE"])
            fetch = source_archive.Archive(folder.parent / "talk", offline=True).fetch
            ledger = source_chain.collect(source_archive.Archive(folder, offline=True).fetch)
            hashes = {
                "11421": "0x5faee41ff7ae7c50b9044fc295887b94f1d927020841f467e8c2065fb5ac6ec1",
                "11218": "0x3a2d4c1df3ad8935514f164d9ac60ba9ec2182a7e3a0ac4488947e736b1a89a4",
                "10644": "0x6d725557de503c75d3863778bac5ba13359eac3aabfb61a2e262e048cd1f5cde",
            }
            wallets = {k: ledger["transactions"][v]["source"] for k, v in hashes.items()}
            labels = {w: dict(topic_id=k) for k, w in wallets.items()}
            checked = ta.verify(ledger, labels, fetch)
            for k in ("11421", "11218"):
                w = wallets[k]
                self.assertEqual(ledger["wallets"][w]["flows"]["funding_in"]["ckb"], "384715")
                self.assertEqual(checked[w]["paid"], {"ckb": "76923"})
            w = wallets["10644"]
            self.assertEqual(ledger["wallets"][w]["flows"]["funding_in"]["ckb"], "697834")
            self.assertEqual(ledger["wallets"][w]["flows"]["refund_out"]["ckb"], "199.99985318")
            self.assertEqual(checked[w]["paid"], {"ckb": "697634"})
            self.assertTrue(checked[w]["paid_complete"])
            self.assertCountEqual([p["amount"] for p in checked[w]["payments"]], ["139527", "558107"])
            self.assertEqual(checked[w]["fees_ckb"], "0.00014682")
            a, b = wallets["11421"], wallets["11218"]
            swapped = ta.verify(ledger, {a: labels[b], b: labels[a]}, fetch)
            for w in (a, b):
                self.assertEqual(swapped[w]["status"], "存在冲突")
                self.assertFalse(swapped[w]["paid"])
