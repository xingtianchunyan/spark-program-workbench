"""Applicant language in public Talk excerpts. Discussion is not a new claim."""
from copy import deepcopy
import json
import sqlite3
import unittest

from spark_web import agenda_rounds, execution_signals as signals
from test_review_requests import observe, post, replay


# Minimal excerpts from https://talk.nervos.org/t/10644/10 and /30.
COMPARISON = "the reduced funding of $700 (down from the original $1,600 request)"
CLAIM = "requesting remaining milestone payment."
# Excerpts from https://talk.nervos.org/t/9995/18, /21 and /34.
PROTOCOL = "解决了“系统内部如何用统一格式协作”的问题"
DOCUMENTS = "能否请委员会提供一份目前“最新、最核心”的官方文档及 Repo 列表？"
LOGS = "以及线上异常能否通过日志快速定位并修复"


class RequestContext(unittest.TestCase):
    def test_tranfr_comparison_and_live_request(self):
        view = replay(observe(post(10, COMPARISON), post(30, CLAIM)))
        self.assertEqual([r["floor"] for r in view["requests"]], ["30"])
        self.assertTrue(view["payment_requested"])
        for text in ("I ask the committee to process my previous funding request",
                     COMPARISON + ". Please release 20,000 CKB.",
                     "First installment request", "Initial payment request"):
            with self.subTest(text=text):
                self.assertIn("payment", signals._intent(text)[0])

    def test_technical_progress_and_request_in_same_thread(self):
        reports = [post(18, "周报\n" + PROTOCOL), post(34, "周报\n" + LOGS)]
        self.assertFalse(replay(observe(*reports))["needs_reply"])
        result = replay(observe(*reports, post(21, DOCUMENTS)))
        self.assertEqual(result["request_floor"], "21")
        self.assertEqual(result["recommendation"], "回应问题")
        self.assertEqual(result["primary_summary"], DOCUMENTS)

    def test_examples_and_real_action_on_same_floor(self):
        for text in (r"退出时执行 \x1B[?25h 恢复光标显示",
                     "用户问“有没有比较靠谱的资料可以看？”或“官方没有比较好的教程吗？”时",
                     "什么时候应该基于合理默认假设继续回答；什么时候应该说明证据边界",
                     "本周我们验证了该方案能否兼容旧版本。文档增加如何运行测试的说明。",
                     "测试支付请求能否转发。", "本周验证了支付是否可以成功？", "本周测试支付请求能否提交。",
                     "@xingtianchunyan 本周验证了 API 能否提供服务。",
                     "Technical decisions\n5.1 Why a Three-Tier Classification?",
                     "The learning path covers:\n1. What is a Cell?\n2. Who owns a Cell?"):
            with self.subTest(text=text):
                self.assertEqual(signals._intent(text)[0], [])
                self.assertEqual(signals._intent(text + "\n" + DOCUMENTS)[0], ["question"])
                view = replay(observe(post(7, text + "\n请验收本阶段，并按原约定拨付 30,000 CKB。")))
                self.assertEqual(view["review_items"][0]["matters"], {"payment": "open", "review": "open"})
                self.assertIn("30,000 CKB", view["primary_summary"])

    def test_do_not_require_question_mark_or_silence_the_whole_report(self):
        for text in ("如何提交补件", "文档如何提交？", "最晚什么时候能提供", "委员能否说明一下", "是否可以延期",
                     "How did you picture combining the two locks for native CKB?",
                     "Does this match what you had in mind?",
                     "Learning path:\n1. How can I request access?",
                     "请问 https://example.invalid/?foo=bar 是否可以使用？"):
            with self.subTest(text=text):
                self.assertIn("question", signals._intent("周报\n" + PROTOCOL + "。\n" + text)[0])

    def cached(self, original, flags, *, primary=None, subject=None, draft=False, reply=False, **override):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
        conn.execute("CREATE TABLE review_drafts(topic_id TEXT, reply_week TEXT, published_floor INTEGER)")
        conn.executescript(agenda_rounds.SCHEMA)
        source = observe(post(10, original))
        source["week"] = "2026-12-16"
        source["observed"] = "2026-12-17"
        if primary is not None:
            agenda_rounds.write(conn, "900", source["week"], dict(bucket="in_progress",
                execution_ballots={"zz": {}}, execution_targets={"zz": primary}))
        if subject:
            conn.execute("INSERT INTO meta VALUES(?,?)", ("review_matters:2026-12-16:900",
                         json.dumps(dict(subjects={subject: {"revisions": [{"username": "zz"}]}}))))
        event, = source["events"]
        event.update(intent_version=3, flags=flags)
        if draft:
            conn.execute("INSERT INTO review_drafts VALUES(?,?,NULL)", ("900", source["week"]))
        if reply:
            source["events"].append(dict(floor=11, applicant=False, decision="待补充说明"))
        entry = dict(floor=10, role="applicant", updated_at=event["updated"], text=original)
        entry.update(override)
        thread = dict(topic_id="900", as_of=source["observed"], source="agenda", complete=True, posts=[entry])
        conn.execute("INSERT INTO meta VALUES(?,?)", ("mcp_thread:900", json.dumps(thread)))
        before, writes = deepcopy(source), conn.total_changes
        result = signals._reassess(conn, "900", source)
        self.assertEqual(source, before)
        self.assertEqual(conn.total_changes, writes)
        self.assertEqual(result["events"][0]["digest"], event["digest"])
        return result["events"][0]["flags"]

    def test_exact_source_required_to_discount_old_comparison(self):
        self.assertEqual(self.cached(COMPARISON, ["payment"]), [])
        for bad in (dict(partial=True), dict(role="committee"), dict(updated_at=""), dict(truncated=True),
                    dict(text=COMPARISON.replace("$700", "$600"))):
            self.assertEqual(self.cached(COMPARISON, ["payment"], **bad), ["payment"])
        self.assertEqual(self.cached(COMPARISON + ". " + CLAIM, ["payment"]), ["payment"])

    def test_preserve_v3_material_with_existing_opinion_or_incomplete_source(self):
        for text, kind in ((COMPARISON, "payment"), (LOGS, "question")):
            flags = [kind]
            self.assertEqual(self.cached(text, flags, primary="30"), [])
            for kw in (dict(primary="10"), dict(primary=""), dict(subject="10/" + kind), dict(partial=True),
                       dict(draft=True), dict(reply=True)):
                self.assertEqual(self.cached(text, flags, **kw), flags)
        self.assertEqual(self.cached(LOGS, ["payment", "question"]), ["payment", "question"])
