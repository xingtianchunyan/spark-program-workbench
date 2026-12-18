"""First disbursement notices from single-post input. No network or real transfers."""
import unittest
from unittest.mock import patch

import test_meeting_draft_api as fixture
from spark_web import first_payment as payment, legacy


WALLET = ("ckb1qrg6n7rh4mfltcruh8zjkcdtjmgx7fg2u6yre3ls5fprmvyhdlyzzqvmyhr4"
          "mge5cz0rfgtqfqyygvku2mkfcnsqw0g8f")
TX = "0x" + "9e" * 32
LINK = "https://explorer.nervos.org/en/transaction/" + TX
SHORT = "首次打款 20%，共 76,923 CKB，\n交易哈希\n" + LINK
FULL = SHORT + "\n多签地址\n" + WALLET


class SinglePayment(unittest.TestCase):
    def test_payment_shorthand_never_confirms_an_automatic_notice(self):
        for label in ("首次打款", "首次拨款", "首笔打款", "首款", "第一笔拨款", "第1期付款"):
            note = FULL.replace("首次打款", label)
            with self.subTest(label=label):
                self.assertIsNone(payment.facts([note]))
                self.assertIsNone(payment.later_facts([note]))
                with self.assertRaises(payment.ConfirmFirstPayment) as preview:
                    payment.single_record(note, "101")
                fields = preview.exception.details
                self.assertEqual(fields["wallet"], WALLET)
                self.assertEqual(fields["amount"], "76,923")
                self.assertEqual(fields["percent"], "20")
                confirmed = payment.single_record(note, "101", dict(fields, confirmed=True))
                self.assertTrue(confirmed["first"])
                self.assertEqual(confirmed["tx_hash"], TX)
        self.assertIsNone(payment.single_record(FULL.replace("首次打款", "第二笔已打款"), "101"))

    def test_explicit_first_payment_and_later_payment_are_independent(self):
        for label in ("首次已打款", "首款已发放", "第一笔已拨款"):
            note = FULL.replace("首次打款", label).replace(LINK, TX)
            self.assertTrue(payment.single_record(note, "101")["first"])
        other = FULL.replace("首次打款", "第二笔已打款")
        self.assertEqual(payment.later_facts([other])["installment"], "second")

    def test_conflicts_fail_without_a_confirmation_offer(self):
        for note, field in [
            (FULL.replace("20%", ""), "比例"),
            (FULL.replace("20%", "120%"), "比例"),
            (FULL.replace("76,923 CKB", "76,923"), "CKB"),
            (FULL + " 或 100 CKB", "CKB"),
            (FULL + " 或 40%", "比例"),
            (FULL + "\n第二期", "期次"),
            (FULL.replace(LINK, ""), "哈希"),
            (FULL.replace(TX, TX[:-1]), "哈希"),
            (FULL.replace("explorer.nervos.org", "example.invalid"), "哈希"),
            (FULL + "\n0x" + "ab"*32, "哈希"),
            (FULL.replace(WALLET, WALLET[:-1] + "x"), "地址"),
            (FULL.replace("ckb1", "ckt1"), "主网"),
            (FULL.replace("ckb1", "ckt1") + "\n" + WALLET, "多签地址"),
        ]:
            with self.subTest(field=field, note=note[:24]):
                with self.assertRaisesRegex(payment.FirstPaymentError, field) as err:
                    payment.single_record(note, "101")
                self.assertNotIsInstance(err.exception, payment.ConfirmFirstPayment)
        for prefix in ("计划", "尚未", "待确认", "未打款", "仅批准", "已批准", "拟", "交易失败", "不确定是否已打款"):
            with self.subTest(prefix=prefix), self.assertRaisesRegex(payment.FirstPaymentError, "不确定信息"):
                payment.single_record(prefix + FULL, "101")

    def test_confirmation_rechecks_fields_and_writes_one_reviewable_notice(self):
        app = fixture.MeetingDraftApiTests()
        app.setUp()
        self.addCleanup(app.tearDown)
        self.enterContext(patch.object(legacy, "fetch_topic", return_value=dict(
            id=101, title="Example", tags=["In-Progress"])))
        payload = dict(topic_id="101", template=payment.GENERAL_NAME, supplement=SHORT)
        status, result = app.call("/api/ai/draft", payload)
        self.assertEqual(status, 409, result)
        preview = result["first_payment_confirmation"]
        self.assertEqual(preview["wallet"], "")
        approved = dict(preview, confirmed=True, wallet=WALLET)
        for change in (dict(confirmed=False), dict(confirmed=1), dict(topic_id="202"),
                       dict(tx_hash="0x"+"ac"*32), dict(percent="50"), dict(amount="76,924"),
                       dict(wallet=""), dict(wallet=WALLET[:-1] + "x")):
            status, result = app.call("/api/ai/draft", dict(
                payload, first_payment_confirmation=dict(approved, **change)))
            self.assertEqual(status, 400, result)
        for edit in (dict(template="__role_auto__"), dict(supplement=SHORT.replace("20%", "25%")),
                     dict(supplement=SHORT.replace("打款", "打款失败"))):
            status, result = app.call("/api/ai/draft", dict(payload, first_payment_confirmation=approved, **edit))
            self.assertEqual(status, 400, result)
        self.assertEqual(app.store.review_drafts(), [])
        status, result = app.call("/api/ai/draft", dict(payload, first_payment_confirmation=approved))
        self.assertEqual(status, 200, result)
        self.assertIn("The first installment (20%, 76,923 CKB) has been disbursed.", result["content"])
        self.assertIn(WALLET, result["content"])
        self.assertIn(LINK, result["content"])
        self.assertEqual(len(app.store.review_drafts()), 1)
        basis = app.store.review_document(result["draft_id"])["basis"]
        self.assertEqual(basis["draft_context"]["materials"]["supplement"], SHORT)
        self.assertEqual(basis["draft_context"]["materials"]["payment"]["wallet"], WALLET)
        self.assertEqual(basis["paragraph_evidence"]["sources"]["PAY"]["url"], LINK)
        self.assertFalse(app.ai_calls)
