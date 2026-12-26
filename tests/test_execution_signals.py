"""Forum-only replays: no network, real users, payments or production data."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from spark_web import agenda_rounds, execution_signals as signals, forum, legacy
from spark_web.storage import Store

WEEK = "2026-12-09"


def post(floor, text, day, op=True):
    return dict(post_number=floor, username="builder" if op else "xingtianchunyan",
                cooked=text, created_at=day)


MAIN = post(1, "Original deliverables: demo and integration tests", "2026-10-01")


def analyze(posts=(), now="2026-12-15", *, incomplete=False, project=None, **settings):
    source = signals.observe([MAIN, *posts], "builder", project or {}, incomplete=incomplete)
    return signals.evaluate(source, {**signals.defaults(), **settings}, now=date.fromisoformat(now))


class FollowUp(unittest.TestCase):
    def test_agreement_takes_precedence_over_transfer_not_approval(self):
        self.assertEqual(analyze(agreed_start="2026-12-01", first_payment_date="2026-11-10")
                         ["reminder_level"], "first")
        early = analyze(agreed_start="2026-12-02", first_payment_date="2026-11-10")
        self.assertEqual(early["start_date"], "2026-12-02")
        self.assertTrue(early["quiet"])
        observed = analyze(project=dict(start_date="2026-11-10",
                           stages=[dict(status="In-Progress", date="2026-11-10")]))
        self.assertNotEqual(observed["recommendation"], "提醒更新")
        self.assertIn("缺少", observed["warning"])
        paid = analyze([post(2, "The first installment has been disbursed on 2026-11-10.", "2026-11-12", False)])
        self.assertEqual(paid["start_basis"], "首款实际发放日期")
        self.assertEqual(paid["start_date"], "2026-11-10")
        notice = analyze([post(2, "The first installment has been disbursed.", "2026-11-12", False)])
        self.assertNotIn("start_date", notice)
        chinese = analyze([post(2, "首款已于2026-11-10发放。", "2026-11-12", False)])
        self.assertEqual(chinese["start_date"], "2026-11-10")
        future = analyze([post(2, "The first installment was paid. Please update us on 2026-12-12.",
                               "2026-11-12", False)])
        self.assertNotIn("start_date", future)

    def test_corven_receipt_wallet_thanks_and_unrelated_comments_never_reset_first_clock(self):
        posts = [post(2, "Wallet address: ckb1abcdef", "2026-11-18"),
                 post(3, "Thanks, payment received!", "2026-11-22"),
                 post(4, "Thanks for the confirmation.", "2026-12-14", False)]
        result = analyze(posts, project=dict(agreed_start="2026-11-16", update_schedule=[{"weekday": "周三"}]))
        self.assertEqual(result["reminder_level"], "first")
        self.assertEqual(result["due_date"], "2026-11-18")
        self.assertFalse(result["quiet"])

    def test_recovery_and_reminder_escalation_cannot_decide_closure(self):
        posts = [post(2, "Progress report: completed the parser.", "2026-11-08")]
        def evaluate():
            return analyze(posts, agreed_start="2026-11-01")
        self.assertEqual(evaluate()["reminder_level"], "gentle")
        posts.append(post(3, "Please share a progress report", "2026-11-23", False))
        self.assertEqual(evaluate()["reminder_level"], "strong")
        posts.append(post(4, "Weekly update reminder: please report progress", "2026-12-07", False))
        self.assertEqual(evaluate()["reminder_level"], "final")
        self.assertEqual(evaluate()["recommendation"], "提醒更新")
        posts.append(post(5, "周报，已完成新的集成测试", "2026-12-13"))
        self.assertTrue(evaluate()["quiet"])

    def test_seedsong_stability_counts_distinct_weeks_and_cooldown(self):
        weekly = [post(n, "Weekly update. Implemented new features.", day)
                  for n, day in enumerate(("2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11"), 2)]
        project = dict(agreed_start="2026-11-13")
        self.assertEqual(analyze(weekly, project=project)["recommendation"], "肯定与鼓励")
        self.assertTrue(analyze(weekly[1:] + [post(6, "Week 4 update.", "2026-12-11")], project=project)["quiet"])
        weekly.append(post(6, "Thanks for the regular updates!", "2026-12-12", False))
        self.assertTrue(analyze(weekly, project=project)["quiet"])

    def test_prior_reminder_and_irrelevant_comments_do_not_trigger_repeat(self):
        recent = analyze([post(2, "Please share a progress report", "2026-12-13", False)],
                         agreed_start="2026-11-01")
        self.assertTrue(recent["waiting"])
        self.assertFalse(recent["needs_reply"])
        normal = analyze([post(2, 'Week 3 update. Added a pull request for payment support. '
                               '<a href="https://example.org/?q=1">demo</a>', "2026-12-10")])
        self.assertTrue(normal["quiet"])
        self.assertFalse(normal["requests"])

    def test_before_approval_requests_and_revisions_do_not_create_execution_tasks(self):
        row = analyze([post(2, "Please review my proposal", "2026-10-25"),
                       post(3, "The committee has approved your proposal. M1 scope: demo", "2026-11-01", False),
                       post(4, "We agreed to a revised scope: M1 command line tests", "2026-11-02", False)])
        self.assertFalse(row["requests"])
        self.assertIn("范围调整", row["evidence"])
        self.assertIn("立项通知", row["evidence"])

    def test_no_automatic_timing_when_fetch_incomplete(self):
        result = analyze(incomplete=True, agreed_start="2026-10-10")
        self.assertFalse(result["recommendation"])
        self.assertTrue(result["warning"])
        self.assertFalse(result["quiet"])

    def test_detect_requests_in_both_languages_and_keep_questions(self):
        for text, scene, payment in (
                ("Please review M2, I am not requesting further funds.", "milestone", False),
                ("请评审 M2，本次不申请拨款。", "milestone", False),
                ("M2已完成，申请拨付后续40%。", "milestone", True),
                ("Please release the next installment.", "milestone", True),
                ("申请结项并发放全部剩余资金。", "final", True),
                ("I would like to request the final payment.", "final", True),
                ("Please review the final delivery.", "final", False),
                ("All milestones completed. Please release the outstanding balance.", "final", True),
                ("请问可以调整开发方式吗？", "progress", False)):
            with self.subTest(text=text):
                row = analyze([post(2, text, "2026-12-10")])
                self.assertEqual(row["scene"], scene)
                self.assertEqual(row["payment_requested"], payment)
                self.assertTrue(row["needs_reply"])
                self.assertEqual(row["request_floor"], "2")
                self.assertEqual(len(row["request_hash"]), 64)

    def test_ordinary_updates_are_quiet_and_quotes_are_not_requests(self):
        row = analyze([post(2, '<aside>please request final payment</aside>'
                               'Week 3. Fixed the main issue. No payment requested.', "2026-12-12")])
        self.assertTrue(row["quiet"])
        self.assertEqual(row["request_floor"], "2")
        self.assertEqual(row["recommendation"], "暂无沟通")
        self.assertFalse(row["needs_reply"])

    def test_pending_matters_take_priority_even_beyond_last_five(self):
        posts = [post(2, "Please review M2 and release 40%.", "2026-11-01"),
                 post(3, "Could you advise on deployment?", "2026-11-02"),
                 post(4, "Thank you for your work!", "2026-11-03", False)]
        posts.extend(post(f, "Thank you!", "2026-11-04") for f in range(5, 12))
        result = analyze(posts, agreed_start="2026-10-10")
        self.assertEqual(result["scene"], "milestone")
        self.assertEqual(result["request_floor"], "2")
        self.assertEqual(len(result["requests"]), 2)
        self.assertIn("deployment", result["request_summary"])
        self.assertFalse(result["reminder_level"])
        self.assertIn("原提案", result["evidence"])

    def test_tranfr_final_supplement_is_not_a_new_milestone(self):
        posts = [post(2, "Please conduct a final review.", "2026-11-01"),
                 post(3, "Please provide a walkthrough video.", "2026-11-02", False),
                 post(4, "Thanks!", "2026-11-03")]
        pending = analyze(posts)
        self.assertTrue(pending["waiting"])
        self.assertTrue(pending["quiet"])
        posts.append(post(5, "Demo video: https://example.org/demonstration", "2026-12-10"))
        result = analyze(posts)
        self.assertEqual(result["scene"], "final")
        self.assertEqual(result["request_floor"], "5")
        self.assertIn("walkthrough", result["follow_up"])
        self.assertTrue(result["needs_reply"])
        self.assertIn("example.org", result["evidence"])


class PublishedHistory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "review.db")
        for name, value in (("_MEETING_ITEMS", {}), ("_EXECUTION_SNAPSHOT", (None, {})),
                            ("_APPLICANT_SNAPSHOT", {})):
            patcher = patch.object(legacy, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def refresh(self, conn, week, posts):
        board = {"classified": {"in_progress": [dict(id=101, title="Example", url="https://talk.nervos.org/t/101")]}}
        with patch.object(legacy, "load_cache", return_value=board), patch.object(
                legacy, "fetch_topic_posts", return_value=posts), patch.object(
                legacy.project_tracking, "load", return_value={}), patch.object(legacy, "load_data", return_value={}):
            refreshed = legacy.meeting_items_refresh()
            cards = dict(refreshed["applicant_updates"])
            signals.capture(conn, week, refreshed, cards=cards)
            agenda_rounds.sync(conn, week, cards, [], "2026-12-13T12:30:00+00:00")
        return refreshed["items"]["in_progress"]

    def link(self, conn, **resolution):
        basis = {"resolution": dict(review_scene="milestone", request_floor="2", **resolution)}
        conn.execute("""INSERT INTO review_drafts(topic_id,draft_content,basis_json,created_at,reply_week,
                        published_floor,published_at) VALUES('101','example',?,'2026-12-02','2026-12-02',3,'2026-12-03')""",
                     (json.dumps(basis),))

    def test_publication_waits_for_real_supplement_then_reopens_across_weeks(self):
        posts = [MAIN, post(2, "Please review M2.", "2026-12-02")]
        with self.store.transaction() as conn:
            self.assertTrue(self.refresh(conn, "2026-12-02", posts))
            self.link(conn, decision="待补充说明", note="请提供测试结果\n仅供内部：测试隐私")
            posts.append(post(3, "Committee response", "2026-12-03", False))
            posts.append(post(4, "Thanks!", "2026-12-09"))
            waiting, = self.refresh(conn, WEEK, posts)
            self.assertTrue(waiting["execution"]["waiting"])
            self.assertTrue(waiting["execution"]["quiet"])
            self.assertFalse(waiting["execution"]["needs_reply"])
        with self.store.transaction() as conn:
            result = signals.describe(conn, "101", WEEK, meetings=[])
            self.assertTrue(result["waiting"])
            self.assertNotIn("测试隐私", json.dumps(result, ensure_ascii=False))
            posts.append(post(5, "测试结果 https://example.org/results", "2026-12-16"))
            self.assertTrue(self.refresh(conn, "2026-12-16", posts))
            self.assertTrue(signals.describe(conn, "101", WEEK, meetings=[])["waiting"])
            reopened = signals.describe(conn, "101", "2026-12-16", meetings=[])
            self.assertEqual(reopened["scene"], "milestone")
            self.assertEqual(reopened["request_floor"], "5")
            self.assertEqual(reopened["follow_up"], "请提供测试结果")

    def test_confirmed_unpublished_and_edited_floor(self):
        posts = [MAIN, post(2, "Please review M2.", "2026-12-02")]
        with self.store.transaction() as conn:
            self.refresh(conn, WEEK, posts)
            resolution = dict(review_scene="milestone", decision="通过评审", request_floor="2", round="1")
            saved = json.dumps(dict(confirmed_by="host", resolution=resolution))
            conn.execute("""INSERT INTO async_minutes(topic_id,week,title,at,fingerprint,outcome,summary,opinions)
                            VALUES('101','2026-12-02','X','2026-12-02','x','通过评审','',?)""", (saved,))
            active = signals.describe(conn, "101", WEEK, meetings=[])
            self.assertTrue(active["needs_reply"])
            self.assertEqual(active["prior_decision"], "通过评审")
            self.link(conn, decision="通过评审", request_hash=active["request_hash"])
            self.assertFalse(signals.describe(conn, "101", WEEK, meetings=[])["needs_reply"])
            posts[1]["cooked"] = "Please review M2, with added tests."
            self.refresh(conn, WEEK, posts)
            self.assertTrue(signals.describe(conn, "101", WEEK, meetings=[])["needs_reply"])

    def test_linked_milestone_uses_structured_funding_action_not_the_budget(self):
        posts = [MAIN, post(2, "请验收 M1 并拨付第二笔资金。", "2026-12-02")]
        with self.store.transaction() as conn:
            self.refresh(conn, WEEK, posts)
            digest = signals.describe(conn, "101", WEEK, meetings=[])["request_hash"]
            for action in ("", "none", "approve"):
                with self.subTest(action=action):
                    self.link(conn, decision="通过评审", request_hash=digest, budget="40%", funding_action=action)
                    row = signals.describe(conn, "101", WEEK, meetings=[])
                    self.assertEqual(row["needs_reply"], action != "approve")
                    self.assertNotIn("payment_floor", row["review_items"][0])
                    if action != "approve":
                        self.assertTrue(row["payment_requested"])
                        self.assertIn("请款仍待处理", row["reason"])
                    conn.execute("DELETE FROM review_drafts WHERE topic_id='101'")

    def test_courtesy_does_not_revoke_votes_but_edited_link_on_earlier_floor_does(self):
        posts = [MAIN, post(2, 'Please review <a href="https://example.org/first">M2</a>.', "2026-12-09")]
        with self.store.transaction() as conn:
            def sync():
                self.refresh(conn, WEEK, posts)
                return agenda_rounds.read(conn, "101", WEEK)
            prior = sync()
            conn.execute("INSERT INTO meeting_opinions VALUES('101', ?, 'hanssen','通过','同意','2026-12-10')", (WEEK,))
            posts.append(post(3, "Thank you!", "2026-12-11"))
            self.assertEqual(sync()["number"], prior["number"])
            self.assertEqual(len(agenda_rounds.effective(conn, "101", WEEK)), 1)
            posts[1]["cooked"] = 'Please review <a href="https://example.org/v2">M2</a>.'
            edited = sync()
            self.assertEqual(edited["number"], prior["number"] + 1)
            self.assertIn("第 2 楼", edited["change"])
            self.assertEqual(edited["past"][-1]["items"][0]["username"], "hanssen")
            self.assertFalse(agenda_rounds.effective(conn, "101", WEEK))
            self.assertEqual(sync()["number"], edited["number"])
            posts.append(post(4, "New test results", "2026-12-12"))
            self.assertEqual(sync()["number"], prior["number"] + 2)

    def test_published_terminal_reply_blocks_reappearance_if_board_stale(self):
        posts = [MAIN, post(2, "Please review M2.", "2026-12-02")]
        with self.store.transaction() as conn:
            self.refresh(conn, "2026-12-02", posts)
            self.link(conn, decision="关停并部分拨款")
            posts.append(post(4, "Updated demo. Please pay the remaining funds.", "2026-12-09"))
            self.assertFalse(self.refresh(conn, WEEK, posts))
            row = signals.describe(conn, "101", WEEK, meetings=[])
            self.assertTrue(row["terminal"])
            self.assertFalse(row["needs_reply"])
            self.assertFalse(row["request_floor"])

    def test_failed_fetch_preserves_original_request(self):
        posts = [MAIN, post(2, "Please review M2.", "2026-12-02")]
        with self.store.transaction() as conn:
            self.refresh(conn, "2026-12-02", posts)
            self.refresh(conn, WEEK, forum.TopicPosts({"post_stream":{"posts":[MAIN]}, "_fetch_incomplete":True}))
            result = signals.describe(conn, "101", WEEK, meetings=[])
            self.assertEqual(result["request_floor"], "2")
            self.assertTrue(result["warning"])

    def test_settings_are_inherited_and_overrides_can_be_cleared(self):
        with self.store.transaction() as conn:
            signals.save_settings(conn, {"first_days": 3})
            signals.save_settings(conn, {"first_days": "5", "agreed_start": "2026-12-01"}, "101")
            self.assertEqual(signals.settings(conn, "101")["first_days"], 5)
            self.assertEqual(signals.settings(conn, "102")["first_days"], 3)
            signals.save_settings(conn, {"first_days": None}, "101")
            self.assertEqual(signals.settings(conn, "101")["first_days"], 3)
            for value in ({"late_days": -1}, {"strong_cycles": True}, {"agreed_start": "2026-02-30"}, {"any": 1}):
                with self.assertRaises(ValueError):
                    signals.save_settings(conn, value, "101")
