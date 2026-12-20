"""Only independent first-payment notices leave a weekly decision open."""
import json
import unittest
from unittest.mock import patch

from spark_web import first_payment, notice_scope


WALLET = ("ckb1qrg6n7rh4mfltcruh8zjkcdtjmgx7fg2u6yre3ls5fprmvyhdlyzzqvmyhr4"
          "mge5cz0rfgtqfqyygvku2mkfcnsqw0g8f")
TX = "0x" + "aB" * 32
PAYMENT = dict(first=True, amount="61,538.4", percent="20", currency="CKB", wallet=WALLET, tx_hash=TX)
BODY = first_payment.BODY.format(**PAYMENT)
EXPECTED = dict(amount="61538.4", percent="20", currency="CKB")


def basis(**changes):
    return dict(draft_context=dict(materials=dict(payment={**PAYMENT, **changes})))


class NoticeScope(unittest.TestCase):
    def test_current_templates_use_the_same_scope(self):
        import test_meeting_draft_api as fixture
        from spark_web import legacy

        app = fixture.MeetingDraftApiTests()
        app.setUp()
        self.addCleanup(app.tearDown)
        self.enterContext(patch.object(legacy, "fetch_topic", side_effect=lambda topic: dict(
            id=int(topic), title="Example", tags=["In-Progress"])))
        for topic, template in (("101", first_payment.GENERAL_NAME), ("202", first_payment.NAME)):
            with self.subTest(template=template):
                tx = "0x" + topic.zfill(64)
                status, result = app.call("/api/ai/draft", dict(
                    topic_id=topic, template=template,
                    supplement=f"首次已打款 20%，共 61,538.4 CKB\n{WALLET}\n{tx}"))
                self.assertEqual(status, 200, result)
                doc = app.store.review_document(result["draft_id"])
                self.assertEqual(notice_scope.first_notice(doc["basis"], doc["draft_content"]), EXPECTED)
                self.assertEqual(notice_scope.receipt_keys(doc["basis"], doc["draft_content"]), {tx})

    def test_legacy_exact_receipt_with_or_without_markdown(self):
        for greeting in ("", "Hi @alice ,", first_payment.greeting("alice")):
            for signature in ("", "Best,\\\nxingtian\\\nOn behalf of the Spark Program Committee"):
                body = "\n\n".join((greeting, BODY, signature))
                for record in ({}, json.dumps(basis())):
                    self.assertEqual(notice_scope.first_notice(record, body), EXPECTED)
                    self.assertEqual(notice_scope.receipt_keys(record, body), {TX.lower()})

    def test_structured_confirmation_wording_and_vote_snapshot(self):
        data = basis()
        data["committee_opinions"] = {"decision": "通过", "confirmed_majority": True}
        for phrase in ("Could you please confirm receipt?", "Please let us know once you receive payment."):
            text = BODY.replace("Please confirm receipt of the funds and we", phrase + " We")
            self.assertEqual(notice_scope.first_notice(data, text), EXPECTED)
        self.assertEqual(notice_scope.first_notice(data, BODY.splitlines()[0]), EXPECTED)
        self.assertIsNone(notice_scope.first_notice({}, BODY.splitlines()[0]))

    def test_amount_format_and_shorter_templates_require_matching_evidence(self):
        self.assertEqual(notice_scope.first_notice(basis(amount="61538.4"), BODY), EXPECTED)
        self.assertEqual(notice_scope.first_notice(basis(), BODY.replace("61,538", "61538")), EXPECTED)
        short = f"Sent 61,538.4 CKB (20%) to {WALLET}. Transaction {TX}. Kindly confirm receipt."
        self.assertEqual(notice_scope.first_notice(basis(), short), EXPECTED)
        self.assertIsNone(notice_scope.first_notice({}, short))
        self.assertIsNone(notice_scope.first_notice(basis(), short + " Please update us."))

    def test_conflicting_receipt_only_when_entire_body_is_a_notice(self):
        other = "0x" + "c" * 64
        for record in (basis(amount="76923"), basis(percent="50"), basis(tx_hash=other)):
            self.assertEqual(notice_scope.first_notice(record, BODY), {"conflict": True})
            self.assertIsNone(notice_scope.first_notice(record, BODY + " Please revise."))
        self.assertIsNone(notice_scope.first_notice(basis(amount="76923"), BODY.splitlines()[0]))
        self.assertIsNone(notice_scope.first_notice(basis(percent="50"), BODY.splitlines()[0]))
        self.assertEqual(notice_scope.receipt_keys(basis(tx_hash=other), BODY), {TX.lower(), other})

    def test_independent_proof_required(self):
        for bad in ("", "{", "null", 1, dict(draft_context=[]), dict(draft_context=dict(materials=42)),
                    basis(first=False), basis(first=1), basis(currency="USDI"), basis(amount="0"),
                    basis(tx_hash="bad"), basis(percent="101"), basis(installment="second"),
                    dict(basis(), resolution={"decision": "同意拨款"}), dict(basis(), meeting_id="m"),
                    dict(basis(), notice_format="short"),
                    {"draft_context": {"committee_opinions": {"formal_review": True}}}):
            with self.subTest(bad=bad):
                self.assertIsNone(notice_scope.first_notice(bad, BODY))
                self.assertFalse(notice_scope.receipt_keys(bad, BODY))

    def test_ambiguity_does_not_bypass_review(self):
        for bad in ("", "已立项", "> " + BODY, BODY.replace("first installment", "second installment"),
                    BODY.replace("has been disbursed", "will be disbursed"), BODY.replace("20%", "130%"),
                    BODY.replace("61,538.4", "0"), BODY.replace(TX, "redacted"), BODY.replace(WALLET, "…"),
                    BODY.replace(TX, "0x" + "c"*64, 1), "Approved. " + BODY,
                    BODY + "\n\nPlease revise your milestone.", BODY + "\n\n委员会同意结项。",
                    BODY + "\n\nCould you explain your progress?", BODY + "\n\n请在周一提交材料。"):
            for record in ({}, basis()):
                with self.subTest(bad=bad):
                    self.assertIsNone(notice_scope.first_notice(record, bad))
                    self.assertFalse(notice_scope.receipt_keys(record, bad))
