from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from spark_web import legacy, meeting_drafts


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self):
        return json.dumps({"nervos-network": {"usd": 0.01}}).encode("utf-8")


class LegacyDraftTests(unittest.TestCase):
    def test_edit_minutes_without_replacing_archived_data(self):
        historical = dict(meet_link="https://meet.google.com/example", transcript="原始记录",
                          talk_topic_url="https://talk.nervos.org/t/11308", ai_summary="旧摘要")
        with tempfile.TemporaryDirectory() as temp, patch.object(legacy, "DATA_PATH", Path(temp) / "data.json"):
            old = legacy.new_meeting(dict(title="原始会议", **historical))
            new = legacy.new_meeting(dict(title="本周会议"))
            self.assertTrue(historical.keys().isdisjoint(new))
            fields = dict(date="2026-12-15", title="修订纪要",
                          resolutions=[{"project": "CellCat", "decision": "有条件通过"}])
            legacy.update_meeting(old["id"], fields)
            revised, fresh = legacy.load_data()["meetings"]
            self.assertEqual(revised, dict(old, **fields, **historical))
            self.assertEqual(fresh, new)

    def setUp(self):
        legacy._CKBRATE_CACHE = (0.0, None, None)

    def tearDown(self):
        legacy._CKBRATE_CACHE = (0.0, None, None)

    @patch("urllib.request.urlopen", return_value=_Response())
    def test_ckb_rate_initializes_and_reuses_global_cache(self, urlopen):
        self.assertEqual(legacy.get_ckb_usd_rate(), (0.01, 100.0))
        self.assertEqual(legacy.get_ckb_usd_rate(), (0.01, 100.0))
        self.assertEqual(urlopen.call_count, 1)

    def test_same_title_topics_remain_distinct_by_topic_id(self):
        first = legacy.topic_id_from_url("https://talk.nervos.org/t/corven/10001")
        second = legacy.topic_id_from_url("https://talk.nervos.org/t/corven/20002")
        self.assertEqual(first, "10001")
        self.assertEqual(second, "20002")
        self.assertNotEqual(first, second)

    def test_partial_thread_does_not_treat_reply_author_as_applicant(self):
        topic = {"details": {"created_by": {"username": "alice"}}, "post_stream": {"posts": [
            {"post_number": 3, "username": "Hanssen", "cooked": "Committee reply."}]}}
        parsed = legacy.parse_post_from_topic(topic)
        self.assertEqual(parsed["author"], "alice")
        self.assertEqual(parsed["content"], "")

    def test_timeline_includes_category_only_classified_posts(self):
        light = {"id": 11062, "title": "Spark Program | Light dApp Kit",
                 "url": "https://talk.nervos.org/t/light/11062", "created_at": "2026-10-28"}
        board = {"all_posts": {}, "classified": {"spark_program": {"pre_review": [light]}}}
        self.assertEqual([post["id"] for post in legacy.timeline(board)], [11062])

    def test_meeting_items_use_untagged_pre_review_bucket_without_repeating_decided_topics(self):
        def post(topic_id):
            return {"id": topic_id, "title": f"Proposal {topic_id}",
                    "url": f"https://talk.nervos.org/t/{topic_id}", "tags": []}

        board = {"classified": {
            "pending": [post(102)],
            "rejection": [post(103)],
            "spark_program": {"pre_review": [post(101), post("102"), post(103), post(104)],
                              "non_proposal": [post(105)], "official": [post(106)]},
        }}

        def posts(topic_id):
            result = [{"post_number": 1, "username": "builder", "cooked": "<p>Proposal details</p>"}]
            if topic_id == "104":
                result.append({"post_number": 2, "username": "Hanssen", "cooked": "<p>Committee reply</p>"})
            return result

        with (patch.object(legacy, "_MEETING_ITEMS", {}),
              patch.object(legacy, "load_cache", return_value=board),
              patch.object(legacy, "fetch_topic_posts", side_effect=posts) as fetch):
            items = legacy.meeting_items_refresh()["items"]
        self.assertEqual([item["post_id"] for item in items["pre_review"]], [101])
        self.assertEqual([item["post_id"] for item in items["pending"]], [102])
        self.assertEqual([call.args[0] for call in fetch.call_args_list], ["102", "101", "104"])

    def test_whitelist_cache_retains_target_for_related_posts(self):
        post = {"id": 10101, "author": "builder", "tags": [], "title": "开发心得"}
        board = {"all_posts": {"spark": [post]}, "classified": {"submitted": [post], "spark_program": {}}}
        result = legacy.apply_whitelist(board, {"10101": "completion"})
        self.assertEqual(result["board_whitelist"]["10101"], "completion")
        self.assertEqual(result["classified"]["completion"][0]["id"], 10101)

    def test_project_name_matching_handles_spacing_and_alias_words(self):
        posts = [
            {"id": 11079, "title": "Spark Program | TapFiber: Fiber Payment Intent",
             "url": "https://talk.nervos.org/t/tapfiber/11079"},
            {"id": 11041, "title": "Spark Program | MeterNet: Pay-per-MB Wi-Fi Hotspots Metered by Fiber Payments",
             "url": "https://talk.nervos.org/t/meternet/11041"},
            {"id": 11062, "title": "Spark Program | Light dApp Kit",
             "url": "https://talk.nervos.org/t/light/11062"},
        ]
        board = {"all_posts": {}, "classified": {"pending": posts, "spark_program": {}}}
        with patch.object(legacy, "load_cache", return_value=board):
            self.assertTrue(legacy.find_post_by_project_name("Tap Fiber").endswith("/11079"))
            self.assertTrue(legacy.find_post_by_project_name("Fiber WiFi").endswith("/11041"))
            self.assertTrue(legacy.find_post_by_project_name("Light DApp Kit").endswith("/11062"))


class TemplateEditTests(unittest.TestCase):
    def test_add_edit_and_rename_preserve_unrelated_templates(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(legacy, "DATA_PATH", Path(directory) / "data.json"), \
             patch.object(legacy, "tracker_module", return_value=SimpleNamespace(TEMPLATES={
                 "内置": {"desc": "原说明", "template": "原文"}})):
            legacy.save_template("内置", "内置", "改说明", "改文")
            self.assertEqual(legacy.merged_templates()["内置"]["desc"], "改说明")
            legacy.save_template("新模板", "", "新说明", "新正文")
            legacy.save_template("重命名", "新模板", "新说明", "新正文")
            self.assertEqual(legacy.merged_templates()["内置"]["template"], "改文")
            self.assertEqual(legacy.merged_templates()["重命名"]["template"], "新正文")
            self.assertNotIn("新模板", legacy.merged_templates())
            with self.assertRaisesRegex(ValueError, "已存在"):
                legacy.save_template("内置", "", "", "覆盖")
            with self.assertRaisesRegex(ValueError, "不能为空"):
                legacy.save_template("无内容", "", "", " ")


    def test_structured_template_persists_across_rename_and_legacy_reads(self):
        structure = {"kind": "reply", "opening": "zh", "knowledge": "off",
                     "sections": {"decision": "按单项决议", "closing": "行天"}}
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(legacy, "DATA_PATH", Path(directory) / "data.json"):
            legacy.save_template("分段模板", "", "", "", structure)
            saved = legacy.merged_templates()["分段模板"]
            self.assertEqual(saved["structure"], structure)
            self.assertIn("按单项决议", saved["template"])
            legacy.save_template("新名字", "分段模板", "", saved["template"])
            self.assertEqual(legacy.merged_templates()["新名字"]["structure"], structure)
            with self.assertRaisesRegex(ValueError, "无效"):
                legacy.save_template("错误", "", "", "正文", {**structure, "knowledge": "anything"})


class MeetingResolutionPromptTests(unittest.TestCase):
    def setUp(self):
        self.meeting = {"id": "m1", "date": "2026-11-27", "title": "委员会会议", "resolutions": [
            {"project": "Alpha", "decision": "通过", "round": "R1", "budget": "500",
             "note": "ALPHA_ONLY_REASON", "main_post_url": "https://talk.nervos.org/t/alpha/101"},
            {"project": "Beta", "decision": "拒绝", "round": "", "budget": "",
             "note": "BETA_PRIVATE_POSITION", "main_post_url": "https://talk.nervos.org/t/beta/202"},
        ]}
        self.tracker = SimpleNamespace(
            TEMPLATES={"Approved (通过通知)": {"desc": "通过", "template": "Decision: [本次决议]"}},
            PHRASING_SECTION_MAP={}, PHRASING_DEFAULT_SECTIONS=[],
            ZZ_SECTION_MAP={}, ZZ_DEFAULT_SECTIONS=[],
            retrieve_knowledge_context=lambda *args, **kwargs: "",
            route_phrasing_sections=lambda *args, **kwargs: "",
        )

    def draft_plan(self, **changes):
        payload = {"template": "Approved (通过通知)",
                   "topic_url": "https://talk.nervos.org/t/alpha/101", "meeting_id": "m1",
                   "resolution_index": 0, "match_reason": "测试：唯一主帖", **changes}
        if payload.get("resolution_index") is None:
            payload.pop("resolution_index", None)
            payload.pop("resolution_fingerprint", None)
        elif "resolution_fingerprint" not in payload:
            payload["resolution_fingerprint"] = meeting_drafts.resolution_fingerprint(
                "m1", 0, self.meeting["resolutions"][0])
        data = {"meetings": [self.meeting], "characters": [], "reply_tone_knowledge": ""}
        with patch.object(legacy, "load_data", return_value=data), \
             patch.object(legacy, "ai_settings", return_value={"provider": "kimi", "model": "test"}), \
             patch.object(legacy, "topic_text", return_value={"id": "101"}), \
             patch.object(legacy, "fetch_topic", return_value={"id": 101, "tags": ["Pending"]}), \
             patch.object(legacy, "parse_post_from_topic", return_value={
                 "title": "Alpha", "author": "alice", "full_url": "https://talk.nervos.org/t/alpha/101",
                 "content": "existing facts", "budget_amount": 500}), \
             patch.object(legacy, "tracker_module", return_value=self.tracker), \
             patch.object(legacy, "get_ckb_usd_rate", return_value=(None, None)):
            with self.assertRaises(legacy.approval_notice.ConfirmTerms) as preview:
                legacy.ai_draft_plan(payload)
            terms = preview.exception.details
            terms.update(rate="0.001",scope="以本轮决议为准 " + self.meeting["resolutions"][0]["note"])
            return legacy.ai_draft_plan(dict(payload,approval_terms=terms))

    def test_batch_prompt_contains_only_selected_resolution_and_basis(self):
        plan = self.draft_plan()
        prompt = plan["stages"][0]["prompt"]
        self.assertIn("ALPHA_ONLY_REASON", prompt)
        self.assertNotIn("BETA_PRIVATE_POSITION", prompt)
        self.assertEqual(plan["resolution_index"], 0)
        self.assertEqual(plan["draft_basis"]["resolution"]["note"], "ALPHA_ONLY_REASON")
        self.assertEqual(plan["draft_basis"]["current_tags"], ["Pending"])
        self.assertEqual(plan["draft_basis"]["match_reason"], "测试：唯一主帖")

    def test_stale_fingerprint_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "指纹"):
            self.draft_plan(resolution_fingerprint="stale")

    def test_manual_meeting_link_requires_one_unique_topic_resolution(self):
        plan = self.draft_plan(resolution_index=None, resolution_fingerprint=None)
        self.assertEqual(plan["resolution_index"], 0)
        self.meeting["resolutions"].append(dict(self.meeting["resolutions"][1],
                                                main_post_url="https://talk.nervos.org/t/alpha-copy/101"))
        with self.assertRaisesRegex(ValueError, "唯一"):
            self.draft_plan(resolution_index=None, resolution_fingerprint=None)

    def test_concise_template_is_always_available(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(legacy, "DATA_PATH", Path(directory) / "missing.json"), \
             patch.object(legacy, "tracker_module", return_value=SimpleNamespace(TEMPLATES={})):
            templates = legacy.merged_templates()
        self.assertIn("简洁决议通知", templates)
        self.assertIn("Decision: [本次决议]", templates["简洁决议通知"]["template"])

    def test_standard_prompt_forbids_free_form_committee_opinions(self):
        with patch.object(legacy, "get_ckb_usd_rate", return_value=(None, None)):
            prompt = legacy._standard_prompt(
                "Approved (通过通知)", "template",
                {"title": "Alpha", "author": "alice"}, resolution_info="决议: 通过")
        self.assertIn("只能忠实压缩、整理和格式化已有委员会意见", prompt)
        self.assertNotIn("最多三条", prompt)
        self.assertIn("理由或下一步没有记录时直接省略", prompt)
        self.assertNotIn("针对帖子内容，补充具体的评审意见或反馈", prompt)

if __name__ == "__main__":
    unittest.main()


class MigratedKnowledgeTests(unittest.TestCase):
    def test_volume_knowledge_and_reference_feed_the_web_pre_review_prompt(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(legacy, "_TRACKER_MODULE", None):
            data = Path(tmp)
            rules = data / "knowledge" / "spark" / "rules.md"
            rules.parent.mkdir(parents=True)
            rules.write_text("## 资金档位\nThis review guidance was loaded from the writable volume.", encoding="utf-8")
            (data / "spark_pre_review_reference.json").write_text(
                json.dumps({"main_post": "Migrated official announcement", "template_post": "Migrated official template"}),
                encoding="utf-8",
            )
            with patch.object(legacy, "DATA_DIR", data):
                self.assertEqual(legacy.knowledge_root(), rules.parent.parent)
                self.assertEqual(legacy.read_knowledge("spark/rules.md")["content"], rules.read_text(encoding="utf-8"))
                self.assertTrue(any(chunk["file"] == "spark/rules.md" for chunk in legacy.knowledge_chunks()))
                prompt = legacy._pre_review_analysis_prompt({"title": "Example"})
                self.assertIn("This review guidance was loaded from the writable volume.", prompt)
                self.assertIn("Migrated official announcement", prompt)
                self.assertIn("Migrated official template", prompt)
