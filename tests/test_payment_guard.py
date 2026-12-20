"""Read-only transaction ownership checks including corrected historical drafts."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import chain, first_payment, funding_evidence, legacy, payment_guard as guard
from spark_web.storage import Store
from spark_web.timeline_funding_history import HISTORY
from spark_web.timeline_payout_history import REPORTS


TX = "0x" + "ab" * 32
WALLET = chain.encode_address(chain.SHORT_CODE_HASHES[1][0], "type", "0x" + "12" * 20)
PAYMENT = dict(first=True, tx_hash=TX, amount="400", percent="20", wallet=WALLET, currency="CKB")
FIBER = dict(PAYMENT, tx_hash=HISTORY["11396"]["9"]["payment"]["tx_hash"], amount="61,538.40")
SHARECUT = dict(PAYMENT, tx_hash=HISTORY["11218"]["13"]["payment"]["tx_hash"], amount="76,923",
                wallet=chain.encode_address(chain.SHORT_CODE_HASHES[1][0], "type", "0x" + "34" * 20))


class PaymentGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = self.enterContext(Store(Path(tmp.name) / "test.db").transaction())
        self.meetings = []
        self.enterContext(patch.object(legacy, "load_data", return_value=dict(meetings=self.meetings)))
        self.rows = {}
        self.enterContext(patch.object(funding_evidence, "rows", return_value=self.rows))

    def draft(self, topic, payment=None, floor=None, body="", **context):
        if payment:
            context["materials"] = dict(payment=payment)
        basis = json.dumps(dict(draft_context=context))
        self.db.execute("""INSERT INTO review_drafts
            (topic_id,basis_json,published_floor,draft_content,created_at) VALUES(?,?,?,?,?)""",
                        (topic, basis, floor, body, "2026-12-17"))

    def reject(self, topic, payment=PAYMENT, reason="其他项目"):
        with self.assertRaisesRegex(ValueError, reason):
            guard.validate(self.db, topic, payment)

    def test_conflicting_draft_cannot_steal_the_verified_transfer(self):
        self.draft("11396", SHARECUT, 9, first_payment.BODY.format(**FIBER))
        self.db.execute("PRAGMA query_only=ON")
        self.reject("11396", SHARECUT)
        self.assertTrue(guard.foreign_owner(self.db, "11396", SHARECUT["tx_hash"]))
        self.assertFalse(guard.foreign_owner(self.db, "11218", SHARECUT["tx_hash"]))
        guard.validate(self.db, "11218", SHARECUT)
        guard.validate(self.db, "11396", FIBER)
        self.reject("102", PAYMENT, "多签")
        guard.validate(self.db, "102", dict(PAYMENT, wallet=SHARECUT["wallet"]))
        # PayMOD received the same amount in a different transaction.
        guard.validate(self.db, "11421", dict(SHARECUT, wallet="",
                       tx_hash=HISTORY["11421"]["5"]["payment"]["tx_hash"]))

    def test_same_transaction_requires_consistent_terms(self):
        for change, reason in ((dict(amount="76,923"), "金额"), (dict(currency="USDI"), "币种"),
                               (dict(first=False), "期次"), (dict(installment="second"), "期次"),
                               (dict(part="final"), "期次"), (dict(percent=25), "比例")):
            with self.subTest(change=change):
                self.reject("11396", dict(FIBER, **change), reason)
        guard.validate(self.db, 11396, dict(FIBER, percent="20.0%", amount="61538.40000000"))

    def test_conflicting_verified_owners_require_review_for_both_projects(self):
        self.rows["101"] = dict(topic_id="101", funding_notices={"3": HISTORY["11396"]["9"]})
        for topic in ("101", "11396"):
            self.assertTrue(guard.foreign_owner(self.db, topic, FIBER["tx_hash"]))
            self.reject(topic, FIBER)
        self.rows["101"]["funding_notices"] = {"3": dict(HISTORY["11396"]["9"], recheck=True)}
        guard.validate(self.db, "11396", FIBER)
        self.reject("101", FIBER)

    def test_another_hash_cannot_replace_a_verified_first_payment(self):
        self.reject("11396", dict(FIBER, tx_hash=TX), "首款")
        guard.validate(self.db, "11396", dict(PAYMENT, first=False, installment="second"))
        self.draft("11396", PAYMENT)
        guard.validate(self.db, "11396", FIBER)

    def test_withdrawn_notice_and_stale_report_do_not_release_the_hash(self):
        self.rows["11396"] = dict(topic_id="11396", funding_notices={})
        self.reject("102", FIBER)
        self.rows["10337"] = dict(topic_id="10337", current_status="Completion",
                                  payout_report=dict(status="Completion", newer=True))
        item = REPORTS["10045"]["payments"][0]
        self.reject("102", dict(PAYMENT, tx_hash=item["tx_hash"]))
        # A newer report in any sibling topic removes the old report's
        # priority over other recorded claims.
        self.draft("102", dict(PAYMENT, tx_hash=item["tx_hash"]), floor=4)
        self.assertTrue(guard.foreign_owner(self.db, "10045", item["tx_hash"]))

    def test_reports_and_same_round_aliases(self):
        for topic, alias in (("10045", "10337"), ("9700", "9699"), ("9863", "9733"), ("9995", "9995")):
            item = REPORTS[topic]["payments"][0]
            payment = dict(tx_hash=item["tx_hash"], currency=item["unit"], amount=item["value"])
            with self.subTest(topic=topic):
                guard.validate(self.db, alias, payment)
                self.reject("101", payment)
                self.assertTrue(guard.foreign_owner(self.db, "101", item["tx_hash"]))
        self.reject("9995", dict(payment, currency="CKB"), "币种")

    def test_unpublished_structured_claim_prevents_reuse_but_is_not_a_payment(self):
        self.draft("101", dict(PAYMENT, tx_hash=TX.upper()))
        self.reject("102")
        guard.validate(self.db, "101", PAYMENT)
        self.assertFalse(guard.foreign_owner(self.db, "102", TX))
        self.draft("101", floor=8, settlement_receipt=PAYMENT)
        self.assertTrue(guard.foreign_owner(self.db, "102", TX))

    def test_only_an_explicit_public_receipt_reserves_a_transaction(self):
        notice = "The first installment of 400 CKB has been disbursed. Transaction hash: " + TX
        self.draft("101", floor=3, body="For comparison: " + TX, materials=dict(supplement=notice))
        self.draft("101", floor=4, body="> " + notice)
        guard.validate(self.db, "102", PAYMENT)
        self.draft("101", floor=5, body=notice)
        self.reject("102")
        self.assertTrue(guard.foreign_owner(self.db, "102", TX))

    def test_manual_pending_notice_cannot_move_to_another_project_or_be_counted_as_paid(self):
        self.draft("101", body=first_payment.BODY.format(**PAYMENT))
        self.reject("102")
        self.assertFalse(guard.foreign_owner(self.db, "102", TX))

    def test_only_verified_first_payment_can_reserve_a_project_multisig(self):
        self.draft("101", PAYMENT, 3, first_payment.BODY.format(**PAYMENT))
        other = dict(PAYMENT, tx_hash="0x" + "cd" * 32)
        guard.validate(self.db, "102", other)
        self.draft("11396", FIBER, 9, first_payment.BODY.format(**FIBER))
        self.reject("102", other, "多签")
        guard.validate(self.db, "102", dict(other, first=False, installment="second"))
        self.reject("102", dict(other, wallet=chain.MAIN_WALLET_ADDRESS), "主钱包")

    def test_retained_committee_notice_only(self):
        for applicant in (True, False):
            raw = json.dumps(dict(events=[dict(floor=7, applicant=applicant, funding_notice=dict(payment=PAYMENT))]))
            self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('execution_history:101',?)", (raw,))
            self.assertEqual(guard.foreign_owner(self.db, "102", TX), not applicant)
        self.reject("102")

    def test_effective_settlement_including_withdrawal_and_manual_minutes(self):
        row = dict(main_post_url="https://talk.nervos.org/t/101", review_scene="final", decision="通过并结项",
                   funding_action="all", grant_source="公告", grant_usd="500", grant_ckb="500", paid_ckb="100",
                   reserved_ckb="0", settlement_status="paid", settlement_ckb="400", settlement_tx=TX)
        self.db.execute("""INSERT INTO async_minutes(topic_id,week,title,at,fingerprint,outcome,summary,opinions)
            VALUES('101','2026-12-16','','','','通过并结项','',?)""",
                        (json.dumps(dict(confirmed_by="operator", resolution=row)),))
        self.reject("102")
        self.db.execute("""INSERT INTO async_minutes(topic_id,week,title,at,fingerprint,outcome,summary,opinions)
            VALUES('101','2026-12-16','','','','','','{}')""")
        guard.validate(self.db, "102", PAYMENT)
        self.meetings.append(dict(date="2026-12-18", resolutions=[row]))
        self.reject("102")
