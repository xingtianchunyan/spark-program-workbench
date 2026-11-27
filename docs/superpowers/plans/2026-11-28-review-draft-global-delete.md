# Review Draft Global Delete Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Add a confirmed, operator-only global delete action for the selected draft in both review queues.

**Architecture:** Reuse the existing authenticated and CSRF-protected `DELETE /api/drafts/<id>` endpoint and its cascading storage deletion. Add one shared button to the existing review action row and an independent frontend action that never saves pending edits before deletion; characterize the existing API behavior with a real HTTP journey test.

**Tech Stack:** Vanilla JavaScript, HTML, Python `unittest`, `urllib.request`, SQLite-backed `Store`.

## Global Constraints

- Global deletion removes the draft from every member's pending and reviewed queues and permanently deletes its comments and review records.
- Preserve the `review_draft_deleted` audit event.
- Never call `persistReviewEdit()` from draft deletion; do not publish posts or change topic tags.
- Hide the control from `viewer`; server-side authorization remains authoritative.
- Do not modify `spark_web/server.py` or `spark_web/storage.py` unless a characterization test exposes a defect.
- Do not commit, push, create a remote, or modify the E-drive backup.
- Execute inline in the existing `feature/meeting-batch-drafts` branch; no subagent or new worktree.

---

### Task 1: Characterize Global Delete API and Permissions

**Files:**
- Modify: `tests/test_review_journey.py:57-70,150-167`

**Interfaces:**
- Consumes: `DELETE /api/drafts/<id>` with a session cookie and `X-CSRF-Token`.
- Produces: Regression coverage proving viewer 403, operator 200, removal from both users' queues, associated-row cleanup, and audit attribution.

- [x] **Step 1: Extend the test HTTP helper with an optional method**

Replace the helper signature and request construction with:

```python
            def call(opener, path, data=None, csrf=None, cookie=None, method=None):
                headers = {"Content-Type": "application/json"}
                if csrf:
                    headers["X-CSRF-Token"] = csrf
                if cookie:
                    headers["Cookie"] = cookie
                request = urllib.request.Request(
                    base + path, data=json.dumps(data).encode() if data is not None else None,
                    headers=headers, method=method or ("POST" if data is not None else "GET"))
```

- [x] **Step 2: Add viewer denial before operator login**

Immediately after the final pre-publish pending-list assertion, add:

```python
                self.assertEqual(call(
                    hanssen, f"/api/drafts/{draft_id}", csrf=hanssen_csrf, method="DELETE")[0], 403)
                self.assertEqual(len(call(hanssen, "/api/drafts?status=pending")[1]["drafts"]), 1)
                self.assertEqual(len(call(zz, "/api/drafts?status=reviewed")[1]["drafts"]), 1)
```

- [x] **Step 3: Add operator deletion and global effects after the publish assertion**

Retain the operator session data and delete the same draft:

```python
                    operator_home = call(hanssen, "/api/workbench")[1]
                    operator_csrf = operator_home["session"]["csrf_token"]
```

After `publish.assert_called_once_with(...)`, add:

```python
                    status, deleted_draft = call(
                        hanssen, f"/api/drafts/{draft_id}", csrf=operator_csrf, method="DELETE")
                    self.assertEqual((status, deleted_draft), (200, {"ok": True}))
                    self.assertEqual(call(hanssen, "/api/drafts?status=pending")[1]["drafts"], [])
                    self.assertEqual(call(zz, "/api/drafts?status=reviewed")[1]["drafts"], [])
                    self.assertIsNone(store.review_draft(draft_id))
                    self.assertEqual(store.query("SELECT * FROM review_draft_reviews"), [])
                    self.assertEqual(store.query("SELECT * FROM review_draft_comments"), [])
                    event = store.audit_events(1)[0]
                    self.assertEqual(
                        (event["actor"], event["action"], event["target"]),
                        (operator_home["session"]["username"], "review_draft_deleted", str(draft_id)))
```

- [x] **Step 4: Run the characterization test**

Run: `python -m unittest tests.test_review_journey.ReviewJourneyTests.test_two_members_review_comment_endorse_and_reopen -v`

Expected: PASS without production server/storage changes. A failure means the existing endpoint differs from the verified design and must be diagnosed before frontend work.

### Task 2: Add the Shared Delete Control with Frontend TDD

**Files:**
- Modify: `tests/test_review_frontend.py`
- Modify: `spark_web/static/index.html:45-48`
- Modify: `spark_web/static/app.js:2,361-374,786-796`
- Modify: `spark_web/config.py:10`

**Interfaces:**
- Consumes: `state.session.role`, `reviewDocument`, `reviewBusy`, `reviewQueueMode`, `reviewIndex`, `refreshReviewQueues()`, `showReviewItem()`, `api(path, options)`.
- Produces: `deleteReviewDraft()` and `#reviewDelete`, sharing the two existing queue modes.

- [x] **Step 1: Write failing frontend contract tests**

Add this test to `ReviewFrontendContractTests`:

```python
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
```

Update both existing build assertions from `2.11.0` to `2.11.1`.

- [x] **Step 2: Run the frontend tests and verify RED**

Run: `python -m unittest tests.test_review_frontend -v`

Expected: FAIL because `reviewDelete` and `deleteReviewDraft()` do not exist.

- [x] **Step 3: Add the button**

Inside `.review-actions`, immediately before `#reviewClose`, add:

```html
<button id="reviewDelete" class="danger">删除草稿</button>
```

- [x] **Step 4: Wire visibility and busy state**

At the end of `reviewControls()`, add:

```javascript
  const canDelete=!!reviewDocument&&state.session?.role!=='viewer';
  $('#reviewDelete').hidden=!canDelete;
  $('#reviewDelete').disabled=!canDelete||reviewBusy;
```

- [x] **Step 5: Implement the independent delete action**

Add before `closeReview()`:

```javascript
async function deleteReviewDraft(){
  if(!reviewDocument||reviewBusy||state.session?.role==='viewer')return;
  const draft=reviewDocument;
  const warning=`确定永久删除草稿「${draft.title||'(无标题)'}」？\n\n将从所有成员的待审和已审阅队列中移除，并删除全部批注和审阅记录。此操作不可恢复。${reviewDirty()?'\n\n当前未保存的修改不会保存。':''}`;
  if(!confirm(warning))return;
  reviewBusy=true;reviewControls();
  try{
    await api(`/api/drafts/${draft.id}`,{method:'DELETE'});
    await refreshReviewQueues();
    reviewList=reviewQueues[reviewQueueMode];
    reviewIndex=Math.max(0,Math.min(reviewIndex,reviewList.length-1));
    await showReviewItem();
    toast('草稿已从所有成员队列中删除');
  }catch(e){reviewStatus(`删除或队列刷新失败：${e.message}`)}
  finally{reviewBusy=false;reviewControls()}
}
```

Bind it beside the other review actions:

```javascript
$('#reviewDelete').onclick=deleteReviewDraft;
```

- [x] **Step 6: Synchronize the build version**

Set both version constants to:

```javascript
const CLIENT_BUILD="2.11.1";
```

```python
BUILD_VERSION = "2.11.1"
```

- [x] **Step 7: Run focused tests and syntax checks**

Run: `python -m unittest tests.test_review_frontend tests.test_review_queue tests.test_review_journey -v`

Expected: PASS.

Run: `node --check spark_web/static/app.js`

Expected: exit code 0 with no output.

### Task 3: Full Regression and Delivery Check

**Files:**
- Verify only; no additional production files planned.

**Interfaces:**
- Consumes: All changes from Tasks 1–2.
- Produces: Verified uncommitted working tree ready for user review.

- [x] **Step 1: Run the complete Python suite**

Run: `python -m unittest discover -s tests -p "test_*.py"`

Expected: all tests PASS; compare the final count with the previous 263 plus newly added test methods.

- [x] **Step 2: Check whitespace and inspect the final diff**

Run: `git diff --check`

Expected: no output, exit code 0.

Run: `git status --short` and `git diff --stat`

Expected: only the design, plan, frontend, config, and two test files listed; no unrelated changes.

- [x] **Step 3: Report results without committing**

Report the implemented behavior and actual test totals. Leave the working tree uncommitted and do not claim a push.
