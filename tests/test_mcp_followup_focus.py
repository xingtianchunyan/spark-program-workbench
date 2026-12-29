"""Read-only project, minutes and liaison follow-up navigation across newer reports."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

import test_mcp_weekly as fixture
from spark_web import business_records, execution_context, mcp_tools, mcp_weekly, weekly_roster


class FollowupFocus(TestCase):
    def setUp(self):
        self.evidence = dict(scene="progress", has_evidence=True, needs_reply=True, request_floor="19",
                             review_items=[dict(floor="32", kind="progress", status="reference"),
                                           dict(floor="19", kind="question", status="open",
                                                matters={"question": "open"}, internal_note="PRIVATE_DETAIL")])
        self.record = dict(phase="in_progress", needs_reply=True, current_floor=32, execution=self.evidence)

    def test_read_only_followup_points_at_open_question_but_keeps_latest_project_floor(self):
        f = fixture.WeeklyTools()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.classified.update(in_progress=[dict(id=81, title="Example")])
        f.sync("81", "in_progress", floor=32)
        refreshed = dict(updated_at=fixture.WEEK+"T10:00:00Z", items=dict(in_progress=[
            dict(post_id="81", title="Example", latest_op_floor=32)]))
        with f.store.transaction() as db:
            weekly_roster.capture(db, fixture.WEEK, panel=["81"], refreshed=refreshed)
            mcp_tools.save_agenda(db, refreshed, {})
        self.enterContext(patch.object(execution_context, "describe", return_value=self.evidence))
        api = {}
        mcp_tools.register_tools(lambda fn: api.setdefault(fn.__name__, fn))
        host = dict(owner=fixture.HOST, member=fixture.HOST)
        followup, = f.read(api["my_pending"], host)["followups"]["items"]
        project = f.read(api["get_project"], host, "81")
        resolution, = project["resolutions"]
        row, = f.read(mcp_weekly.rows)["items"]
        full = f.read(mcp_weekly.detail, row["row_id"])
        check, = f.read(mcp_weekly.check)["items"]
        for item in (followup, resolution, row, full, check):
            self.assertEqual(item["followup_floor"], 19)
            self.assertNotIn("PRIVATE_DETAIL", str(item))
        self.assertEqual((project["floor"], followup["floor"]), (32, 32))
        self.assertEqual(project["execution"]["request_floor"], "19")
        self.assertNotIn("PRIVATE_DETAIL", str(project))
        member = dict(member=fixture.A, owner=fixture.A)
        self.assertNotIn("followups", f.read(api["my_pending"], member))

    def test_payments_supplements_and_closed_or_unproven_questions_preserve_existing_target(self):
        for override in (dict(kind="payment", matters={"payment": "open"}),
                         dict(kind="supplement"), dict(status="handled"), dict(floor="18"),
                         dict(matters={"question": "open", "payment": "open"}), dict(matters={})):
            with self.subTest(override=override):
                record = deepcopy(self.record)
                record["execution"]["review_items"][1].update(override)
                followup = business_records.liaison_followup(record)
                mcp_tools.focus_open_question(followup, record)
                self.assertEqual(followup["followup_floor"], 32)

    def test_no_new_followup_or_retargeting_of_reconciliation_and_pending(self):
        for overrides in (dict(reconcile_required=True), dict(phase="pending"),
                          dict(tasks=[business_records.RECONCILE_MATERIAL]), dict(needs_reply=False)):
            record = dict(self.record, **overrides)
            item = business_records.liaison_followup(record)
            before = deepcopy(item)
            mcp_tools.focus_open_question(item, record)
            self.assertEqual(item, before)
        item = {}
        mcp_tools.focus_open_question(item, self.record)
        self.assertEqual(item, {})
