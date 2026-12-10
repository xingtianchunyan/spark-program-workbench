from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class MeetingDraftFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "spark_web/static/index.html").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "spark_web/static/app.js").read_text(encoding="utf-8")
        cls.css = (ROOT / "spark_web/static/style.css").read_text(encoding="utf-8")

    def test_matching_table_and_batch_controls_exist(self):
        for element_id in ("meetingDraftPlan", "meetingDraftRows", "generateMeetingDrafts",
                           "meetingDraftProgress", "openMeetingReview", "meetingDraftSummary"):
            self.assertIn(f'id="{element_id}"', self.html)
        for heading in ("项目 / 主帖", "目标决议", "原始备注", "轮次 / 预算", "当前标签",
                        "匹配模板", "匹配原因 / 警告", "处理状态"):
            self.assertIn(heading, self.html)
        self.assertIn("读取会议纪要并匹配", self.html)
        self.assertIn("一键生成选中草稿", self.html)
        self.assertIn(".meeting-draft-plan", self.css)

    def test_plan_and_sequential_generation_are_wired(self):
        self.assertIn("/api/ai/meeting-drafts/plan", self.javascript)
        for name in ("loadMeetingDraftPlan", "renderMeetingDraftPlan", "generateSelectedMeetingDrafts"):
            self.assertIn(f"function {name}", self.javascript)
        self.assertIn("resolution_fingerprint:row.resolution_fingerprint", self.javascript)
        self.assertIn("resolution_index:row.resolution_index", self.javascript)
        self.assertIn("for(let i=0;i<rows.length;i++)", self.javascript)
        self.assertIn("await api('/api/ai/draft'", self.javascript)
        self.assertIn("row.status='failed'", self.javascript)
        self.assertIn("row.status='success'", self.javascript)
        self.assertIn("loadReviewBadge()", self.javascript)
        self.assertIn("row.requires_confirmation", self.javascript)
        self.assertIn("confirm(", self.javascript)
        self.assertIn("meetingDraftBusy", self.javascript)

    def test_review_basis_is_read_only_text_and_cleared_between_items(self):
        self.assertIn('id="reviewBasis"', self.html)
        self.assertIn('id="reviewBasisContent"', self.html)
        self.assertIn("function renderReviewBasis", self.javascript)
        self.assertIn("basisContent.replaceChildren()", self.javascript)
        self.assertIn("body.textContent=text", self.javascript)
        self.assertIn("renderReviewBasis(value)", self.javascript)
        self.assertIn("renderReviewBasis(null)", self.javascript)
        self.assertNotIn("basisContent.innerHTML", self.javascript)
        self.assertIn("row.append(left,body)", self.javascript)
        self.assertIn("basis.paragraph_evidence", self.javascript)
        self.assertIn("ids=counts.get(key)===1?byText.get(key):null", self.javascript)
        self.assertIn('id="reviewSharedBasisDialog"', self.html)
        self.assertIn('id="reviewEditMode"', self.html)
        self.assertIn(".review-basis-row", self.css)

    def test_plan_controls_lock_and_stale_results_are_cleared(self):
        self.assertIn("meetingDraftBusy=true;button.textContent='正在读取并匹配…';renderMeetingDraftPlan();", self.javascript)
        self.assertIn("$('#draftMeeting').disabled=meetingDraftBusy", self.javascript)
        self.assertIn('$("#loadResolution").onclick=loadMeetingDraftPlan', self.javascript)
        self.assertIn('$("#generateMeetingDrafts").onclick=generateSelectedMeetingDrafts', self.javascript)
        self.assertNotIn('$("#loadResolution").onclick=loadResolutionPreview', self.javascript)
        self.assertGreaterEqual(self.javascript.count("meetingDraftPlan=null;meetingDraftProgressText=''"), 2)

    def test_template_change_preserves_selection_until_a_real_protection_check(self):
        start = self.javascript.index("async function changeMeetingDraftTemplate(")
        end = self.javascript.index("async function loadOpinionDraftWeeks(", start)
        script = self.javascript[start:end] + """
const assert = require('node:assert/strict');
let meetingDraftBusy=false;
const renderMeetingDraftPlan=()=>{};
const meetingDraftPayload=row=>row;
let response;
const toast=(message)=>assert.equal(message,'offline');
const api=async(path, request)=>{
  assert.equal(path,'/api/ai/drafts/template-guard');
  assert.equal(JSON.parse(request.body).template,'new');
  if(!response)throw new Error('offline');
  return response;
};
(async()=>{
  const row={template:'old',selected:true,warnings:['previous template warning']};
  await changeMeetingDraftTemplate(row,'new');
  assert.equal(row.template,'old');
  assert.equal(row.selected,true);
  response={selected:true,requires_confirmation:false,warnings:[]};
  await changeMeetingDraftTemplate(row,'new');
  assert.equal(row.template,'new');
  assert.equal(row.selected,true);
  assert.equal(row.requires_confirmation,false);
  assert.deepEqual(row.warnings,[]);
  response={selected:false,requires_confirmation:true,warnings:['protected']};
  await changeMeetingDraftTemplate(row,'new');
  assert.equal(row.selected,false);
  assert.equal(row.requires_confirmation,true);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_batch_ui_has_no_publish_or_tag_mutation_hook(self):
        start = self.javascript.index("function loadMeetingDraftPlan")
        end = self.javascript.index("/* ============================== 常用链接", start)
        batch = self.javascript[start:end]
        self.assertNotIn("/api/forum/post", batch)
        self.assertNotIn("publishDraft", batch)
        self.assertNotIn("tag-update", batch)


if __name__ == "__main__":
    unittest.main()
