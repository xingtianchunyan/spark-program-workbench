"""An explicitly unlinked draft keeps review history without answering a meeting."""
import json
import unittest

import test_execution_workflow as workflow
from spark_web import agenda_rounds, business_records, minutes_view, notice_scope, review_reconcile


class StandaloneScope(unittest.TestCase):
    def test_only_server_marked_unbound_documents_are_independent(self):
        for kind in ("reply", "report"):
            basis = dict(standalone=True, draft_context=dict(kind=kind, materials=dict(supplement="请跟进")))
            self.assertTrue(notice_scope.standalone(basis))
            self.assertTrue(notice_scope.outside_round(json.dumps(basis), "Thanks for the update."))
            self.assertIsNone(notice_scope.first_notice(basis, "Thanks for the update."))
        for other in ({}, {"standalone": 1}, {"standalone": "true"}, None, "{", "[]"):
            self.assertFalse(notice_scope.outside_round(other, "Thanks for the update."))
        for source in (dict(meeting_id="m"), dict(resolution_index=0), dict(resolution={"decision": "通过"}),
                       dict(minutes_batch=True), dict(committee_opinions={"week": workflow.WEEK}),
                       dict(notice_format="report"), dict(resolution_fingerprint="previous")):
            with self.subTest(source=source):
                self.assertFalse(notice_scope.standalone(dict(source, standalone=True)))
        for context in (dict(approval={"amount": "200"}), dict(materials=dict(payment={"first": False})),
                        dict(committee_opinions={"count": 2}), dict(fixed_decision="已核准"),
                        dict(settlement_receipt={"status": "paid"}), dict(draft_situation={"recorded_decision": "完成"}),
                        dict(notice_format="short"), dict(materials=1), ["bad"]):
            with self.subTest(context=context):
                self.assertFalse(notice_scope.standalone(dict(standalone=True, draft_context=context)))

    def test_no_synthetic_minutes_for_an_unbound_topic(self):
        record = dict(week=workflow.WEEK, topic_id="901", title="Standalone", drafts=[dict(standalone=True)])
        self.assertEqual(minutes_view.build([], [record]), [])
        # Existing loose drafts without the new marker keep their original semantics.
        original = dict(number=1, floor=2)
        record["drafts"].append(original)
        self.assertEqual(business_records.decision_drafts(record), [original])
        self.assertEqual(minutes_view.build([], [record])[0]["rows"][0]["status"], "已发布")

    def test_unlinked_reply_can_be_reviewed_and_published_without_consuming_final_decision(self):
        flow = workflow.ExecutionWorkflow()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        store, week, topic = flow.store, workflow.WEEK, "101"
        draft = store.save_review_draft(topic, "Tranfr", "", "回复", "Thank you for the demo.",
                                        basis=dict(standalone=True, draft_context=dict(kind="reply")),
                                        reply_week=week, replace_untouched=False)
        self.assertEqual([d["id"] for d in store.review_drafts("pending", workflow.A)], [draft])
        flow.act("scene", review_scene="final")
        for member in (workflow.A, workflow.B):
            flow.vote(member, "final", "通过并结项")
        flow.act("next", review_scene="final", decision="通过并结项", force=True,
                 request_floor="30", checklist="已核验恢复操作", funding_action="all", **workflow.LOCKED)

        def rows():
            code, result = flow.api.call("/api/business-records")
            self.assertEqual(code, 200, result)
            row, = next(w for w in result["weeks"] if w["week"] == week)["rows"]
            record = next(r for r in result["records"] if r["week"] == week and r["topic_id"] == topic)
            return row, record

        row, record = rows()
        self.assertTrue(row["selectable"], row)
        self.assertNotIn("first_notices", row)
        entry, = record["drafts"]
        self.assertTrue(entry["standalone"])
        self.assertEqual(entry["notices"] + entry["reasons"], [])
        reviewed = store.mark_review_draft(draft, workflow.A)
        store.set_draft_publication(draft, reviewed["revision"], workflow.A, dict(
            id=7131, post_number=31, url="https://talk.nervos.org/t/101/31", created_at=week+"T10:00:00Z"))
        self.assertEqual([d["id"] for d in store.review_drafts("published", workflow.A)], [draft])
        with store.read_snapshot() as conn:
            self.assertEqual(list(agenda_rounds.decision_drafts(conn, week, topic)), [])
            self.assertEqual(agenda_rounds.publication_index(conn, topic), {})
            self.assertEqual(agenda_rounds.publications(conn, topic, week), [])
            self.assertEqual(review_reconcile._drafts(conn, topic, week), [])
        self.assertFalse(store.agenda_context(topic, week)["closed"])
        row, record = rows()
        self.assertTrue(row["selectable"], row)
        self.assertTrue(record["publications"][0]["standalone"])
        self.assertEqual(record["drafts"][0]["count"], 1)
        self.assertIn("起草正式回复", record["tasks"])
        self.assertNotIn("publication_warning", record)

        selection = dict(week=week, meeting_id=row["meeting_id"], minutes_selection=[
            dict(key=row["key"], revision=row["revision"])])
        code, plan = flow.api.call("/api/ai/meeting-drafts/plan", selection)
        self.assertEqual(code, 200, plan)
        item, = plan["items"]
        self.assertTrue(item["selected"], item)
        code, result = flow.api.call("/api/ai/draft", dict(
            flow.api.draft_payload(item), **selection, opinion_fingerprint=row["opinion_fingerprint"],
            knowledge_mode="off"))
        self.assertEqual(code, 200, result)
        self.assertNotEqual(result["draft_id"], draft)
        row, record = rows()
        self.assertEqual(row["status"], "已起草")
        final, = business_records.decision_drafts(record)
        self.assertEqual((final["id"], final["notice_format"]), (result["draft_id"], "short"))
        self.assertEqual(len(record["drafts"]), 2)
