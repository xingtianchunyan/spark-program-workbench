"""Exercise the public draft route with a real review queue and offline model replies."""
from pathlib import Path
import unittest
from unittest.mock import patch

import test_meeting_draft_api as api
from spark_web import liaison_corpus, role_reply_templates


# The public project and the duplicate sentence reproduce the regression. The
# account, meeting, reply excerpts and supporting materials are test fixtures.
TITLE = "Spark Program | Sigsheet: a unified standard for signing CKB multisig transactions"
ECHO = "We have reviewed your application and have decided not to move forward with it at this stage."
REASON = "The scope is too large for a Spark grant."
REFERRAL = "We suggest you consider applying to the Community Fund DAO."


class DecisionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.app = api.MeetingDraftApiTests()
        self.app.setUp()
        self.addCleanup(self.app.tearDown)
        legacy = api.server.legacy
        self.enterContext(patch.object(liaison_corpus.config, "DATA_DIR", Path(self.app.tmp.name)))
        self.enterContext(patch.object(legacy.project_tracking, "stage_history", return_value=[]))
        self.enterContext(patch.object(legacy.project_tracking, "load", return_value={}))
        self.posts = [
            dict(post_number=1, username="alice", cooked="A standard for signing multisig transactions."),
            dict(post_number=2, username="xingtianchunyan",
                 cooked="Your proposal remains Pending. What would wallet users be able to do?"),
            dict(post_number=3, username="alice", cooked="We plan to revise the proposal around a wallet."),
            dict(post_number=4, username="alice",
                 cooked="Here is our revised proposal. It builds Ringi, a multisig wallet."),
        ]
        self.topic = dict(id=101, title=TITLE, tags=["Pending"], post_stream=dict(posts=self.posts))
        self.enterContext(patch.object(legacy, "fetch_topic", return_value=self.topic))
        self.resolution = dict(project="Sigsheet", decision="拒绝", note="范围太大。",
                               main_post_url="https://talk.nervos.org/t/sigsheet/101")
        self.app.meeting["resolutions"] = [self.resolution]

    def draft(self, output, *, single=False):
        if single:
            payload = dict(topic_id="101", template=role_reply_templates.AUTO_TEMPLATE, meeting_id="m1")
        else:
            row, = self.app.plan()["items"]
            self.assertTrue(row["selected"], row)
            payload = self.app.draft_payload(row)
        with patch.object(self.app.tracker, "call_ai_api", return_value=(output, None)) as ai:
            result = self.app.call("/api/ai/draft", dict(payload, knowledge_mode="off"))
        ai.assert_called_once()
        return result

    def read(self, draft_id):
        status, document = self.app.call(f"/api/drafts/item?id={draft_id}&proposal=0")
        self.assertEqual(status, 200, document)
        return document

    def test_follow_up_on_submitted_revision_keeps_authorized_advice_once(self):
        self.resolution["note"] += "建议考虑向 Community Fund DAO 申请。"
        output = (f"{ECHO} {REASON} {REFERRAL}\n\n"
                  "We also acknowledge your plan to revise the proposal around a multisig wallet.")
        for single in (True, False):
            with self.subTest(single=single):
                status, result = self.draft(output, single=single)
                self.assertEqual(status, 200, result)
                doc = self.read(result["draft_id"])
                text = doc["draft_content"]
                self.assertEqual(text, result["content"])
                self.assertIn("Ringi", result["prompt"])
                self.assertIn("Thank you for revising", text)
                self.assertEqual(text.count("regrets to reject the Sigsheet proposal"), 1)
                self.assertNotRegex(text, r"move forward|plan to revise|\[\[|Thank you for your reply")
                self.assertEqual(text.count(REASON), 1)
                self.assertEqual(text.count(REFERRAL), 1)
                self.assertEqual(text.count("Best,\nxingtian"), 1)
                self.assertEqual(doc["basis"]["resolution"], self.resolution)

    def test_mixed_script_referral_is_linked_to_minutes_and_survives_edit(self):
        self.resolution.update(project="Example", note="项目规模过大，建议去Community Fund DAO 申请")
        self.topic["title"] = "Spark Program | Example"
        plain = f"{ECHO} {REASON}\n\n{REFERRAL}"
        structured = f"[[reason]] {REASON}\n[[basis:N1]]\n\n[[suggestion]] {REFERRAL}\n[[basis:F]]"
        for single, output in ((False, plain), (True, structured)):
            with self.subTest(single=single):
                status, result = self.draft(output, single=single)
                self.assertEqual(status, 200, result)
                doc = self.read(result["draft_id"])
                text = doc["draft_content"]
                self.assertEqual(text.count("regrets to reject the Example proposal"), 1)
                self.assertNotIn(ECHO, text)
                self.assertEqual(text.count(REFERRAL), 1)
                evidence = doc["basis"]["paragraph_evidence"]
                links = {p["text"]: p["source_ids"] for p in evidence["paragraphs"]}
                self.assertEqual(links[REFERRAL], ["N1"])
                self.assertEqual(evidence["sources"]["N1"]["text"], self.resolution["note"])
                edited = text.replace("too large", "too broad")
                self.assertNotEqual(text, edited)
                status, saved = self.app.call("/api/drafts/edit", dict(
                    id=doc["id"], revision=doc["revision"], content=edited))
                self.assertEqual(status, 200, saved)
                latest = self.read(doc["id"])
                self.assertEqual(latest["draft_content"], edited)
                self.assertEqual(latest["basis"]["resolution"], self.resolution)

    def test_reason_and_reply_citations_survive_removal_and_manual_save(self):
        fact = "The revision describes a multisig wallet called Ringi."
        for paragraph in ("**We have decided not to proceed with your proposal.** " + REASON,
                          "We cannot fund this proposal because the scope is too large for a Spark grant."):
            with self.subTest(paragraph=paragraph):
                output = f"{paragraph}\n[[basis:D,N1]]\n\n{fact}\n[[basis:F]]"
                status, result = self.draft(output)
                self.assertEqual(status, 200, result)
                doc = self.read(result["draft_id"])
                basis = doc["basis"]
                decision = basis["draft_context"]["fixed_decision"]
                text = doc["draft_content"]
                self.assertEqual(text.count(decision), 1)
                self.assertNotRegex(text, r"not to proceed|cannot fund|\[\[")
                evidence = basis["paragraph_evidence"]
                links = {p["text"]: p["source_ids"] for p in evidence["paragraphs"]}
                self.assertEqual(links[decision], ["D"])
                self.assertEqual(links[REASON], ["N1"])
                self.assertEqual(links[fact], ["F"])
                self.assertTrue(evidence["sources"]["F"]["url"].endswith("/101/4"))
                edited = text.replace("too large", "too broad")
                self.assertNotEqual(text, edited)
                status, saved = self.app.call("/api/drafts/edit", dict(
                    id=doc["id"], revision=doc["revision"], content=edited))
                self.assertEqual(status, 200, saved)
                updated = self.read(doc["id"])
                self.assertEqual(updated["draft_content"], edited)
                self.assertEqual(updated["basis"]["resolution"], self.resolution)
                self.assertEqual(updated["basis"]["draft_context"]["fixed_decision"], decision)
                status, _ = self.app.call("/api/drafts/edit", dict(
                    id=doc["id"], revision=doc["revision"], content=text))
                self.assertEqual(status, 409)
                self.assertEqual(self.read(doc["id"])["draft_content"], edited)

    def test_structured_generation_needs_committee_evidence(self):
        self.posts[-1]["cooked"] = "Here is our revised proposal. It builds Ringi, a multisig wallet."
        status, result = self.draft(f"[[reason]] {REASON}\n[[basis:F]]")
        self.assertEqual(status, 400, result)
        self.assertEqual(self.app.store.review_drafts(), [])
        status, result = self.draft(f"[[reason]] {REASON}\n[[basis:N1]]")
        self.assertEqual(status, 200, result)
        self.assertNotIn("先交代决定", result["prompt"])
        self.assertNotIn("- D 会议决议", result["prompt"])
        self.assertIn("Ringi", result["content"])
        self.assertNotIn("[[", result["content"])
        doc = self.read(result["draft_id"])
        fixed = doc["basis"]["draft_context"]["fixed_decision"]
        edited = result["content"].replace(fixed, "We have decided not to fund your proposal.")
        status, saved = self.app.call("/api/drafts/edit", dict(id=doc["id"], revision=doc["revision"], content=edited))
        self.assertEqual(status, 200, saved)
        latest = self.read(doc["id"])
        self.assertEqual(latest["draft_content"], edited)
        self.assertEqual(latest["basis"]["resolution"], doc["basis"]["resolution"])
        self.assertEqual(latest["basis"]["paragraph_evidence"]["paragraphs"][0],
                         {"text": "We have decided not to fund your proposal.", "source_ids": ["D"]})

    def test_repeated_pending_keeps_question_and_one_status(self):
        self.resolution.update(decision="待定", note="请说明参与测试的签名人。")
        question = "Which signers will take part in the test?"
        output = f"The application remains **Pending**. {question}\n[[basis:N1]]"
        status, result = self.draft(output)
        self.assertEqual(status, 200, result)
        doc = self.read(result["draft_id"])
        self.assertIn("Your proposal remains **Pending**.", doc["draft_content"])
        self.assertEqual(doc["draft_content"].lower().count("pending"), 1)
        self.assertEqual(doc["draft_content"].count(question), 1)
        self.assertIn(dict(text=question, source_ids=["N1"]), doc["basis"]["paragraph_evidence"]["paragraphs"])

    def test_milestone_clarification_keeps_the_request_without_rejecting_the_project(self):
        self.topic["tags"] = ["In-Progress"]
        self.posts[-1]["cooked"] = "M2 is ready for review."
        self.resolution.update(decision="待补充说明", weekly_phase="in_progress", review_scene="milestone",
                               milestone_id="M2", request_floor="4", request_summary="提交阶段成果",
                               note="还未看到签名演示。", follow_up="请补充实际签名的演示。")
        question = "Could you share the signing demo?"
        output = f"The milestone review is still pending.\n[[basis:D]]\n\n{question}\n[[basis:T1]]"
        status, result = self.draft(output)
        self.assertEqual(status, 200, result)
        doc = self.read(result["draft_id"])
        self.assertEqual(doc["draft_content"].count("M2 review"), 1)
        self.assertNotRegex(doc["draft_content"].lower(), r"pending|reject|approved")
        self.assertIn(dict(text=question, source_ids=["T1"]), doc["basis"]["paragraph_evidence"]["paragraphs"])
        status, error = self.draft(f"We've approved M2.\n[[basis:D]]\n\n{question}\n[[basis:T1]]")
        self.assertEqual(status, 400, error)
        self.assertEqual(self.read(doc["id"]), doc)

    def test_conflicts_or_empty_reasons_never_replace_existing_review(self):
        status, result = self.draft(REASON + "\n[[basis:N1]]")
        self.assertEqual(status, 200, result)
        before = self.read(result["draft_id"])
        for bad in (ECHO, "We have decided to move forward with your proposal. " + REASON,
                    "[[decision]] We have approved your application.\n[[basis:D]]\n\n" + REASON):
            with self.subTest(output=bad):
                status, result = self.draft(bad)
                self.assertEqual(status, 400, result)
                self.assertIn("待核对", result["error"])
                self.assertEqual(self.read(before["id"]), before)
                self.assertEqual(len(self.app.store.review_drafts()), 1)

    def test_applicant_cannot_authorize_a_committee_referral(self):
        self.posts[-1]["cooked"] = "Here is our revised proposal. We are also considering the Community Fund DAO."
        status, result = self.draft(f"{REASON} {REFERRAL}\n[[basis:F,N1]]")
        if status == 400:
            self.assertIn("待核对", result["error"])
            self.assertEqual(self.app.store.review_drafts(), [])
        else:
            self.assertEqual(status, 200, result)
            doc = self.read(result["draft_id"])
            self.assertIn(REASON, doc["draft_content"])
            self.assertNotIn("Community Fund DAO", doc["draft_content"])
