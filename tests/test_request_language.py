"""Local projection checks for current and previous observation formats."""
import json
import sqlite3
import unittest
from copy import deepcopy

from spark_web import execution_signals as signals
from test_review_requests import index, observe, post, replay


class ApplicantQuestions(unittest.TestCase):
    def test_interface_question_and_self_answer(self):
        for text in ('The browser shows a dialog: “Add this node?”',
                     '对话框提示「是否连接设备？」',
                     'Who uses the data? People who run the client.',
                     'Download the list using .addresses[]? | .host'):
            with self.subTest(text=text):
                self.assertFalse(replay(observe(post(2, text)))["needs_reply"])

    def test_genuine_requests_survive_ui_context(self):
        for text in ('Who should check the server? Those who debug nodes?',
                     'The app asks “Can the committee help?”',
                     'The browser says “Add node?” Can you confirm?',
                     'Who builds tools? Developers who use them. How can I join?',
                     '界面提示“继续吗？” 请问委员会还需要其他材料吗？'):
            with self.subTest(text=text):
                self.assertTrue(replay(observe(post(2, text)))["needs_reply"])
        row = replay(observe(post(2, '界面提示“继续吗？” 请验收里程碑。请发放中期款。')))
        self.assertTrue(row["payment_requested"])
        self.assertIn("review", index(row)[2]["matters"])

    def test_retest_is_a_request_not_approval(self):
        for text in ('已解决，请再次检查 https://test.invalid/a', '已修复。请复测。',
                     'The error is fixed. Please retest.'):
            with self.subTest(text=text):
                row = replay(observe(post(2, text)))
                self.assertEqual((row["request_floor"], row["scene"]), ("2", "progress"))
                self.assertIn("复测", row["reason"])
                self.assertFalse(row["payment_requested"])
                self.assertEqual(index(row)[2]["status"], "open")
        for text in ('已修复，无需复测。', '如果已修复，请检查。', '尚未修复，请检查。', 'Bug fixed.',
                     'When fixed, please retest.', 'It is not fixed. Please try again.'):
            with self.subTest(text=text):
                self.assertFalse(replay(observe(post(2, text)))["needs_reply"])

    def test_targeted_schedule_only(self):
        item = post(2, '每周二下午更新周报，这个时间可以吗？')
        ok = post(3, '完全没问题。', committee=True, reply=2)
        row = replay(observe(item, ok))
        self.assertFalse(row["needs_reply"])
        self.assertEqual(index(row)[2]["reply_floor"], "3")
        for original, response in [
                (item, dict(ok, reply_to_post_number=None)),
                (item, dict(ok, reply_to_post_number=1)),
                (item, dict(ok, cooked="感谢更新。")),
                (item, dict(ok, cooked="完全没问题，不过还需确认。")),
                (dict(item, updated_at="2026-12-19T01:00:00Z"), ok),
                (post(2, '何时可以测试？'), ok),
                (post(2, '每周更新，这个时间可以吗？如何提交？'), ok),
                (post(2, '每周更新，这个时间可以吗？申请延期两周。'), ok)]:
            with self.subTest(original=original, response=response):
                self.assertTrue(replay(observe(original, response))["needs_reply"])

    def test_retest_leaves_previous_conditional_answer_visible(self):
        row = replay(observe(post(2, "能帮忙转发吗？"),
                             post(3, "如果准备好内容，可以考虑转发。", committee=True, reply=2),
                             post(4, "已修复，请复测。")))
        self.assertEqual(row["request_floor"], "4")
        self.assertEqual(index(row)[2]["status"], "acknowledged")
        self.assertIn("复测", row["primary_summary"])
        self.assertNotIn("转发", row["primary_summary"])

    def test_outstanding_request_preserved(self):
        row = replay(observe(post(2, "Which version can I use?"),
                             post(3, 'The browser says “Proceed?”'),
                             post(4, 'Thanks!', committee=True, reply=3)))
        self.assertEqual(row["request_floor"], "2")


class CachedEvidence(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
        self.text = 'The browser asks “Add this peer?”'
        self.source = observe(post(2, self.text))
        self.source["observed"] = "2026-12-17"
        self.event = self.source["events"][0]
        self.event.update(intent_version=1, flags=["question"], summary=self.text[:-1])
        self.entry = dict(floor=2, role="applicant", updated_at=self.event["updated"], text=self.text)
        self.thread = dict(topic_id="782", as_of="2026-12-17", source="agenda", complete=True, posts=[self.entry])

    def project(self):
        self.conn.execute("REPLACE INTO meta VALUES(?,?)", ("mcp_thread:782", json.dumps(self.thread)))
        before, writes = deepcopy(self.source), self.conn.total_changes
        row = replay(signals._reassess(self.conn, "782", self.source))
        self.assertEqual(self.source, before)
        self.assertEqual(self.conn.total_changes, writes)
        return row

    def test_full_same_observation_only(self):
        self.assertFalse(self.project()["needs_reply"])
        for kw in (dict(complete=False), dict(topic_id="783"), dict(as_of="2026-12-18"),
                   dict(posts=[]), dict(posts=[self.entry, self.entry])):
            old = self.thread
            self.thread = dict(old, **kw)
            self.assertTrue(self.project()["needs_reply"])
            self.thread = old
        for kw in (dict(role="other"), dict(truncated=True), dict(updated_at=""), dict(text="Unrelated?"),
                   dict(text=self.text + " How do we submit?")):
            self.thread["posts"] = [dict(self.entry, **kw)]
            self.assertTrue(self.project()["needs_reply"])
        self.thread["posts"] = [self.entry]
        self.source["incomplete"] = True
        self.assertTrue(self.project()["needs_reply"])

    def test_old_payment_and_retest_digest(self):
        self.event.update(flags=["question", "payment"])
        self.assertTrue(self.project()["payment_requested"])
        text = "已修正，请复测 https://example.invalid/test"
        self.event.update(flags=[], digest=signals.request_digest(text), summary="已修正，请复测")
        self.entry.update(text=text)
        self.assertTrue(self.project()["needs_reply"])
        self.entry.update(text=text + "2")
        self.assertFalse(self.project()["needs_reply"])

    def test_committee_digest_and_reply(self):
        q = "每周更新周报，这个时间可以吗？"
        text = "完全没问题。"
        reply = observe(post(3, text, committee=True, reply=2))["events"][0]
        reply.pop("topic_answer", None)
        self.event.update(summary="这个时间可以吗？", digest=signals.request_digest(q))
        self.entry.update(text=q)
        self.source["events"].append(reply)
        self.thread["posts"].append(dict(floor=3, role="committee", at=reply["posted_at"], text=text))
        self.assertFalse(self.project()["needs_reply"])
        self.thread["posts"][1]["text"] = "时间可以。"
        self.assertTrue(self.project()["needs_reply"])
