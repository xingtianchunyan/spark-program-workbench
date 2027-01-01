"""Four independent sessions replay public Talk material. All actions are simulated."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_cellcat_replay as cell
import test_matters_replay as replay
from spark_web import forum_intake, forum_refresh, legacy, reference_text, server, storage


CHECK = "/api/meeting-items/check-topic"
BATCH = "/api/meeting-items/refresh"


class SafeMaterialRefresh(unittest.TestCase):
    def setUp(self):
        self.r = replay.MatterReplay()
        self.addCleanup(self.r.doCleanups)
        self.r.setUp()
        self.f = self.r.f
        self.enterContext(patch.object(legacy, "fetch_topic_posts",
                                       side_effect=AssertionError("Use the validated full topic")))
        self.f.when = "2026-12-29T07:00:00+00:00"

    def before_change(self):
        self.original = self.f.old_vote()
        self.f.when = "2026-12-29T07:00:00+00:00"

    def unchanged(self):
        for who in self.f.sessions:
            value = self.f.view(who)
            for field in ("votes", "number", "floor", "items", "pending_reviewers", "suspended"):
                self.assertEqual(value[field], self.original[field], (who, field))
        self.assertFalse(self.f.store.review_drafts())
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def check(self, who):
        value = self.f.call(who, CHECK, cell.SUBJECT)
        self.assertEqual(value["username"], who)
        self.assertTrue(value["can_check_topic"])
        self.assertEqual(value["can_refresh_topic"], who == cell.HOST)
        self.assertEqual(value["votes"], self.original["votes"])
        check = value["topic_check"]
        self.assertEqual((check["outcome"], check["changed_floors"]), ("review", [23]))
        self.assertTrue(check["message"])
        self.assertTrue(check["version"])
        preview = check["preview"]
        self.assertFalse(preview["adopted"] or preview["can_reference"])
        self.assertEqual((preview["topic_id"], preview["week"], preview["check_version"]),
                         (cell.TOPIC, cell.WEEK, check["version"]))
        post, = preview["posts"]
        self.assertEqual((post["floor"], post["post_id"], post["role"]), (23, 28799, "applicant"))
        self.assertIn("结项验收", post["text"])
        self.assertNotIn("cooked", post)
        return dict(**cell.SUBJECT, version=check["version"])

    def test_candidate_only_visible_in_check_and_cannot_be_cited(self):
        self.before_change()
        post = self.f.topic["post_stream"]["posts"][-1]
        post["cooked"] = "<p>test@example.com</p>" + post["cooked"] + "x" * 6000
        def snapshot():
            with self.f.store.read_snapshot() as conn:
                return list(conn.iterdump())
        before = snapshot()
        for who in self.f.sessions:
            candidate = self.f.call(who, CHECK, cell.SUBJECT)["topic_check"]["preview"]
            row, = candidate["posts"]
            self.assertTrue(row["partial"])
            self.assertEqual(len(row["text"]), 4096)
            self.assertNotIn("test@example.com", str(candidate))
            with self.f.store.read_snapshot() as conn, self.assertRaises(storage.ReviewConflict):
                reference_text._resolve(conn, cell.TOPIC, dict(floor=23, post_id=row["post_id"],
                                        revision=row["revision"], start=0, end=3), {})
        self.assertEqual(snapshot(), before)
        self.unchanged()

    def test_nonmember_and_missing_csrf_never_read_talk(self):
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE users SET forum_username='outsider' WHERE username='operator'")
        for path, data in ((CHECK, cell.SUBJECT), (BATCH, {}), (cell.REFRESH, cell.SUBJECT)):
            self.f.call(cell.HOST, path, data, 403)
            code, _ = self.f.app.call(path, data, token=self.f.sessions[cell.ZZ]["token"], csrf=False)
            self.assertEqual(code, 403)
        self.f.fetch.assert_not_called()
        legacy.fetch_topic_posts.assert_not_called()

    def test_cold_read_neither_fetches_nor_opens_another_round(self):
        self.before_change()
        with patch.object(legacy, "_MEETING_ITEMS", {"items": {}, "updated_at": ""}):
            for who in self.f.sessions:
                self.f.call(who, "/api/meeting-items")
            self.f.fetch.assert_not_called()
            legacy.fetch_topic_posts.assert_not_called()
            self.unchanged()

    def test_preview_keeps_all_votes_and_only_liaison_can_adopt_once(self):
        self.before_change()
        cached = deepcopy(legacy.meeting_items_get(refresh_if_empty=False))
        for who in self.f.sessions:
            request = self.check(who)
            if who != cell.HOST:
                self.f.call(who, cell.REFRESH, request, 403)
        self.assertEqual(self.f.fetch.call_count, len(self.f.sessions))
        self.f.fetch.assert_called_with(cell.TOPIC, ingest=False)
        self.assertEqual(legacy.meeting_items_get(refresh_if_empty=False), cached)
        with self.f.store.read_snapshot() as conn:
            self.assertFalse(forum_intake.read(conn, cell.TOPIC))
        self.f.call(cell.HANS, "/api/meeting-items/continuity", {})
        self.unchanged()
        request = self.check(cell.HOST)
        self.f.when = "2026-12-29T07:03:00+00:00"
        self.f.call(cell.HOST, cell.REFRESH, request)
        self.f.fetch.assert_called_with(cell.TOPIC, ingest=False)
        self.f.call(cell.HOST, cell.REFRESH, request, 409)
        for who in self.f.sessions:
            value = self.f.view(who)
            self.assertEqual((value["number"], value["floor"], value["votes"]), (5, 23, {}))
            self.f.check_original(value, True)
        self.r.no_formal_decision()

    def test_commit_rejects_revised_floor_and_peers_voting_during_fetch(self):
        self.before_change()
        request = self.check(cell.HOST)
        post = self.f.topic["post_stream"]["posts"][-1]
        post.update(cooked=post["cooked"] + " 模拟补充验收依据", updated_at="2026-12-29T06:55:00Z")
        self.f.call(cell.HOST, cell.REFRESH, request, 409)
        self.unchanged()
        request = self.check(cell.HOST)

        def concurrent(topic, **_):
            self.assertEqual(topic, cell.TOPIC)
            self.f.vote(cell.HANS, self.f.view(cell.HANS), "暂无沟通", "模拟另一人的新表态")
            return self.f.topic

        self.f.fetch.side_effect = concurrent
        self.f.call(cell.HOST, cell.REFRESH, request, 409)
        current = self.f.view(cell.YIXIU)
        self.assertEqual((current["number"], current["floor"]), (4, 20))
        self.assertEqual(current["votes"], {"提醒更新": 1, "暂无沟通": 1})
        self.assertFalse(current["suspended"])

    def test_same_material_updates_without_reopening_and_failed_check_is_local(self):
        self.before_change()
        source = deepcopy(self.f.topic)
        source.update(posts_count=22, highest_post_number=22)
        source["post_stream"]["posts"].pop()
        source["post_stream"]["stream"].pop()
        self.f.fetch.return_value = source
        for who in (cell.YIXIU, cell.HOST):
            check = self.f.call(who, CHECK, cell.SUBJECT)["topic_check"]
            self.assertEqual((check["outcome"], check["changed_floors"]), ("updated", []))
            self.assertNotIn("preview", check)
        with self.f.store.read_snapshot() as conn:
            saved = forum_intake.read(conn, cell.TOPIC)
            self.assertEqual(saved["highest"], 22)
        batch = self.f.call(cell.HANS, BATCH, {})
        self.assertEqual(batch["checks"][cell.TOPIC]["outcome"], "updated")
        self.assertEqual(batch["status"], "ok")
        self.assertEqual(batch["applicant_updates"][cell.TOPIC]["latest_op_floor"], 20)
        self.unchanged()
        source["post_stream"]["posts"].pop(5)
        self.f.call(cell.ZZ, CHECK, cell.SUBJECT, 409)
        self.assertFalse(forum_refresh.running())
        with self.f.store.read_snapshot() as conn:
            self.assertEqual(forum_intake.read(conn, cell.TOPIC), saved)
        self.assertFalse(self.f.view(cell.ZZ)["materials"]["pending"])
        self.unchanged()

    def test_batch_isolates_incomplete_topic_for_voter_and_liaison(self):
        self.before_change()
        board = legacy.load_cache()["classified"]["in_progress"]
        board.append(dict(id=int(replay.TRANFR), title="Tranfr", author="SalmanDev", posts_count=30,
                          highest_post_number=30, url="https://talk.nervos.org/t/10644"))
        server._sync_agenda(legacy.meeting_items_get(refresh_if_empty=False))

        def fetch(key, **_):
            if key == cell.TOPIC:
                return self.f.topic
            self.assertEqual(key, replay.TRANFR)
            raise RuntimeError("private upstream error")

        self.f.fetch.side_effect = fetch
        for who in (cell.HANS, cell.HOST):
            batch = self.f.call(who, BATCH, {})
            checks = batch["checks"]
            self.assertEqual(checks[cell.TOPIC]["outcome"], "review")
            self.assertEqual(checks[cell.TOPIC]["changed_floors"], [23])
            row, = checks[cell.TOPIC]["preview"]["posts"]
            self.assertEqual(row["floor"], 23)
            self.assertLessEqual(len(row["text"]), 512)
            self.assertNotIn("preview", checks[replay.TRANFR])
            self.assertEqual(checks[replay.TRANFR]["outcome"], "failed")
            self.assertNotIn("private upstream error", str(checks))
            self.assertTrue(all(call.kwargs == {"ingest": False} for call in self.f.fetch.call_args_list))
            self.f.call(who, "/api/meeting-items/continuity", {})
            self.unchanged()
        self.assertFalse(forum_refresh.running())

    def test_first_pre_review_can_check_before_a_round_exists(self):
        # Simulated first presentation with a real proposal, no prior seat.
        board = legacy.load_cache()["classified"]
        board["spark_program"]["pre_review"] = [
            dict(id=int(replay.TRANFR), title="Tranfr", author="SalmanDev", posts_count=1,
                 highest_post_number=1, url="https://talk.nervos.org/t/10644")]
        post = replay.tranfr_posts()[0]
        self.f.fetch.return_value = dict(id=int(replay.TRANFR), posts_count=1, highest_post_number=1,
                                         post_stream=dict(posts=[post], stream=[post["id"]]))
        url = f"{cell.OPINIONS}?topic_id={replay.TRANFR}&week={cell.WEEK}"
        for who in self.f.sessions:
            view = self.f.call(who, url)
            self.assertTrue(view["can_check_topic"])
            self.assertEqual(view["can_refresh_topic"], who == cell.HOST)
        self.f.fetch.assert_not_called()
        value = self.f.call(cell.ZZ, CHECK, dict(topic_id=replay.TRANFR, week=cell.WEEK))
        self.assertEqual(value["topic_check"]["outcome"], "updated")
        self.assertEqual(value["floor"], 1)
        self.assertFalse(value["votes"])
        self.f.fetch.assert_called_once_with(replay.TRANFR, ingest=False)

    def test_cold_partial_batch_publishes_only_the_safe_project(self):
        self.before_change()
        board = legacy.load_cache()["classified"]
        board["in_progress"].append(dict(id=int(replay.TRANFR), title="Tranfr", author="SalmanDev",
                                         posts_count=30, highest_post_number=30, url="https://talk.nervos.org/t/10644"))
        posts = replay.tranfr_posts()
        other = dict(id=int(replay.TRANFR), posts_count=30, highest_post_number=30,
                     post_stream=dict(posts=posts, stream=[p["id"] for p in posts]))
        self.f.fetch.side_effect = lambda k, **kw: other if k == replay.TRANFR else self.f.topic
        with patch.object(legacy, "_MEETING_ITEMS", {}):
            result = self.f.call(cell.ZZ, BATCH, {})
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["checks"][cell.TOPIC]["outcome"], "review")
            self.assertEqual(result["checks"][replay.TRANFR]["outcome"], "updated")
            cached = self.f.call(cell.HANS, "/api/meeting-items?cached=1")
            self.assertEqual(set(cached["applicant_updates"]), {replay.TRANFR})
            self.assertFalse(cached["last_success_at"])
            self.f.call(cell.HANS, "/api/meeting-items/continuity", {})
            self.unchanged()

    def test_independent_payment_changes_are_never_silently_adopted(self):
        # Deliberate edits of a real payment sentence, not historical payment amounts.
        posts = replay.tranfr_posts()
        post = posts[-1]
        post["cooked"] = post["cooked"].replace("requesting remaining milestone payment.",
                                                "requesting remaining milestone payment of 20,000 CKB.")
        self.r.load_tranfr(posts)

        def payment(who):
            return replay.subject(self.r.view(who), "payment", 30)

        self.r.ballot(cell.HANS, payment(cell.HANS), "同意拨款", "模拟原额度")
        self.f.when = "2026-12-29T08:00:00+00:00"
        post.update(cooked=post["cooked"].replace("20,000 CKB", "30,000 CKB"),
                    updated_at="2026-12-29T07:30:00Z")
        target = dict(topic_id=replay.TRANFR, week=cell.WEEK)
        check = self.f.call(cell.HOST, CHECK, target)["topic_check"]
        self.assertEqual(check["outcome"], "review")
        self.assertEqual(payment(cell.ZZ)["votes"], {"同意拨款": 1})
        self.r.ballot(cell.YIXIU, payment(cell.YIXIU), "暂缓拨款", "模拟追加意见")
        self.f.call(cell.HOST, cell.REFRESH, dict(**target, version=check["version"]), 409)
        self.assertEqual(payment(cell.HOST)["votes"], {"同意拨款": 1, "暂缓拨款": 1})
        prior = payment(cell.HANS)
        revised = self.f.call(cell.HOST, CHECK, target)["topic_check"]
        self.assertNotEqual(check["version"], revised["version"])
        self.assertEqual(revised["changed_floors"], [30])
        self.f.call(cell.HOST, cell.REFRESH, dict(**target, version=revised["version"]))
        self.r.ballot(cell.HANS, prior, "同意拨款", "旧版本不得确认新额度", 409)
        for who in self.f.sessions:
            item = payment(who)
            self.assertEqual(item["votes"], {})
            self.assertCountEqual([r["username"] for r in item["items"] if r["needs_review"]],
                                  [cell.HANS, cell.YIXIU])
        self.r.ballot(cell.HANS, payment(cell.HANS), "暂缓拨款", "复核新额度后表态")
        current = payment(cell.HOST)
        self.assertEqual(current["votes"], {"暂缓拨款": 1})
        self.assertEqual([r["username"] for r in current["items"] if r["needs_review"]], [cell.YIXIU])
        self.r.no_formal_decision()
