"""T22 evidence comparison must be read-only, explainable and conservative."""
from copy import deepcopy
import json
import unittest

from tools.source_compare import compare
from tools.source_facts import analyze


def topic(tid, title="Example"):
    rows = [dict(id=tid * 10 + n, post_number=n, topic_id=tid, user_id=uid, username=user,
                 cooked=text, created_at="2026-12-26T12:00:00Z", version=1)
            for n, uid, user, text in [
                (1, 10, "author", "<p>Email: old@example.org</p><p>每周三更新</p>"),
                (2, 42, "Hanssen", "We approved your proposal."),
                (3, 10, "author", "请委员会审阅并确认 M4 结项验收。")]]
    return dict(id=tid, title=title, post_stream=dict(stream=[p["id"] for p in rows], posts=rows))


class Compare(unittest.TestCase):
    def setUp(self):
        self.topics = {"44": topic(44), "45": topic(45)}
        self.analysis = analyze(self.topics)
        self.tracking = dict(projects=[dict(topic_id="44", applicant="author", name="Example",
                                              stages=[dict(status="Rejection", post_number=2)],
                                              repository_url="https://github.com/demo/name",
                                              update_channels="每周三更新")])
        self.page = dict(id="a", kind="project", body=dict(text="Project Proposal: https://talk.nervos.org/t/44"))
        self.row = dict(kind="completed_projects", row_id="a", fields={})
        self.archive = dict(topic_id="44", post_number=1, post_id=441, username="author", source_version=1,
                            body="Email: old@example.org 每周三更新", contact_body="Email: old@example.org",
                            complete=True)
        self.package = dict(pages=[self.page], rows=[self.row], media=[], contacts=[],
                            directory=dict(posts=[self.archive], board_only={"46": "legacy"}))
        self.baseline = dict(rounds=[dict(members=[dict(topic="44"), dict(topic="46")])],
                             decisions=[dict(topic="44"), dict(topic="")])

    def comparison(self):
        return compare(self.topics, self.analysis, self.tracking, self.package, self.baseline)

    def test_bidirectional_no_mutation_or_contact_leak(self):
        before = deepcopy(self.package)
        result = self.comparison()
        self.assertEqual(result, self.comparison())
        self.assertEqual(before, self.package)
        self.assertNotIn("old@example", json.dumps(result))
        self.assertNotIn('"author":', json.dumps(result))
        s = result["summary"]
        self.assertEqual(s["topics"], dict(public_only=1, historical_only=1, both=1))
        self.assertEqual(s["public_author_posts"], dict(public_only=3, same_locator_only=1))
        self.assertEqual(s["contact_lines"], dict(text_present_only=1))
        self.assertEqual(s["directory"], dict(same_id_version_plaintext=1))
        self.assertEqual(s["internal_versions"], dict(same_topic_only=1, no_topic=1))
        self.assertEqual(s["schedules"], dict(same_weekday_mention_only=1))
        self.assertEqual(s["delivery_links"], dict(no_exact_url=1))
        self.assertEqual(s["material_request"]["no_directory_copy"], 2)
        self.assertEqual(s["stages"], dict(decision_differs=1))
        self.assertEqual(s["notion_projects"], dict(candidate_only=1))
        self.assertIsNone(result["records"]["notion_projects"][0]["topic_id"])

    def test_revision_and_reused_floor_do_not_confirm_contacts(self):
        for edits, status in [
                (dict(source_version=2), "different_revision"),
                (dict(post_id=999), "post_id_conflict"),
                (dict(complete=False), "incomplete_copy"),
                (dict(username="other"), "author_differs")]:
            self.package["directory"]["posts"] = [dict(self.archive, **edits)]
            summary = self.comparison()["summary"]
            self.assertEqual(summary["directory"], {status: 1})
            self.assertEqual(summary["contact_lines"], {status: 1})

    def test_explicit_links_do_not_hide_disagreement_or_bind_descendants(self):
        self.row["fields"] = dict(topic_id="44", proposal_url="https://talk.nervos.org/t/44")
        self.package["pages"].append(dict(kind="child", id="b", parent_id="a"))
        self.package["media"].append(dict(parent_id="b"))
        self.package["contacts"].append(dict(topic_id=""))
        s = self.comparison()["summary"]
        self.assertEqual(s["notion_projects"], dict(explicit_link_only=1))
        self.assertEqual(s["notion_pages"], dict(parent_locator_only=2))
        self.assertEqual(s["media"], dict(content_not_compared=1))
        self.assertEqual(s["notion_contacts"], dict(no_binding=1))
        self.page["body"]["text"] = "Project Proposal: https://talk.nervos.org/t/45"
        s = self.comparison()["summary"]
        self.assertEqual(s["notion_projects"], dict(explicit_link_conflict=1))
        self.assertEqual(s["notion_pages"], dict(no_binding=2))
        self.package["pages"][1]["parent_id"] = "b"
        with self.assertRaises(ValueError):
            self.comparison()

    def test_legacy_projection_differences_are_not_silently_discarded(self):
        self.archive["html_literal_normalized"] = True
        opening = self.topics["44"]["post_stream"]["posts"][0]
        for text, previous, status in [
                ('Hello <img title=":smile:">', 'Hello :smile:', 'same_with_image_titles'),
                ('A B', 'AB', 'spacing_review'),
                ('Use &lt;T&gt;', 'Use ＜T＞', 'angle_width_review'),
                ('Use &lt;T&gt;', 'Use', 'legacy_literal_review')]:
            opening["cooked"] = text
            self.archive["body"] = previous
            self.analysis = analyze(self.topics)
            self.assertEqual(self.comparison()["summary"]["directory"], {status: 1})

    def test_nearby_repository_paths_are_not_receipts_or_exact_matches(self):
        opening = self.topics["44"]["post_stream"]["posts"][0]
        opening["cooked"] = '<a href="https://github.com/team/project">release</a>'
        self.analysis = analyze(self.topics)
        row = self.tracking["projects"][0]
        for old, expected in [("https://github.com/team", "account_subpath_only"),
                              ("https://github.com/tea", "no_exact_url"),
                              ("http://github.com/team/project", "scheme_differs")]:
            row["repository_url"] = old
            self.assertEqual(self.comparison()["summary"]["delivery_links"], {expected: 1})

    def test_submission_is_not_a_competing_decision_and_weekdays_are_only_clues(self):
        row = self.tracking["projects"][0]
        opening = self.topics["44"]["post_stream"]["posts"][0]
        opening.update(username="Hanssen", user_id=42, cooked="We approved your proposal. 每周四更新。")
        self.analysis = analyze(self.topics)
        row.update(manual_update_weekdays={"0": "周三"},
                   stages=[dict(status="Submitted", post_number=1),
                           dict(status="Completion", post_number=2)])
        result = self.comparison()
        self.assertEqual(result["summary"]["stages"], dict(submission_and_notice=1, decision_differs=1))
        issue = next(x for x in result["issues"] if x["code"] == "decision_differs")
        self.assertTrue(issue["legacy_completion"])
        self.assertEqual(issue["public_candidates"], ["In-Progress"])
        schedule = result["records"]["schedules"][0]
        self.assertEqual(schedule["status"], "other_weekday_mention")
        self.assertTrue(schedule["manual"])
        self.assertFalse(schedule["confirmed"])

    def test_different_snapshot_is_rejected(self):
        self.topics["44"]["post_stream"]["posts"][0]["cooked"] = "replacement"
        with self.assertRaises(ValueError):
            self.comparison()
