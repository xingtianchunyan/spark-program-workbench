"""Redacted approval-denial regressions from the two August 12 replies."""
import unittest

from spark_web import lifecycle, project_tracking


class ApprovalDenial(unittest.TestCase):
    def test_decision_sentences_and_committee_events(self):
        for topic, floor, decision in (
            ("10566", 7, "Regrettably, we won’t be able to approve your application."),
            ("10558", 6, "After careful consideration, the committee regrets to inform you "
                         "that we were unable to approve the project."),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(lifecycle.event_status(decision), "Rejection")
                post = dict(username="zz_tovarishch", post_number=floor,
                            created_at="2026-08-12T01:51:00Z",
                            cooked="<p>Hi Alex, thanks for your proposal.</p>"
                                   f"<p>{decision} We wish you well.</p><p>On behalf of the committee</p>")
                events = project_tracking._topic_events(dict(post_stream=dict(posts=[post])))
                self.assertEqual([(e["status"], e["post_number"]) for e in events], [("Rejection", floor)])

    def test_plain_decisions(self):
        for text in ("We won't be able to approve your application.",
                     "We were unable to approve the project."):
            with self.subTest(text=text):
                self.assertEqual(lifecycle.event_status(text), "Rejection")

    def test_context_disallows_denial_inference(self):
        for text in (
            "If you do not update the proposal, we won't be able to approve your application.",
            "We won't be able to approve your application unless the budget changes.",
            "If that happens,\nwe won't be able to approve your application.",
            "We were unable to approve the project yet.",
            "We were unable to approve the project's completion.",
            "We were unable to approve the project milestone.",
            "We won't be able to approve your application for a second payment.",
            "Regarding milestone 2:\nWe won't be able to approve your application.",
            "We were unable to approve the project. This is not a rejection.",
            "We were not unable to approve the project.",
            "We won't be able to approve your application?",
            "“We were unable to approve the project.”",
            "> We won't be able to approve your application.",
            "Previously:\nWe were unable to approve the project.",
            "We were unable to approve the project. We have now approved the revised proposal.",
        ):
            with self.subTest(text=text):
                self.assertIsNone(lifecycle.event_status(text))

    def test_current_decision_survives_prior_denial(self):
        for text in (
            "Previously, we were unable to approve the project. We approved your proposal.",
            "Previous decision:\nWe were unable to approve the project.\nWe approved your proposal.",
            project_tracking._post_text({"cooked": "<blockquote>We were unable to approve the project."
                                                   "</blockquote><p>We approved your proposal.</p>"}),
        ):
            with self.subTest(text=text):
                self.assertEqual(lifecycle.event_status(text), "In-Progress")
