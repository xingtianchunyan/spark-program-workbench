"""Async minutes use shared statements only. Model output is a separate preview."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from spark_web import agenda_rounds, legacy, meeting_agenda, minute_suggestion, weekly_minutes
from spark_web.storage import Store, utcnow


WEEK = "2026-12-09"
A, B, C, HOST = "hanssen", "zz_tovarishch", "yixiu.ckbfans.bit", "xingtianchunyan"


def votes(first, second, decision="待定"):
    return [dict(username=member, decision=decision, note=text)
            for member, text in [(A, first), (B, second)]]


def resolve(items, bucket="pre_review", **info):
    return weekly_minutes.automatic("101", dict(title="Demo", bucket=bucket, **info),
                                    meeting_agenda.opinion_snapshot(WEEK, items))


class WeeklyConsensus(unittest.TestCase):
    def test_only_common_sentences_are_promoted_and_history_survives_host_confirmation(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "weekly.db")
        cards = {"101": dict(title="Demo", bucket="pending")}
        opinions = votes("请补充 run log。建议展示视频。\n仅供内部：沟通细节",
                         "补充run log！有待对照源码。\n内部讨论：另一条记录")
        with patch.object(legacy, "ai_credentials", side_effect=AssertionError("unexpected AI call")):
            with store.transaction() as db:
                agenda_rounds.sync(db, WEEK, cards, [], utcnow())
            for vote in opinions:
                store.save_meeting_opinion("101", WEEK, vote["username"], vote["decision"], vote["note"])
            with store.transaction() as db:
                auto, = weekly_minutes.resolutions(db, WEEK)
                self.assertEqual((auto["decision"], auto["note"]), ("待定", "请补充 run log。"))
                self.assertEqual(weekly_minutes.suggested_note(db, "101", WEEK), auto["note"])
                saved = json.loads(weekly_minutes.latest(db, "101", WEEK)["opinions"])
                self.assertEqual([r["note"] for r in saved["items"]], [v["note"] for v in opinions])
                weekly_minutes.confirm(db, "101", WEEK, HOST, dict(note="请提供完整复现记录。"), utcnow())
                agenda_rounds.sync(db, WEEK, cards, [], utcnow())
                current, = weekly_minutes.resolutions(db, WEEK)
                self.assertEqual(current["note"], "请提供完整复现记录。")
                self.assertEqual(json.loads(weekly_minutes.latest(db, "101", WEEK)["opinions"])["confirmed_by"], HOST)

    def test_same_vote_different_reasons_does_not_make_individual_requests_binding(self):
        for decision in ("拒绝", "待定"):
            with self.subTest(decision):
                items = votes("现有工具已经覆盖。", "用户需求证据较弱。", decision)
                original = copy.deepcopy(items)
                entry = resolve(items)
                self.assertEqual((entry["decision"], entry["note"], entry["budget"]), (decision, "", ""))
                self.assertEqual(items, original)
        self.assertIsNone(resolve(votes("方案靠谱", "现有用户需要", "通过")))

    def test_progress_needs_unambiguous_milestone_agreement(self):
        for note in ("M1 通过评审。", "里程碑 2 验收通过", "第一个里程碑通过", "Milestone 1 passed"):
            entry = resolve(votes(note, note, "通过"), "in_progress")
            self.assertEqual((entry["decision"], entry["note"], entry["budget"]), ("通过评审", note, ""))
        for a, b in [("同意", "通过"), ("请展示演示", "请发布文档"), ("", ""),
                     ("请继续更新周报。", "请继续更新周报。"), ("通过评审", "通过评审"),
                     ("M1 通过评审", "M2 通过评审"), ("M1 通过评审", ""),
                     ("M1 通过评审", "M1 通过评审，拨款 40%"), ("M1 未通过评审", "M1 未通过评审")]:
            with self.subTest(a):
                self.assertIsNone(resolve(votes(a, b, "通过"), "in_progress"))
        for choice in ("拒绝", "待定"):
            self.assertIsNone(resolve(votes("M1 通过评审", "M1 通过评审", choice), "in_progress"))
        entry = resolve(votes("请继续更新周报。", "建议继续更新周报。"), "pending")
        self.assertEqual(entry["note"], "建议继续更新周报。")

    def test_a_second_vote_alone_does_not_approve_a_private_request(self):
        items = votes("请提交完整报告。", "")
        self.assertEqual(resolve(items)["note"], "")
        self.assertIsNone(resolve(items, "in_progress"))
        self.assertIsNone(resolve(votes("暂无沟通", "")))
        items.append(dict(username=C, decision="待定", note="提交完整报告。"))
        self.assertEqual(resolve(items)["note"], "请提交完整报告。")

    def test_contested_terms_and_non_voters_require_review_even_with_a_shared_sentence(self):
        for flag in ("压缩预算", "申请500U", "调整为 400", "20％", "首款", "支付 400 USDT", "保留火焰图",
                     "调整交付范围", "申请验收", "去掉里程碑", "建议拒绝", "不用补充材料", "无需回复",
                     "需要再上会讨论", "hanssen 认为可以", "not required"):
            with self.subTest(flag):
                self.assertIsNone(resolve(votes("请补充材料。", "请补充材料。" + flag)))
        for person, vote in [(C, "拒绝"), (C, ""), (HOST, "待定")]:
            with self.subTest(person=person, vote=vote):
                self.assertIsNone(resolve(votes("请补充材料。", "请补充材料。") +
                                          [dict(username=person, decision=vote, note="另一条意见")]))

    def test_automatic_does_not_bypass_quorum_or_reopen_a_deferred_decision(self):
        items = votes("示例不足。", "缺少录屏。")
        self.assertIsNone(resolve(items[:1]))
        self.assertIsNone(resolve(items, warning="申请人有更新"))
        self.assertIsNone(resolve(items, deferred_fingerprint=meeting_agenda.opinion_snapshot(WEEK, items)["fingerprint"]))
        items[0]["origin_week"] = "2026-12-02"
        self.assertIsNone(resolve(items))


class WeeklyPreview(unittest.TestCase):
    def setUp(self):
        self.credentials = self.enterContext(patch.object(legacy, "ai_credentials", return_value=("test", "key", "model")))
        self.call = Mock(return_value=("请补充 run log。\n仅供内部：不应出现", None))

    def preview(self, items):
        return minute_suggestion.summarize("Demo", "pre_review", "待定", items, self.call)

    def test_explicit_preview_filters_internal_notes_and_does_not_mutate_opinions(self):
        items = votes("同 Hanssen，请补充 run log。\n仅供内部：秘密", "请补充 run log。")
        items.append(dict(username=HOST, decision="", note="内部备忘"))
        original = copy.deepcopy(items)
        self.assertEqual(self.preview(items), {"text": "请补充 run log。"})
        self.assertEqual(items, original)
        args = self.call.call_args.args
        self.assertEqual(args[0], "meeting_summary")
        for private in (A, B, HOST, "秘密", "内部备忘"):
            self.assertNotIn(private, args[3].casefold())
        data = json.loads(args[3].splitlines()[-1])
        self.assertEqual((data["majority"], data["phase"], len(data["notes"])), ("待定", "pre_review", 2))

    def test_errors_are_actionable_and_never_log_comments_or_credentials(self):
        for raw, label in [('请求超时', '超时'), ('API 错误 (401)', '密钥'), ('API 错误 (429)', '受限'),
                           ('API 返回了空内容', '未返回'), ('502', '暂时不可用')]:
            self.call.return_value = None, raw + ' PRIVATE'
            with self.assertLogs('spark_web.minute_suggestion') as logs, self.assertRaisesRegex(ValueError, label) as err:
                self.preview(votes('PRIVATE', '另一条'))
            self.assertNotIn('PRIVATE', str(err.exception) + str(logs.output))
            self.assertEqual(self.call.call_args.kwargs["timeout"], 120)

    def test_preview_rejects_sensitive_or_unusable_responses(self):
        for response in ["无。", "无共识", "建议 500U", "批准立项", "已验收", "支付尾款", "Hanssen 的意见", "很" * 801]:
            self.call.return_value = response, None
            with self.subTest(response=response[:15]), self.assertRaises(ValueError):
                self.preview(votes("补充示例", "补录视频"))

    def test_no_provider_called_for_private_only_or_missing_key(self):
        with self.assertRaises(ValueError):
            self.preview(votes("仅供内部：需要讨论", ""))
        self.credentials.assert_not_called()
        self.credentials.return_value = "test", "", "model"
        with self.assertRaises(ValueError):
            self.preview(votes("补充示例", "补录视频"))
        self.call.assert_not_called()
