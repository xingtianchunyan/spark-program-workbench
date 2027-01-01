"""Read-only reconstruction of committee records. All decisions below are simulated."""
import json
from pathlib import Path
import tempfile
import unittest

import test_cellcat_replay as cell
import test_matters_replay as matters
from spark_web import lifecycle_reviews, meeting_drafts, project_lifecycle, storage


def selected(rows, kind):
    return [r for r in rows if r["kind"] == kind]


def read(store, meetings=()):
    with store.read_snapshot() as c:
        c.execute("PRAGMA query_only=ON")
        result = lifecycle_reviews.events(c, cell.TOPIC, meetings=meetings)
        assert c.total_changes == 0
    return result


class PeriodHistory(unittest.TestCase):
    def setUp(self):
        self.fixture = matters.MatterReplay()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.store = self.fixture.f.store

    def test_cellcat_correction_keeps_source_and_does_not_remint_automatic_outcome(self):
        self.fixture.test_morning_reminders_and_evening_final_are_not_two_against_one()
        results = read(self.store)
        self.assertEqual(results, read(self.store))
        self.assertEqual(selected(results, "decision"), [])
        opinions = selected(results, "opinion")
        self.assertCountEqual([(r["actor"], r["floor"], r["round"], r["historical"]) for r in opinions],
                              [(matters.A, 20, "4", True), (matters.B, 20, "4", True), (matters.C, 23, "5", False)])
        self.assertTrue(all(len(r["material_version"]) == 64 for r in opinions))
        ids = {r["id"] for r in results}
        self.assertEqual(len(ids), len(results))
        for row in results:
            self.assertTrue(set(row["related"]) <= ids)
        self.assertNotIn("模拟评审", json.dumps(results, ensure_ascii=False))

    def test_disputed_subjects_retain_their_own_provenance(self):
        self.fixture.test_same_floor_disagreement_requires_liaison_and_never_transfers_votes()
        results = read(self.store)
        joined, = selected(results, "merge")
        self.assertEqual(joined["actor"], cell.HOST)
        self.assertEqual(joined["floor"], 23)
        self.assertEqual(len(joined["related"]), 2)
        self.assertTrue({r["id"] for r in selected(results, "matter")} >= set(joined["related"]))
        self.assertTrue(any(r.get("matter_kind") and r["historical"] for r in selected(results, "opinion")))

    def test_two_requests_on_tranfr_floor_do_not_require_a_ballot_to_be_visible(self):
        self.fixture.load_tranfr()
        with self.store.read_snapshot() as c:
            results = lifecycle_reviews.events(c, matters.TRANFR, meetings=[])
        subjects = selected(results, "matter")
        self.assertTrue(any(r["matter_kind"] == "payment" and r["floor"] == 30 for r in subjects))
        self.assertTrue(all(r["detected"] and r["warning"] for r in subjects))
        self.assertFalse(selected(results, "opinion") or selected(results, "decision"))


class DecisionHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = storage.Store(Path(tmp.name) / "history.db")
        self.doc = dict(main_post_url="https://talk.nervos.org/t/11308", project="CellCat", round="R04",
                        decision="提醒更新", request_floor="20", note="private reason", internal_note="private note")
        self.meeting = dict(id="M", date="2026-12-29", resolutions=[self.doc])
        self.basis = dict(meeting_id="M", resolution_index=0, resolution=self.doc,
                          resolution_fingerprint=meeting_drafts.resolution_fingerprint("M", 0, self.doc))

    def draft(self, login=cell.ZZ):
        uid = self.store.save_review_draft(cell.TOPIC, "CellCat", "", "模板", "private reply message",
                                           basis=self.basis, reply_week=cell.WEEK)
        self.assertIsInstance(uid, int)
        draft = self.store.review_document(uid)
        self.store.comment_on_review_draft(uid, draft["revision"], 0, 7, "private review", login)
        return self.store.mark_review_draft(uid, login, revision=draft["revision"])

    def test_local_reviewer_needs_a_single_active_binding_and_login_stays_private(self):
        self.draft("private-login")
        sql = "INSERT INTO users VALUES (?, '', 'viewer', ?, 1, '')"
        for name in (None, "private-login", "conflicting-login"):
            if name:
                with self.store.transaction() as c:
                    c.execute(sql, (name, cell.HANS))
            rows = read(self.store, [self.meeting])
            self.assertNotIn("private-login", json.dumps(rows))
            for kind in ("comment", "review"):
                entry, = selected(rows, kind)
                if name == "private-login":
                    self.assertEqual(entry["actor"], cell.HANS)
                else:
                    self.assertNotIn("actor", entry)
                    self.assertIn("待核实", entry["warning"])

    def test_prior_version_keeps_its_own_review(self):
        draft = self.draft()
        self.store.change_round(draft["id"], draft["round_token"], cell.HOST)
        rows = read(self.store, [self.meeting])
        current, = [r for r in selected(rows, "draft") if not r["historical"]]
        prior, = [r for r in selected(rows, "draft") if r["historical"]]
        self.assertNotEqual(current["id"], prior["id"])
        for kind in ("comment", "review"):
            entry, = selected(rows, kind)
            self.assertTrue(entry["historical"])
            self.assertEqual(entry["related"], [prior["id"]])

    def test_validated_link_from_minutes_to_review_and_reply(self):
        draft = self.draft()
        self.store.set_draft_publication(draft["id"], draft["revision"], cell.ZZ,
            dict(id=28672, post_number=22, url="https://talk.nervos.org/t/11308/22", created_at="2026-12-24"))
        rows = read(self.store, [self.meeting])
        decision, = selected(rows, "decision")
        source, = selected(rows, "draft")
        self.assertEqual(source["related"], [decision["id"]])
        self.assertEqual((source["round"], source["floor"]), ("4", 20))
        self.assertEqual(decision["row_digest"], storage.checksum(self.doc))
        for kind in ("comment", "review", "reply"):
            row, = selected(rows, kind)
            self.assertEqual(row["related"], [source["id"]])
            self.assertEqual(row["draft_id"], draft["id"])
        self.assertEqual(row["floor"], 22)
        self.assertNotIn("private", json.dumps(rows))
        with self.store.transaction() as c:
            c.execute("UPDATE review_drafts SET published_url='https://talk.nervos.org/t/10644/22'")
        mismatched, = selected(read(self.store, [self.meeting]), "reply")
        self.assertNotIn("floor", mismatched)
        self.assertNotIn("post_id", mismatched)
        self.assertTrue(mismatched.get("warning"))

    def test_cross_topic_snapshot_cannot_be_promoted_to_a_decision(self):
        other = dict(self.doc, main_post_url="https://talk.nervos.org/t/10644")
        with self.store.transaction() as c:
            c.execute("INSERT INTO async_minutes VALUES(NULL, ?, ?, '', '', '', '提醒更新', '', ?)",
                      (cell.TOPIC, cell.WEEK, json.dumps(dict(resolution=other))))
        with self.store.read_snapshot() as c:
            rows = lifecycle_reviews.events(c, cell.TOPIC, meetings=[], active={cell.WEEK: [other]})
        self.assertFalse(selected(rows, "decision"))
        prior, = selected(rows, "minutes")
        self.assertNotIn("floor", prior)
        self.assertEqual(prior["opinion_snapshot"], [])
        self.assertIn("待核实", prior["warning"])

    def test_superseded_minutes_preserve_only_safe_choices_without_casting_another_vote(self):
        at = "2026-12-29T01:10:00Z"
        items = [dict(username=user, updated_at=at, decision="提醒更新", note="private note")
                 for user in (cell.ZZ, cell.HANS, cell.HOST, "private-login")]
        with self.store.transaction() as c:
            c.execute("INSERT INTO async_minutes VALUES(NULL, ?, ?, '', ?, '', '提醒更新', '', ?)",
                      (cell.TOPIC, cell.WEEK, at, json.dumps(dict(resolution=self.doc, items=items))))
        rows = read(self.store, [self.meeting])
        prior, = selected(rows, "minutes")
        self.assertTrue(prior["historical"])
        self.assertEqual(prior["opinion_snapshot"],
                         [dict(actor=user, at=at, decision="" if user == cell.HOST else "提醒更新")
                          for user in (cell.ZZ, cell.HANS, cell.HOST)])
        self.assertFalse(selected(rows, "opinion"))
        self.assertNotIn("private", json.dumps(rows))

    def test_changed_or_unrelated_decisions_are_not_guessed_by_title(self):
        self.draft()
        for doc in [dict(self.doc, note="revised"), dict(self.doc, main_post_url="https://talk.nervos.org/t/10644")]:
            rows = read(self.store, [dict(self.meeting, resolutions=[doc])])
            draft, = selected(rows, "draft")
            self.assertEqual(draft["related"], [])
            self.assertIn("待核实", draft["warning"])

    def test_archived_draft_keeps_child_records_without_reopening_it(self):
        draft = self.draft()
        self.store.delete_review_draft(draft["id"], draft["round_token"], cell.HOST)
        rows = read(self.store, [self.meeting])
        for kind in ("draft", "review", "comment"):
            entry, = selected(rows, kind)
            self.assertTrue(entry["historical"])
        self.assertEqual(self.store.review_drafts(), [])

    def test_missing_legacy_archive_and_invalid_topic(self):
        with self.store.transaction() as c:
            c.execute("DROP TABLE review_draft_archive")
        self.assertEqual(read(self.store), [])
        with self.store.read_snapshot() as c:
            self.assertIsInstance(project_lifecycle.Catalog(c, tracking={}).topics(), list)
            for invalid in ("*", "???", "011308", "1:11308", "1/2"):
                with self.assertRaises(ValueError):
                    lifecycle_reviews.events(c, invalid)
            self.assertEqual(lifecycle_reviews.events(c, "123456789012345", meetings=[]), [])
