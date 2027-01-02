"""Public Tranfr #30, synthetic amounts and four local users. No real votes."""
import unittest
from unittest.mock import patch

import test_matters_replay as replay
from spark_web import execution_signals, forum_intake, review_impact
from spark_web.storage import checksum


class DeliveryAmounts(unittest.TestCase):
    def test_only_an_explicit_request_can_change_without_reopening_delivery(self):
        for line in (
            "申请拨款 20,000 CKB。", "请验收本阶段，并按原约定拨付 20,000 CKB。",
            "申请发放 20，000.125 CKB。", "Please review M1, and release 20,000 CKB.",
            "Please release USD 20,000.", "Please disburse $20,000.",
            "@xingtianchunyan requesting remaining milestone payment of 20,000 CKB.",
            "申请拨款 20,000 CKB，设备预算为 500 USD。",
        ):
            with self.subTest(line=line):
                edited = line.replace("20", "30")
                self.assertEqual(review_impact.delivery(line), review_impact.delivery(edited))
                self.assertNotEqual(execution_signals.request_digest(line), execution_signals.request_digest(edited))
        self.assertEqual(review_impact.delivery("申请拨款 20,000 CKB。"),
                         checksum("申请拨款 <payment amount> CKB。"))

    def test_ambiguous_budgets_units_and_technical_material_are_retained(self):
        for line in (
            "申请拨款 20,000 CKB 或 500 USD。", "申请拨款 20,000 CKB，另有 500 USD。",
            "申请拨款 20,000 CKB，申请发放 500 USD。", "申请拨款 20,000 CKB。设备预算为 500 USD。",
            "申请拨款 20,000 CKB，测试设备预算为 500 USD。", "申请拨款 20,000 CKB测试设备预算为 500 USD。",
            "申请拨款 20,000 CKB, equipment budget: 500 USD.", "申请拨款 20,000 CKB；测试完成 500%。",
            "申请拨款 20,000 CKB。已拨付 500 USD。", "不申请拨款 500 USD。",
            "Please review the payment demo at https://example.invalid/payment/500USD",
            "The demo payment of 500 CKB was sent.", "Please review, and do not disburse 500 USD.",
        ):
            with self.subTest(line=line):
                self.assertNotEqual(review_impact.delivery(line), review_impact.delivery(line.replace("500", "600")))
        self.assertNotEqual(review_impact.delivery("申请拨款 20,000 CKB。"),
                            review_impact.delivery("申请拨款 20,000 USD。"))
        self.assertNotEqual(review_impact.delivery("申请拨款 20,000 CKB，500 USD。"),
                            review_impact.delivery("申请拨款 30,000 CKB，500 USD。"))

    def test_main_delivery_review_keeps_its_own_funding_constraints(self):
        def impact(line):
            source = execution_signals.observe([dict(username="applicant", post_number=30,
                                                     cooked=line)], "applicant", {})
            return review_impact.overview(source["events"])

        text = "申请拨款 20,000 CKB，测试设备预算为 500 USD。"
        previous = dict(execution_scene="final", execution_impact=impact(text))
        payment_only = impact(text.replace("20,000", "30,000"))
        budget = impact(text.replace("500", "600"))
        self.assertFalse(review_impact.requires_review(previous, payment_only, [30]))
        self.assertTrue(review_impact.requires_review(previous, budget, [30]))
        self.assertTrue(review_impact.requires_review(previous, {}, [30]))
        previous["execution_ballots"] = {replay.B: dict(budget="20,000 CKB")}
        self.assertTrue(review_impact.requires_review(previous, payment_only, [30]))


class DeliveryReplay(unittest.TestCase):
    def setUp(self):
        self.r = replay.MatterReplay()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()
        self.assertEqual(len(self.r.f.sessions), 4)
        self.posts = replay.tranfr_posts()
        self.last = self.posts[-1]

    def submit(self, text):
        self.last["cooked"] += "\n<p>" + text + "</p>"
        self.r.load_tranfr(self.posts)
        self.r.ballot(replay.A, replay.subject(self.r.view(replay.A), "payment", 30), "同意拨款", "模拟原申请")
        current = self.r.view(replay.B)
        if not any(row["id"] == "30/final" for row in current["matters"]["items"]):
            current = self.r.act(replay.B, "propose", current["matters"], kind="final", floor=30)
        self.r.ballot(replay.B, replay.subject(current, "final", 30), "通过并结项", "仅评估交付")

    def discover(self):
        self.r.act(replay.C, "discover", self.r.view(replay.C)["matters"])

    def check_change(self, prefix, original, replacement, retained):
        self.submit(prefix)
        before = self.r.view(replay.HOST)
        self.assertEqual(replay.subject(before, "payment", 30)["votes"], {"同意拨款": 1})
        self.assertEqual(replay.subject(before, "final", 30)["votes"], {"通过并结项": 1})
        self.r.f.when = "2026-12-29T07:00:00+00:00"
        self.last.update(updated_at="2026-12-29T06:30:00+00:00",
                         cooked=self.last["cooked"].replace(prefix, prefix.replace(original, replacement)))
        self.discover()
        after = self.r.view(replay.HOST)
        payment = replay.subject(after, "payment", 30)
        final = replay.subject(after, "final", 30)
        self.assertTrue(payment["items"][0]["needs_review"])
        self.assertEqual(payment["votes"], {})
        self.assertEqual(final["votes"], {"通过并结项": 1} if retained else {})
        self.assertEqual(final["items"][0]["needs_review"], not retained)
        self.assertEqual(final["items"][0]["note"], "仅评估交付")
        if not retained:
            self.assertIn("金额用途", final["hint"])
        tasks = self.r.f.call(replay.B, "/api/committee-tasks?contract=v1")["tasks"]
        task, = [r for r in tasks["vote"] if r.get("topic_id") == replay.TRANFR and r.get("kind") == "vote"]
        self.assertIn("拨款申请 0/3", task["next"])
        self.assertIn(f"最终交付评审 {int(retained)}/3", task["next"])
        self.r.no_formal_decision()

    def test_payment_only(self):
        self.check_change("申请拨款 20,000 CKB。", "20,000", "30,000", True)

    def test_equipment_comma(self):
        self.check_change("申请拨款 20,000 CKB，测试设备预算为 500 USD。", "500", "600", False)

    def test_equipment_full_stop(self):
        self.check_change("申请拨款 20,000 CKB。测试设备预算为 500 USD。", "500", "600", False)

    def test_ambiguous_amounts(self):
        self.check_change("申请拨款 20,000 CKB 或 500 USD。", "20,000", "30,000", False)

    def test_missing_raw_evidence_cannot_authorize_a_legacy_digest(self):
        self.submit("申请拨款 20,000 CKB，测试设备预算为 500 USD。")
        original = forum_intake.read

        def unknown(conn, topic):
            source = original(conn, topic)
            if topic == replay.TRANFR:
                data = source["review"]
                data["materials"].pop("30", None)
                data["delivery"]["30"] = data["impact"]["30"]["delivery"] = "a" * 64
            return source

        self.r.f.when = "2026-12-29T03:00:00+00:00"
        with patch.object(forum_intake, "read", side_effect=unknown):
            source = self.r.f.fetch.return_value
            forum_intake.capture(self.r.f.store, dict(id=source["id"]), source, self.r.f.when)
        with self.r.f.store.read_snapshot() as conn:
            captured = original(conn, replay.TRANFR)
        expected = review_impact.delivery(execution_signals.applicant_text(self.last))
        self.assertEqual(captured["review"]["delivery"]["30"], expected)

    def test_legacy_digest_reused_only_for_the_unchanged_capture(self):
        text = "申请拨款 20,000 CKB，测试设备预算为 500 USD。"
        original = review_impact.delivery

        def legacy(body):
            return original(body.replace("500 USD", "<payment amount> USD"))

        with patch.object(review_impact, "delivery", side_effect=legacy):
            self.submit(text)
        self.r.f.when = "2026-12-29T03:00:00+00:00"
        self.discover()
        self.assertEqual(replay.subject(self.r.view(replay.HOST), "final", 30)["votes"], {"通过并结项": 1})
        self.r.f.when = "2026-12-29T07:00:00+00:00"
        self.last.update(updated_at="2026-12-29T06:30:00+00:00",
                         cooked=self.last["cooked"].replace(text, text.replace("500", "600")))
        self.discover()
        self.assertEqual(replay.subject(self.r.view(replay.HOST), "final", 30)["votes"], {})
        with self.r.f.store.read_snapshot() as conn:
            captured = forum_intake.read(conn, replay.TRANFR)
        self.assertIn("600 USD", captured["posts"]["30"]["text"])
        self.assertEqual(captured["review"]["delivery"]["30"], original(execution_signals.applicant_text(self.last)))
