from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReviewFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "spark_web/static/index.html").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "spark_web/static/app.js").read_text(encoding="utf-8")
        cls.css = (ROOT / "spark_web/static/style.css").read_text(encoding="utf-8")
        cls.config = (ROOT / "spark_web/config.py").read_text(encoding="utf-8")

    def test_empty_queue_and_dual_list_framework_exist(self):
        for element_id in ("reviewPendingTab", "reviewReviewedTab", "reviewEmpty",
                           "reviewApprove", "reviewPeers"):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertNotIn("if(!v.drafts.length)return toast", self.javascript)
        self.assertIn("refreshReviewQueues", self.javascript)
        self.assertIn('reviewQueueMode="pending"', self.javascript)

    def test_decision_reopen_and_comment_mutation_routes_are_wired(self):
        for route in ("/api/drafts/approve", "/api/drafts/endorse", "/api/drafts/reopen",
                      "/api/drafts/comment/update", "/api/drafts/comment/delete"):
            self.assertIn(route, self.javascript)
        self.assertIn("reviewEditingCommentId", self.javascript)
        self.assertIn("deleted_by", self.javascript)
        self.assertIn("updated_by", self.javascript)

    def test_reviewed_documents_are_read_only_and_version_is_updated(self):
        self.assertIn("reviewEditor().readOnly=!editable", self.javascript)
        self.assertIn('CLIENT_BUILD="2.12.0"', self.javascript)
        self.assertIn('BUILD_VERSION = "2.12.0"', self.config)
        self.assertIn(".review-queue-tabs", self.css)
        self.assertIn(".review-peers", self.css)

    def test_global_delete_control_is_operator_only_and_does_not_autosave(self):
        self.assertIn('<button id="reviewDelete" class="danger">删除草稿</button>', self.html)
        self.assertIn("async function deleteReviewDraft()", self.javascript)
        self.assertIn("await api(`/api/drafts/${draft.id}`,{method:'DELETE'})", self.javascript)
        self.assertIn("$('#reviewDelete').onclick=deleteReviewDraft", self.javascript)
        self.assertIn("$('#reviewDelete').hidden=!canDelete", self.javascript)
        self.assertIn("$('#reviewDelete').disabled=!canDelete||reviewBusy", self.javascript)
        self.assertIn("state.session?.role==='viewer'", self.javascript)
        self.assertIn("从所有成员的待审和已审阅队列中移除", self.javascript)
        start = self.javascript.index("async function deleteReviewDraft()")
        end = self.javascript.index("$('#reviewDelete').onclick=deleteReviewDraft", start)
        self.assertNotIn("persistReviewEdit()", self.javascript[start:end])

    def test_review_header_stacks_proposal_information_above_controls(self):
        self.assertRegex(
            self.css,
            r"\.review-header\{[^}]*flex-direction:column;align-items:stretch",
        )

    def test_review_queue_reuses_the_shared_topbar_and_standard_view(self):
        review_view = '<section class="view" id="view-review">'
        self.assertIn(review_view, self.html)
        self.assertLess(self.html.index("<main>"), self.html.index(review_view))
        self.assertLess(self.html.index(review_view), self.html.index("</main>"))
        self.assertNotIn('id="reviewOverlay"', self.html)
        self.assertNotIn("#reviewOverlay", self.javascript)
        self.assertNotIn("#reviewOverlay", self.css)
        self.assertIn('review:["COMMITTEE REVIEW","审阅队列"]', self.javascript)
        self.assertIn("switchView('review')", self.javascript)
        self.assertIn("!$('#view-review').classList.contains('active')", self.javascript)

    def test_review_phrase_notes_use_an_isolated_floating_module(self):
        for element_id in ("reviewPhrases", "phraseLayer", "phraseToolbar", "phraseNew",
                           "phraseRefresh", "phraseShareAll", "phraseCards", "phraseStatus"):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn('<script src="/static/review_phrases.js"></script>', self.html)
        phrases_js = (ROOT / "spark_web/static/review_phrases.js").read_text(encoding="utf-8")
        for route in ("/api/review-phrases", "/api/review-phrases/update",
                      "/api/review-phrases/share", "/api/review-phrases/share-all",
                      "/api/review-phrases/delete"):
            self.assertIn(route, phrases_js)
        self.assertIn("setRangeText", phrases_js)
        self.assertIn("localStorage", phrases_js)
        self.assertIn("pointerdown", phrases_js)
        self.assertNotIn("persistReviewEdit", phrases_js)
        self.assertIn("window.reviewPhraseHost", self.javascript)
        self.assertIn(".phrase-card", self.css)


if __name__ == "__main__":
    unittest.main()
