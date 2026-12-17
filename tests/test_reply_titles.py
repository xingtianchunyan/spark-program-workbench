"""Recover corrupted Talk labels without editing the source title or billing records."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from spark_web import draft_templates, legacy

SEEDSONG = ("[Spark Program] SeedsSpark Program | Seedsong: On-Chain Generative Music with "
            "Spore DOB and light-client-wasmong 种子唱片")
BROKEN = {
    SEEDSONG: "Seedsong",
    "#100 [CKB Eco Fund] abcSpark Program Proposal — Abc-XYZ: New tools": "Abc-XYZ",
    "Spark Program | Spark Program 申请｜CellCat：暖暖猫舍": "CellCat",
    "SeedsSpark Program | Seedsong: Music": "Seedsong",
}
NORMAL = {
    "Spark Program | TalkDID — Bind did:ckb to Talk": "TalkDID",
    "Spark Program 申请 | CellCat（暖暖猫舍）：链上基因猫": "CellCat（暖暖猫舍）",
    "CKB Eco Fund Proposal — A-B | V2": "A-B",
    "Tracker: Spark Program | DAO": "Tracker",
    "A Tool for Spark Program | Pilot": "A Tool for Spark Program",
    "Manual short name": "Manual short name",
    "Cost-free-kit": "Cost-free-kit",
    "#101": "#101",
    "": "",
}


class ReplyTitleTests(unittest.TestCase):
    def test_repair_only_corrupted_display_titles(self):
        for title, short in {**NORMAL, **BROKEN}.items():
            with self.subTest(title=title):
                self.assertEqual(draft_templates.reply_display_title(title), BROKEN.get(title, title))
                self.assertEqual(draft_templates.reply_project_name(title), short)
        self.assertEqual(draft_templates.reply_project_name("Spark Program Proposal"), "")
        self.assertEqual(draft_templates.reply_project_name("CKB Eco Fund"), "")

    def test_public_decisions_prefer_tracked_name_and_leave_sources_intact(self):
        post = {"title": SEEDSONG}
        tracked = {"projects": [{"topic_id": 10997, "short_name": "SeedSong"}]}
        with patch.object(legacy.project_tracking, "load", return_value=tracked):
            self.assertEqual(legacy._completion_project("10997", {}, post), "SeedSong")
            self.assertEqual(legacy._completion_project("101", {}, post), "Seedsong")
        self.assertEqual(post["title"], SEEDSONG)
        self.assertEqual(tracked["projects"][0]["short_name"], "SeedSong")
        decision = draft_templates.proposal_rejection_lines(SEEDSONG)["decision"]
        self.assertIn("Seedsong", decision)
        self.assertNotIn("SeedsSpark", decision)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the UI check")
    def test_draft_and_tracking_titles_agree_with_python(self):
        source = (Path(__file__).resolve().parents[1] / "spark_web/static/app.js").read_text("utf-8")
        parser = source[source.index("function replyTitleParts("):source.index("function trackingProposalLink(")]
        script = parser + """
const assert = require('node:assert/strict');
for(const [title,short,display] of JSON.parse(process.argv[1])){
    assert.equal(replyDisplayTitle(title),display);
    assert.equal(trackingShortTitle(title),short||'未命名项目');
}
"""
        samples = [[title, short, BROKEN.get(title, title)] for title, short in {**NORMAL, **BROKEN}.items()]
        subprocess.run(["node", "-e", script, json.dumps(samples)], check=True, timeout=10)
