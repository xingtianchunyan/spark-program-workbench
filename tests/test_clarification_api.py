"""Replay imperfect model output through the HTTP draft route and the SQLite review queue."""
import copy
from pathlib import Path
import unittest
from unittest.mock import patch

import test_meeting_draft_api as api
from spark_web import liaison_corpus


# The introductory clause mirrors the observed duplicate. The project, materials,
# notes and people in this fixture are synthetic.
MODEL_REPLY = (
    "The committee has reviewed the current state of the project and needs some clarification "
    "before it can complete the final review.\n[[basis:D]]\n\n"
    "We have identified a few issues that are affecting our assessment. First, the current state "
    "of the project is not yet suitable for the committee to help with promotion. "
    "Second, exporting takes too long, which impacts the user experience.\n[[basis:N1,V1]]\n\n"
    "Could you share a demo video?\n[[basis:T1]]\n\n"
    "We can offer feedback on the interface.\n[[basis:N1]]"
)


class ClarificationApi(unittest.TestCase):
    def setUp(self):
        self.app = api.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        self.enterContext(patch.object(liaison_corpus.config, "DATA_DIR", Path(self.app.tmp.name)))
        self.enterContext(patch.object(api.server.legacy.project_tracking, "stage_history", return_value=[]))
        self.app.meeting["resolutions"] = [dict(
            project="Alpha", decision="待补充说明", weekly_phase="in_progress", review_scene="final",
            main_post_url="https://talk.nervos.org/t/alpha/101", request_floor="8", request_summary="提交演示",
            note="委员会暂不推广当前版本。委员会可以提供界面建议。", checklist="测试时导出耗时过长。",
            follow_up="请提供演示视频。", internal_note="PRIVATE_REVIEW_NOTE",
        )]
        self.original_meeting = copy.deepcopy(self.app.meeting)
        topic = dict(id=101, title="Alpha", tags=["In-Progress"], post_stream=dict(posts=[
            dict(post_number=1, username="alice", cooked="Proposal"),
            dict(post_number=8, username="alice", cooked="Here is the updated demo."),
        ]))
        self.enterContext(patch.object(api.server.legacy, "fetch_topic", return_value=topic))
        row, = self.app.plan()["items"]
        self.assertTrue(row["selected"], row)
        self.payload = dict(self.app.draft_payload(row), knowledge_mode="off")

    def test_clarification_is_rendered_once_and_sources_survive_storage(self):
        with patch.object(self.app.tracker, "call_ai_api", return_value=(MODEL_REPLY, None)) as model:
            status, result = self.app.call("/api/ai/draft", self.payload)
        self.assertEqual(status, 200, result)
        model.assert_called_once()
        self.assertEqual(result["prompt"], model.call_args.args[2])
        status, saved = self.app.call(f"/api/drafts/item?id={result['draft_id']}&proposal=0")
        self.assertEqual(status, 200, saved)
        self.assertEqual(self.app.meeting, self.original_meeting)
        self.assertEqual(saved["title"], "Alpha")
        self.assertEqual(saved["draft_content"], result["content"])
        text = saved["draft_content"]
        context = saved["basis"]["draft_context"]
        self.assertEqual(context["draft_situation"]["recorded_decision"], "待补充说明")
        decision = context["fixed_decision"]
        self.assertNotIn("PRIVATE_REVIEW_NOTE", result["prompt"] + text)
        self.assertEqual(text.count(decision), 1)
        self.assertEqual(text.casefold().count("final review"), 1)
        self.assertNotIn("reviewed the current state", text)
        self.assertTrue(text.startswith("Hi @alice,"))
        self.assertTrue(text.endswith("Best,\nxingtian\nOn behalf of the Spark Program Committee"))
        self.assertNotIn("[[", text)
        evidence = saved["basis"]["paragraph_evidence"]
        paragraphs = evidence["paragraphs"]
        self.assertEqual([p["source_ids"] for p in paragraphs if p["text"] == decision], [["D"]])
        for keyword, source in (("export", "V1"), ("video", "T1"), ("interface", "N1"), ("promot", "N1")):
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, text.casefold())
                self.assertIn(source, evidence["sources"])
                self.assertTrue(any(keyword in p["text"].casefold() and source in p["source_ids"]
                                    and p["text"] in text for p in paragraphs))
        self.assertNotIn(decision, result["prompt"])

    def test_failed_regeneration_does_not_change_existing_review_and_success_archives_only_target(self):
        store = self.app.store
        draft, other = [store.save_review_draft(
            "101", "Alpha", self.payload["topic_url"], self.payload["template"], body,
            reply_week="2026-11-25", replace_untouched=False) for body in ("Old draft", "Other draft")]
        store.comment_on_review_draft(draft, store.review_document(draft)["revision"], 0, 3,
                                      "Keep this comment", "operator")
        before, untouched = store.review_document(draft), store.review_document(other)
        payload = dict(self.payload, target_id=draft, target_revision=before["revision"], writing_mode="compose")
        echo_only = MODEL_REPLY.split("\n\n", 1)[0]
        for invalid in ("[[review]]", echo_only):
            with self.subTest(output=invalid), patch.object(self.app.tracker, "call_ai_api",
                                                           return_value=(invalid, None)):
                status, result = self.app.call("/api/ai/draft", payload)
                self.assertEqual(status, 400, result)
                self.assertIn("待核对", result["error"])
                self.assertEqual(store.review_document(draft), before)
                self.assertEqual(store.review_document(other), untouched)
        with patch.object(self.app.tracker, "call_ai_api", return_value=(MODEL_REPLY, None)):
            status, result = self.app.call("/api/ai/draft", payload)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["draft_id"], draft)
        after = store.review_document(draft)
        self.assertEqual(after["round_number"], 2)
        self.assertEqual(after["draft_content"].casefold().count("final review"), 1)
        self.assertEqual(after["history"][0]["final"], before["draft_content"])
        self.assertEqual(after["history"][0]["comments"], before["comments"])
        with patch.object(self.app.tracker, "call_ai_api") as model:
            self.assertEqual(self.app.call("/api/ai/draft", payload)[0], 409)
            model.assert_not_called()
        self.assertEqual(store.review_document(draft), after)
        self.assertEqual(store.review_document(other), untouched)
        self.assertEqual(self.app.meeting, self.original_meeting)

    def test_manual_rewording_on_existing_draft_retains_the_decision_and_evidence(self):
        fixed = "The committee needs clarification before it can complete the final review."
        intro = "Hi @alice,\n\n"
        first = ("The committee has reviewed the current implementation and would like to see a few "
                 "improvements before completing its final review.")
        body = ("\n\n- The export process, which takes up to 10 minutes, is still too slow.\n"
                "- We encountered issues when connecting the wallet.\n"
                "- The UI/UX needs further refinement, and the committee would be very happy to help."
                "\n\nRegarding promotion, we recommend revisiting the discussion once the user experience has "
                "been further improved.\n\nBest,\nxingtian\nOn behalf of the Spark Program Committee")
        original = intro + fixed + "\n\n" + MODEL_REPLY.split("\n")[0] + body
        row = self.original_meeting["resolutions"][0]
        basis = dict(resolution=row, draft_context=dict(fixed_decision=fixed,
                     draft_situation=dict(recorded_decision="待补充说明")),
                     paragraph_evidence=dict(sources={"D": {"label":"会议决议", "text":"待补充说明"}},
                        paragraphs=[dict(text=fixed, source_ids=["D"])]))
        store = self.app.store
        draft_id = store.save_review_draft("101","Alpha",row["main_post_url"],"结项 · 待补材料", original, basis=basis)
        doc = store.review_document(draft_id, "operator")
        start = original.index("wallet")
        doc = store.comment_on_review_draft(draft_id, doc["revision"], start, start+6, "Keep", "operator")
        def save(revision, text):
            return self.app.call("/api/drafts/edit", dict(id=draft_id,revision=revision,content=text))
        for phrase in (first, first.replace("a few improvements", "some improvements")):
            edited = intro+phrase+body
            previous = doc["revision"]
            status, result = save(previous, edited)
            self.assertEqual(status, 200, result)
            doc = store.review_document(draft_id,"operator")
            self.assertEqual(doc["draft_content"], edited)
            self.assertEqual(doc["round_base"], original)
            self.assertEqual(doc["basis"]["resolution"], row)
            self.assertEqual(doc["basis"]["draft_context"]["fixed_decision"], phrase)
            self.assertEqual(doc["basis"]["paragraph_evidence"]["paragraphs"], [dict(text=phrase, source_ids=["D"])])
            self.assertEqual(doc["comments"][0]["body"], "Keep")
            self.assertEqual(save(previous, original)[0], 409)
        for invalid in ("The committee has approved completion.", "The committee has closed this project.",
                        "The final review is complete.", "The committee has paid you 200 CKB.", ""):
            self.assertEqual(save(doc["revision"], intro+invalid+body)[0],400)
            self.assertEqual(store.review_document(draft_id,"operator"), doc)

    def test_structured_response_orders_responsibilities_without_model_decision(self):
        model_text = ("[[arrangement]] We’ll hold off on promoting this version.\n[[basis:N1]]\n\n"
                      "[[offer]] We can offer feedback on the interface.\n[[basis:N1]]\n\n"
                      "[[point]] The final review is pending.\n[[basis:D]]\n\n"
                      "[[ask]] Could you send the demo video?\n[[basis:T1]]\n\n"
                      "[[point]] Exporting takes a long time. Where is the delay?\n[[basis:V1]]")
        with patch.object(self.app.tracker, "call_ai_api", return_value=(model_text, None)) as model:
            status, result = self.app.call("/api/ai/draft", self.payload)
        self.assertEqual(status, 200, result)
        model.assert_called_once()
        text = result["content"]
        self.assertEqual(text.count("final review"), 1)
        self.assertIn("Thank you for the update on Alpha!", text)
        words = ["update on Alpha", "final review", "Exporting", "Could you send", "offer feedback", "promoting"]
        positions = [text.index(w) for w in words]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("[[", text)
        self.assertNotIn("D 会议决议", result["prompt"])
        self.assertLess(result["prompt"].index("导出耗时过长"), result["prompt"].index("委员会暂不推广"))
        self.assertNotIn("needs clarification", result["prompt"])

    def test_specific_thanks_survive_and_a_pure_tagged_echo_cannot_be_saved(self):
        opening = "Thank you for sharing the updated demo."
        with patch.object(self.app.tracker, "call_ai_api", return_value=(
                opening+"\n[[basis:F]]\n\nCould you send the video?\n[[basis:T1]]", None)):
            status, result = self.app.call("/api/ai/draft", self.payload)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["content"].count("Thank you"), 1)
        self.assertIn(opening, result["content"])
        with patch.object(self.app.tracker, "call_ai_api", return_value=(
                "[[point]] The final review is still pending.\n[[basis:D]]", None)):
            self.assertEqual(self.app.call("/api/ai/draft", self.payload)[0], 400)


class MinutesReplyReplay(unittest.TestCase):
    """Public Talk windows, synthetic deliberation, four isolated logins and no provider."""
    def setUp(self):
        import json
        import os
        import test_cellcat_replay as cell
        from spark_web import server
        self.f = cell.CellCatReplay()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.app = self.f.app
        self.members = (cell.HOST, cell.ZZ, cell.HANS, cell.YIXIU)
        self.topics = {}
        self.app.meeting.update(date="2026-12-29", resolutions=[])
        self.app.data["meetings"] = [self.app.meeting]
        for name, topic, author, floor, excerpt, note in (
                ("Corven", 10807, "lestonEth", 48, "Corven IDE Spark Program Final Report",
                 "请补充：\n1. 补齐 Fiber 工具与两个模板的源码和文档。\n2. 修复切换节点的状态显示并演示。\n3. 说明额外的经费需求，附支出凭据。"),
                ("Seedsong", 10997, "Officeyutong", 21, "已修复，请检查",
                 "待核对：\n1. 请作者演示 JoyID 铸造和播放。\n2. 汇总试听情况。委员会也可以协助转发。\n3. 正式提交报告。")):
            path = os.getenv("SPARK_" + name.upper() + "_TOPIC")
            posts = (json.loads(Path(path).read_text("utf8"))["post_stream"]["posts"] if path else
                     [dict(post_number=i, username=author, cooked=body) for i, body in [(1, name), (floor, excerpt)]])
            self.assertEqual((posts[-1]["post_number"], posts[-1]["username"]), (floor, author))
            self.topics[str(topic)] = dict(id=topic, title=name, tags=["In-Progress"], post_stream=dict(posts=posts))
            self.app.meeting["resolutions"].append(dict(
                project=name, decision="待补充说明", weekly_phase="in_progress", review_scene="milestone",
                main_post_url=f"https://talk.nervos.org/t/{topic}", request_floor=str(floor),
                request_summary="核对演示", note=note+"\n内部备注：PRIVATE_SAMPLE", funding_action="defer"))
        for obj, key, fn in (
                (server.legacy, "fetch_topic", lambda k: self.topics[str(k)]),
                (server.legacy, "parse_post_from_topic", lambda t: dict(title=t["title"], content="EXCLUDED_POST",
                                                                       author=t["post_stream"]["posts"][0]["username"])),
                (server.legacy.project_tracking, "stage_history", lambda *_: []),
                (server.legacy.draft_templates, "select_knowledge", AssertionError("Unexpected retrieval")),
                (server.legacy, "_standard_prompt", AssertionError("Unexpected general prompt"))):
            self.enterContext(patch.object(obj, key, side_effect=fn))
        self.enterContext(patch.object(liaison_corpus.config, "DATA_DIR", Path(self.app.tmp.name)))

    def generate(self, index, answer, code=200):
        row = self.app.plan()["items"][index]
        with patch.object(self.app.tracker, "call_ai_api", return_value=(answer, None)) as model:
            response = self.f.call(self.members[0], "/api/ai/draft", self.app.draft_payload(row), code=code)
        model.assert_called_once()
        prompt = model.call_args.args[2]
        public = self.app.meeting["resolutions"][index]["note"].split("\n内部备注")[0]
        self.assertEqual(prompt.count(public), 1)
        self.assertNotRegex(prompt, r"PRIVATE_SAMPLE|EXCLUDED_POST|\[\[|multi-hop|已修复，请检查")
        return response

    def test_same_authority_and_materials_in_three_reviewers_views(self):
        originals = copy.deepcopy(self.app.meeting)
        for i, body in enumerate((
                "1. Please share the Fiber tool, both templates and instructions.\n"
                "2. Please fix the node switch and show a full demo.\n3. Please document the extra costs and share receipts.",
                "Could you show the JoyID mint and playback?\n\nPlease report the listening test results. "
                "We can help circulate the invitation.\n\nPlease submit the final report.")):
            result = self.generate(i, body)
            for reviewer in self.members[1:]:
                saved = self.f.call(reviewer, f"/api/drafts/item?id={result['draft_id']}&proposal=0")
                self.assertEqual(saved["draft_content"], result["content"])
                self.assertNotIn("PRIVATE_SAMPLE", saved["draft_content"])
                self.assertEqual(saved["draft_content"].count("Best,"), 1)
                evidence = saved["basis"]["paragraph_evidence"]["paragraphs"]
                self.assertEqual([p["source_ids"] for p in evidence if p["text"][:1].isdigit()],
                                 [["N2"], ["N3"], ["N4"]])
        self.assertEqual(self.app.meeting, originals)
        self.assertEqual(len(self.app.store.review_drafts()), 2)

    def test_chinese_reply_preserves_plain_text_and_uses_local_status(self):
        templates = api.server.legacy.merged_templates()
        template = self.app.plan()["items"][1]["template"]
        templates[template]["structure"]["opening"] = "zh"
        with patch.object(api.server.legacy, "merged_templates", return_value=templates):
            result = self.generate(1, "1、请演示 JoyID 铸造和播放。\n2、请汇总试听情况。委员会可以协助转发。\n3、请正式提交报告。")
        self.assertIn("用中文", result["prompt"])
        self.assertEqual(result["content"].count("评审结束前"), 1)
        self.assertIn("2. 请汇总试听情况。委员会可以协助转发。", result["content"])

    def test_translation_variation_only_warns_and_checks_do_not_expose_private_notes(self):
        self.app.meeting["resolutions"][0].update(
            note="1. 请提交 App 首次启动失败的录屏。\n2. 附带日志。",
            checklist="已复测。\n内部备注：PRIVATE_SAMPLE")
        result = self.generate(0, "Please record the initial launch failure.\n\nPlease attach the log.")
        brief = result["draft_context"]["reply_brief"]
        self.assertIn("第 1 项", brief["warnings"][0])
        self.assertNotIn("PRIVATE_SAMPLE", str(brief))
        self.assertIn("已复测。", str(brief))

    def test_incomplete_duplicate_unsupported_and_extra_requests_do_not_queue(self):
        for body in ("How would Omni Lock work?", "1. Fiber\n2. Switch\n2. Cost",
                     "1. Fiber\n2. Switch\n3. Switch",
                     "1. Fiber\n2. Switch\n3. Cost\n4. New requirement",
                     "1. Fiber\n2. Switch\n3. We can coordinate with a third party.",
                     "1. Fiber\n2. Switch\n3. Costs\n[[basis:F]]"):
            with self.subTest(body=body):
                self.assertIn("项", self.generate(0, body, 400)["error"])
        self.assertFalse(self.app.store.review_drafts())
        audit = self.app.store.query("SELECT details_json FROM audit_events WHERE action='ai_draft_failed'")
        self.assertTrue(audit)
        for row in audit:
            self.assertIn("validation", row["details_json"])
            self.assertNotIn("PRIVATE_SAMPLE", row["details_json"])
