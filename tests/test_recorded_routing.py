"""Weekly replies are selected from the checked decision, independently of the signer."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from spark_web import draft_situations, legacy, meeting_drafts as drafts, role_reply_templates
from spark_web.execution_decisions import COMBINED, INTERIM


AUTO = role_reply_templates.AUTO_TEMPLATE
URL = "https://talk.nervos.org/t/101"
TAGS = {"pending": ["Pending"], "pre_review": [], "submitted": ["Submitted"], "in_progress": ["In-Progress"]}
AUTHORS = ("xingtianchunyan", "zz_tovarishch", "hanssen", "yixiu.ckbfans.bit")


class RecordedRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tracker = SimpleNamespace(TEMPLATES={name: {} for name in (
            "周报互动-轻柔提醒", "周报互动-压力提醒", "周报互动-最后通牒", "里程碑评审",
            "结项报告模板", "关停通知", "打款通知")})
        with patch.object(legacy, "tracker_module", return_value=tracker), patch.object(legacy, "load_data", return_value={}):
            cls.templates = legacy.merged_templates()

    def preview(self, decision, note="", *, phase="in_progress", author=AUTHORS[0], fields=None, tags=None,
                minute_phase="", requested=AUTO):
        row = dict(project="Demo", decision=decision, note=note, main_post_url=URL, **(fields or {}))
        if phase:
            row["weekly_phase"] = phase
        meeting = dict(id="m", resolutions=[row], minutes_batch=True, minutes_phases={0: minute_phase})
        topic = dict(tags=tags if tags is not None else TAGS[phase or minute_phase])
        plan = drafts.plan_meeting_drafts(meeting, templates=self.templates, role_author=author,
                                           post_matcher=self.fail, requested_template=requested,
                                           topic_loader=lambda _: topic)
        item, = plan["items"]
        self.assertEqual(item["resolution_fingerprint"], drafts.resolution_fingerprint("m", 0, row))
        if not phase:
            self.assertNotIn("weekly_phase", row)
        if item["selected"]:
            # Preview and generation use the same route, including for trusted
            # phases inferred by the server from old, unmodified manual minutes.
            choice = drafts.resolve_draft_inputs(
                self.templates, topic, {}, resolution=row, minutes_batch=True,
                minutes_phase=minute_phase, requested=item["template"], role_author=author,
                initial_review=drafts.initial_review_topic(topic))
            self.assertEqual(item["template"], choice["template"])
            self.assertEqual(item["draft_situation"], choice["draft_situation"])
            self.assertFalse(choice.get("payment"))
        return item

    def test_execution_terms_do_not_replace_a_grant_decision(self):
        examples = [
            ("通过", "按里程碑拨款", "立项 · 通过"),
            ("通过", "每周提交周报", "立项 · 通过"),
            ("有条件通过", "此前申请 900 美元，仅调整至 400 美元。无需删除火山图。按里程碑拨款。",
             "立项 · 有条件通过"),
            ("有条件通过", "预算调整至400美元，首款20%，其余80%按里程碑拨款", "立项 · 有条件通过"),
            ("待定", "请补充拨款安排", "立项 · 待补材料"),
            ("拒绝", "里程碑验收标准不清楚", "立项 · 拒绝"),
        ]
        for author in AUTHORS:
            for phase in ("pending", "pre_review", "submitted"):
                for decision, note, template in examples:
                    with self.subTest(author=author, phase=phase, decision=decision, note=note):
                        row = self.preview(decision, note, phase=phase, author=author,
                                           fields=dict(budget="400") if "通过" in decision else {})
                        self.assertTrue(row["selected"], row)
                        self.assertEqual(row["template"], template)
                        self.assertEqual(row["draft_situation"]["request"]["ids"], ["application"])

    def test_history_negation_and_weak_keyword_hints_cannot_escalate(self):
        for decision, note, options, template in [
            ("完成", "M3 里程碑已验收", {}, "结项 · 确认完成"),
            ("完成", "无需结项报告", {}, "结项 · 确认完成"),
            ("完成", "需要完整结项报告", {}, "结项 · 确认完成"),
            ("完成", "M3 里程碑已验收", dict(notice_format="report"), "结项报告模板"),
            ("关闭", "此前曾提醒更新", {}, "关闭 · 简短通知"),
            ("关闭", "M2 里程碑未通过评审，关闭", dict(closure_scope="funding"), "关闭 · 简短通知"),
            ("关闭", "此前曾提醒更新", dict(notice_format="report", closure_scope="project"), "关停通知"),
            ("提醒更新", "无需发送最终通知", {}, "周报互动-轻柔提醒"),
            ("提醒更新", "请发送最后通牒", {}, "周报互动-轻柔提醒"),
            ("提醒更新", "上周没有进展", dict(reminder_level="strong"), "周报互动-压力提醒"),
            ("提醒更新", "已多次联系", dict(reminder_level="final"), "周报互动-最后通牒"),
            ("提醒更新", "回应申请人的技术问题", dict(reply_matter="progress"), "进展 · 日常回应"),
        ]:
            with self.subTest(decision=decision, note=note, options=options):
                item = self.preview(decision, note, fields=options)
                self.assertTrue(item["selected"], item)
                self.assertEqual(item["template"], template)

    def test_different_requests_and_funding_outcomes_have_distinct_routes(self):
        for decision, fields, template, subjects, outcome in [
            ("通过评审", dict(milestone_id="M2"), "里程碑 · 通过评审", ["milestone"], "approved"),
            ("未通过评审", {}, "里程碑 · 未通过评审", ["milestone"], "rejected"),
            ("未通过评审", dict(reply_matter="completion"), "结项 · 待补材料", ["completion"], "deferred"),
            ("未通过评审", dict(reply_matter="funding", funding_action="defer"), "拨款 · 暂缓", ["funding"], "deferred"),
            ("未通过评审", dict(reply_matter="funding", funding_action="decline"),
             "拨款 · 本期不批准", ["funding"], "rejected"),
            ("同意拨款", dict(budget="40%"), "拨款 · 同意", ["funding"], "approved"),
            (COMBINED, dict(budget="40%"), "里程碑 · 通过评审", ["milestone", "funding"], "approved"),
            ("通过评审", dict(funding_action="defer"), "里程碑 · 通过评审", ["milestone", "funding"], "approved"),
            ("未通过评审", dict(funding_action="decline"), "里程碑 · 未通过评审", ["milestone", "funding"], "rejected"),
            (INTERIM, {}, drafts.SIMPLE_TEMPLATE, ["progress"], "deferred"),
        ]:
            for author in AUTHORS:
                with self.subTest(author=author, decision=decision, fields=fields):
                    item = self.preview(decision, "请核对录像。", fields=fields, author=author)
                    self.assertTrue(item["selected"], item)
                    self.assertEqual(item["template"], template)
                    basis = item["draft_situation"]
                    self.assertEqual((basis["request"]["ids"], basis["conclusion"]["id"]), (subjects, outcome))
                    if fields.get("funding_action"):
                        self.assertEqual(basis["reply_options"]["funding_action"], fields["funding_action"])
                        self.assertNotIn("不说明或推测任何资金安排", draft_situations.prompt_context(basis))

    def test_block_actual_conflicts_without_turning_a_note_into_authorization(self):
        for phase, decision, note, fields in [
            ("in_progress", "未通过评审", "本次中期资金申请暂不批准", {}),
            ("in_progress", "通过评审", "本期拨款暂缓", {}),
            ("in_progress", "通过评审", "M2 验收未通过", {}),
            ("in_progress", "通过评审", "M1 验收通过", dict(milestone_id="M2")),
            ("in_progress", "未通过评审", "M2 里程碑已通过评审", {}),
            ("in_progress", "同意拨款", "本次批准拨款 80%", dict(budget="40%")),
            ("in_progress", "完成", "结项未通过", {}),
            ("in_progress", "通过评审", "批准本期拨款", dict(funding_action="defer")),
            ("pending", "通过", "立项通过，按里程碑拨款。另有拨款申请。", {}),
            ("pending", "通过", "立项通过，首款已打款。", {}),
            ("pending", "拒绝", "批准本期拨款", dict(funding_action="approve")),
            ("pre_review", "同意拨款", "通过", dict(budget="40%")),
        ]:
            with self.subTest(decision=decision, note=note):
                item = self.preview(decision, note, phase=phase, fields=fields)
                self.assertEqual((item["action"], item["selected"]), ("blocked", False), item)
        note = "本次中期资金申请暂不批准，请补充复核材料。"
        item = self.preview("未通过评审", note, fields=dict(reply_matter="funding", funding_action="defer"))
        self.assertTrue(item["selected"], item)
        self.assertEqual(item["template"], "拨款 · 暂缓")
        item = self.preview("通过评审", "此前同意拨款。建议批准拨款。\n仅供内部：批准本期拨款")
        self.assertTrue(item["selected"], item)
        self.assertEqual(item["draft_situation"]["request"]["ids"], ["milestone"])
        item = self.preview("同意拨款", "此前首笔已打款 20%。本次批准拨款 40%。", fields=dict(budget="40%"))
        self.assertTrue(item["selected"], item)

    def test_skip_and_manual_checked_rows(self):
        for decision, note in [("暂无沟通", ""), ("完成", "本轮无需回复。"), ("预审", "仅供内部")]:
            self.assertEqual(self.preview(decision, note)["action"], "skip")
        for phase, decision, note, template in [
            ("in_progress", "完成", "M3 里程碑已验收", "结项 · 确认完成"),
            ("pending", "通过", "按里程碑拨款", "立项 · 通过"),
            ("pre_review", "待定", "请补充拨款安排", "立项 · 待补材料"),
        ]:
            item = self.preview(decision, note, phase="", minute_phase=phase)
            self.assertTrue(item["selected"], item)
            self.assertEqual(item["template"], template)
        for phase, tags in [("in_progress", ["Pending"]), ("in_progress", ["In-Progress", "Pending"])]:
            self.assertFalse(self.preview("通过评审", phase=phase, tags=tags)["selected"])
        self.assertFalse(self.preview("待定", phase="pending", minute_phase="in_progress")["selected"])
        self.assertFalse(self.preview("待定", phase="pending", fields=dict(phase="pre_review"))["selected"])

    def test_single_import_with_explicit_phase_checks_the_current_topic(self):
        resolution = dict(decision="通过", phase="pending", note="按里程碑拨款")
        result = drafts.resolve_draft_inputs(self.templates, dict(tags=["Pending"]), {},
                                             resolution=resolution, requested=AUTO)
        self.assertEqual(result["template"], "立项 · 通过")
        self.assertNotIn("weekly_phase", resolution)
        with self.assertRaises(drafts.DraftNeedsConfirmation):
            drafts.resolve_draft_inputs(self.templates, dict(tags=["In-Progress"]), {},
                                         resolution=resolution, requested=AUTO)

    def test_manual_template_or_subject_cannot_change_the_decision(self):
        resolution = dict(decision="通过", weekly_phase="pending", note="按里程碑拨款")
        for overrides in (dict(requested="拨款 · 同意"), dict(requested="打款通知"),
                          dict(matter="funding"), dict(outcome="rejected")):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                drafts.resolve_draft_inputs(self.templates, {"tags": ["Pending"]}, {},
                                             resolution=resolution, **overrides)
        item = self.preview("通过", "按里程碑拨款", phase="pending", requested="打款通知")
        self.assertEqual(item["template"], "立项 · 通过")
        self.assertTrue(item["warnings"])
        choice = drafts.resolve_draft_inputs({"里程碑评审": {}}, {"tags": ["In-Progress"]}, {},
                                             requested=AUTO, resolution=dict(decision="通过评审"))
        self.assertEqual(choice["template"], "里程碑评审")
