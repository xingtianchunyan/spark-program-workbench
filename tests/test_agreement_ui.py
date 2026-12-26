"""Offline Chromium tests for public reporting agreements and private, versioned decisions."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import project_tracking, tracking_review, update_agreements
from test_tracking_date_ui import STATIC, TrackingBrowserCase


def public_agreement():
    return dict(status="confirmed", status_label="已确认", original="每周六 22:00 前", timezone="WAT",
                beijing="每周日 05:00 前", first_due="2026-12-19（当地）", notice="仅核对",
                evidence=[dict(post_number=12, label="更新依据", summary="Saturday", url="javascript:alert(1)")],
                simulation=dict(last_update="2026-12-20", due="2026-12-27 05:00", grace_days=7,
                                remind_at="2027-01-03 05:00", note="模拟结果", as_of="2026-12-21", period="2026-12-26"))


class AgreementUI(TrackingBrowserCase):
    def setUp(self):
        super().setUp()
        self.p.add_style_tag(path=STATIC / "minutes_table.css")
        self.p.add_script_tag(path=STATIC / "minutes_table.js")
        self.errors, self.calls = [], []
        self.p.on("pageerror", lambda error: self.errors.append(str(error)))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "fixture.json"
        self.enterContext(patch.object(project_tracking, "PROJECT_TRACKING_PATH", self.path))
        row = dict(topic_id="701", name="Fixture", current_status="In-Progress", proposal_date="2024-03-01",
                   update_schedule=[dict(weekday="周一", text="每周更新")], evidence_complete=True,
                   date_evidence=dict(signals=[
                       dict(kind="schedule", weekday="周六", time="22:00", timezone="WAT",
                            timing="by", post_number=12, summary="Saturday"),
                       dict(kind="one_off", post_number=14, summary="单次安排")]))
        project_tracking.save({"projects": [row]})
        self.original = self.path.read_bytes()
        self.status = 200

        def submit(route):
            payload = route.request.post_data_json
            self.calls.append(payload)
            if self.status != 200:
                return route.fulfill(status=self.status, json={"error": "无法复核"})
            try:
                update_agreements.decide(payload, "reviewer", {})
            except tracking_review.Conflict as exc:
                return route.fulfill(status=409, json={"error": str(exc)})
            except ValueError as exc:
                return route.fulfill(status=400, json={"error": str(exc)})
            route.fulfill(json=self.preview())

        self.p.route("**/api/project-tracking/agreement", submit)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def preview(self, can_review=True):
        row = project_tracking.load()["projects"][0]
        return dict(can_review=can_review, projects=[
            dict(row, **update_agreements.presentation(row, can_review=can_review))])

    def render(self, role="operator", data=None):
        self.p.evaluate("""([role,data])=>{
          state={config:{},session:{role},weeks:[],board:{},project_tracking:data};
          switchView('timeline');switchTimelineTab('tracking');
        }""", [role, data or self.preview(role == "operator")])

    def open_editor(self):
        self.p.locator(".agreement-open").click()
        return self.p.locator("#trackingAgreement")

    def save(self, reason=""):
        p = self.p
        p.fill("#agreementReason", reason)
        p.locator("#agreementSave").click()
        p.locator("#agreementConfirm").wait_for(state="hidden")

    def test_confirmation_source_selection_and_undo_restore_old_weekday(self):
        self.render()
        p = self.p
        self.assertIn("北京", p.locator(".legacy-weekday").inner_text())
        editor = self.open_editor()
        self.assertEqual(editor.locator('[name="time"]').input_value(), "22:00")
        self.assertEqual(editor.locator('[name="post_numbers"]').count(), 2)
        editor.locator('[name="first_due"]').fill("2024-03-09")
        editor.locator('button[type="submit"]').click()
        self.assertIn("首报 2024-03-09", p.locator("#agreementSummary").inner_text())
        p.locator("#agreementSave").click()
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse(self.calls)
        self.save("private-evidence")
        self.assertEqual(self.calls[0]["values"], dict(weekday="周六", time="22:00", timezone="WAT",
                                                     timing="by", first_due="2024-03-09", post_numbers=[12]))
        self.assertIn("周日", p.locator(".agreement-open").inner_text())
        self.assertEqual(p.locator(".tracking-weekday").count(), 0)
        self.assertIn("05:00", editor.inner_text())
        editor.locator("details details summary").click()
        editor.get_by_role("button", name="撤销").click()
        self.save()
        self.assertEqual(self.calls[1]["action"], "undo")
        self.assertNotIn("values", self.calls[1])
        self.assertIn("history_id", self.calls[1])
        self.assertNotEqual(self.calls[0]["version"], self.calls[1]["version"])
        self.assertEqual(p.locator(".tracking-weekday").input_value(), "周一")

    def test_defer_cancel_and_export_leave_private_decisions_out(self):
        self.render()
        p = self.p
        editor = self.open_editor()
        editor.locator(".agreement-defer").click()
        p.locator("#agreementCancel").click()
        self.assertFalse(self.calls)
        editor.locator(".agreement-defer").click()
        self.save("private-note")
        self.assertNotIn("values", self.calls[0])
        self.assertEqual(self.calls[0]["action"], "defer")
        self.assertIn("暂缓", p.locator(".agreement-open").inner_text())
        p.locator('#trackingDetail [command="close"]').click()
        with p.expect_download() as exported:
            p.locator("#exportTracking").click()
        raw = exported.value.path().read_text("utf-8")
        self.assertEqual(json.loads(raw)["projects"][0]["update_agreement"]["status"], "deferred")
        for private in ("private-note", "reviewer", "agreement_review", self.calls[0]["version"]):
            self.assertNotIn(private, raw)

    def test_stale_editor_cannot_overwrite_a_newer_decision_or_replay(self):
        self.render()
        p = self.p
        editor = self.open_editor()
        editor.locator(".agreement-defer").click()
        other = dict(action="defer", topic_id="701", reason="another reviewer",
                     version=self.preview()["projects"][0]["agreement_review"]["version"])
        update_agreements.decide(other, "other", {})
        expected = self.path.read_bytes()
        p.fill("#agreementReason", "stale")
        p.locator("#agreementSave").click()
        p.locator("#agreementError").wait_for()
        self.assertTrue(p.locator("#agreementSave").is_disabled())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.path.read_bytes(), expected)

    def test_invalid_zone_and_changed_permissions_keep_inputs_and_do_not_retry(self):
        self.render()
        p = self.p
        editor = self.open_editor()
        editor.locator('[name="timezone"]').fill("Not/AZone")
        editor.locator('button[type="submit"]').click()
        p.fill("#agreementReason", "原帖")
        p.locator("#agreementSave").click()
        p.locator("#agreementError").wait_for()
        self.assertTrue(p.locator("#agreementSave").is_enabled())
        p.once("dialog", lambda dialog: dialog.accept())
        with p.expect_event("dialog") as discard:
            p.locator("#agreementCancel").click()
        self.assertEqual((discard.value.type, discard.value.message),
                         ("confirm", "窗口中有未保存的修改。放弃修改并关闭？"))
        self.assertEqual(editor.locator('[name="timezone"]').input_value(), "Not/AZone")
        self.status = 403
        editor.locator('[name="timezone"]').fill("WAT")
        editor.locator('button[type="submit"]').click()
        p.fill("#agreementReason", "重试")
        p.locator("#agreementSave").click()
        p.locator("#agreementError").wait_for()
        self.assertTrue(p.locator("#agreementSave").is_disabled())
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_editor_stays_in_view_and_conflicts_filter_without_mutations(self):
        p = self.p
        data = self.preview()
        row = data["projects"][0]
        row["update_agreement"].update(status="conflict", status_label="有冲突")
        data["projects"].append(dict(row, topic_id="702", update_agreement=public_agreement()))
        self.render(data=data)
        p.select_option("#trackingDifference", "agreementConflict")
        self.assertEqual(p.locator(".agreement-open").count(), 1)
        for width in (390, 1920):
            p.set_viewport_size(dict(width=width, height=810))
            editor = self.open_editor()
            self.assertTrue(p.eval_on_selector("#trackingDetail", "e=>e.scrollWidth===e.clientWidth"))
            editor.locator('button[type="submit"]').click()
            self.assertTrue(p.eval_on_selector("#agreementConfirm", "e=>e.scrollWidth===e.clientWidth"))
            p.locator("#agreementCancel").click()
            p.locator('#trackingDetail [command="close"]').click()
        self.assertFalse(self.calls)

    def test_first_only_without_time_untrusted_or_missing_sources(self):
        self.render()
        editor = self.open_editor()
        editor.locator('[name="weekday"]').select_option("")
        editor.locator('[name="timing"]').select_option("day")
        editor.locator('[name="timezone"]').fill("")
        editor.locator('[name="post_numbers"][value="12"]').uncheck()
        editor.locator('button[type="submit"]').click()
        self.assertFalse(self.p.locator("#agreementConfirm").is_visible())
        editor.locator('[name="first_due"]').fill("2024-03-09")
        editor.locator('button[type="submit"]').click()
        self.save("手工核对")
        self.assertEqual(self.calls[0]["values"], dict(weekday="", timing="day", time="", timezone="",
                                                     first_due="2024-03-09", post_numbers=[]))
        self.assertIn("时区未注明", editor.inner_text())
        self.assertNotIn("00:00", editor.inner_text())

    def test_readonly_full_card_and_bounded_layout(self):
        p = self.p
        for width, role in ((390, "viewer"), (1920, "approver")):
            p.set_viewport_size(dict(width=width, height=820))
            data = self.preview(False)
            data["projects"][0]["update_agreement"] = public_agreement()
            self.render(role, data)
            editor = self.open_editor()
            self.assertEqual(p.locator(".tracking-weekday, .agreement-editor, #trackingAgreement button").count(), 0)
            for value in ("原时区", "WAT", "每周日 05:00", "2026-12-19（当地）", "只读模拟", "不自动发送",
                          "2026-12-27 05:00", "2027-01-03 05:00", "宽限 7 天", "2026-12-26", "2026-12-21"):
                self.assertIn(value, editor.inner_text())
            self.assertTrue(p.eval_on_selector("#trackingDetail", "e=>e.scrollWidth===e.clientWidth"))
            p.locator('#trackingDetail [command="close"]').click()
        self.assertFalse(self.calls)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_minutes_render_only_safe_talk_floors_and_hide_superseded_dates(self):
        data = public_agreement()
        data["evidence"].append(dict(post_number="2/999", summary="<img src=x>", label="<script>"))
        self.p.evaluate("""agreement=>{
          const info={due_date:'obsolete-due',last_update:'obsolete-last',start_date:'2024-01-01'};
          document.body.replaceChildren(MinutesTable.reviewCard({...info,update_agreement:agreement},'701'),
                                        MinutesTable.reviewCard(info,'702'));
        }""", data)
        cards = self.p.locator(".execution-card")
        first, second = cards.nth(0), cards.nth(1)
        self.assertEqual(first.locator(".agreement-evidence a").count(), 1)
        self.assertEqual(first.locator(".agreement-evidence a").get_attribute("href"),
                         "https://talk.nervos.org/t/701/12")
        self.assertEqual(first.locator("img,script").count(), 0)
        self.assertIn("<img src=x>", first.inner_text())
        self.assertIn("2024-01-01", first.text_content())
        self.assertNotIn("obsolete", first.text_content())
        self.assertIn("obsolete-due", second.text_content())
        self.assertIn("obsolete-last", second.text_content())
        self.assertEqual(second.locator(".update-agreement").count(), 0)

    def test_live_update_ignores_stale_opinions_and_keeps_unsaved_ballot(self):
        self.render()
        p = self.p
        p.evaluate("""agreement=>{
          api=()=>new Promise(resolve=>window.reply=resolve);
          showMiDetail({post_id:'701', title:'Project', execution:{update_agreement:agreement}},
                       '进行中');
          MinutesTable.refreshAgreement(miDetailBody,{...agreement,original:'最新约定'},'701');
          reply({bucket:'in_progress',number:1,items:[],votes:{},username:'member',
                 execution:{update_agreement:{...agreement,original:'旧意见返回'}}});
        }""", public_agreement())
        detail = p.locator("#miDetailBody")
        self.assertIn("最新约定", detail.text_content())
        self.assertNotIn("旧意见返回", detail.text_content())
        self.assertEqual(detail.locator(".update-agreement").count(), 1)
        p.evaluate("""agreement=>{
          miDetailBody.querySelector('textarea').value='未提交';
          miDetailBody.querySelector('.execution-card details').open=true;
          MinutesTable.refreshAgreement(miDetailBody,{...agreement,original:'新值'},'701');
          MinutesTable.refreshAgreement(miDetailBody,{...agreement,original:'其他项目'},'702');
        }""", public_agreement())
        self.assertEqual(detail.locator("textarea").input_value(), "未提交")
        self.assertTrue(detail.locator(".execution-card details").get_attribute("open") is not None)
        self.assertIn("新值", detail.text_content())
        self.assertNotIn("其他项目", detail.text_content())


if __name__ == "__main__":
    unittest.main()
