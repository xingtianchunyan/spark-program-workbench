from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ReviewFrontendContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "spark_web/static/index.html").read_text(encoding="utf-8")
        cls.javascript = (ROOT / "spark_web/static/app.js").read_text(encoding="utf-8")
        cls.css = (ROOT / "spark_web/static/style.css").read_text(encoding="utf-8")
        cls.config = (ROOT / "spark_web/config.py").read_text(encoding="utf-8")

    def test_progress_and_personal_tabs(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js required")
        js = self.javascript
        source = js[js.index("function reviewProgress("):js.index("async function changeReviewRound(")]
        script = """
const assert = require('node:assert/strict');
const lamp={dataset:{}},version={},historyPanel={replaceChildren(){}};
const $=id=>({'#reviewLamp':lamp,'#reviewVersion':version,'#roundHistory':historyPanel})[id];
const state={session:{}};
let reviewQueueMode='pending';
const d={history:[],comments:[],reviewers:[],other_reviews:[],viewer_status:'pending',round_number:1};
function check(color){
  renderRound(d);
  assert.equal(lamp.hidden,false);
  assert.equal(lamp.dataset.color,color);
}
check('red');
d.comments=[{body:'comment'}];check('orange');
assert.match(lamp.textContent,/待处理批注/);
d.reviewers=['a'];check('orange');
d.comments[0].overlap_ids=[42];check('orange');
assert.match(lamp.textContent,/待裁定/);
d.comments[0].disposition='已被替代';check('blue');
d.comments[0].disposition='已采纳';check('blue');
d.comments=[{disposition:'已采纳',legacy_accepted:true,handled_by:'legacy-user'}];check('orange');
assert.equal(reviewProgress(d).open,1);
assert.match(reviewCommentResult(d.comments[0]),/旧版已采纳 · 待应用 · legacy-user/);
d.comments[0].applied_text='$400,';check('blue');
assert.equal(reviewProgress(d).open,0);
d.modified=true;check('orange');
assert.match(lamp.textContent,/已修改 · 待复核/);
d.modified=false;d.record_alerts=['change'];check('orange');
for(const tab of ['reviewed','published']){
  reviewQueueMode=tab;d.viewer_status=tab;renderRound(d);assert.equal(lamp.hidden,true);
  d.modified=true;renderRound(d);assert.equal(lamp.hidden,tab==='published');d.modified=false;
}
"""
        subprocess.run([node,"-e",source+script],check=True,timeout=10)

    def test_empty_queue_and_dual_list_framework_exist(self):
        for element_id in ("reviewPendingTab", "reviewReviewedTab", "reviewEmpty",
                           "reviewApprove", "reviewPeers"):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertNotIn("if(!v.drafts.length)return toast", self.javascript)
        self.assertIn("refreshReviewQueues", self.javascript)
        self.assertIn('reviewQueueMode="pending"', self.javascript)

    def test_decision_reopen_and_comment_mutation_routes_are_wired(self):
        for route in ("/api/drafts/approve", "/api/drafts/endorse", "/api/drafts/reopen",
                      "/api/drafts/comment/update", "/api/drafts/comment/delete", "/api/drafts/comment/apply"):
            self.assertIn(route, self.javascript)
        self.assertIn("reviewEditingCommentId", self.javascript)
        self.assertIn("deleted_by", self.javascript)
        self.assertIn("updated_by", self.javascript)
        for control in ("reviewCommentKind", "reviewApplyComment", "reviewApplyKind", "reviewApplyBody",
                        "reviewApplyDraft", "reviewApplyWarning", "reviewApplySubmit", "reviewApplyOpen",
                        "reviewApplyUsd", "reviewApplyConfirmUsd"):
            self.assertIn(f'id="{control}"', self.html)

    def test_reviewed_documents_are_read_only_and_version_is_updated(self):
        self.assertIn("reviewEditor().readOnly=!editable", self.javascript)
        version = re.search(r'BUILD_VERSION = "(\d+\.\d+\.\d+)"', self.config)
        self.assertIsNotNone(version)
        self.assertIn(f'CLIENT_BUILD="{version.group(1)}"', self.javascript)
        self.assertIn(".review-queue-tabs", self.css)
        self.assertIn(".review-peers", self.css)

    def test_approval_toolbar_reuses_existing_review_draft(self):
        for control in ("reviewApprovalRewrite", "approvalBudgetOnly", "approvalReviewNotes", "approvalUsePrevious",
                        "approvalFirstPercent", "approvalRemainingPercent"):
            self.assertIn(f'id="{control}"', self.html)
        self.assertIn("核对立项并重写", self.html)
        start = self.javascript.index("async function regenerateReviewDraft(")
        action = self.javascript[start:self.javascript.index("function renderReviewBasis(", start)]
        for guard in ("reviewDirty()", "d.published_post_id", "reviewQueueMode==='published'", "confirm("):
            self.assertIn(guard, action)
        self.assertIn("target_id:d.id,target_revision:d.revision", action)
        self.assertIn("await requestReplyDraft(payload)", action)

    def test_global_delete_control_is_operator_only_and_does_not_autosave(self):
        self.assertIn('<button id="reviewDelete" class="danger">删除草稿</button>', self.html)
        self.assertIn("async function deleteReviewDraft()", self.javascript)
        self.assertIn("method:'DELETE',headers:{'If-Match':JSON.stringify(draft.round_token)}", self.javascript)
        self.assertIn("previous_post_id:draft.published_post_id??null", self.javascript)
        self.assertIn('id="draftTrashOpen"', self.html)
        self.assertIn("await api('/api/drafts/archive')", self.javascript)
        self.assertIn("await api('/api/drafts/restore'", self.javascript)
        self.assertIn("$('#reviewDelete').onclick=deleteReviewDraft", self.javascript)
        self.assertIn("$('#reviewDelete').hidden=!canDelete", self.javascript)
        self.assertIn("$('#reviewDelete').disabled=!canDelete||reviewBusy", self.javascript)
        trash_guard = self.javascript.split("function canManageDraftTrash(){", 1)[1].split("}", 1)[0]
        self.assertIn("['operator','approver','administrator'].includes(state.session?.role)", trash_guard)
        guard = self.javascript.split("function canDeleteReviewDraft(){", 1)[1].split("}", 1)[0]
        self.assertIn("canManageDraftTrash()", guard)
        self.assertIn("!reviewDocument.published_post_id", guard)
        self.assertIn("从所有成员的待审和已审阅队列中移除", self.javascript)
        start = self.javascript.index("async function deleteReviewDraft()")
        end = self.javascript.index("$('#reviewDelete').onclick=deleteReviewDraft", start)
        action = self.javascript[start:end]
        self.assertIn("!canDeleteReviewDraft()", action)
        self.assertIn("await api(`/api/drafts/${draft.id}`,{method:'DELETE'", action)
        self.assertNotIn("persistReviewEdit()", action)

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
        self.assertRegex(self.html, r'data-group="reply" data-view="review"[^>]*>审阅队列')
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

    def test_review_queues_support_wednesday_to_tuesday_navigation(self):
        for element_id in ("reviewWeek", "reviewWeekPrev", "reviewWeekNext", "reviewWeekInfo"):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn("function reviewWeekKey(", self.javascript)
        self.assertIn("function reviewWeeks(", self.javascript)
        self.assertIn("applyReviewWeekFilter", self.javascript)
        filter_body = self.javascript[self.javascript.index("function applyReviewWeekFilter("):
                                      self.javascript.index("function stepReviewWeek(")]
        self.assertIn("reviewPendingTab", filter_body)
        self.assertIn("reviewReviewedTab", filter_body)
        self.assertIn(".review-week-bar", self.css)
        self.assertIn("周三至周二，北京时间", self.html)

    def test_topic_category_filters_the_active_week_and_status(self):
        import subprocess
        import tempfile

        buckets = self.javascript.index("const REVIEW_TOPIC_BUCKET_LABELS=")
        buckets_end = self.javascript.index("\n", buckets)
        start = self.javascript.index("function applyReviewWeekFilter(")
        end = self.javascript.index("function stepReviewWeek(", start)
        script = self.javascript[buckets:buckets_end] + "\n" + self.javascript[start:end] + """
const assert=require('node:assert/strict');
let reviewWeek='2026-12-09',reviewCategory='',reviewList=[],reviewQueueMode='pending';
const drafts={
  pending:[{id:1,created_at:reviewWeek,topic_bucket:'pending',reply_category:{id:'approved'}},
           {id:2,created_at:'2026-12-02',topic_bucket:'pending'},
           {id:3,created_at:reviewWeek,topic_bucket:'in_progress',reply_category:{id:'deferred'}},
           {id:5,created_at:reviewWeek,topic_bucket:''}],
  reviewed:[{id:4,created_at:reviewWeek,topic_bucket:'pre_review'}],published:[]};
const reviewQueues=drafts,reviewWeekKey=value=>value,reviewWeeks=()=>['2026-12-09','2026-12-02'];
const reviewWeekCount=mode=>drafts[mode].filter(d=>d.created_at===reviewWeek).length;
const renderReviewWeekBar=()=>{};
const nodes=new Map();
const $=id=>{if(!nodes.has(id))nodes.set(id,{replaceChildren(...items){this.options=items}});return nodes.get(id)};
class Option{constructor(text,value){this.text=text;this.value=value}}
assert.deepEqual(applyReviewWeekFilter().map(d=>d.id),[3,1,5]);
assert.deepEqual($('#reviewCategory').options.map(option=>option.text),
                ['全部分类（3）','In-Progress（1）','Pending（1）','预审项目（0）']);
assert.equal($('#reviewCategory').options[3].disabled,true);
reviewCategory='pending';
assert.deepEqual(applyReviewWeekFilter().map(d=>d.id),[1]);
reviewQueueMode='reviewed';
assert.deepEqual(applyReviewWeekFilter().map(d=>d.id),[4]);
assert.equal($('#reviewCategory').value,'');
assert.equal($('#reviewCategory').options[3].disabled,false);
console.log('REVIEW_CATEGORY_TEST_OK');
"""
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "review_category_test.js"
            script_path.write_text(script, encoding="utf-8")
            result = subprocess.run(["node", str(script_path)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("REVIEW_CATEGORY_TEST_OK", result.stdout)

    def test_meeting_navigation_follows_the_committee_workflow(self):
        nav = self.html.split('<nav id="sectionNav"', 1)[1].split("</nav>", 1)[0]
        import re
        links = re.findall(r'data-view="([^"]+)"', nav)
        index = links.index("meeting-items")
        self.assertEqual(links[index:index + 4], ["meeting-items", "meetings", "draft", "review"])

    def test_review_week_matches_report_dates_across_timezone_and_year_boundaries(self):
        import os
        import subprocess
        import tempfile
        start = self.javascript.index("const reviewCalendar=")
        end = self.javascript.index("\nfunction reviewWeeks(", start)
        source = self.javascript[start:end]
        script = source + """
const cases=[['2026-12-01T15:59:59Z','2026-11-25'],['2026-12-01T16:00:00Z','2026-12-02'],
 ['2026-12-08T15:59:59Z','2026-12-02'],['2026-12-08T16:00:00Z','2026-12-09'],
 ['2026-12-08T16:00:00','2026-12-09'],['2026-12-09T00:00:00+09:00','2026-12-02'],
 ['2027-01-01T09:00:00Z','2026-12-30'],['', '']];
for(const [input,expected] of cases){
  const actual=reviewWeekKey(input);
  if(actual!==expected){console.error(input,actual,expected);process.exit(1)}
}
if(reviewWeekLabel('2026-12-02')!=='2026年12月2日 至 12月8日')process.exit(1);
if(reviewWeekLabel('2026-12-30')!=='2026年12月30日 至 2027年1月5日')process.exit(1);
console.log('WEEK_OK');"""
        result = None
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "week_check.js"
            script_path.write_text(script, encoding="utf-8")
            result = subprocess.run(["node", str(script_path)], capture_output=True, text=True, timeout=30,
                                    env={**os.environ, "TZ": "America/Los_Angeles"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WEEK_OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
