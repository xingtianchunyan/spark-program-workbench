"""Combined requests, original amounts and read-only projection of v2 events."""
from copy import deepcopy
import json
import sqlite3
import unittest

from spark_web import execution_signals as signals, project_focus
from test_review_requests import index, observe, post, replay


COMBINED = "请验收本阶段，并按原约定拨付 30,000 CKB"
PAYMENT = "申请发放 20,000 CKB"


class RequestAmounts(unittest.TestCase):
    def test_request_carries_only_to_adjacent_payment_action(self):
        for text in [COMBINED, COMBINED + "（首款已到账）", "请验收本阶段, 并按照原约定支付 30，000 CKB",
                     "请验收 M2，同时发放 1,234,567.89012345 CKB",
                     "Please review M1, and release 20,000 CKB",
                     "Please review this milestone, and disburse 10,000.50 USD"]:
            with self.subTest(text=text):
                source = observe(post(7, text))
                event, = source["events"]
                self.assertEqual(event["summary"], text)
                self.assertEqual(event["flags"], ["payment", "review"])
                self.assertEqual(event["digest"], signals.request_digest(text))
                self.assertEqual(index(replay(source))[7]["matters"], {"review": "open", "payment": "open"})

    def test_finishing_one_matter_preserves_the_other_regardless_of_order(self):
        data = observe(post(7, COMBINED), post(9, "谢谢！"))
        for first, remaining, last in [("通过评审", "payment", "同意拨款"),
                                       ("同意拨款", "review", "通过评审")]:
            replies = [dict(floor=8, request_floor="7", decision=first)]
            first_reply = replay(data, publications=replies)
            self.assertEqual(index(first_reply)[7]["matters"][remaining], "open")
            self.assertEqual(first_reply["request_floor"], "7")
            self.assertEqual(first_reply["primary_summary"], COMBINED)
            replies.append(dict(floor=10, request_floor="7", decision=last))
            self.assertFalse(replay(data, publications=replies)["needs_reply"])

    def test_no_carry_from_old_payment_status_negation_or_new_sentence(self):
        for text in ["请验收本阶段，同时支付模块已完成优化。", "请验收支付接口。",
                     "请验收本阶段，并按原约定拨付 30,000 CKB 已经到账。", "请验收本阶段，本次无需拨款。", "请验收本阶段，并不必付款。", "请验收并暂不拨款。",
                     "请验收，请勿拨付 20,000 CKB。", "请验收，上一笔已发放 20,000 CKB。",
                     "请验收，并按原约定拨付的 20,000 CKB 已收到。", "请验收，计划下周申请拨款。",
                     "请验收，材料见附件，并按原约定拨付 20,000 CKB。", "请验收。并发放 20,000 CKB。",
                     "请验收；并支付 20,000 CKB。", "请验收，付款时间已确认。", "请验收，并确认付款方式。",
                     "Please review M1, and release version 2.0.", "Please review, and do not disburse funds."]:
            with self.subTest(text=text):
                flags, _ = signals._intent(text)
                self.assertIn("review", flags)
                self.assertNotIn("payment", flags)
        for text in ["已收到 20,000 CKB，谢谢。", "上次已申请发放 20,000 CKB，现已收到。", "请问第二笔拨款何时发放？",
                     "Payment received, thanks!", "I will request payment next week."]:
            self.assertNotIn("payment", signals._intent(text)[0], text)

    def test_grouping_multiple_amounts_and_currency_not_a_part_reference(self):
        for text, amounts in [
            (PAYMENT, ["20,000 CKB"]), (PAYMENT + "（首款已到账）", ["20,000 CKB"]),
            ("申请发放 20，000.00000123 CKB。", ["20，000.00000123 CKB"]),
            ("Please release USD 1,200.50", ["USD 1,200.50"]),
            ("申请发放第二笔款 10,000 CKB，另请发放 5,000.10 CKB。", ["10,000 CKB", "5,000.10 CKB"])]:
            item, = observe(post(2, text))["events"]
            self.assertIn("payment", item["flags"])
            self.assertEqual(item["part"], "")
            for amount in amounts:
                self.assertIn(amount, item["summary"])

    def test_aggregate_drops_a_whole_floor_instead_of_half_a_number(self):
        posts = [post(i, "申请发放" + "材料" * 115 + " 20,000 CKB") for i in range(2, 7)]
        result = replay(observe(*posts))
        self.assertLessEqual(len(result["request_summary"]), 1000)
        for line in result["request_summary"].splitlines():
            self.assertTrue(line.endswith("20,000 CKB") or line == "…", line)
        self.assertEqual(len(result["review_items"]), 5)

    def test_long_excerpts_never_end_mid_amount(self):
        for n in (172, 181, 188, 192, 301, 307, 308, 312, 318, 560):
            text = "请验收" + "材料" * (n // 2) + "，并按原约定拨付 30,000.125 CKB。"
            summary = replay(observe(post(7, text)))["primary_summary"]
            self.assertLessEqual(len(summary), 320)
            self.assertIn("30,000.125 CKB", summary)
            short = project_focus._brief(summary)
            self.assertLessEqual(len(short), 191)
            self.assertIn("30,000.125 CKB", short)


class ExistingObservations(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")

    def cached(self, original, old_flags, summary, **post_fields):
        source = observe(post(7, original))
        source["observed"] = "2026-12-17"
        event, = source["events"]
        event.update(intent_version=2, flags=old_flags, summary=summary)
        entry = dict(floor=7, role="applicant", updated_at=event["updated"], text=original)
        entry.update(post_fields)
        thread = dict(topic_id="900", as_of=source["observed"], source="agenda", complete=True, posts=[entry])
        self.conn.execute("REPLACE INTO meta VALUES(?,?)", ("mcp_thread:900", json.dumps(thread)))
        before, writes = deepcopy(source), self.conn.total_changes
        result = signals._reassess(self.conn, "900", source)
        self.assertEqual(source, before)
        self.assertEqual(self.conn.total_changes, writes)
        self.assertEqual(result["events"][0]["digest"], event["digest"])
        return result

    def test_matching_full_text_repairs_only_the_read_view(self):
        row = replay(self.cached(PAYMENT, ["payment"], "申请发放 20"))
        self.assertEqual(row["primary_summary"], PAYMENT)
        corrected = self.cached(COMBINED, ["review"], "请验收本阶段")
        self.assertTrue(replay(corrected)["payment_requested"])
        for decision in ("通过并结项", "关闭", "通过评审 + 同意拨款"):
            result = replay(corrected, publications=[dict(floor=8, request_floor="7", decision=decision)])
            self.assertFalse(result["needs_reply"])
            self.assertFalse(result["request_floor"])

    def test_uncertain_original_cannot_add_a_request(self):
        for bad in [dict(truncated=True), dict(updated_at=""), dict(role="committee"),
                    dict(text=COMBINED.replace("30,000", "10,000")), dict(text="请验收")]:
            with self.subTest(bad=bad):
                source = self.cached(COMBINED, ["review"], "请验收本阶段", **bad)
                self.assertFalse(replay(source)["payment_requested"])
