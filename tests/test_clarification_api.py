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
