"""Regression fixtures for project funding sources, verification and corrections."""
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from spark_web import (chain, project_tracking, tracking_chain, tracking_funding as funding,
                       tracking_review)
from spark_web.storage import Store

ADDRESS = chain.encode_address(chain.SHORT_CODE_HASHES[0][0], "type", "0x" + "22"*20)
TX = "0x" + "1"*64


def event(number, body, username="xingtianchunyan", **fields):
    return dict(post_number=number, cooked=body, username=username, **fields)


def show(topic="901", stage="", **fields):
    return funding.presentation(dict(topic_id=topic, current_status="In-Progress", **fields), stage)


class TrackingFunding(unittest.TestCase):
    def test_archive_is_per_receipt_not_a_stored_balance(self):
        expected = {"10653": ("1280", "252965"), "10807": ("520", "170377"), "10997": ("1000", "169838"),
                    "11041": ("680", "348420"), "11218": ("500", "76923"), "11308": ("580", "129032"),
                    "11396": ("400", "61538.4"), "11421": ("500", "76923"), "11446": ("400", "61538.4")}
        hashes = set()
        for topic, amounts in expected.items():
            data = show(topic)
            self.assertEqual((data["approved"]["value"], data["paid"]["value"]), amounts)
            self.assertEqual(data["paid"]["source"], "链上收款输出")
            self.assertEqual(data["verified_count"], len(data["receipts"]))
            for receipt in data["receipts"]:
                self.assertNotIn(receipt["tx_hash"], hashes)
                hashes.add(receipt["tx_hash"])
        self.assertEqual(len(hashes), 13)
        self.assertEqual(show("11041")["paid"]["extra"], "60%")
        self.assertNotIn("amount", funding.HISTORY["11041"]["16"]["payment"])

    def test_source_priority_and_applicability(self):
        for props in [dict(proposed_amount="$500", proposed_amount_source="ongoing_projects.total_funding"),
                      dict(actual_amount="20%", actual_amount_source="ongoing_projects.distributed"),
                      dict(actual_amount="$400", actual_amount_source="completed_projects.funding_amount"),
                      dict(proposal_budget="600 USD")]:
            data = show(**props)
            self.assertEqual([data[k]["value"] for k in funding.UNITS], ["", ""])
        for stage in ["Pending", "Pre-review", "Rejection", "申请人有话说"]:
            self.assertIsNone(funding.presentation(dict(topic_id="11041",current_status=stage), stage))
        self.assertFalse(show("11446",stage="Pending")["editable"])
        manual = {"paid": dict(value="0", unit="CKB")}
        first = show("11041", funding_overrides=manual)
        self.assertTrue(first["paid"]["manual"])
        self.assertEqual(first["paid"]["display"], "0 CKB")
        self.assertEqual(first["approved"], show("11041")["approved"])
        self.assertIn("348,420 CKB", str(first["notes"]))

    def test_hash_dedup_same_part_conflict_and_chain_amount_wins(self):
        notices = deepcopy(funding.HISTORY["11041"])
        notices["22"] = deepcopy(notices["6"])
        self.assertEqual(show(funding_notices=notices)["paid"]["value"], "348420")
        notices["22"]["payment"]["tx_hash"] = TX
        data = show(funding_notices=notices)
        self.assertTrue(data["paid"]["conflict"])
        self.assertEqual(data["paid"]["value"], "232280")
        self.assertEqual(data["verified_count"], 1)
        del notices["22"]
        notices["6"]["payment"]["amount"] = "1"
        data = show(funding_notices=notices)
        self.assertTrue(data["paid"]["conflict"])
        self.assertEqual(data["paid"]["value"], "348420")
        self.assertEqual(data["receipts"][0]["status"], "金额不符")

    def test_public_hash_only_and_refresh_idempotence(self):
        posts = [event(1,"Proposal","creator"),event(2, ADDRESS,"creator"),
                 event(3,"The committee has approved the project for 500 USD (200,000 CKB)."),
                 event(4,"第二笔资助 40% 已发放，交易哈希：" + TX)]
        proof = dict(amount="79999.12345678", block=123, outputs=[1])
        with patch.object(tracking_chain,"verify",return_value=proof) as verify:
            notices = funding.capture(posts,"creator","901",rpc="test")
            verify.assert_called_once_with("test", TX, ADDRESS, "")
            self.assertEqual(funding.capture(posts,"creator","901",prior=notices), notices)
            self.assertEqual(verify.call_count, 1)
        data = show(funding_notices=notices)
        self.assertEqual(data["approved"]["value"], "500")
        self.assertEqual(data["paid"]["value"], "79999.12345678")
        self.assertEqual(data["paid"]["extra"], "40%")
        with patch.object(tracking_chain,"verify",side_effect=chain.ChainError("offline")):
            unverified = funding.capture(posts,"creator","901")
        self.assertEqual(show(funding_notices=unverified)["paid"]["value"], "")

    def test_untrusted_posts_and_withdrawn_notices_are_not_reused(self):
        text = "The first installment of 5 CKB has been disbursed. Transaction hash: " + TX
        posts = [event(1, ADDRESS,"creator"), event(2, text,"creator"), event(3,text,"bystander"),
                 event(4,text, hidden=True), event(5,text,deleted_at="2026-12-01"),
                 event(6,"<blockquote>"+text+"</blockquote>"),event(7,"首款尚未发放，交易哈希："+TX)]
        with patch.object(tracking_chain,"verify",side_effect=AssertionError):
            notices = funding.capture(posts, "creator","11041")
        data = show("11041", funding_notices=notices)
        self.assertEqual(data["paid"]["value"], "")
        self.assertTrue(data["paid"]["conflict"])
        self.assertFalse(data["verified_count"])

    def test_same_hash_in_ledger_and_forum_counted_once_no_network_no_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/"fixture.db")
            topic = "11421"
            payment = funding.HISTORY[topic]["5"]["payment"]
            with store.transaction() as conn:
                for i, floor in enumerate((5, None),1):
                    proof = dict(currency="CKB", amount="76923" if floor else "100", tx_hash=payment["tx_hash"] if floor else TX)
                    conn.execute("""INSERT INTO review_drafts
                        (topic_id,reply_week,reply_number,created_at,draft_content,published_floor,basis_json)
                        VALUES(?,?,?,?,?,?,?)""", (topic,"2026-12-16",i,"2026-12-16","76,923 CKB",floor,
                            json.dumps(dict(draft_context=dict(materials=dict(payment=proof))))))
            with patch.object(project_tracking, "PROJECT_TRACKING_PATH", Path(tmp)/"tracking.json"):
                row = dict(topic_id=topic, current_status="In-Progress", funding_log=[{"user":"secret"}])
                project_tracking.save(dict(projects=[row]))
                before = project_tracking.PROJECT_TRACKING_PATH.read_bytes()
                with store.read_snapshot() as conn, patch.object(chain.ChainRPC,"rpc",side_effect=AssertionError):
                    view = tracking_review.preview(project_tracking.load(), conn=conn)["projects"][0]
                    self.assertNotIn("funding_log",view)
                    self.assertNotIn("secret",json.dumps(view))
                    self.assertEqual(view["funding"]["paid"]["value"],"76923")
                    self.assertEqual(len(view["funding"]["receipts"]),1)
                self.assertEqual(project_tracking.PROJECT_TRACKING_PATH.read_bytes(),before)
