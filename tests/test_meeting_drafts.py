from __future__ import annotations

import unittest

from spark_web.meeting_drafts import (
    APPLICATION_TEMPLATES,
    SIMPLE_TEMPLATE,
    plan_meeting_drafts,
    resolution_fingerprint,
    topic_tags,
    unique_resolution_for_topic,
    validated_resolution,
)


TEMPLATE_NAMES = [
    "Approved (通过通知)", "Pending (打回待完善)", "Rejection (拒绝通知)", "关停通知",
    "周报互动-轻柔提醒", "周报互动-压力提醒", "周报互动-最后通牒",
    "结项报告模板", "预审反馈", "简洁决议通知",
]
TEMPLATES = {name: {"desc": "", "template": name} for name in TEMPLATE_NAMES}
URL = "https://talk.nervos.org/t/alpha/101"


def meeting_with(resolution):
    return {"id": "m1", "date": "2026-11-27", "title": "测试会议", "resolutions": [resolution]}


def linked_resolution(**changes):
    return {"project": "Alpha", "decision": "通过", "round": "R1", "budget": "500",
            "note": "委员会已记录理由", "main_post_url": URL, **changes}


def plan_one(resolution, **kwargs):
    options = {
        "templates": TEMPLATES,
        "topic_loader": lambda _: {"id": 101, "title": "Alpha 主帖", "tags": []},
        "post_matcher": lambda _: "",
    }
    options.update(kwargs)
    return plan_meeting_drafts(meeting_with(resolution), **options)


class MeetingDraftPlanningTests(unittest.TestCase):
    def test_execution_votes_are_not_formal_decisions_and_do_not_break_other_items(self):
        from spark_web import draft_situations, execution_scenes, meeting_agenda, meeting_drafts

        week = "2026-12-23"
        votes = {}
        for scene, decisions in execution_scenes.SCENES.items():
            for decision in decisions:
                for count in (1, 2):
                    members = ("hanssen", "zz_tovarishch")[:count]
                    snapshot = meeting_agenda.opinion_snapshot(week, [
                        dict(username=user, decision=decision, note="核对本次交付", review_scene=scene)
                        for user in members])
                    votes[str(len(votes) + 1)] = snapshot
                    with self.subTest(scene=scene, decision=decision, count=count):
                        basis = draft_situations.build(["In-Progress"], opinions=snapshot)
                        self.assertNotIn("recorded_decision", basis)
                        self.assertNotEqual(basis["request"]["ids"], ["application"])
        votes["101"] = meeting_agenda.opinion_snapshot(week, [
            dict(username=user, decision="拒绝", note="缺乏实际使用场景") for user in ("hanssen", "zz_tovarishch")])
        plan = meeting_drafts.plan_opinion_drafts(
            week, votes, templates={**TEMPLATES, APPLICATION_TEMPLATES["rejected"]: {"template": "reply"}},
            topic_loader=lambda t: {"id": t, "tags": [] if t == "101" else ["In-Progress"]},
            draft_guard=lambda *_: dict(selected=True, requires_confirmation=False, warnings=[]))
        self.assertEqual(plan["total"], len(votes))
        self.assertEqual([row["topic_id"] for row in plan["items"] if row["selected"]], ["101"])
        self.assertEqual(plan["skipped"], 1)  # Two votes explicitly request no reply.
        self.assertEqual(plan["blocked"], len(votes) - 2)

    def test_pending_topic_can_receive_approval_and_tags_are_normalized(self):
        row = plan_one(linked_resolution(), topic_loader=lambda _: {
            "id": 101, "title": "Alpha 主帖",
            "tags": ["Pending", {"name": "In-Progress", "slug": "in-progress"}, {"slug": "other"}],
        })["items"][0]
        self.assertEqual(row["template"], "Approved (通过通知)")
        self.assertEqual(row["current_tags"], ["Pending", "In-Progress", "other"])
        self.assertEqual(row["title"], "Alpha 主帖")
        self.assertTrue(row["selected"])
        self.assertEqual(row["action"], "generate")

    def test_decision_and_special_action_mapping(self):
        cases = [
            ({"decision": "通过"}, "Approved (通过通知)"),
            ({"decision": "待定"}, "Pending (打回待完善)"),
            ({"decision": "拒绝"}, "Rejection (拒绝通知)"),
            ({"decision": "关闭"}, "关停通知"),
            ({"decision": "待定", "note": "简单催促更新"}, "周报互动-轻柔提醒"),
            ({"decision": "待定", "note": "需要升级施压"}, "周报互动-压力提醒"),
            ({"decision": "待定", "note": "请发送最后通牒，限本周回复"}, "周报互动-最后通牒"),
            ({"decision": "完成"}, "简洁决议通知"),
            ({"decision": "完成", "note": "需要完整结项报告"}, "结项报告模板"),
            ({"decision": "其他"}, "简洁决议通知"),
        ]
        for resolution, expected in cases:
            with self.subTest(expected=expected, resolution=resolution):
                row = plan_one(linked_resolution(**resolution))["items"][0]
                self.assertEqual(row["template"], expected)
                self.assertEqual(row["action"], "generate")

    def test_formal_decision_wins_over_pre_review_current_tag(self):
        row = plan_one(linked_resolution(decision="拒绝", note="给出正式拒绝结论"),
                       topic_loader=lambda _: {"id": 101, "title": "Alpha", "tags": ["Pre-review"]})["items"][0]
        self.assertEqual(row["template"], "Rejection (拒绝通知)")

    def test_meeting_decisions_match_the_formal_application_templates(self):
        templates = {**TEMPLATES, **{name: {} for name in APPLICATION_TEMPLATES.values()}}
        for decision, expected in (("通过", "approved"), ("待定", "deferred"), ("拒绝", "rejected")):
            with self.subTest(decision=decision):
                row = plan_one(linked_resolution(decision=decision), templates=templates)["items"][0]
                self.assertEqual(row["template"], APPLICATION_TEMPLATES[expected])
                self.assertTrue(row["selected"])

    def test_skip_does_not_read_topic_or_match_post(self):
        def unusable(_):
            raise AssertionError("无需回复项目不得读取或匹配主帖")
        for note in ("本次无需回复", "暂不回复", "No reply needed", "本周暂无沟通，无需回复。",
                     "项目暂无更新，本轮无需回复。", "内部记录：暂不回复"):
            with self.subTest(note=note):
                row = plan_one(linked_resolution(note=note), topic_loader=unusable,
                               post_matcher=unusable)["items"][0]
                self.assertEqual((row["action"], row["selected"]), ("skip", False))
                self.assertIn("无需回复", row["match_reason"])

    def test_internal_pre_review_and_bare_deadline_do_not_trigger_a_public_notice(self):
        self.assertEqual(plan_one(linked_resolution(decision="预审", note="仅需联络员预审反馈"))["items"][0]["action"], "skip")
        row = plan_one(linked_resolution(decision="待定", note="已到最后期限"))["items"][0]
        self.assertEqual(row["template"], "Pending (打回待完善)")

    def test_acceptance_can_pass_while_the_final_payment_stays_on_hold(self):
        note = "上次批准立项。M2 验收通过，但尾款暂缓，待复核演示视频。"
        row = plan_one(linked_resolution(note=note), topic_loader=lambda _: {"id": 101, "tags": ["In-Progress"]})["items"][0]
        clauses = row["match_evidence"]
        self.assertEqual([(item["ids"], item["outcome"]) for item in clauses],
                         [(["milestone"], "approved"), (["funding"], "deferred")])
        self.assertEqual(row["template"], SIMPLE_TEMPLATE)
        self.assertFalse(row["selected"])
        self.assertTrue(row["needs_review"])

    def test_missing_decision_is_blocked(self):
        row = plan_one(linked_resolution(decision=""))["items"][0]
        self.assertEqual(row["action"], "blocked")
        self.assertFalse(row["selected"])
        self.assertIn("决议缺失", row["error"])

    def test_existing_link_is_used_before_name_matching(self):
        def unexpected(_):
            raise AssertionError("已有主帖链接时不应再次名称匹配")
        row = plan_one(linked_resolution(), post_matcher=unexpected)["items"][0]
        self.assertEqual(row["topic_id"], "101")
        self.assertEqual(row["main_post_url"], URL)

    def test_unique_name_match_is_used_when_link_is_absent(self):
        row = plan_one(linked_resolution(main_post_url=""), post_matcher=lambda name: URL)["items"][0]
        self.assertEqual(row["topic_id"], "101")
        self.assertEqual(row["main_post_url"], URL)
        self.assertIn("项目名唯一匹配", row["match_reason"])

    def test_ambiguous_invalid_and_unreadable_topics_are_blocked(self):
        cases = [
            (linked_resolution(main_post_url=""), lambda _: "", lambda _: {}, "唯一主帖"),
            (linked_resolution(main_post_url="https://example.com/not-talk"), lambda _: "", lambda _: {}, "主帖 URL"),
            (linked_resolution(), lambda _: "", lambda _: (_ for _ in ()).throw(OSError("offline")), "无法读取"),
        ]
        for resolution, matcher, loader, message in cases:
            with self.subTest(message=message):
                row = plan_one(resolution, post_matcher=matcher, topic_loader=loader)["items"][0]
                self.assertEqual(row["action"], "blocked")
                self.assertFalse(row["selected"])
                self.assertIn(message, row["error"])

    def test_absent_tags_warn_without_overriding_target_decision(self):
        row = plan_one(linked_resolution(), topic_loader=lambda _: {"id": 101, "title": "Alpha"})["items"][0]
        self.assertEqual(row["action"], "generate")
        self.assertEqual(row["template"], "Approved (通过通知)")
        self.assertTrue(any("标签" in warning for warning in row["warnings"]))

    def test_missing_special_template_falls_back_to_simple(self):
        templates = {"简洁决议通知": {"template": "short"}}
        row = plan_one(linked_resolution(), templates=templates)["items"][0]
        self.assertEqual(row["template"], "简洁决议通知")
        self.assertTrue(any("回退" in warning for warning in row["warnings"]))

    def test_missing_simple_and_special_templates_blocks_row(self):
        row = plan_one(linked_resolution(), templates={})["items"][0]
        self.assertEqual(row["action"], "blocked")
        self.assertIn("模板", row["error"])

    def test_draft_guard_controls_default_selection(self):
        guard = lambda *_: {"selected": False, "requires_confirmation": True,
                            "warnings": ["已有人工修改，将保留并新建"]}
        row = plan_one(linked_resolution(), draft_guard=guard)["items"][0]
        self.assertEqual(row["action"], "generate")
        self.assertFalse(row["selected"])
        self.assertTrue(row["requires_confirmation"])
        self.assertIn("已有人工修改", row["warnings"][0])

    def test_plan_counts_include_every_resolution(self):
        meeting = {"id": "m1", "resolutions": [
            linked_resolution(),
            linked_resolution(project="Skip", decision="待定", note="无需回复", main_post_url=""),
            linked_resolution(project="Blocked", decision="", main_post_url=""),
        ]}
        result = plan_meeting_drafts(meeting, templates=TEMPLATES,
            topic_loader=lambda _: {"id": 101, "title": "Alpha", "tags": []},
            post_matcher=lambda _: "")
        self.assertEqual((result["total"], result["ready"], result["skipped"], result["blocked"]),
                         (3, 1, 1, 1))
        self.assertEqual([row["resolution_index"] for row in result["items"]], [0, 1, 2])


class ResolutionConsistencyTests(unittest.TestCase):
    def test_fingerprint_changes_with_resolution_content(self):
        resolution = linked_resolution()
        first = resolution_fingerprint("m1", 0, resolution)
        self.assertEqual(first, resolution_fingerprint("m1", 0, dict(resolution)))
        self.assertNotEqual(first, resolution_fingerprint("m1", 0, linked_resolution(note="已修改")))
        self.assertNotEqual(first, resolution_fingerprint("m2", 0, resolution))

    def test_validated_resolution_accepts_only_same_meeting_index_fingerprint_and_topic(self):
        resolution = linked_resolution()
        meeting = meeting_with(resolution)
        fingerprint = resolution_fingerprint("m1", 0, resolution)
        self.assertEqual(validated_resolution(meeting, "m1", 0, fingerprint, "101"), resolution)
        for kwargs, message in [
            ({"meeting_id": "other", "index": 0, "fingerprint": fingerprint, "topic_id": "101"}, "会议"),
            ({"meeting_id": "m1", "index": 1, "fingerprint": fingerprint, "topic_id": "101"}, "索引"),
            ({"meeting_id": "m1", "index": 0, "fingerprint": "old", "topic_id": "101"}, "指纹"),
            ({"meeting_id": "m1", "index": 0, "fingerprint": fingerprint, "topic_id": "202"}, "主帖"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                validated_resolution(meeting, kwargs["meeting_id"], kwargs["index"],
                                     kwargs["fingerprint"], kwargs["topic_id"])

    def test_unique_resolution_for_topic_rejects_zero_or_multiple_matches(self):
        first = linked_resolution()
        self.assertEqual(unique_resolution_for_topic(meeting_with(first), "101"), (0, first))
        with self.assertRaisesRegex(ValueError, "唯一"):
            unique_resolution_for_topic(meeting_with(linked_resolution(main_post_url="")), "101")
        meeting = {"id": "m1", "resolutions": [first, linked_resolution(project="Alpha 2")]}
        with self.assertRaisesRegex(ValueError, "唯一"):
            unique_resolution_for_topic(meeting, "101")

    def test_topic_tags_accepts_strings_and_objects(self):
        self.assertEqual(topic_tags({"tags": ["Pending", {"name": "Approved"},
                                                {"slug": "closure"}, {"id": 7}, None]}),
                         ["Pending", "Approved", "closure"])


if __name__ == "__main__":
    unittest.main()
