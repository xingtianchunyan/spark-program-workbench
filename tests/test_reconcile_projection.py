"""Check that merged weeks produce just one actionable record and no draft bypass."""
import json
from unittest import TestCase
from unittest.mock import patch

import test_notice_scope as receipt
import test_review_reconcile_api as api
from spark_web import agenda_rounds, business_records, first_payment, mcp_weekly, publication_work, server, weekly_minutes
from spark_web.timeline_funding_history import HISTORY

A, B, TOPIC = api.A, api.B, api.TOPIC


class Projection(TestCase):
    def setUp(self):
        self.describe = server.execution_signals.describe
        self.case = api.Reconciliation()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.store = self.case.store

    def test_late_material_is_a_new_review_in_the_original_period_only(self):
        self.case._seed_late_material()
        with self.store.transaction() as conn:
            weekly_minutes.defer(conn, TOPIC, A)
            for week in (A, B):
                api.review_calendar.put(conn, f"execution_snapshot:{TOPIC}:{week}", self.case.signals[week])
        self.case.change(self.case.item())
        # Use the real execution snapshot lookup, including its material week.
        with patch.object(server.execution_signals, "describe", self.describe), self.store.read_snapshot() as conn:
            start = conn.total_changes
            rows = mcp_weekly.rows(conn, A, TOPIC)["items"]
            self.assertEqual(len(rows), 2)
            history, = [r for r in rows if r["past_round"]]
            active, = [r for r in rows if not r["past_round"]]
            self.assertEqual((history["status"], history["material_floor"]), ("历史轮次", 19))
            self.assertNotIn("material_at", history)
            self.assertFalse(history["needs_reply"] or history["selectable"] or history["confirmable"])
            vote, = mcp_weekly.detail(conn, history["row_id"], A)["opinions"]
            self.assertEqual((vote["budget"], vote["updated_at"]), ("600", api.TUE))
            self.assertEqual((active["material_floor"], active["execution"]["request_floor"]), (20, "20"))
            self.assertEqual(active["material_at"], "2026-12-22T08:33:12.135Z")
            self.assertEqual(active["followup_floor"], 20)
            self.assertFalse(active["followup_deferred"])
            self.assertTrue(active["needs_reply"])
            self.assertFalse(active["opinion_count"] or active["majority"] or active["decision"] or active["budget"])
            self.assertEqual(active["status"], "待定论 · 需回复")
            actionable, = mcp_weekly.check(conn, A)["items"]
            self.assertEqual(actionable["row_id"], active["row_id"])
            self.assertEqual(actionable["followups"], [business_records.RECONCILE_MATERIAL])
            self.assertEqual(mcp_weekly.check(conn, B)["counts"]["actionable"], 0)
            self.assertEqual(conn.total_changes, start)

    def test_merged_majority_waits_for_explicit_confirmation_even_after_sync(self):
        # Both periods existed before their independent submissions arrived.
        topic = "101"
        cards = {topic: dict(bucket="pending", title="Example", latest_op_floor=2, latest_hash="same")}
        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, A, cards, [], api.TUE)
            agenda_rounds.sync(conn, B, cards, [], api.WED)
        self.case.fixture.when = api.TUE
        self.store.save_meeting_opinion(topic, A, "hanssen", "拒绝", "需求不明确")
        self.case.fixture.when = api.WED
        self.store.save_meeting_opinion(topic, B, "zz_tovarishch", "拒绝", "需求不明确")
        item = next(r for r in self.case.call(api.PREVIEW)["items"] if r["topic_id"] == topic)
        self.assertTrue(item["can_merge"], item)
        self.case.call(api.URL, dict(week=B, topic_id=topic, action="merge", revision=item["revision"]))

        def read(week):
            group = next(w for w in self.case.call("/api/business-records")["weeks"] if w["week"] == week)
            return next(r for r in group["rows"] if r["topic_id"] == topic)

        with self.store.transaction() as conn:
            agenda_rounds.sync(conn, A, cards, [], api.WED)
            agenda_rounds.sync(conn, B, cards, [], api.WED)
            self.assertFalse(weekly_minutes.settled(conn, topic, A))
            self.assertIsNone(weekly_minutes.carry(conn, topic, A, agenda_rounds.read(conn, topic, A)))
        self.assertFalse(self.store.query("SELECT * FROM async_minutes"))
        original, pointer = read(A), read(B)
        self.assertEqual((original["majority"], original["confirmable"], original["selectable"]), ("拒绝", True, False))
        self.assertEqual(original["followup_reason"], business_records.RECONCILE_CONFIRM)
        self.assertNotIn("followup_reason", pointer)
        action = "/api/weekly-minutes/confirm"
        for week, row, expected in [(B, pointer, 409), (A, original, 200), (A, original, 409)]:
            self.case.call(action, dict(week=week, key=row["key"], revision=row["revision"],
                                       decision="拒绝", note="需求不明确"), code=expected)
        confirmed = read(A)
        self.assertEqual((confirmed["source"], confirmed["selectable"]), ("host", True))
        self.assertNotIn("followup_reason", confirmed)
        self.assertFalse(read(B)["confirmable"])
        self.assertEqual(len(self.store.query("SELECT * FROM async_minutes")), 1)
        with self.store.read_snapshot() as conn:
            self.assertTrue(weekly_minutes.settled(conn, topic, A))
        self.store.save_meeting_opinion(topic, A, "yixiu.ckbfans.bit", "待定", "补充核对")
        changed = read(A)
        self.assertTrue(changed["reconcile_required"])
        self.assertFalse(changed["selectable"] or changed["confirmable"])

    def test_unchanged_defer_is_preserved_and_later_week_is_not_a_missing_decision(self):
        self.case._seed(second=None)
        with self.store.transaction() as conn:
            weekly_minutes.defer(conn, TOPIC, A)
        self.case.change(self.case.item())
        self.assertEqual(self.case.row(A)["status"], "已暂缓")
        self.assertEqual(self.case.row(B)["status"], "上期续评")
        with self.store.read_snapshot() as conn:
            before = conn.total_changes
            queue = mcp_weekly.check(conn, B)
            self.assertEqual(queue["counts"]["missing_decision"], 0)
            self.assertEqual(queue["counts"]["actionable"], 0)
            records = {r["week"]: r for r in mcp_weekly.snapshot(conn)["records"] if r["topic_id"] == TOPIC}
            self.assertTrue(records[A]["followup_required"] and records[A]["followup_deferred"])
            self.assertFalse(records[B]["tasks"] or records[B]["followup_required"])
            self.assertEqual(conn.total_changes, before)

    def test_changed_ballots_reopen_only_the_original_defer_and_undo_restores_it(self):
        self.case._seed()
        with self.store.transaction() as conn:
            weekly_minutes.defer(conn, TOPIC, A)
        merged = self.case.change(self.case.item())
        self.assertNotEqual(self.case.row(A)["status"], "已暂缓")
        self.assertTrue(self.case.row(A)["confirmable"])
        self.assertFalse(self.case.row(B)["confirmable"])
        with self.store.read_snapshot() as conn:
            source, = mcp_weekly.rows(conn, A, TOPIC)["items"]
            opinions = mcp_weekly.detail(conn, source["row_id"], A)["opinions"]
            self.assertEqual([(o["submitted_week"], o["updated_at"]) for o in opinions
                              if o.get("submitted_week")], [(B, api.WED)])
        self.case.change(merged, "undo")
        self.assertEqual(self.case.row(A)["status"], "已暂缓")

    def test_host_resolution_stays_intact_and_review_applies_only_to_exact_ballots(self):
        self.case._seed(manual=True)
        # The same resolution can predate the upgrade as a host-confirmed snapshot.
        resolution, = self.case.manual.pop()["resolutions"]
        with self.store.transaction() as conn:
            saved = business_records.snapshot(conn, TOPIC, A)
            saved.update(confirmed_by="xingtianchunyan", resolution=resolution)
            conn.execute("""INSERT INTO async_minutes
                (topic_id, week, title, at, fingerprint, outcome, summary, opinions)
                VALUES(?,?,?,?,?,?,?,?)""", (TOPIC, A, "MeterNet", api.TUE, saved["fingerprint"],
                                            api.PARTIAL, resolution["note"], json.dumps(saved)))
        before = self.store.query("SELECT * FROM async_minutes")
        merged = self.case.change(self.case.item())
        self.assertTrue(merged["review_required"])
        self.assertFalse(self.case.row(A)["selectable"])
        self.case.change(merged, "review")
        row = self.case.row(A)
        self.assertEqual((row["source"], row["budget"], row["selectable"]), ("host", "192", True))
        self.case._vote(A, "yixiu.ckbfans.bit", "复核后新增意见")
        row = self.case.row(A)
        self.assertTrue(row["reconcile_required"])
        self.assertFalse(row["selectable"] or row["confirmable"])
        self.assertEqual(before, self.store.query("SELECT * FROM async_minutes"))

    def test_unpublished_draft_needs_recheck_even_if_acknowledged_but_not_first_payment(self):
        self.case._seed(manual=True)
        draft = self.store.save_review_draft(TOPIC, "MeterNet", "", "reply", "Original", reply_week=A)
        payment = {**receipt.PAYMENT, **HISTORY[TOPIC]["6"]["payment"]}
        first = self.store.save_review_draft(TOPIC, "MeterNet", "", "receipt", first_payment.BODY.format(**payment),
                                             basis=receipt.basis(**payment), reply_week=A)
        merged = self.case.change(self.case.item())
        self.assertTrue(merged["review_required"])
        doc = server._review_context(self.store.review_document(draft))
        self.assertIn(business_records.RECONCILE_WARNING, doc["record_alerts"])
        self.assertEqual(doc["publish_stage"], "依据变化待复核")
        self.assertFalse(server._review_context(self.store.review_document(first))["record_alerts"])
        self.store.change_round(draft, doc["round_token"], "operator", decision_ack=doc["decision_stamp"])
        doc = server._review_context(self.store.review_document(draft))
        self.assertIn(business_records.RECONCILE_WARNING, doc["record_alerts"])
        with self.store.read_snapshot() as conn:
            data = mcp_weekly.snapshot(conn)
            self.assertFalse(publication_work.agenda_choices(data["weeks"]))
            self.assertEqual(mcp_weekly.check(conn, B)["counts"]["actionable"], 0)
            pending, = mcp_weekly.check(conn, A)["items"]
            self.assertTrue(pending["reconcile_required"])
            self.assertEqual(pending["stale_draft_count"], 1)
            self.assertEqual(pending["followups"], ["复核跨周评审"])
            self.assertEqual(pending["budget"], "192")
