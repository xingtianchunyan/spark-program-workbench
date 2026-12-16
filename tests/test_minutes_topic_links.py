"""Talk permalinks must not reassign a resolution to the reply floor."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from spark_web import legacy, meeting_drafts, review_import


class MinutesTopicLinks(unittest.TestCase):
    def test_topic_and_reply_formats_agree_with_review_import(self):
        base = "https://talk.nervos.org/t/"
        for path in ("11206", "11206/", "11206/9", "11206/123/?u=member#p-77",
                     "talkdid/11206", "talkdid/11206/9", "2026-spark/11206/9?u=member",
                     "项目名/11206#9"):
            with self.subTest(path=path):
                url = base + path
                self.assertEqual(review_import.normalize_topic(url), (base + "11206", ""))
                self.assertEqual(legacy.topic_id_from_url(url), "11206")
                self.assertEqual(meeting_drafts._topic_id(url), "11206")
                self.assertGreater(legacy._project_match_score(url, {"id": 11206}), 0)
                self.assertLess(legacy._project_match_score(url, {"id": 123}), 0)

    def test_original_input_rules_are_preserved(self):
        for read in (legacy.topic_id_from_url, meeting_drafts._topic_id):
            self.assertEqual(read("11206"), "11206")
            self.assertEqual(read("http://talk.nervos.org/t/11206/9"), "11206")
        self.assertEqual(legacy.topic_id_from_url("/t/11206/9"), "11206")
        self.assertGreater(legacy._project_match_score("项目 #11206", {"id": 11206}), 0)
        for url in ("/t/11206/9", "https://other.example/t/11206/9", "https://talk.nervos.org/t/name"):
            self.assertEqual(meeting_drafts._topic_id(url), "")

    def test_linked_attachment_uses_topic_and_keeps_original_permalink(self):
        data = {"meetings": [{"id": "m", "resolutions": [{}]}]}
        response = {"title": "Example", "post_stream": {"posts": [{"cooked": "<p>Body</p>"}]}}
        with tempfile.TemporaryDirectory() as root, patch.object(legacy, "DATA_DIR", Path(root)), \
                patch.object(legacy, "load_data", return_value=data), patch.object(legacy, "save_data"), \
                patch.object(legacy, "fetch_topic", return_value=response) as fetch:
            with self.assertRaises(ValueError):
                legacy.link_talk("m", 0, "https://talk.nervos.org/t/2026-example")
            fetch.assert_not_called()
            for path in ("11206", "11206/9", "example/11206/9"):
                url = "https://talk.nervos.org/t/" + path
                output = legacy.link_talk("m", 0, url)
                fetch.assert_called_with("11206")
                self.assertIn(url, Path(output["file"]).read_text(encoding="utf-8"))
                self.assertEqual(data["meetings"][0]["resolutions"][0]["talk_url"], url)
