"""End-to-end draft plans for explicit execution decisions, without network calls."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spark_web import draft_situations, legacy, meeting_agenda, meeting_drafts, review_basis
from spark_web.execution_decisions import COMBINED, INTERIM


class ExecutionDraftTests(unittest.TestCase):
    def setUp(self):
        self.topic = dict(id=101, title="Alpha", tags=["In-Progress"])
        self.post = dict(title="Alpha", content="Here is the demo.", author="alice")
        self.row = dict(project="Alpha", decision="通过评审", weekly_phase="in_progress",
                        main_post_url="https://talk.nervos.org/t/101", note="M2 交付已核实。")
        self.meeting = dict(id="m", date="2026-12-15", resolutions=[self.row])
        self.votes = meeting_agenda.opinion_snapshot("2026-12-09", [
            dict(username=u, decision="通过", note="PRIVATE_OPINION 申请人希望直接打款。")
            for u in ("hanssen", "zz_tovarishch")])
        tracker = SimpleNamespace(TEMPLATES={t: dict(template=t) for t in
                                  ("里程碑评审", "周报互动-轻柔提醒", "打款通知")})
        for key, value in {
            "load_data": dict(meetings=[self.meeting]), "tracker_module": tracker,
            "ai_settings": dict(provider="kimi", model="mock", has_key=False),
            "fetch_topic": self.topic, "parse_post_from_topic": self.post,
        }.items():
            mock = patch.object(legacy, key, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        history = patch.object(legacy.project_tracking, "load", return_value={})
        history.start()
        self.addCleanup(history.stop)

    def preview(self, **changes):
        self.row.update(changes)
        result = meeting_drafts.plan_meeting_drafts(
            self.meeting, templates=legacy.merged_templates(), topic_loader=lambda _: self.topic,
            post_matcher=self.fail, opinions_by_topic={"101": self.votes}, role_author="xingtianchunyan")
        self.assertEqual(result["total"], 1)
        return result["items"][0]

    def generate(self, **changes):
        item = self.preview(**changes)
        self.assertTrue(item["selected"], item)
        payload = dict(meeting_id="m", topic_id="101", template=item["template"], knowledge_mode="off",
                       resolution_index=0, resolution_fingerprint=item["resolution_fingerprint"])
        plan = legacy.ai_draft_plan(payload, forum_username="xingtianchunyan", committee_opinions=self.votes)
        self.assertEqual(self.votes, plan["draft_basis"]["committee_opinions"])
        self.assertEqual(self.row, plan["draft_basis"]["resolution"])
        self.assertNotIn("approval", plan["draft_context"])
        self.assertNotIn("payment", plan["draft_context"]["materials"])
        self.assertFalse(plan["proposal_rejection"])
        self.assertFalse(plan["proposal_pending"])
        self.assertNotIn("PRIVATE_OPINION", str(plan["stages"]))
        self.assertNotIn("PRIVATE_OPINION", str(review_basis.generation_sources(plan)))
        return plan

    def test_milestone_decision_never_confirms_earlier_payment_or_application(self):
        for decision, result in [("通过评审", "approved"), ("未通过评审", "rejected")]:
            with self.subTest(decision=decision):
                plan = self.generate(decision=decision, note="M2 演示记录。首笔资助已打款 20%，129,032 CKB。")
                basis = plan["draft_context"]["draft_situation"]
                self.assertEqual(basis["request"]["ids"], ["milestone"])
                self.assertEqual(basis["conclusion"]["id"], result)
                self.assertIn("里程碑", plan["template_name"])
                self.assertIn("里程碑" + decision, plan["stages"][0]["prompt"])
                self.assertIn("本项未授权拨款", plan["stages"][0]["prompt"])
                self.assertEqual(draft_situations.review_category(plan["draft_basis"], "")["id"], "milestone")
        self.assertEqual(self.preview(decision="未通过评审", note="仅供内部：缺少录像")["action"], "blocked")

    def test_approved_funding_only_and_combined_decisions(self):
        for decision, amount in [("同意拨款", "$400"), ("同意拨款", "400 USD"), (COMBINED, "40%"), (COMBINED, "400")]:
            with self.subTest(decision=decision, amount=amount):
                plan = self.generate(decision=decision, budget=amount,
                                     note="第二期。此前首笔已打款 20%。\n仅供内部：内部用语")
                self.assertEqual(len(plan["stages"]), 1)
                subjects = plan["draft_context"]["draft_situation"]["request"]["ids"]
                self.assertEqual(subjects, ["milestone", "funding"] if decision == COMBINED else ["funding"])
                self.assertIn("里程碑" if decision == COMBINED else "拨款", plan["template_name"])
                sources = review_basis.generation_sources(plan)
                prompt = review_basis.annotate_prompt(plan["stages"][0]["prompt"], sources)
                self.assertIn("本期批准拨款: " + amount, prompt)
                self.assertIn("不得声称已付款", prompt)
                self.assertNotIn("内部用语", prompt)
                if decision == COMBINED:
                    self.assertIn("同一份回复先写里程碑结论", prompt)
                else:
                    self.assertIn("不推定任何里程碑通过评审", prompt)
        for amount in ("", "0", "110%", "40% 或 80%", "500 CKB"):
            self.assertEqual(self.preview(decision=COMBINED, budget=amount, note="建议 40%")["action"], "blocked")

    def test_skip_reminder_and_changed_phase(self):
        self.assertEqual(self.preview(decision="暂无沟通", note="")["action"], "skip")
        self.assertEqual(self.generate(decision="提醒更新")["template_name"], "周报互动-轻柔提醒")
        self.topic.update(tags=["Pending"])
        self.assertEqual(self.preview(decision="通过评审")["action"], "blocked")

    def test_interim_requires_no_model_or_retrieval_and_never_exposes_disagreement(self):
        self.votes = meeting_agenda.opinion_snapshot("2026-12-09", [
            dict(username="hanssen", decision="拒绝", note="PRIVATE_OPINION"),
            dict(username="zz_tovarishch", decision="通过", note="PRIVATE_OPINION")])
        with patch.object(legacy.draft_templates, "select_knowledge", side_effect=AssertionError):
            for content, phrase in [("An update on M2", "still reviewing"), ("本周完成了 M2。", "仍在评审中")]:
                self.post["content"] = content
                plan = self.generate(decision=INTERIM, note="尚有争议，请考虑拨款 $400")
                self.assertEqual(plan["stages"], [])
                text = plan["interim_text"]
                self.assertIn("@alice", text)
                self.assertIn(phrase, text)
                self.assertNotRegex(text, r"400|分歧|争议|approved|payment|PRIVATE_OPINION")


class ExecutionImportTests(unittest.TestCase):
    def test_numbered_decisions_preserve_phase_and_scope(self):
        rows = legacy.parse_meeting_text(
            "In-progress\n1. Alpha：未通过评审，缺少 M2 视频\n2. Beta：通过评审+同意拨款 40%，M3\n"
            "3. Gamma：同意拨款 400 USD\n4. Delta：暂无沟通\n5. Omega：提醒更新\n"
            "6. Epsilon：申请打款 $100，之前已通过立项。\n7. Iota：同意拨款 50% 或 60%\n"
            "Pending\n8. Kappa：待定")["resolutions"]
        self.assertTrue(all(row["weekly_phase"] == "in_progress" for row in rows[:-1]))
        self.assertEqual([row["decision"] for row in rows],
                         ["未通过评审", COMBINED, "同意拨款", "暂无沟通", "提醒更新", "", "同意拨款", "待定"])
        self.assertEqual([row["budget"] for row in rows], ["", "40%", "400 USD", "", "", "", "", ""])
        self.assertEqual(rows[0]["note"], "缺少 M2 视频")
        self.assertEqual(rows[1]["note"], "M3")

    def test_other_import_paths_do_not_convert_negation_to_approval(self):
        for text in ("Alpha | 未通过评审 | | 缺录像", "项目：Alpha | 决议：未通过评审 | 预算： | 备注：缺录像",
                     "纪要\nAlpha 未通过评审 缺录像", "1. Alpha：未通过评审，缺录像",
                     "| Alpha | 未通过评审 | | 缺录像 |", "Alpha\t未通过评审\t\t缺录像"):
            with self.subTest(text=text):
                row = legacy.parse_meeting_text(text)["resolutions"][0]
                self.assertEqual(row["decision"], "未通过评审")
                self.assertEqual(row["note"], "缺录像")
        self.assertEqual(legacy.standardize_decision("通过评审＋同意拨款"), COMBINED)

    def test_ambiguous_amount_does_not_get_truncated(self):
        rows = legacy.parse_meeting_text("In-progress\n1. A：同意拨款 $1,000\n2. B：通过")["resolutions"]
        self.assertEqual((rows[0]["budget"], rows[0]["note"]), ("", "$1,000"))
        self.assertEqual((rows[1]["decision"], rows[1]["note"]), ("", "通过"))
