"""Final funding is a projection over public reports, never a write to the ledger."""
import json
import tempfile
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from spark_web import (chain, legacy, mcp_timeline, project_tracking as tracking, timeline_history,
                       tracking_chain, tracking_funding as funding, tracking_payouts as payouts, tracking_review)
from spark_web.storage import Store
from spark_web.timeline_payout_history import REPORTS


def row(topic, **extra):
    topic = str(topic)
    status = "Closure" if topic in timeline_history.OTHER else "Completion"
    return dict(topic_id=topic, current_status=status, **extra)


def show(topic, **extra):
    return funding.presentation(row(topic, **extra), "", can_review=True)


def post(n, text, author="xingtianchunyan"):
    return dict(post_number=n, username=author, cooked="<p>" + text + "</p>")


class HistoricalPayouts(unittest.TestCase):
    def test_all_rounds_separate_assets_and_payment_coverage(self):
        expected = {
            "10644": "697,634 CKB", "10562": "1,204,820 CKB", "10448": "1,084,340 CKB",
            "10385": "643,900 CKB", "10338": "947,369 CKB", "10045": "664,452 CKB",
            "10212": "1,809,000.99985318 CKB", "10098": "700 USDI", "10008": "665,780 CKB",
            "9995": "1,400 USDI + 600 USDT", "9700": "809,800 CKB", "8873": "130,275 CKB",
            "9844": "177,265 CKB", "9726": "83,950 CKB + 204 USDI", "9725": "86,021 CKB + 400 USDI",
            "10487": "121,952 CKB", "10326": "157,895 CKB", "10131": "6,743 CKB + 10 USDI",
            "9863": "44,445 CKB + 120 USDI", "9824": "36,765 CKB",
            "10214": "不适用", "10698": "不适用", "10390": "不适用", "10148": "不适用",
        }
        self.assertEqual(set(expected), set(REPORTS))
        keys = set()
        counts = Counter()
        with patch.object(chain.ChainRPC, "rpc", side_effect=AssertionError), \
                patch.object(funding.funds, "_ledger", side_effect=AssertionError):
            for tid, display in expected.items():
                data = show(tid, actual_amount="888", actual_amount_source="completed_projects.funding_amount")
                self.assertEqual(data["paid"]["display"], display, tid)
                self.assertEqual(data["applicable"], display != "不适用")
                self.assertNotIn("888 USD", str(data))
                counts["matched"] += data["verified_count"]
                for payment in REPORTS[tid]["payments"]:
                    key = payment["chain"], payment["tx_hash"], payment["index"]
                    self.assertNotIn(key, keys)
                    keys.add(key)
                    counts[payment["unit"]] += 1
                self.assertEqual(len(data["receipts"]), len(REPORTS[tid]["payments"]))
                self.assertEqual(data["paid"]["conflict"], any(not p["match"] for p in REPORTS[tid]["payments"]))
        self.assertEqual(len(keys), 50)
        self.assertEqual(counts, dict(matched=29, CKB=38, USDI=11, USDT=1))
        self.assertFalse(show(9995)["paid"]["unit"])
        self.assertEqual(show(9995)["receipts"][-1]["chain"], "ethereum")
        self.assertEqual(show(10448)["references"][0]["floor"], 32)
        self.assertEqual([r["floor"] for r in show(10448)["receipts"]], [9, 30])
        self.assertEqual(show(10644)["references"][0]["label"], "结项决定")
        self.assertEqual(len(show(10212)["receipts"]), 4)

    def test_all_aliases_resolve_without_duplicating_transactions(self):
        ids = list(timeline_history.COMPLETED_BY_TOPIC) + [
            t for t, info in timeline_history.OTHER.items() if info[0] == "Closure"]
        self.assertEqual(len(ids), 37)
        groups = {show(t)["round_id"] for t in ids}
        self.assertEqual(groups, set(REPORTS))
        for t in ids:
            projection = show(t)
            self.assertEqual(projection["receipts"], show(projection["round_id"])["receipts"])
        self.assertEqual(show(9731)["references"][0]["topic_id"], "9863")
        self.assertEqual(show(10337)["references"][0]["topic_id"], "10045")
        self.assertFalse(show(10214)["editable"])
        self.assertNotEqual(show(10214)["round_id"], show(10562)["round_id"])
        self.assertFalse(show(10098)["editable"])
        self.assertFalse(show(9995)["editable"])
        self.assertEqual(funding.presentation(dict(topic_id="9863",current_status="In-Progress"),"")["paid"]["display"], "")

    def test_change_or_retraction_invalidates_sibling_without_silently_falling_back(self):
        for posts in ([], [post(1, "changed")], [dict(post(1, "withdrawn"), hidden=True)]):
            primary = row(9844, payout_report=payouts.capture(posts, "9844", "Completion"))
            other = row(9582)
            state = dict(projects=[primary, other])
            before = deepcopy(state)
            for r in tracking_review.preview(state)["projects"]:
                self.assertEqual(r["funding"]["paid"]["display"], "")
                self.assertTrue(r["funding"]["paid"]["conflict"])
                self.assertNotIn("payout_report", r)
                self.assertFalse(r["funding"]["receipts"])
            self.assertEqual(before, state)
        partial = show(9844, evidence_complete=False)
        self.assertIn("177,265", partial["paid"]["display"])
        self.assertIn("不完整", str(partial["notes"]))

    def test_duplicate_outputs_and_inconsistent_evidence(self):
        single = deepcopy(REPORTS["10326"])
        payment = single["payments"][0]
        single["payments"].append(dict(payment))
        receipts = []
        self.assertEqual(payouts._totals(single, receipts), [dict(value="157895", unit="CKB")])
        self.assertEqual(len(receipts), 1)
        single["payments"][1]["value"] = "100"
        self.assertFalse(payouts._totals(single, []))
        single["payments"][1]["index"] += 1
        self.assertEqual(payouts._totals(single, [])[0]["value"], "157995")

    def test_new_report_verification_cache_partial_and_edit(self):
        address = chain.encode_address(chain.SHORT_CODE_HASHES[0][0], "type", "0x" + "22"*20)
        tx, tx2 = "0x"+"a"*64, "0x"+"b"*64
        posts = [post(1, address, "creator"),
                 post(8, "项目结项报告</p><p>资金发放明细</p><p>首款 "+tx+"</p><p>尾款 "+tx2)]
        proof = dict(amount="1.00000001", block=123, outputs=[0])
        with patch.object(tracking_chain, "verify", side_effect=[proof, ValueError("missing")]):
            first = payouts.capture(posts, "8001", "Completion", rpc="mock")
        result = show(8001, payout_report=first)
        self.assertEqual(result["paid"]["display"], "")
        self.assertTrue(result["paid"]["conflict"])
        self.assertEqual(result["verified_count"], 1)
        self.assertNotIn(address, str(first))
        with patch.object(tracking_chain, "verify", return_value=proof) as verify:
            second = payouts.capture(posts, "8001", "Completion", prior=first, rpc="mock")
            verify.assert_called_once_with("mock", tx2, address)
            self.assertEqual(show(8001, payout_report=second)["paid"]["display"], "2.00000002 CKB")
            self.assertEqual(payouts.capture(posts, "8001", "Completion", prior=second), second)
            self.assertEqual(verify.call_count, 1)
            posts[1]["hidden"] = True
            missing = payouts.capture(posts, "8001", "Completion", prior=second)
            self.assertEqual(show(8001, payout_report=missing)["paid"]["display"], "")


    def test_terminal_without_hash_keeps_prior_valid_receipt_as_detail_only(self):
        address = chain.encode_address(chain.SHORT_CODE_HASHES[0][0], "type", "0x" + "22"*20)
        tx = "0x"+"a"*64
        posts = [post(1, address, "creator"), post(2, "第二笔资助 40% 已发放，交易哈希：" + tx)]
        proof = dict(amount="34.25", block=97, outputs=[1])
        with patch.object(tracking_chain, "verify", return_value=proof):
            notices = funding.capture(posts, "creator", "8200", rpc="mock")
        posts.append(post(3, "公司开发提案 · 终止资助公告"))
        record = dict(topic_id="8200", current_status="Closure")
        with patch.object(tracking_chain, "verify", side_effect=AssertionError):
            record["payout_report"] = payouts.capture(posts, "8200", "Closure", notices=notices)
            data = funding.presentation(record, "Closure")
            self.assertEqual(data["paid"]["display"], "")
            self.assertEqual(data["receipts"][0]["display"], "34.25 CKB")
            self.assertTrue(data["paid"]["conflict"])
            posts[0]["hidden"] = True
            record["payout_report"] = payouts.capture(posts, "8200", "Closure", notices=notices)
            self.assertFalse(funding.presentation(record, "Closure")["receipts"])

    def test_archived_sources_including_sibling_payer_must_stay_intact(self):
        for topic in ["10644", "10385", "10448", "9995", "9863"]:
            report = REPORTS[topic]
            evidence = list(payouts._sources(report))
            topics = {p["topic_id"] for p in evidence}
            rows = {k: row(k, payout_report=dict(status=report["status"], stamps={
                str(p["floor"]):p["digest"] for p in evidence if p["topic_id"] == k})) for k in topics}
            def read():
                return funding.presentation(rows[topic], "", projects=rows.values())
            self.assertTrue(read()["paid"]["display"])
            p = report["payments"][-1]
            address_source = p.get("recipient") or p["payer"]
            stamps = rows[address_source["topic_id"]]["payout_report"]["stamps"]
            stamps[str(address_source["floor"])] = ""
            self.assertEqual(read()["paid"]["display"], "")
            self.assertFalse(read()["verified_count"])

    def test_new_eth_link_is_not_a_native_ckb_receipt(self):
        address = chain.encode_address(chain.SHORT_CODE_HASHES[0][0], "type", "0x" + "22"*20)
        tx = "0x"+"b"*64
        posts = [post(1,address,"creator"),
                 post(4, f'结项报告</p><p>尾款已支付 <a href="https://etherscan.io/tx/{tx}">交易</a>')]
        with patch.object(tracking_chain, "verify", side_effect=AssertionError):
            data = payouts.capture(posts, "8900", "Completion")
            view = show(8900, payout_report=data)
        self.assertEqual(view["receipts"][0]["chain"], "ethereum")
        self.assertTrue(view["paid"]["conflict"])
        self.assertEqual(view["paid"]["display"], "")


class SharedPayouts(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root/"tracking.json"
        self.enterContext(patch.object(tracking, "PROJECT_TRACKING_PATH", self.path))
        self.enterContext(patch.object(legacy, "load_data", return_value={}))
        self.enterContext(patch.object(legacy, "load_cache", return_value={}))
        self.store = Store(root/"fixture.db")

    def read(self, t):
        rows = tracking_review.preview(tracking.load(), can_review=True)["projects"]
        return next(r["funding"] for r in rows if r["topic_id"] == str(t))

    def write(self, t, version, **changes):
        funding.decide(dict(topic_id=str(t), version=version, changes=changes), "operator", self.store, lambda: {})

    def test_group_manual_precedence_restore_and_stale_version(self):
        tracking.save(dict(projects=[row(10045), row(10337)]))
        before = self.read(10045)["version"]
        version = self.read(10337)["version"]
        with self.assertRaises(ValueError):
            self.write(10337, version, approved=dict(value="20", unit="USD"))
        self.write(10337, version, paid=dict(value="0", unit="CKB"))
        self.assertEqual(self.read(10045)["paid"]["display"], "0 CKB")
        self.assertFalse(self.read(10045)["editable"])
        with self.assertRaises(tracking_review.Conflict):
            self.write(10045, before, paid=dict(value="15", unit="CKB"))
        self.write(10337, self.read(10337)["version"], paid=None)
        self.assertEqual(self.read(10045)["paid"]["display"], "664,452 CKB")
        self.assertEqual(len(tracking.load()["projects"][1]["funding_log"]), 2)

    def test_old_override_on_token_can_be_reset_without_losing_approved_field(self):
        changes = dict(paid=dict(value="1",unit="USD"), approved=dict(value="500",unit="USD"))
        tracking.save(dict(projects=[row(9995, funding_overrides=changes)]))
        data = self.read(9995)
        self.assertEqual(data["paid"]["display"], "1 USD")
        self.assertTrue(data["reset_only"])
        with self.assertRaises(ValueError):
            self.write(9995, data["version"], paid=dict(value="7",unit="CKB"))
        self.write(9995, data["version"], paid=None)
        self.assertFalse(self.read(9995)["editable"])
        self.assertEqual(tracking.load()["projects"][0]["funding_overrides"], {"approved":changes["approved"]})
        self.assertEqual(len(self.read(9995)["paid"]["assets"]), 2)

    def test_mcp_round_lookup_keeps_sibling_and_hides_private_fields(self):
        tracking.save(dict(projects=[row(9995), row(10337), row(10045,
            funding_overrides={"paid":dict(value="42",unit="CKB")}, funding_log=[{"user":"private"}])]))
        with self.store.transaction() as db:
            db.execute("INSERT INTO users VALUES(?,?,?,?,?,?)", ("test","-","operator","hanssen",1,""))
        before = self.path.read_bytes()
        grant = {"member":"xingtianchunyan","owner":"test"}
        with self.store.read_snapshot() as conn:
            page = mcp_timeline.query(conn, grant)
            single = mcp_timeline.query(conn, grant, topic_id="10337")["items"][0]
        self.assertEqual(before, self.path.read_bytes())
        paid = page["items"][0]["funding"]["paid"]
        self.assertEqual(paid["assets"], [{"unit":"USDI","value":"1400"},{"unit":"USDT","value":"600"}])
        self.assertEqual(single["funding"]["round_id"], "10045")
        self.assertEqual(single["funding"]["paid"]["value"], "42")
        data = json.dumps(page)
        for key in ["private", "receipts", "tx_hash", "0x", "digest", "approved"]:
            self.assertNotIn(key, data)
