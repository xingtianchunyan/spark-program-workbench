"""Read and review synthetic snapshots only. No traffic reaches a real service."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import project_tracking, tracking_review
from test_tracking_date_ui import TrackingBrowserCase


def preview(can_review=True):
    floor = dict(label="批准", value="2026-12-17", post_number=3, summary="有条件立项",
                 url="https://talk.example/t/11/3")
    fields = [
        dict(field="start_date", label="开工", current="", candidate=None, status="unknown",
             evidence=[], reason="约定开工尚未开始"),
        dict(field="planned_completion", label="计划结项", current="", candidate="2027-01-10",
             reason="明确截止日期", status="pending", evidence=[]),
        dict(field="actual_completion", label="实际结项", current="2026-12-17", candidate="",
             status="pending", evidence=[floor], reason="通过立项", impact="不触发提醒"),
    ]
    review = dict(version="revision-a", round=1, issues=["进行中项目有结项日期"], fields=fields,
                  board_status="In-Progress", signals=[], history=[])
    project = dict(topic_id=11, current_status="In-Progress", review=review, name="A project",
                   actual_completion="2026-12-17", tags=["spark", "in-progress"],
                   update_schedule=[dict(text="每周更新", weekday="周一")],
                   stages=[dict(status="Submitted", post_number=1)])
    other = dict(topic_id=22, current_status="Completion", name="Other", review=dict(
        review, fields=[], issues=[], version="revision-b"))
    return dict(projects=[project, other], can_review=can_review,
                forum_refreshed_at="2026-12-18T16:15:00Z",
                funding_synced_at="2026-12-17T13:10:00Z",
                last_reviewed_at="2026-12-18T12:22:00Z",
                updated_at="2026-12-20T12:22:00Z")


class TrackingReviewUI(TrackingBrowserCase):
    def load(self, data=None, role="operator"):
        self.data = data or preview()
        self.requests = []
        self.status = 200

        def respond(route):
            request = route.request
            body = request.post_data_json if request.post_data else None
            self.requests.append((request.method, request.url.split("/")[-1], body))
            response = dict(error="版本已变化") if self.status != 200 else self.data
            route.fulfill(status=self.status, json=response)

        self.p.route("**/api/project-tracking/**", respond)
        self.p.evaluate("""([data, role])=>{
            state = {config:{notion_configured:true},session:{role,csrf_token:'private'},
                     weeks:[],board:{},project_tracking:data};
            switchView('timeline');
            switchTimelineTab('tracking');
        }""", [self.data, role])

    def test_preview_export_and_jump_never_refresh_or_change_records(self):
        data = preview()
        data["projects"][0]["review"]["history"] = [dict(reason="private note")]
        data["projects"][0]["review"]["fields"][0]["evidence"] = [
            dict(kind="manual", summary="private reviewer")]
        self.load(data)
        p = self.p
        rows = p.locator("#trackingRows tr[data-topic]")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(p.locator("#trackingStatus").input_value(), "In-Progress")
        self.assertEqual(p.locator(".tracking-weekday").input_value(), "周一")
        for stamp in ("00:15", "21:10", "20:22", "北京时间"):
            self.assertIn(stamp, p.locator("#trackingSync").inner_text())
        self.assertNotIn("2026/12/20", p.locator("#trackingSync").inner_text())
        p.evaluate("jumpToTracking(99)")
        self.assertTrue(p.locator("#trackingAddTopic").is_visible())
        p.evaluate("jumpToTracking(22)")
        self.assertEqual(rows.get_attribute("data-topic"), "22")
        p.locator("#previewTracking").click()
        p.locator('#trackingRows tr[data-topic="11"]').wait_for()
        self.assertEqual(rows.count(), 2)
        p.select_option("#trackingDifference", "issues")
        self.assertEqual(rows.count(), 1)
        with p.expect_download() as download:
            p.locator("#exportTracking").click()
        exported = json.loads(download.value.path().read_text("utf-8"))
        self.assertNotIn("private", str(exported))
        self.assertNotIn("revision-a", str(exported))
        self.assertEqual([r["topic_id"] for r in exported["projects"]], [11])
        self.assertEqual(self.requests, [("GET", "preview", None)])
        self.assertEqual(p.evaluate("state.project_tracking"), self.data)

    def test_read_only_users_see_no_edit_controls_and_text_is_escaped(self):
        data = preview(can_review=False)
        malicious = '"><img src=x onerror=alert(1)>'
        data["projects"][0]["review"]["signals"] = [dict(
            label=malicious, value=malicious, summary=malicious, url="javascript:alert(1)"),
            dict(kind="first_due", label="首报", value="12/30", conditional=True,
                 partial=True, conflict=True, weekday="周五", time="23:00")]
        self.load(data, role="viewer")
        p = self.p
        self.assertFalse(p.locator("#openTrackingTools").is_visible())
        self.assertTrue(p.locator(".tracking-weekday").is_disabled())
        detail = self.open_detail(11)
        for text in ("上会内部决议", "Talk 标签", "spark · in-progress", "Submitted", malicious,
                     "有冲突", "提议或附条件", "日期不完整", "时区未注明", "周五 23:00"):
            self.assertIn(text, detail.inner_text())
        self.assertEqual(detail.locator("button[data-action],img").count(), 0)
        self.assertEqual(detail.locator(".tracking-evidence a").all_inner_texts(), ["#3"])
        self.assertEqual(self.requests, [])

    def test_actions_require_confirmation_and_clearing_requires_evidence(self):
        self.load()
        p = self.p
        detail = self.open_detail(11)
        self.assertEqual(detail.locator('[data-field="start_date"] [data-action="accept"]').count(), 0)
        field = detail.locator('article[data-field="actual_completion"]')
        for action in ("defer", "manual", "keep"):
            field.locator(f'[data-action="{action}"]').click()
            p.locator("#trackingCancel").click()
        field.locator('[data-action="accept"]').click()
        p.locator("#trackingSubmit").click()
        self.assertTrue(p.locator("#trackingConfirm").is_visible())
        self.assertEqual(self.requests, [])
        row = self.data["projects"][0]
        row.update(actual_completion="")
        row["review"]["fields"][2].update(status="accepted", current="", candidate=None)
        row["review"].update(version="v2", history=[dict(
            id="h1", round=1, field="actual_completion", action="accept", before="2026-12-17",
            after="", user="test", at="2026-12-19T04:00:00Z", reason="人工查看", can_undo=True)])
        p.fill("#trackingReason", "人工查看")
        p.locator("#trackingSubmit").click()
        detail.locator('[data-action="undo"]').click()
        self.assertEqual(self.requests, [("POST", "review", dict(
            topic_id="11", field="actual_completion", action="accept",
            version="revision-a", reason="人工查看"))])
        self.assertIn("2026-12-17", p.locator("#trackingConfirm").inner_text())
        p.locator("#trackingSubmit").click()
        p.locator("#trackingConfirm").wait_for(state="hidden")
        self.assertEqual(self.requests[1][2], dict(
            topic_id="11", field="actual_completion", action="undo",
            version="v2", history_id="h1", reason=""))

    def discard_manual_edit(self):
        self.p.once("dialog", lambda dialog: dialog.accept())
        with self.p.expect_event("dialog") as discard:
            self.p.locator("#trackingCancel").click()
        self.assertEqual((discard.value.type, discard.value.message),
                         ("confirm", "窗口中有未保存的修改。放弃修改并关闭？"))
        self.p.locator("#trackingConfirm").wait_for(state="hidden")

    def test_changed_version_or_session_does_not_replay_a_decision(self):
        self.load()
        p = self.p
        detail = self.open_detail(11)
        for status in (403, 409):
            self.status = status
            detail.locator('[data-action="manual"][data-field="start_date"]').click()
            p.fill("#trackingManualDate", "2026-12-16")
            p.fill("#trackingReason", "核对原帖")
            p.locator("#trackingSubmit").click()
            p.locator("#trackingConfirmError").wait_for()
            self.assertTrue(p.locator("#trackingSubmit").is_disabled())
            self.discard_manual_edit()
            self.assertEqual(p.evaluate("state.project_tracking"), self.data)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[-1][2], dict(
            topic_id="11", field="start_date", version="revision-a",
            action="manual", value="2026-12-16", reason="核对原帖"))

    def test_explicit_clear_only_and_future_actual_date_guard(self):
        self.load()
        p = self.p
        detail = self.open_detail(11)
        detail.locator('[data-action="manual"][data-field="start_date"]').click()
        p.fill("#trackingManualDate", "2099-12-17")
        p.fill("#trackingReason", "未来不应确认")
        p.locator("#trackingSubmit").click()
        self.assertTrue(p.locator("#trackingConfirm").is_visible())
        self.discard_manual_edit()
        detail.locator('[data-action="manual"][data-field="actual_completion"]').click()
        self.assertFalse(p.locator("#trackingManualDate").is_visible())
        p.fill("#trackingReason", "仍在进行")
        p.locator("#trackingSubmit").click()
        self.assertEqual(self.requests, [])
        p.locator("#trackingClearDate").check()
        p.locator("#trackingSubmit").click()
        p.locator("#trackingConfirm").wait_for(state="hidden")
        self.assertEqual(self.requests, [("POST", "review", dict(
            topic_id="11", field="actual_completion", action="manual", value="",
            version="revision-a", reason="仍在进行"))])

    def test_confirmed_grant_is_distinct_from_proposal_and_payout(self):
        data = preview()
        data["projects"][0].update(proposal_budget="$900", proposed_amount="$800",
                                    actual_amount_source="ongoing_projects.distributed", actual_amount="20%")
        self.load(data)
        self.p.evaluate("""()=>{
          state.weeks=[{rows:[{topic_id:11,source:'manual',decision:'通过',budget:'$500'},
             {topic_id:11,past_round:true,source:'host',decision:'通过',budget:'$600'}]}];
          renderProjectTracking();
        }""")
        cell = self.p.locator("#trackingRows tr[data-topic='11'] .tracking-money").inner_text()
        self.assertIn("批准 $500", cell)
        self.assertIn("已发放 20%", cell)
        for old in ("$600", "$900", "$800"):
            self.assertNotIn(old, cell)
        self.assertEqual(self.requests, [])

    def test_internal_resolution_is_distinct_from_forum_and_history(self):
        self.load()
        p = self.p
        p.evaluate("""()=>{
          state.weeks=[{rows:[{topic_id:11,review_scene:'completion',source:'host',decision:'通过并结项'}]}];
          jumpToTracking(11);
        }""")
        self.assertEqual(p.locator("#trackingStatus").input_value(), "Completion")
        summary = self.open_detail(11).locator(".tracking-sources strong").all_inner_texts()
        self.assertEqual(summary, ["通过并结项", "spark · in-progress", "In-Progress", "In-Progress", "Submitted"])
        self.assertEqual(self.requests, [])

    def test_real_projection_clear_and_undo_with_temporary_store(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(project_tracking, "PROJECT_TRACKING_PATH", Path(folder) / "fixture.json"))
        row = dict(topic_id="11", name="Fixture", current_status="In-Progress",
                   proposal_date="2024-01-01", actual_completion="2024-03-02",
                   evidence_complete=True, evidence_revision="fixture",
                   stages=[dict(status="In-Progress", conditional=True, date="2024-03-02", post_number=3)])
        project_tracking.save({"projects": [row]})
        self.load(tracking_review.preview(project_tracking.load(), can_review=True))
        p = self.p
        p.route("**/api/project-tracking/review", lambda route: route.fulfill(json=tracking_review.decide(
            route.request.post_data_json, actor="fixture")))
        detail = self.open_detail(11)
        self.assertIn("有条件通过", detail.inner_text())
        detail.locator('[data-action="accept"][data-field="actual_completion"]').click()
        p.fill("#trackingReason", "核对回帖")
        p.locator("#trackingSubmit").click()
        undo = detail.locator('[data-action="undo"]')
        undo.wait_for()
        self.assertEqual(project_tracking.load()["projects"][0]["actual_completion"], "")
        undo.click()
        p.locator("#trackingSubmit").click()
        p.locator("#trackingConfirm").wait_for(state="hidden")
        self.assertEqual(project_tracking.load()["projects"][0]["actual_completion"], "2024-03-02")
        self.assertEqual(detail.locator('[data-action="undo"]').count(), 0)

    def test_weekday_edit_and_explicit_refresh_do_not_chain_into_funding(self):
        self.load()
        p = self.p
        self.data["projects"][0]["update_schedule"][0]["weekday"] = "周二"
        p.select_option(".tracking-weekday", label="周二")
        p.locator("#openTrackingTools").click()
        p.once("dialog", lambda dialog: dialog.accept())
        p.locator("#refreshTracking").click()
        p.locator('#previewTracking:enabled').wait_for()
        self.assertEqual(self.requests, [
            ("POST", "update-weekday", dict(topic_id="11", index=0, weekday="周二")),
            ("POST", "refresh", dict(scope="active")),
        ])

    def test_wide_and_narrow_layout_keep_actions_in_view(self):
        self.load()
        p = self.p
        for width in (1920, 390):
            p.set_viewport_size(dict(width=width, height=800))
            bounds = p.locator(".tracking-wrap").bounding_box()
            self.assertLessEqual(bounds["x"] + bounds["width"], width)
            self.assertGreater(bounds["width"], width - 340)
            if width == 1920:
                self.assertTrue(p.eval_on_selector(".tracking-wrap", "e=>e.scrollWidth===e.clientWidth"))
            self.open_detail(11)
            self.assertTrue(p.eval_on_selector("#trackingDetail", "e=>e.scrollWidth===e.clientWidth"))
            p.locator("#trackingDetail [command=close]").click()


if __name__ == "__main__":
    unittest.main()
