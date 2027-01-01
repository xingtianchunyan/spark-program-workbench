"""Public CellCat thread. Isolated actors, calendar, edits and votes are simulated."""
from copy import deepcopy
import unittest

import test_ballot_provenance as prior
import test_matters_replay as matters
from spark_web import forum_intake, review_calendar, review_matters, review_thread


HOST, A, B, C = matters.HOST, matters.A, matters.B, matters.C
TOPIC, FIRST, NEXT = prior.cell.TOPIC, prior.FIRST, prior.NEXT
URL = "/api/meeting-items/thread?topic_id=" + TOPIC


def bind_wallet_roles(f):
    # Match wallet-only committee sessions on this disposable server only.
    with f.store.transaction() as conn:
        count = conn.execute("UPDATE users SET role='operator' WHERE forum_username IN (?,?,?)",
                             (A, B, C)).rowcount
        if count != 3:
            raise AssertionError("expected three bound voting identities")


class PreviousWeek(unittest.TestCase):
    def setUp(self):
        self.p = prior.BallotProvenance()
        self.addCleanup(self.p.doCleanups)
        self.p.setUp()
        self.f = self.p.f
        bind_wallet_roles(self.f)

    def observe(self, week, n):
        self.p.sync(week, n)
        source = deepcopy(self.f.topic)
        stream = source["post_stream"]
        stream.update(posts=stream["posts"][:n], stream=stream["stream"][:n])
        source.update(highest_post_number=n, posts_count=n)
        forum_intake.capture(self.f.store, dict(id=int(TOPIC)), source, self.f.when)

    def snapshot(self):
        with self.f.store.read_snapshot() as conn:
            return list(conn.iterdump()), self.f.fetch.call_count

    def read(self, who):
        path = URL + "&week=" + NEXT
        plain = self.f.call(who, path)
        self.assertNotIn("cross_week", plain)
        result = self.f.call(who, path + "&compare=previous")
        for key in ("personal", "adopted", "posts", "reference_context"):
            self.assertEqual(result.get(key), plain.get(key))
        return result["cross_week"]

    def assert_unknown(self, result):
        self.assertFalse(result["available"])
        self.assertTrue(result["reason"])
        for field in ("edited", "added", "unavailable"):
            self.assertNotIn(field, result)

    def test_first_vote_then_notes_withdrawal_and_new_floor(self):
        self.observe(FIRST, 22)
        at = self.f.when
        for voter in (A, B):
            self.p.submit(voter, "模拟表态", week=FIRST, decision="拒绝")
        self.f.when = FIRST + "T06:30:00+00:00"
        self.p.submit(A, "只修改留言", week=FIRST)
        self.p.submit(B, "撤回", decision="", week=FIRST)
        self.p.submit(C, "仅留言", week=FIRST)
        self.observe(NEXT, 23)
        self.p.submit(A, "本期补留言", week=NEXT)
        before = self.snapshot()
        result = self.read(A)
        self.assertTrue(result["available"], result)
        self.assertEqual(result["subject"], "pre_review")
        self.assertEqual((result["start"]["week"], result["end"]["week"]), (FIRST, NEXT))
        self.assertNotEqual(result["start"]["version"], result["end"]["version"])
        self.assertEqual(result["added"], [23])
        self.assertEqual(result["edited"], [])
        self.assertIn(at, [r["at"] for r in result["history"]])
        self.assertNotIn("只修改留言", str(result))
        for who in (HOST, B, C):
            self.assert_unknown(self.read(who))
        self.assertEqual(before, self.snapshot())
        self.f.call(A, URL + "&compare=previous", code=400)
        self.f.call(A, URL + "&week=" + NEXT + "&compare=guess", code=400)

    def test_edited_and_hidden_are_distinct_and_missing_origin_is_unknown(self):
        self.observe(FIRST, 22)
        self.p.submit(C, "模拟表态", week=FIRST, decision="拒绝")
        posts = self.f.topic["post_stream"]["posts"]
        posts[19].update(cooked="模拟修订", updated_at="2027-01-01T01:00:00Z")
        posts[21]["hidden"] = True
        self.observe(NEXT, 23)
        result = self.read(C)
        self.assertTrue(result["available"], result)
        self.assertIn(22, result["unavailable"])
        self.assertEqual(result["edited"], [20])
        self.assertEqual(result["added"], [23])
        self.assertNotIn(posts[21]["cooked"], str(result))
        with self.f.store.transaction() as conn:
            key = review_thread._basis_key(TOPIC, FIRST, C, "pre_review")
            saved = review_calendar.get(conn, key)
            conn.execute("DELETE FROM meta WHERE key=?", ("review_thread_versions:" + saved["manifest"],))
        missing = self.read(C)
        self.assert_unknown(missing)
        self.assertTrue(missing["history"])

    def test_no_change_requires_matching_versions(self):
        self.observe(FIRST, 22)
        self.p.submit(C, "模拟表态", week=FIRST, decision="拒绝")
        self.observe(NEXT, 22)
        result = self.read(C)
        self.assertTrue(result["available"], result)
        self.assertEqual(result["start"]["version"], result["end"]["version"])
        self.assertEqual(result["added"] + result["edited"], [])
        with self.f.store.transaction() as conn:
            review_calendar.put(conn, forum_intake.REVIEW_FAILURE + TOPIC, dict(at=self.f.when, reason="offline"))
        self.assert_unknown(self.read(C))


class IndependentHistory(unittest.TestCase):
    def test_supplement_voter_crosses_weeks_without_transferring_a_vote(self):
        m = matters.MatterReplay()
        self.addCleanup(m.doCleanups)
        m.setUp()
        bind_wallet_roles(m.f)
        m.open_overlap()
        m.f.when = "2026-12-31T15:59:59+00:00"
        m.ballot(B, matters.subject(m.view(B), "milestone"), "通过评审", "模拟补评")
        m.f.when = "2026-12-31T16:00:00+00:00"
        # Pilot periods end only when the liaison explicitly confirms the handoff.
        preview = m.f.call(HOST, matters.CALENDAR)["periods"][1]
        self.assertEqual((preview["week"], preview["status"]), (prior.cell.WEEK, "cancelled"))
        m.f.call(HOST, matters.CALENDAR, dict(action="finish", week=prior.cell.WEEK,
                                              revision=preview["revision"], work_version=preview["work_version"]))
        m.refresh_week()
        url = URL + "&week=" + matters.NEXT + "&compare=previous"
        for who in m.f.sessions:
            result = m.f.call(who, url + "&subject=23/milestone")["cross_week"]
            self.assertEqual(result["available"], who == B, result)
            if who == B:
                self.assertEqual(result["start"]["week"], prior.cell.WEEK)
                self.assertEqual(result["end"]["week"], matters.NEXT)
            self.assertFalse(m.f.call(who, url)["cross_week"]["available"])
            self.assertFalse(matters.subject(m.view(who, matters.NEXT), "milestone")["votes"])
        # Recreating the same kind on the same floor must not imply a handoff.
        with m.f.store.transaction() as conn:
            state = review_matters._read(conn, matters.NEXT, TOPIC)
            state["subjects"]["23/milestone"].pop("origin_week")
            review_calendar.put(conn, review_matters._key(matters.NEXT, TOPIC), state)
        self.assertFalse(m.f.call(B, url + "&subject=23/milestone")["cross_week"]["available"])


class PilotCarryReferences(unittest.TestCase):
    def test_quoting_a_new_floor_does_not_confirm_an_inherited_vote(self):
        from test_review_references import link, select

        replay = PreviousWeek()
        self.addCleanup(replay.doCleanups)
        replay.setUp()
        replay.observe(FIRST, 22)
        for voter in prior.VOTERS:
            replay.p.submit(voter, "模拟评审", week=FIRST, decision="拒绝")
        original = replay.p.view(week=FIRST)["items"]
        replay.observe(NEXT, 23)
        member = prior.cell.ZZ
        path = URL + "&week=" + NEXT + "&compare=previous&floor=23"
        page = replay.f.call(member, path)
        self.assertTrue(page["cross_week"]["available"])
        replay.p.submit(member, "只补一句并引用", **link(page, select(page)))
        replay.p.pending(prior.VOTERS)
        self.assertTrue(replay.p.view(member)["carried_confirmation_required"])
        self.assertFalse(replay.p.resolutions())
        opened = replay.f.call(member, path)
        row, = opened["reference_reviews"]
        self.assertEqual(row["username"], member)
        self.assertEqual(row["references"][0]["floor"], 23)

        # A legacy form that resubmits the preselected choice may neither
        # confirm the carried vote nor erase its linked passage.
        replay.p.submit(member, "旧页携带原选项并清除引用", decision="拒绝", code=409, **link(opened))
        self.assertEqual(replay.f.call(member, path)["reference_reviews"], [row])
        replay.p.pending(prior.VOTERS)
        replay.p.submit(member, "本人主动复核", decision="拒绝", confirm_carried=True)
        self.assertEqual(replay.p.view(week=FIRST)["items"], original)
        updated, = replay.f.call(member, path)["reference_reviews"]
        self.assertNotEqual(row["id"], updated["id"])
        # A fresh opinion revision gets its own relationship ID but keeps
        # the same source coordinates, text, visibility and version.
        earlier, = row["references"]
        latest, = updated["references"]
        self.assertNotEqual(earlier.pop("relationship_id"), latest.pop("relationship_id"))
        self.assertEqual(earlier, latest)
        replay.p.pending([who for who in prior.VOTERS if who != member])
        self.assertFalse(replay.p.resolutions())
