from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReviewImportFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "spark_web/static/index.html").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "spark_web/static/app.js").read_text(encoding="utf-8")
        cls.css = (ROOT / "spark_web/static/style.css").read_text(encoding="utf-8")
        cls.manual_js = cls.javascript.split("function renderManualProjectOptions()", 1)[-1].split(
            "async function completeReviewAction", 1)[0]

    def test_dialog_has_single_batch_modes_and_all_import_controls(self):
        for element_id in (
            "manualSinglePane", "manualBatchPane", "manualImportRaw", "manualImportParse",
            "manualImportRows", "manualImportSummary", "manualImportSave", "manualImportProgress",
        ):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn('data-manual-mode="single"', self.html)
        self.assertIn('data-manual-mode="batch"', self.html)
        self.assertIn(".manual-import-row", self.css)

    def test_parser_preview_and_validation_functions_are_wired(self):
        for name in (
            "setManualDraftMode", "parseManualImport", "renderManualImport",
            "validateManualImportItems", "saveSelectedManualImports",
        ):
            self.assertRegex(self.javascript, rf"(?:async )?function {name}\(")
        for state in ("manualImportItems", "manualDraftBusy", "manualDraftMode"):
            self.assertIn(state, self.javascript)
        self.assertIn("api('/api/drafts/parse'", self.manual_js)
        self.assertIn("setManualDraftMode(button.dataset.manualMode)", self.javascript)
        self.assertIn("$('#manualImportRaw').oninput=manualDraftControls", self.javascript)

    def test_preview_uses_safe_editable_dom_values_and_per_row_state(self):
        self.assertIn("document.createElement('textarea')", self.manual_js)
        self.assertIn(".value=item.content", self.manual_js)
        self.assertIn(".value=item.title", self.manual_js)
        self.assertIn(".value=item.topic_url", self.manual_js)
        self.assertIn(".textContent=item.error", self.manual_js)
        self.assertNotIn("innerHTML=item.content", self.manual_js)
        self.assertIn("item.draft_id", self.manual_js)
        self.assertIn("item.selected=false", self.manual_js)

    def test_save_is_sequential_and_retry_excludes_successful_rows(self):
        self.assertRegex(
            self.manual_js,
            re.compile(r"for\(let i=0;i<manualImportItems\.length;i\+\+\).*?await api\('/api/drafts'", re.S),
        )
        self.assertIn("if(item.draft_id)continue", self.manual_js)
        self.assertIn("await refreshReviewQueues()", self.manual_js)
        self.assertIn("manualDraftBusy=true", self.manual_js)
        self.assertIn("manualDraftBusy=false", self.manual_js)
        self.assertIn("event.preventDefault()", self.manual_js)

    def test_failed_selected_rows_can_be_retried_without_editing(self):
        self.assertIn(
            "manualImportItems.some(item=>item.selected&&!item.draft_id)", self.manual_js)
        self.assertIn(
            "manualImportItems.filter(item=>item.selected&&!item.draft_id).length", self.manual_js)

    def test_batch_parser_passes_selected_meeting_for_main_post_matching(self):
        self.assertIn('id="manualImportMeeting"', self.html)
        self.assertIn("function renderManualImportMeetings()", self.manual_js)
        self.assertIn("meeting_id:$('#manualImportMeeting').value", self.manual_js)
        self.assertIn("sel.value=String(meetings[0]?.id||'')", self.manual_js)

    def test_manual_import_never_publishes_or_mutates_tags(self):
        self.assertNotIn("/api/forum/post", self.manual_js)
        self.assertNotIn("publishDraft", self.manual_js)
        self.assertNotRegex(self.manual_js, r"api\([^\n]*(?:tag|label)")


if __name__ == "__main__":
    unittest.main()
