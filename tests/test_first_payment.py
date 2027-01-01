"""First disbursement notices from single-post input. No network or real transfers."""
import unittest
from unittest.mock import patch

import test_meeting_draft_api as fixture
from spark_web import first_payment as payment, legacy, payment_edits, review_basis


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

    def test_chinese_later_notice_retains_evidence_and_is_still_checked(self):
        # 11041/16 uses a linked Hi greeting, a Chinese statement and a short receipt request.
        opening = "Hi [@Timilehin_Olowu](https://talk.nervos.org/u/Timilehin_Olowu)"
        self.assertEqual(payment.greeting("@Timilehin_Olowu", "zh"), opening)
        self.assertEqual(payment.greeting("@Timilehin_Olowu"), opening + ",")
        with self.assertRaises(payment.FirstPaymentError):
            payment.greeting("name](https://example.org)", "zh")
        note = f"第二笔已打款 232,280 CKB，40%。交易哈希 {TX}\n{WALLET}\n下次更新日期：2027-01-06"
        facts = payment.later_facts([note], required=True)
        marked = payment.later_body(facts, language="zh")
        self.assertEqual(marked.count("[[basis:PAY]]"), 4)
        body = review_basis.clean_basis_markers(marked)
        self.assertIn("第二笔资助（232,280 CKB，40%）已发放。", body)
        self.assertIn(f"交易哈希：[{TX}]({LINK})。", body)
        self.assertIn("请及时查收。", body)
        self.assertEqual(payment.later_facts([body], required=True), facts)
        self.assertTrue(payment_edits._matches(facts, payment_edits.fields(body)))
        for old, new in (("已发放", "尚未发放"), ("第二笔", "第三笔"), ("232,280", "232,281"),
                         ("40%", "50%"), (LINK, LINK[:-1] + "f"), (WALLET, "")):
            with self.subTest(field=old):
                self.assertFalse(payment_edits._matches(facts, payment_edits.fields(body.replace(old, new))))
        self.assertEqual(payment.later_body(facts), payment.later_body(facts, language="en"))
        self.assertIn("The second installment (232,280 CKB, 40%)", payment.later_body(facts))

    def test_chinese_later_notice_does_not_infer_missing_fields(self):
        for label in ("第二笔", "第九笔", "中期款", "尾款"):
            with self.subTest(label=label):
                facts = payment.later_facts([f"{label}已拨付 111 USDT。{LINK}"], required=True)
                body = review_basis.clean_basis_markers(payment.later_body(facts, language="zh"))
                self.assertIn(label, body)
                self.assertNotRegex(body, r"%|收款地址|下次更新|CKB")
                self.assertEqual(payment.later_facts([body], required=True), facts)
                self.assertTrue(payment_edits._matches(facts, payment_edits.fields(body)))
        with self.assertRaises(payment.FirstPaymentError):
            payment.later_body(dict(facts, first=True), language="zh")

    def test_zk_lock_final_payment_requires_an_unqualified_record(self):
        # Public payment lines from https://talk.nervos.org/t/10448/30.
        tx = "0x4bbe71affee4b0c32fd2afc99cc0266d9bbbeef0358e2a07d255de3732befef2"
        line = "最后一期款项：80%，867,472 CKB 已拨付完毕。请查收您的账户。"
        note = line + "\n交易哈希：" + tx
        facts = payment.later_facts([note], required=True)
        self.assertEqual((facts["installment"], facts["percent"], facts["amount"], facts["tx_hash"]),
                         ("final", "80", "867,472", tx))
        self.assertIn("The final installment (867,472 CKB, 80%)", payment.later_body(facts))
        for wording in ("尚未拨付", "并非已拨付", "计划拨付", "是否已拨付", "已拨付？", "无法确认已拨付",
                        "如已拨付", "已拨付吗", "不能确认已拨付", "不代表已拨付"):
            with self.subTest(wording=wording), self.assertRaises(payment.FirstPaymentError):
                payment.later_facts([note.replace("已拨付", wording)], required=True)
        with self.assertRaisesRegex(payment.FirstPaymentError, "冲突"):
            payment.later_facts([note, "尾款尚未拨付。"])
        self.assertEqual(payment.later_facts([note, "第二笔是否已支付？"]), facts)
        for incomplete in (line, note.replace("867,472 CKB", ""), note.replace("最后一期款项", "")):
            with self.assertRaises(payment.FirstPaymentError):
                payment.later_facts([incomplete], required=True)

    def test_automatic_payment_choice_respects_the_same_uncertainty_as_manual(self):
        for flag in ("尚未确认", "计划", "是否"):
            self.assertIsNone(payment.facts([flag + FULL.replace("首次打款", "首次已打款")]))
            self.assertIsNone(payment.later_facts([flag + FULL.replace("首次打款", "第二笔已打款")]))
        # 10008/44 names the committee in the signature, not a future payment plan.
        posted = "第二笔预算(266,312 CKB，40%) 已经发放：\n" + LINK + "\n请确认到账。\n代表星火计划委员会"
        self.assertEqual(payment.later_facts([posted], required=True)["amount"], "266,312")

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
