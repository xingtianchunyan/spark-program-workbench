"""Offline checks of the actual prompt, reply assembly and evidence map."""
import unittest

from spark_web import committee_writing, draft_templates, review_basis


def draft(note, *, mode="edit"):
    user = "hanssen"
    material, writing = committee_writing.prepare(
        {"items": [{"username": user, "decision": "拒绝", "note": note}], "votes": {"拒绝": 1}},
        "拒绝", {"writing_mode": mode}, {"account": user},
        {"id": user, "decision_position": "last"}, "")
    context = {"kind": "reply", "writing": writing}
    plan = dict(draft_context=context, draft_basis={"draft_context": context},
                proposal_rejection=draft_templates.proposal_rejection_lines("Example"),
                rejection_reasons_only=True, is_pre_review=False, opinion_material=material,
                writing=writing, opening="", signature="", ending="")
    return plan, review_basis.generation_sources(plan)


class EditFidelityTests(unittest.TestCase):
    def test_one_legacy_citation_cannot_disguise_a_summary(self):
        plan, sources = draft("感谢你提交了初步样例。\n\n我们认可设计方向，不过已有同类实现。\n\n"
                              "目前仅有示例 A，尚未验证实际需求。\n\n鼓励向原有仓库贡献测试。", mode="auto")
        self.assertEqual(plan["writing"]["mode"], "edit")
        result = review_basis.finish_draft(plan, "[[reason]] Demand remains unverified.\n[[basis:C1]]", sources)
        self.assertIn("Demand remains", result)
        self.assertIn("C1", plan["draft_basis"]["paragraph_evidence"]["sources"])
        self.assertIn("压缩", str(plan["writing"]["warnings"]))
        self.assertIn("逐段", str(plan["writing"]["warnings"]))

    def test_public_segments_can_be_reordered_merged_and_split(self):
        plan, sources = draft("1. 只有示例 A 覆盖了 3 个环境。\n2. 尚未验证真实需求。\n"
                              "3. 尚未验证真实需求。\n\n建议向上游贡献测试。\n内部备注：保密")
        prompt = review_basis.annotate_prompt("test", sources)
        self.assertIn("C1P1", prompt)
        self.assertNotIn("保密", str(sources) + prompt)
        result = review_basis.finish_draft(
            plan, "[[reason]] Demand has not been verified. Only example A covers 3 environments.\n"
            "[[basis:C1P2,C1P1]]\n\n[[suggestion]] Consider upstream contributions.\n[[basis:C1P3]]\n\n"
            "[[suggestion]] Tests could be useful there.\n[[basis:C1P3]]", sources)
        self.assertNotIn("[[", result)
        self.assertFalse(any("底稿" in w for w in plan["writing"]["warnings"]))
        evidence = plan["draft_basis"]["paragraph_evidence"]
        self.assertEqual(evidence["paragraphs"][1]["source_ids"], ["C1P2", "C1P1"])
        self.assertIn("3 个环境", evidence["sources"]["C1P1"]["text"])
        self.assertEqual(evidence["paragraphs"][0]["source_ids"], ["C1"])

    def test_missing_key_details_and_unmapped_paragraph_are_reported(self):
        plan, sources = draft("示例 B 中的 RPC 延迟为 140 ms。\n\n需求尚未验证。\n\n维护成本偏高。")
        review_basis.finish_draft(plan, "[[reason]] Latency was 40 ms.\n[[basis:C1P1]]\n\n"
                                  "[[reason]] Demand was verified.\n[[basis:C1P2]]", sources)
        warnings = str(plan["writing"]["warnings"])
        for detail in ("C1P1", "140", "RPC", "B", "C1P2", "否定", "C1P3", "遗漏"):
            self.assertIn(detail, warnings)

    def test_a_single_sentence_with_every_id_still_needs_review(self):
        plan, sources = draft("已有类似实现。\n\n真实需求没有验证。\n\n本轮维护成本仍高。")
        review_basis.finish_draft(plan, "[[reason]] Demand was not verified.\n[[basis:C1P1,C1P2,C1P3]]", sources)
        self.assertIn("压缩", str(plan["writing"]["warnings"]))

    def test_legacy_evidence_can_flag_a_lost_example_without_guessing_the_mapping(self):
        plan, sources = draft("目前仅有示例 A。\n需求尚未验证。")
        review_basis.finish_draft(plan, "[[reason]] Demand was verified in a test.\n[[basis:C1]]", sources)
        warnings = str(plan["writing"]["warnings"])
        for detail in ("例子", "否定", "限定"):
            self.assertIn(detail, warnings)
        self.assertEqual(set(plan["draft_basis"]["paragraph_evidence"]["sources"]), {"C1"})

    def test_decimals_and_grouped_numbers_are_not_list_labels(self):
        for sample, expected in (("1.5% 的请求超过 1,200 ms。", "1.5% of requests exceed 1200 ms."),
                                 ("例如空输入仍缺少验证。", "For example, validation of empty input is missing.")):
            with self.subTest(sample=sample):
                plan, sources = draft("Hi @alice,\n" + sample + "\nBest regards,")
                self.assertEqual(sources["C1P1"]["text"], sample)
                self.assertNotIn("C1P2", sources)
                review_basis.finish_draft(plan, f"[[reason]] {expected}\n[[basis:C1P1]]", sources)
                self.assertEqual(plan["writing"]["warnings"], [])

    def test_other_modes_keep_their_existing_sources_and_prompt(self):
        for mode in ("brief", "compose"):
            plan, sources = draft("先比较维护成本。\n\n建议贡献到上游。", mode=mode)
            self.assertEqual(list(sources), ["C1"])
            self.assertNotIn("逐段", review_basis.annotate_prompt("test", sources))
            review_basis.finish_draft(plan, "[[reason]] Costs matter.\n[[basis:C1]]", sources)
            self.assertEqual(plan["writing"]["warnings"], [])
