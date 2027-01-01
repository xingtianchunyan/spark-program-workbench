"""Browser, real loopback handlers and disposable settings. No calls to AI services."""
import unittest
from unittest.mock import patch

import test_ai_connections as connections
import test_personal_ai as personal
import test_unified_minutes_ui as ui
from spark_web import ai_providers, legacy, server


class AIProvidersUI(personal.PersonalFixture):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    open_settings = personal.PersonalAIUI.open_settings

    def test_personal_endpoint_key_binding_probe_and_disable(self):
        page = self.open_settings("operator")
        for field in ("#personalProvider", "#settingProvider"):
            self.assertEqual(page.locator(field + " option").evaluate_all("opts=>opts.map(o=>o.value)"),
                             [provider["id"] for provider in ai_providers.catalog()])
        page.check("#personalEnabled")
        page.select_option("#personalProvider", "gemini")
        self.assertEqual(page.input_value("#personalModel"), "")
        page.fill("#personalKey", "unsaved-fixture")
        page.select_option("#personalProvider", "custom_responses")
        self.assertEqual(page.input_value("#personalKey"), "")
        page.fill("#personalBaseUrl", "https://first.example.com/v1")
        page.fill("#personalModel", "unlisted-model")
        page.fill("#personalKey", "unsaved-fixture")
        page.fill("#personalBaseUrl", "https://second.example.com/v1")
        self.assertEqual(page.input_value("#personalKey"), "")
        self.assertTrue(page.is_disabled("#personalTest"))
        page.click("#savePersonalAI")
        page.get_by_text("须填写对应的个人 API Key", exact=False).wait_for()
        self.assertFalse(self.state("operator")["personal_ai"]["has_key"])
        page.fill("#personalKey", "fixture-member")
        prompts = []

        def accept(dialog):
            prompts.append(dialog.message)
            dialog.accept()

        page.on("dialog", accept)
        page.click("#savePersonalAI")
        page.locator("#effectiveAIStatus", has_text="unlisted-model").wait_for()
        self.assertIn("内部材料", prompts[0])
        self.assertIn("second.example.com", prompts[0])
        self.assertNotIn("fixture-member", prompts[0])
        self.assertEqual(page.input_value("#personalKey"), "")
        self.assertEqual(page.input_value("#draftModel"), "unlisted-model")
        self.assertIn("Responses", page.text_content("#weeklyAIStatus"))
        self.assertNotIn("unlisted-model", str(self.state("approver")))
        self.assertEqual(page.input_value("#settingModel"), "initial")
        page.fill("#personalModel", "different")
        self.assertTrue(page.is_disabled("#personalTest"))
        page.fill("#personalModel", "unlisted-model")
        with patch.object(ai_providers, "probe", return_value=dict(
                ok=True, provider="custom_responses", model="unlisted-model",
                scope="personal", elapsed_ms=50)) as probe:
            with page.expect_request("**/api/ai/test-connection") as request:
                page.click("#personalTest")
            page.locator("#personalTestStatus", has_text="连接成功").wait_for()
            self.assertEqual(request.value.post_data_json, {"scope": "personal"})
            probe.assert_called_once()
            self.assertEqual(probe.call_args.args[1].base_url, "https://second.example.com/v1")
            self.assertIn("可能产生费用", prompts[-1])
        page.uncheck("#personalEnabled")
        page.click("#savePersonalAI")
        page.locator("#effectiveAIStatus", has_text="共用配置").wait_for()
        self.assertTrue(page.is_disabled("#personalTest"))
        self.assertEqual(page.input_value("#draftModel"), "initial")
        saved = self.state("operator")["personal_ai"]
        self.assertFalse(saved["enabled"])
        self.assertTrue(saved["has_key"])
        self.assertEqual(saved["base_url"], "https://second.example.com/v1")

    def test_shared_custom_switch_and_single_failed_probe(self):
        page = self.open_settings("operator")
        page.select_option("#settingProvider", "custom_messages")
        page.fill("#settingBaseUrl", "https://team.example.com/v1")
        page.fill("#settingModel", "my-messages-model")
        page.fill("#settingKey", "fixture-team")
        page.on("dialog", lambda dialog: dialog.accept())
        page.click("#saveSettings")
        page.locator("#effectiveAIStatus", has_text="my-messages-model").wait_for()
        self.assertEqual(page.input_value("#settingKey"), "")
        self.assertEqual(page.input_value("#personalBaseUrl"), "")
        self.assertIn("Anthropic Messages", page.text_content("#draftAIScope"))
        with patch.object(ai_providers, "probe", side_effect=ValueError("连接超时")) as probe:
            with page.expect_request("**/api/ai/test-connection") as request:
                page.click("#settingTest")
            page.locator("#settingTestStatus", has_text="连接超时").wait_for()
            probe.assert_called_once()
            self.assertEqual(request.value.post_data_json, {"scope": "shared"})
        page.fill("#settingKey", "unsubmitted-fixture")
        page.select_option("#settingProvider", "custom")
        self.assertEqual(page.input_value("#settingKey"), "")
        self.assertEqual(page.input_value("#settingBaseUrl"), "")
        self.assertTrue(page.is_disabled("#settingTest"))
        page.select_option("#settingProvider", "kimi")
        self.assertFalse(page.is_visible("#settingBaseUrl"))
        page.fill("#settingModel", "my-other-model")
        with page.expect_request("**/api/settings/ai") as request:
            page.click("#saveSettings")
        page.locator("#effectiveAIStatus", has_text="my-other-model").wait_for()
        self.assertEqual(request.value.post_data_json, dict(provider="kimi", model="my-other-model", api_key=""))

    def test_read_only_access_and_legacy_workbench_without_catalog(self):
        viewer = self.open_settings("viewer")
        for field in ("#settingTest", "#personalTest"):
            self.assertFalse(viewer.is_visible(field))
        page = self.open_settings("operator")
        page.evaluate("() => {delete state.ai_providers;renderAISettingsAccess();renderDraftModel()}")
        self.assertFalse(page.is_visible("#settingTest"))
        self.assertFalse(page.is_visible("#personalTest"))
        self.assertEqual(page.locator("#settingProvider option").count(), 2)
        self.assertEqual(page.input_value("#draftModel"), "initial")


class WeeklyDraftUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(ui.WeeklyPage.doClassCleanups)
        ui.WeeklyPage.setUpClass()

    def test_seedsong_timeout_preserves_selection_and_ignores_single_post_model(self):
        workbench = ui.WeeklyPage()
        self.addCleanup(workbench.doCleanups)
        workbench.setUp()
        page, fixture = workbench.page, workbench.fixture
        post = connections.seedsong()
        fixture.manual["date"] = "2026-12-29"
        fixture.manual["resolutions"][1].update(
            project="Seedsong", main_post_url="https://talk.nervos.org/t/10997",
            weekly_phase="in_progress", round="5", review_scene="milestone",
            decision="待补充说明", note="请核对申请人第 21 楼的更新。")
        reply = dict(id=28690, topic_id=10997, post_number=21, username="Officeyutong",
                     created_at="2026-12-24T14:47:11.576Z", cooked=post)
        self.enterContext(patch.object(legacy, "fetch_topic", return_value=dict(
            id=10997, title="Seedsong", tags=["In-Progress"], post_stream=dict(posts=[reply]))))
        self.enterContext(patch.object(legacy, "parse_post_from_topic", return_value=dict(
            title="Seedsong", author="Officeyutong", content="一个基于 Spore DOB 的链上生成音乐原型",
            full_url="https://talk.nervos.org/t/10997")))
        page.evaluate("refreshRecords('meetings')")
        page.locator('#meetingList button[data-week="2026-12-23"]').click()
        row = workbench.row("Seedsong")
        row.locator(".wm-select").check()
        week = page.locator("#meetingList button.active").get_attribute("data-week")
        page.evaluate("() => {const m=document.querySelector('#draftModel');m.value=m.options[0].value}")
        self.assertNotEqual(page.input_value("#draftModel"), "test-model")
        with patch.object(server, "_call_ai", return_value=(None, "请求超时")) as model:
            page.click("#weeklyGenerate")
            page.locator("#weeklyMessage", has_text="失败 1 项").wait_for()
            self.assertIn("请求超时", row.inner_text())
            model.assert_called_once()
            self.assertEqual(model.call_args.args[4], "test-model")
        self.assertEqual(page.locator("#meetingList button.active").get_attribute("data-week"), week)
        self.assertTrue(row.locator(".wm-select").is_checked())
        self.assertTrue(page.is_enabled("#weeklyGenerate"))
        requests = [payload for path, payload in workbench.calls if path == ui.api.DRAFT]
        self.assertEqual(len(requests), 1)
        self.assertNotIn("provider", requests[0])
        self.assertNotIn("model", requests[0])
        self.assertEqual(fixture.store.query("SELECT * FROM review_drafts"), [])
        workbench.tearDown()
