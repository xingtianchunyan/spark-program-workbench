"""Tranfr #10644/30 public excerpt. Amounts, #31 and four members' actions are simulated."""
import unittest

import test_matters_replay as replay
from test_matters_replay import A, B, C, HOST, TRANFR, subject


class PaymentAmendments(unittest.TestCase):
    def setUp(self):
        self.r = replay.MatterReplay()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()
        self.f = self.r.f
        posts = replay.tranfr_posts()
        posts[-1]["cooked"] = posts[-1]["cooked"].replace(
            "requesting remaining milestone payment", "requesting remaining milestone payment of 20,000 CKB")
        self.r.load_tranfr(posts)
        original = subject(self.r.view(A), "payment", 30)
        self.r.act(A, "vote", original, id=original["id"], decision="同意拨款", note="模拟原请款",
                   suggested_amount="20,000", suggested_currency="CKB")
        view = self.r.view(B)
        if not any(item["id"] == "30/final" for item in view["matters"]["items"]):
            view = self.r.act(B, "propose", view["matters"], kind="final", floor=30)
        self.r.ballot(B, subject(view, "final", 30), "通过并结项", "只核对交付")
        self.stale = subject(self.r.view(C), "payment", 30)
        self.assertEqual(self.stale["votes"], {"同意拨款": 1})

    def reply(self, body):
        self.f.when = "2026-12-29T08:00:00+00:00"
        at = "2026-12-29T07:30:00Z"
        source = self.f.fetch.return_value
        stream = source["post_stream"]
        post = dict(id=12345678, topic_id=int(TRANFR), post_number=31, reply_to_post_number=30,
                    username=stream["posts"][-1]["username"], cooked=body, created_at=at, updated_at=at)
        stream["posts"].append(post)
        stream["stream"].append(post["id"])
        source.update(posts_count=31, highest_post_number=31)

    def adopt(self, body):
        self.reply(body)
        target = dict(topic_id=TRANFR, week=replay.cell.WEEK)
        with self.f.store.read_snapshot() as conn:
            before = list(conn.iterdump())
        check = self.f.call(HOST, "/api/meeting-items/check-topic", target)["topic_check"]
        self.assertEqual((check["outcome"], check["changed_floors"]), ("review", [31]))
        self.assertFalse(check["preview"]["adopted"])
        self.assertIn(body, check["preview"]["posts"][0]["text"])
        with self.f.store.read_snapshot() as conn:
            self.assertEqual(list(conn.iterdump()), before)
        self.f.call(HOST, replay.cell.REFRESH, dict(**target, version=check["version"]))

    def assert_old_vote_suspended(self):
        old = subject(self.r.view(C), "payment", 30)
        self.assertEqual(old["votes"], {})
        vote, = old["items"]
        self.assertTrue(vote["needs_review"])
        self.assertEqual((vote["username"], vote["note"], vote["suggested_amount"]), (A, "模拟原请款", "20000"))
        self.r.ballot(C, self.stale, "同意拨款", "未刷新的旧页", 409)
        return old

    def test_reply_replaces_only_the_payment(self):
        self.adopt("金额更正为 30,000 CKB。")
        old = self.assert_old_vote_suspended()
        self.assertTrue(old["read_only"])
        self.r.ballot(C, old, "同意拨款", "刷新后仍提交旧楼", 409)
        view = self.r.view(C)
        new = subject(view, "payment", 31)
        self.assertEqual((new["votes"], new["items"]), ({}, []))
        self.assertEqual(subject(view, "final", 30)["votes"], {"通过并结项": 1})
        self.r.ballot(C, new, "同意拨款", "核对新申请")
        after = self.r.view(HOST)
        self.assertEqual(subject(after, "payment", 30)["votes"], {})
        current = subject(after, "payment", 31)
        self.assertEqual(current["votes"], {"同意拨款": 1})
        self.assertEqual([vote["username"] for vote in current["items"]], [C])
        self.r.no_formal_decision()

    def test_discovery_suspends_before_adoption_without_transferring_votes(self):
        self.reply("请款金额改为 30,000 CKB。")
        self.r.act(C, "discover", self.r.view(C)["matters"])
        self.assert_old_vote_suspended()
        view = self.r.view(HOST)
        self.assertEqual((view["materials"]["basis_floor"], view["materials"]["latest_floor"]), (30, 31))
        for item in view["matters"]["items"]:
            if item["id"] == "31/payment":
                self.assertFalse(item["votes"] or item["items"])
        self.r.no_formal_decision()

    def test_unclear_amount_allows_delivery_but_blocks_funding(self):
        self.adopt("请款金额是否能改为 30,000 CKB？")
        self.assert_old_vote_suspended()
        self.f.when = "2026-12-29T09:00:00+00:00"
        for who in (A, C):
            view = self.r.view(who)
            vote = dict(topic_id=TRANFR, week=replay.cell.WEEK, number=view["number"], material=view["material"],
                        review_scene="milestone", decision="通过评审", note="只确认交付")
            if who == A:
                self.f.call(who, replay.cell.OPINIONS, dict(vote, budget="40%"), 409)
            saved = self.f.call(who, replay.cell.OPINIONS, vote)
        self.assertEqual(saved["majority"], "通过评审")
        weeks = self.f.call(HOST, "/api/business-records")["weeks"]
        row, = [r for w in weeks if w["week"] == replay.cell.WEEK for r in w["rows"] if r["topic_id"] == TRANFR]
        approval = dict(key=row["key"], revision=row["revision"], week=replay.cell.WEEK, review_scene="milestone",
                        decision="通过评审", milestone_id="M2", funding_action="approve", budget="40%",
                        grant_usd="1000", grant_ckb="200000", paid_ckb="40000", reserved_ckb="0",
                        grant_source="模拟立项通知", note="模拟审批")
        minutes = self.f.store.query("SELECT * FROM async_minutes ORDER BY id")
        # #22 is an unrelated applicant comment. A different floor must not bypass the hold.
        for floor in ("30", "31", "", "22"):
            with self.subTest(floor=floor):
                error = self.f.call(HOST, "/api/weekly-minutes/confirm", dict(approval, request_floor=floor), 400)
                self.assertIn("请款", error["error"])
        self.assertEqual(self.f.store.query("SELECT * FROM async_minutes ORDER BY id"), minutes)
        meeting = replay.weekly_minutes.meeting(self.f.store, "async-" + replay.cell.WEEK)
        self.assertEqual(meeting["resolutions"], [])
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def test_demo_transfer_amount_does_not_replace_a_request(self):
        self.adopt("补充验收材料：测试转账 30,000 CKB，仅用于演示。")
        view = self.r.view(C)
        self.assertEqual(subject(view, "payment", 30)["votes"], {"同意拨款": 1})
        self.assertNotIn("31/payment", [item["id"] for item in view["matters"]["items"]])
        self.r.no_formal_decision()

    def test_only_current_application_can_be_approved_once(self):
        from spark_web import execution_funds
        from test_execution_funds import record

        self.adopt("请款金额由 20,000 CKB 调整至 30,000 CKB。")
        with self.f.store.read_snapshot() as conn:
            def validate(floor, meetings=()):
                row = record(main_post_url=TRANFR, request_floor=floor, grant_source="模拟立项依据")
                execution_funds.validate_snapshot(conn, TRANFR, row, week=replay.cell.WEEK, meetings=meetings)

            for floor in ("30", "22", ""):
                with self.assertRaisesRegex(ValueError, "请款"):
                    validate(floor)
            validate("31")
            prior = record(main_post_url=TRANFR, request_floor="30", milestone_id="old", round="1",
                           budget="10%", payout_ckb="20000")
            with self.assertRaisesRegex(ValueError, "原申请已经批准"):
                validate("31", [dict(date="2026-12-24", resolutions=[prior])])
        self.r.no_formal_decision()

    def test_upgrade_rechecks_full_verified_body_without_rewriting_old_events(self):
        from spark_web import execution_signals, review_calendar

        self.adopt("请款金额改为 30,000 CKB。")
        key = "execution_history:" + TRANFR
        with self.f.store.transaction() as conn:
            source = review_calendar.get(conn, key)
            event = next(e for e in source["events"] if e["floor"] == 31)
            event.update(intent_version=4, summary="请款金额改为 30,000 CKB")
            event.pop("amendment")
            review_calendar.put(conn, key, source)
        self.assert_old_vote_suspended()
        with self.f.store.read_snapshot() as conn:
            self.assertEqual(review_calendar.get(conn, key), source)
            event["digest"] = execution_signals.request_digest("a different revision")
            projected = execution_signals._reassess(conn, TRANFR, source)
            self.assertFalse(any(e.get("amendment") for e in projected["events"] if e["floor"] == 31))
