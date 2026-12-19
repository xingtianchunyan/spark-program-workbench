"""Run the agreement API against real loopback requests and disposable sessions."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_tracking_review_http as fixture
from spark_web import project_tracking as tracking, server


ENDPOINT = "/api/project-tracking/agreement"
LEGACY = "/api/project-tracking/update-weekday"
REASON = "PRIVATE_REVIEW_NOTE_701"


class AgreementHTTPTests(unittest.TestCase):
    # Reuse the loopback server and SQLite sessions without inheriting the date tests.
    call = fixture.TrackingReviewHTTPTests.call

    def setUp(self):
        fixture.TrackingReviewHTTPTests.setUp(self)
        for name in ("urllib.request.urlopen", "spark_web.server.fetch_topic",
                     "spark_web.legacy.fetch_topic", "spark_web.project_tracking.refresh_from_forum",
                     "spark_web.project_tracking.sync_funding"):
            guard = self.enterContext(patch(name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)
        jobs = self.enterContext(patch.object(self.store, "queue_job", side_effect=AssertionError("read only")))
        self.addCleanup(jobs.assert_not_called)

    def preview(self, role="operator"):
        status, data = self.call(role=role)
        self.assertEqual(status, 200, data)
        return data

    def submit(self, payload, **options):
        return self.call(payload, path=ENDPOINT, **options)

    def confirm(self):
        review = self.preview()["projects"][0]["agreement_review"]
        return {"topic_id": "701", "action": "confirm", "version": review["version"], "reason": REASON,
                "values": {"weekday": "周六", "time": "22:00", "timezone": "WAT", "timing": "by",
                           "first_due": "2024-03-09", "post_numbers": []}}

    def test_guest_or_read_only_role_and_missing_or_wrong_csrf_cannot_write(self):
        original = self.path.read_bytes()
        payload = self.confirm()
        for role in (None, "guest", "viewer", "approver"):
            with self.subTest(role=role):
                self.assertEqual(self.submit(payload, role=role)[0], 403)
        for csrf in (False, "csrf-administrator"):
            self.assertEqual(self.submit(payload, csrf=csrf)[0], 403)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])

    def test_confirmation_uses_session_actor_and_preview_hides_private_history(self):
        payload = dict(self.confirm(), user="spoof", username="spoof", actor="spoof")
        status, data = self.submit(payload)
        self.assertEqual(status, 200, data)
        row = data["projects"][0]
        self.assertEqual(row["start_date"], "2024-03-01")
        public = row["update_agreement"]
        self.assertEqual(public["status"], "confirmed")
        self.assertIn("周日", public["beijing"])
        self.assertIn("05:00", public["beijing"])
        self.assertIn("simulation", public)
        review = row["agreement_review"]
        entry, = review["history"]
        self.assertEqual((entry["user"], entry["action"], entry["reason"]), ("user-operator", "confirm", REASON))
        self.assertTrue(entry["can_undo"])
        self.assertEqual([event["actor"] for event in self.store.audit_events()], ["user-operator"])
        original = self.path.read_bytes()
        with patch.object(tracking, "save") as save:
            self.assertEqual(self.preview(), data)
            for role in ("viewer", "approver"):
                response = self.preview(role)
                self.assertFalse(response["can_review"])
                self.assertNotIn("agreement_review", response["projects"][0])
                self.assertEqual(response["projects"][0]["update_agreement"], public)
                serialized = json.dumps(response, ensure_ascii=False)
                for private in (REASON, "spoof", "user-operator", entry["id"], review["version"]):
                    self.assertNotIn(private, serialized)
            save.assert_not_called()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(len(self.store.audit_events()), 1)

    def test_missing_reason_invalid_local_time_and_invented_evidence_are_rejected(self):
        payload = self.confirm()
        original = self.path.read_bytes()
        invalid = [dict(payload, reason="   "), dict(payload, reason="字" * 501),
                   dict(payload, action="defer", reason=""), dict(payload, action="publish")]
        for values in ({"weekday": "", "first_due": ""}, {"first_due": "2024-02-31"},
                       {"timing": "day"}, {"time": "25:00"}, {"time": ""}, {"timezone": "Moon/Sea"},
                       {"post_numbers": [999]}, {"post_numbers": [True]}):
            invalid.append(dict(payload, values={**payload["values"], **values}))
        for request in invalid:
            with self.subTest(request=request):
                self.assertEqual(self.submit(request)[0], 400)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])

    def test_first_due_without_weekday_or_time_survives_a_separate_date_review(self):
        payload = self.confirm()
        payload["values"].update(weekday="", time="", timezone="", timing="day")
        status, data = self.submit(payload)
        self.assertEqual(status, 200, data)
        row = data["projects"][0]
        public = row["update_agreement"]
        self.assertEqual(public["status"], "confirmed")
        self.assertIn("2024-03-09", public["first_due"])
        self.assertNotIn("00:00", json.dumps(public))
        date = {"topic_id": "701", "field": "start_date", "version": row["review"]["version"],
                "action": "manual", "value": "2024-03-02", "reason": "开工已核实"}
        status, edited = self.call(date)
        self.assertEqual(status, 200, edited)
        self.assertEqual(edited, self.preview())
        current = edited["projects"][0]
        self.assertEqual(current["start_date"], date["value"])
        self.assertEqual(current["agreement_review"]["history"], row["agreement_review"]["history"])
        self.assertEqual(current["update_agreement"]["first_due"], public["first_due"])

    def test_changed_post_blocks_both_a_stale_save_and_an_undo_against_new_evidence(self):
        source = {"kind": "schedule", "post_number": 12, "weekday": "周六", "time": "22:00",
                  "timezone": "WAT", "timing": "by", "summary": "每周六 22:00 WAT 前"}
        snapshot = tracking.load()
        snapshot["projects"][0].update(evidence_complete=True, date_evidence={"signals": [source]})
        tracking.save(snapshot)
        payload = self.confirm()
        payload["values"]["post_numbers"] = [12]
        status, confirmed = self.submit(payload)
        self.assertEqual(status, 200, confirmed)
        row = confirmed["projects"][0]
        self.assertEqual(row["agreement_review"]["values"]["post_numbers"], [12])
        history_id = row["agreement_review"]["history"][0]["id"]
        snapshot = tracking.load()
        snapshot["projects"][0]["date_evidence"]["signals"][0].update(time="21:00", summary="改为 21:00 WAT 前")
        tracking.save(snapshot)
        original = self.path.read_bytes()
        stale = dict(payload, version=row["agreement_review"]["version"])
        self.assertEqual(self.submit(stale)[0], 409)
        changed = self.preview()["projects"][0]
        self.assertEqual(changed["update_agreement"]["status"], "conflict")
        review = changed["agreement_review"]
        self.assertFalse(review["history"][0]["can_undo"])
        self.assertEqual(self.submit({"topic_id": "701", "action": "undo", "version": review["version"],
                                      "history_id": history_id})[0], 409)
        self.assertEqual(self.path.read_bytes(), original)

    def test_undo_must_target_latest_decision_and_does_not_reopen_old_versions(self):
        payload = self.confirm()
        status, confirmed = self.submit(payload)
        self.assertEqual(status, 200, confirmed)
        review = confirmed["projects"][0]["agreement_review"]
        deferred = {"topic_id": "701", "action": "defer", "version": review["version"], "reason": "等待澄清"}
        status, result = self.submit(deferred, role="administrator")
        self.assertEqual(status, 200, result)
        row = result["projects"][0]
        self.assertEqual(row["update_agreement"]["status"], "deferred")
        latest, older = row["agreement_review"]["history"]
        self.assertTrue(latest["can_undo"])
        self.assertFalse(older["can_undo"])
        undo = {"topic_id": "701", "action": "undo", "version": row["agreement_review"]["version"],
                "history_id": latest["id"]}
        self.assertEqual(self.submit(dict(undo, history_id=older["id"]))[0], 409)
        status, restored = self.submit(undo)
        self.assertEqual(status, 200, restored)
        self.assertEqual(restored["projects"][0]["update_agreement"], confirmed["projects"][0]["update_agreement"])
        self.assertEqual(self.submit(undo)[0], 409)
        self.assertEqual(self.submit(deferred)[0], 409)
        self.assertEqual(self.submit(payload)[0], 409)
        self.assertEqual(self.preview(), restored)
        self.assertEqual([event["actor"] for event in self.store.audit_events()],
                         ["user-operator", "user-administrator", "user-operator"])

    def test_parallel_edits_allow_one_success_and_block_old_weekday_control(self):
        payload = self.confirm()
        competing = dict(payload, values=dict(payload["values"], time="20:00"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.submit, payload)
            second = pool.submit(self.submit, competing, role="administrator")
            results = [first.result(), second.result()]
        self.assertCountEqual([status for status, _ in results], [200, 409])
        winner = next(data for status, data in results if status == 200)
        self.assertEqual(self.preview(), winner)
        original = self.path.read_bytes()
        status, _ = self.call({"topic_id": "701", "index": 0, "weekday": "周三"}, path=LEGACY)
        self.assertIn(status, (400, 409))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(len(self.store.audit_events()), 1)

    def test_version_cannot_be_reused_for_another_project_or_after_a_stage_change(self):
        snapshot = tracking.load()
        snapshot["projects"].append(dict(snapshot["projects"][0], topic_id="702"))
        tracking.save(snapshot)
        server.legacy.load_cache()["classified"]["in_progress"].append({"id": 702, "title": "Other"})
        payload = self.confirm()
        original = self.path.read_bytes()
        self.assertEqual(self.submit(dict(payload, topic_id="702"))[0], 409)
        closed = {"board_whitelist": {}, "classified": {"closure": [{"id": 701}]}}
        with patch.object(server.legacy, "load_cache", return_value=closed):
            self.assertIn(self.submit(payload)[0], (400, 409))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.store.audit_events(), [])
