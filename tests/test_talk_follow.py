"""The website must support the floating view without bundling a Chrome extension."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class TalkFollowTests(unittest.TestCase):
    def test_website_only_deploys_the_workbench(self):
        docker = (ROOT / "Dockerfile").read_text()
        self.assertNotIn("COPY browser-extension", docker)
        self.assertFalse(list((ROOT / "browser-extension").rglob("manifest.json")))
        self.assertTrue((ROOT / "browser-extension/spark-review-panel/PRIVACY.md").is_file())

    def test_review_float_and_agenda(self):
        html = (ROOT/"spark_web/static/index.html").read_text()
        self.assertNotIn('miCol-other', html)
        self.assertNotIn('data-mi-focus="other"', html)
        self.assertIn('id="reviewFloat"', html)
        self.assertIn('type="checkbox" class="check" id="reviewApprove"', html)
