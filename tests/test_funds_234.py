"""Read-only replays of older committee notices with synthetic transaction IDs."""
import json
from pathlib import Path
import tempfile
import unittest

from spark_web import execution_context, execution_funds as funds, execution_signals, funding_notices
from spark_web.storage import Store


GRANT = (
    "We are pleased to inform you that the Spark Program Committee has **conditionally approved** "
    "the CellCat proposal, with a funding amount of **580 USD** (100% paid in CKB, at 0.000899 "
    "USD/CKB, totaling approximately **645,160 CKB**).\n\n"
    "The total grant is 580 USD (100% paid in CKB, totaling approximately **645,160 CKB**).")
TX = "0x" + "a" * 64
PAID = (
    "The first installment (20%, 129,032 CKB) has been disbursed.\n\n"
    "The funding has been transferred to the project's multi-signature wallet.\n\n"
    f"Transaction hash [{TX}](https://explorer.nervos.org/en/transaction/{TX}).")
TOPIC = "99130"  # Legacy parser only. No independent recipient evidence for this fixture.
WEEK = "2026-12-16"


class PublishedFunds(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.conn = self.enterContext(Store(Path(temp) / "example.db").transaction())

    def post(self, floor, body, *, topic=TOPIC, week="2026-12-09", basis=None):
        number = self.conn.execute("SELECT count(*)+1 FROM review_drafts").fetchone()[0]
        self.conn.execute("""INSERT INTO review_drafts
            (topic_id,reply_week,reply_number,created_at,draft_content,published_floor,basis_json)
            VALUES(?,?,?,?,?,?,?)""", (topic, week, number, week, body, floor, json.dumps(basis or {})))

    def view(self, meetings=()):
        return funds.snapshot(self.conn, TOPIC, week=WEEK, meetings=meetings)

    def observe(self, *posts):
        source = execution_signals.observe([
            dict(post_number=n, username=name, raw=text, created_at=WEEK) for n, name, text in posts
        ], "author", {})
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)",
                          ("execution_history:" + TOPIC, json.dumps(dict(source, week=WEEK))))

    def test_cross_week_payment_without_structured_metadata(self):
        self.post(9, GRANT, week="2026-11-25")
        self.post(16, PAID)
        self.post(17, PAID)
        count = self.conn.total_changes
        detail = execution_context.describe(self.conn, TOPIC, WEEK, meetings=[])
        self.assertEqual(self.conn.total_changes, count)
        self.assertEqual((detail["grant_usd"], detail["grant_ckb"]), ("580", "645160"))
        self.assertEqual(detail["grant_source"], f"https://talk.nervos.org/t/{TOPIC}/9")
        self.assertEqual((detail["paid_ckb"], detail["reserved_ckb"]), ("129032", ""))
        self.assertIn("#9", detail["evidence"])
        self.assertIn("#16", detail["evidence"])
        self.assertNotIn(TX, str(detail))
        self.assertNotIn("start_date", detail)
        with self.assertRaises(ValueError):
            funds.calculate(dict(detail, funding_action="all"))
        self.assertEqual(funds.calculate(dict(detail, reserved_ckb="0", funding_action="all")), "516128")
        with self.assertRaisesRegex(ValueError, "实付"):
            funds.validate_snapshot(self.conn, TOPIC, dict(detail, reserved_ckb="0", paid_ckb="0",
                                    funding_action="all"), week=WEEK, meetings=[])

    def test_other_topics_quotes_candidates_and_multisig_deposits_are_not_transfers(self):
        self.post(None, GRANT)
        self.post(4, PAID, topic="1991")
        self.post(8, GRANT, basis=dict(draft_context=dict(approval=dict(confirmed=False))))
        self.post(20, "The grant of 645,160 CKB has been transferred to the project's multi-signature wallet. " + TX)
        self.post(21, "The first installment of 129,032 CKB was paid into the multisig wallet. " + TX)
        self.post(22, "[quote]"+PAID+"[/quote]")
        self.post(23, PAID.replace("has been disbursed", "has been approved"))
        self.post(24, PAID.replace("has been disbursed", "has not been disbursed"))
        self.post(25, PAID.replace("129,032 CKB", ""))
        self.observe((1, "author", GRANT), (2, "author", PAID), (3, "other", GRANT))
        view = self.view()
        self.assertFalse(view["grant_ckb"])
        self.assertEqual((view["paid_ckb"], view["reserved_ckb"]), ("", ""))

    def test_missing_or_foreign_hash_never_promotes_a_visible_amount(self):
        self.post(9, GRANT)
        self.post(16, PAID.replace(TX, "[hidden]"))
        self.post(17, PAID.replace("explorer.nervos.org", "example.org"))
        self.post(18, PAID + "\n0x" + "b" * 64)
        view = self.view()
        self.assertEqual(view["grant_ckb"], "645160")
        self.assertEqual(view["paid_ckb"], "")
        self.assertIn("129032 CKB", view["warning"])
        self.assertIn("未计入实付", view["warning"])

    def test_same_installment_distinct_hashes_and_different_amounts_require_review(self):
        self.post(9, GRANT)
        self.post(16, PAID)
        self.post(17, PAID.replace(TX, "0x"+"c"*64).replace("first installment", "first payment"))
        self.assertEqual(self.view()["paid_ckb"], "")
        self.assertIn("同一期次", self.view()["warning"])
        self.post(18, PAID.replace("129,032", "128,100"))
        self.assertIn("同一笔交易", self.view()["warning"])

    def test_committee_refresh_and_linked_publications_do_not_double_count(self):
        self.observe((9, "xingtianchunyan", GRANT), (16, "xingtianchunyan", PAID))
        self.assertEqual(self.view()["grant_ckb"], "645160")
        self.assertEqual(self.view()["paid_ckb"], "129032")
        self.post(16, PAID)
        self.post(17, PAID, basis=dict(draft_context=dict(materials=dict(payment=dict(
            amount="129032", currency="CKB", tx_hash=TX)))))
        self.assertEqual(self.view()["paid_ckb"], "129032")
        self.post(19, PAID.replace("first", "second").replace(TX, "0x"+"b"*64))
        self.assertEqual(self.view()["paid_ckb"], "258064")

    def test_unambiguous_grant_only_and_manual_totals_prevail(self):
        self.post(9, GRANT)
        self.post(10, GRANT.replace("580 USD", "400 USD"))
        self.assertFalse(self.view()["grant_usd"])
        self.assertIn("不一致", self.view()["warning"])
        verified = dict(review_scene="milestone", decision="通过评审", funding_action="approve",
                        grant_usd="600", grant_ckb="670000", paid_ckb="100000", reserved_ckb="1000",
                        milestone_id="M2", budget="10%", round="2", request_floor="7",
                        main_post_url=TOPIC, grant_source="人工核定")
        view = self.view([dict(date="2026-12-09", resolutions=[verified])])
        self.assertEqual((view["grant_usd"], view["grant_ckb"]), ("600", "670000"))
        self.assertEqual((view["paid_ckb"], view["reserved_ckb"]), ("100000", "68000"))
        self.assertIn("保留核定金额", view["warning"])

    def test_repeated_totals_must_match_and_rate_never_appears_as_an_amount(self):
        self.assertNotIn("grant", funding_notices.extract(GRANT.replace("580 USD", "400 USD", 1)))
        self.assertNotIn("grant", funding_notices.extract(
            "The committee approved the project for 500 USD. The first installment will be 90,000 CKB."))
        self.assertNotIn("grant", funding_notices.extract(
            "If the committee approved the project for 500 USD (100,000 CKB), would that be enough?"))
        self.assertNotIn("payment", funding_notices.extract(
            "The first installment (10,000 CKB) has been disbursed. Contract code hash: " + TX))
        zh = "星火计划委员会已通过本提案，资助金额为 500 美元（单价 0.0013 美元/CKB 折算，约为 384,615 CKB）。"
        self.assertEqual(funding_notices.extract(zh)["grant"], ["500", "384615"])
