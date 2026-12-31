"""Four offline sessions replaying public CellCat posts. All votes, dates and phases here are simulated."""
import unittest

import test_cellcat_replay as cell
from spark_web import legacy, review_calendar, server, weekly_minutes


FIRST, NEXT = "2026-12-30", "2027-01-06"
VOTERS = (cell.ZZ, cell.HANS, cell.YIXIU)


class BallotProvenance(unittest.TestCase):
    def setUp(self):
        self.f = cell.CellCatReplay()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE sessions SET expires_at='2027-01-15T00:00:00+00:00'")

    def sync(self, week, count):
        """Stage the captured floors in a pre-review, without fetching or publishing."""
        self.f.when = week + "T06:00:00+00:00"
        posts = self.f.topic["post_stream"]["posts"][:count]
        card = dict(id=int(cell.TOPIC), title="CellCat", author=cell.OWNER, posts_count=count,
                    highest_post_number=count, url=f"https://talk.nervos.org/t/{cell.TOPIC}")
        board = dict(spark_program=dict(pre_review=[card]))
        legacy.load_cache.return_value = dict(classified=board)
        current, snapshots, observations, history = legacy.collect_known_posts(
            board, lambda _: posts, self.f.when, {})
        # CellCatReplay patches these for each isolated server instance.
        legacy._MEETING_ITEMS = current
        legacy._APPLICANT_SNAPSHOT = snapshots
        legacy._EXECUTION_SNAPSHOT = (current["applicant_updates"], observations)
        legacy._TOPIC_SNAPSHOT = (current["applicant_updates"], history)
        server._sync_agenda(current)

    def view(self, who=cell.HOST, week=NEXT):
        return self.f.call(who, f"{cell.OPINIONS}?topic_id={cell.TOPIC}&week={week}")

    def submit(self, who, note, *, week=NEXT, opened=None, code=200, **extra):
        previous = opened or self.view(who, week)
        return self.f.call(who, cell.OPINIONS, dict(topic_id=cell.TOPIC, week=week, note=note,
                           number=previous["number"], material=previous["material"], **extra), code)

    def resolutions(self, week=NEXT):
        with self.f.store.read_snapshot() as conn:
            return [row["decision"] for row in weekly_minutes.resolutions(conn, week)]

    def carried(self, count):
        self.sync(FIRST, 22)
        for voter in VOTERS:
            self.submit(voter, "预算不合理" if voter == cell.ZZ else "", decision="拒绝", week=FIRST)
        self.assertEqual(self.resolutions(FIRST), [])
        prior = self.view(week=FIRST)["items"]
        self.sync(NEXT, count)
        now = self.view()
        self.assertEqual((now["bucket"], bool(now["warning"])), ("pre_review", count == 23))
        self.assertEqual([r.get("origin_week") for r in now["items"]], [FIRST] * 3)
        return prior

    def pending(self, expected):
        def votes(member, groups):
            tasks = self.f.call(member, "/api/committee-tasks?contract=v1")["tasks"]
            return [r for group in groups for r in tasks[group]
                    if r["topic_id"] == cell.TOPIC and r["kind"] == "vote"]
        self.assertCountEqual(self.view()["pending_reviewers"], expected)
        liaison = votes(cell.HOST, ["waiting", "followup"])
        self.assertCountEqual([m for r in liaison for m in r["missing"]], expected)
        for voter in VOTERS:
            self.assertEqual(bool(votes(voter, ["vote"])), voter in expected)

    def test_new_material_comment_does_not_reconfirm_anyone(self):
        prior = self.carried(23)
        self.pending(VOTERS)
        for voter in VOTERS:
            opened = self.view(voter)
            current = self.submit(voter, "补充留言", opened=opened)
            self.submit(voter, "旧页", opened=opened, code=409)
            item, = [r for r in current["items"] if r["username"] == voter]
            self.assertEqual((item["decision"], item["origin_week"], item["note"]), ("拒绝", FIRST, "补充留言"))
            self.assertEqual(item["decision_at"], prior[0]["updated_at"])
            self.pending(VOTERS)
        self.sync(NEXT, 23)
        self.pending(VOTERS)
        for i, voter in enumerate(VOTERS):
            self.submit(voter, "本人已复核", decision="拒绝", confirm_carried=True)
            self.pending(VOTERS[i+1:])
        self.assertEqual(self.view(week=FIRST)["items"], prior)
        self.assertFalse(self.f.store.query("SELECT * FROM sync_jobs"))

    def test_two_comments_do_not_create_an_automatic_rejection(self):
        prior = self.carried(22)
        self.submit(cell.ZZ, "材料不全")
        self.submit(cell.HANS, "目标不清晰")
        self.assertEqual(self.resolutions(), [])
        self.sync(NEXT, 22)
        self.assertEqual(self.resolutions(), [])
        self.submit(cell.ZZ, "材料不全", decision="拒绝", confirm_carried=True)
        self.assertEqual(self.resolutions(), [])
        self.submit(cell.HANS, "目标不清晰", decision="拒绝", confirm_carried=True)
        self.assertEqual(self.resolutions(), ["拒绝"])
        self.assertEqual(self.view(week=FIRST)["items"], prior)

    def test_repeated_comments_across_another_week_preserve_original_time(self):
        prior = self.carried(23)
        self.submit(cell.ZZ, "本周留言")
        # Hand off the still-unresolved application, otherwise unchanged
        # evidence is correctly routed back to its open previous period.
        with self.f.store.transaction() as conn:
            review_calendar.finish(conn, NEXT, "2027-01-12T12:30:00+00:00", [cell.TOPIC])
        following = "2027-01-13"
        self.sync(following, 23)
        self.submit(cell.ZZ, "继续补充", week=following)
        self.sync(following, 23)
        latest = self.view(week=following)
        own, = [r for r in latest["items"] if r["username"] == cell.ZZ]
        self.assertEqual((own["origin_week"], own["decision_at"]), (FIRST, prior[0]["updated_at"]))
        self.assertEqual(own["note"], "继续补充")
        self.assertCountEqual(latest["pending_reviewers"], VOTERS)
        self.assertEqual(self.resolutions(following), [])
        self.assertEqual(self.view(week=FIRST)["items"], prior)

    def test_late_publication_cannot_resurrect_inherited_decision_from_note(self):
        self.carried(22)
        self.submit(cell.HANS, "我的本期留言")
        draft = self.f.store.save_review_draft(cell.TOPIC, "CellCat", "", "", "模拟回复", reply_week=FIRST)
        with self.f.store.transaction() as conn:
            conn.execute("UPDATE review_drafts SET published_post_id=28672, published_floor=22 WHERE id=?", (draft,))
        current = self.view()
        self.assertEqual(current["votes"], {})
        self.assertEqual([(r["username"], r["note"]) for r in current["items"]], [(cell.HANS, "我的本期留言")])

    def test_explicit_withdrawal_is_not_a_note_or_reconfirmation(self):
        self.carried(23)
        withdrawn = self.submit(cell.ZZ, "暂不表态", decision="", confirm_carried=True)
        own, = [r for r in withdrawn["items"] if r["username"] == cell.ZZ]
        self.assertFalse(own.get("origin_week"))
        self.assertEqual(own["decision"], "")
        self.assertEqual(withdrawn["votes"].get("拒绝", 0), 2)
        self.assertEqual(self.resolutions(), [])

    def test_new_round_note_does_not_hide_a_previous_rounds_pending_vote(self):
        self.f.old_vote()
        self.f.when = "2026-12-29T09:10:00+00:00"
        self.f.call(cell.HOST, cell.REFRESH, cell.SUBJECT)
        self.submit(cell.ZZ, "新一轮只补留言", week=cell.WEEK)
        for who in self.f.sessions:
            current = self.f.view(who)
            self.assertEqual(current["votes"], {})
            self.f.check_original(current, True)
        self.f.vote(cell.ZZ, self.f.view(cell.ZZ), "待补充说明", "本人已核对")
        self.f.check_original(self.f.view(cell.HOST), False)
