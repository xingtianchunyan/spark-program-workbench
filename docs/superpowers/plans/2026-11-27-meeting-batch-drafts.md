# Meeting Batch Drafts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking. This session must use superpowers:executing-plans because the owner forbids subagents.

**Goal:** Build a read-only meeting matching preview and a user-confirmed, sequential one-click drafting flow whose successes enter the existing review queue with auditable evidence.

**Architecture:** A new pure planning module owns resolution fingerprints, topic/tag snapshots, action selection and template matching. The existing single-topic AI endpoint remains the only generation path; the browser calls it sequentially for selected rows. Review storage gains a separate JSON evidence field without weakening the existing human-edit/comment/review overwrite protections.

**Tech Stack:** Python 3 standard library, `unittest`, SQLite, vanilla JavaScript, HTML and CSS; no new dependencies.

## Global Constraints

- Work only in `D:\Backup\Documents\Kimi\Workspaces\Spark Program\service_runtime\Spark Program v2.9.4` on branch `feature/meeting-batch-drafts`.
- Preserve every pre-existing modified and untracked file; do not reset, clean, stash, overwrite or commit them automatically.
- Do not use subagents. Do not add packages or replace `unittest` with another runner.
- Meeting decisions `通过、待定、拒绝、关闭` are target post-decision tag states; current tags describe the pre-decision stage and never veto a target decision.
- Never call Talk publishing or tag-mutation APIs in this feature. Real meetings may be used only for read-only matching; automated AI calls must be mocked.
- Explicit `本次无需回复、暂不回复、无需回复、no reply needed` produces a visible skipped row and no AI call.
- Simple follow-up defaults to `周报互动-轻柔提醒`; only explicit escalation or deadline wording may select a stronger reminder.
- Missing unique topic, missing decision, or changed `meeting_id + resolution_index + resolution_fingerprint` blocks that item.
- Each prompt receives only its own resolution. Drafts may compress and format recorded committee opinions, never invent commitments, amounts, dates, technical judgments, acceptance conclusions or next steps.
- Ordinary replies use a short conclusion, at most three recorded committee points, and a necessary next step; mandatory template structure remains intact.
- Untouched, uncommented and undecided pending drafts with the same Topic and template may be replaced. Protected drafts are never silently overwritten; possible duplicates start unselected and require an explicit checkbox selection.
- Authentication, CSRF and existing role behavior remain unchanged. API keys and access codes must not appear in responses, logs or audit details.
- No automatic commit step is included. Completion requires tests, syntax/diff checks and a final `git status --short --branch` review.

---

### Task 1: Deterministic Meeting Draft Planning

**Files:**
- Create: `spark_web/meeting_drafts.py`
- Create: `tests/test_meeting_drafts.py`

**Interfaces:**
- Produces: `resolution_fingerprint(meeting_id: str, index: int, resolution: dict) -> str`.
- Produces: `validated_resolution(meeting: dict, meeting_id: str, index: int, fingerprint: str, topic_id: str = "") -> dict`; raises `ValueError` on stale, missing, out-of-range or cross-topic input.
- Produces: `unique_resolution_for_topic(meeting: dict, topic_id: str) -> tuple[int, dict]`; requires exactly one linked resolution.
- Produces: `topic_tags(topic: dict) -> list[str]`; accepts string tags and `{id,name,slug}` objects.
- Produces: `plan_meeting_drafts(meeting: dict, *, templates: dict, topic_loader: Callable[[str], dict], post_matcher: Callable[[str], str], draft_guard: Callable[[str, str], dict] | None = None) -> dict`.
- Plan result: `{meeting_id, meeting_date, meeting_title, items, total, ready, skipped, blocked}`. Every item contains `resolution_index, resolution_fingerprint, project, decision, round, budget, note, main_post_url, topic_id, title, current_tags, template, match_reason, action, selected, requires_confirmation, warnings, status, error`.

- [x] **Step 1: Write failing planner tests**

Create `tests/test_meeting_drafts.py` with fixtures whose template names include all decision templates, three reminder strengths, `结项报告模板`, `预审反馈` and `简洁决议通知`. Cover at minimum:

```python
def test_pending_topic_can_receive_approval_and_tags_are_normalized(self):
    meeting = meeting_with({"project": "Alpha", "decision": "通过",
                            "main_post_url": "https://talk.nervos.org/t/alpha/101"})
    plan = plan_meeting_drafts(meeting, templates=TEMPLATES,
        topic_loader=lambda _: {"id": 101, "title": "Alpha",
                                "tags": ["Pending", {"name": "In-Progress", "slug": "in-progress"}]},
        post_matcher=lambda _: "")
    row = plan["items"][0]
    self.assertEqual(row["template"], "Approved (通过通知)")
    self.assertEqual(row["current_tags"], ["Pending", "In-Progress"])
    self.assertTrue(row["selected"])

def test_skip_does_not_read_topic_or_match_post(self):
    meeting = meeting_with({"project": "Alpha", "decision": "待定", "note": "本次无需回复"})
    def unusable(_):
        raise AssertionError("must not be called")
    row = plan_meeting_drafts(meeting, templates=TEMPLATES,
        topic_loader=unusable, post_matcher=unusable)["items"][0]
    self.assertEqual((row["action"], row["selected"]), ("skip", False))

def test_stale_fingerprint_and_cross_topic_execution_are_rejected(self):
    resolution = {"project": "Alpha", "decision": "通过", "main_post_url": "https://talk.nervos.org/t/a/101"}
    meeting = {"id": "m1", "resolutions": [resolution]}
    fingerprint = resolution_fingerprint("m1", 0, resolution)
    self.assertEqual(validated_resolution(meeting, "m1", 0, fingerprint, "101"), resolution)
    with self.assertRaisesRegex(ValueError, "指纹"):
        validated_resolution(meeting, "m1", 0, "old", "101")
    with self.assertRaisesRegex(ValueError, "主帖"):
        validated_resolution(meeting, "m1", 0, fingerprint, "202")

def test_decision_and_special_action_mapping(self):
    cases = [
        ({"decision": "通过"}, "Approved (通过通知)"),
        ({"decision": "待定"}, "Pending (打回待完善)"),
        ({"decision": "拒绝"}, "Rejection (拒绝通知)"),
        ({"decision": "关闭"}, "关停通知"),
        ({"decision": "待定", "note": "简单催促更新"}, "周报互动-轻柔提醒"),
        ({"decision": "待定", "note": "升级施压"}, "周报互动-压力提醒"),
        ({"decision": "待定", "note": "已到最后期限"}, "周报互动-最后通牒"),
        ({"decision": "完成"}, "简洁决议通知"),
        ({"decision": "完成", "note": "需要完整结项报告"}, "结项报告模板"),
        ({"decision": "预审", "note": "仅需联络员预审反馈"}, "预审反馈"),
        ({"decision": "其他"}, "简洁决议通知"),
    ]
    for resolution, expected in cases:
        with self.subTest(expected=expected, resolution=resolution):
            value = {"project": "Alpha", "main_post_url": "https://talk.nervos.org/t/a/101", **resolution}
            row = plan_meeting_drafts(meeting_with(value), templates=TEMPLATES,
                topic_loader=lambda _: {"id": 101, "title": "Alpha", "tags": []},
                post_matcher=lambda _: "")["items"][0]
            self.assertEqual(row["template"], expected)

def test_protected_duplicate_starts_unselected_but_can_be_confirmed(self):
    meeting = meeting_with({"project": "Alpha", "decision": "通过",
                            "main_post_url": "https://talk.nervos.org/t/a/101"})
    row = plan_meeting_drafts(meeting, templates=TEMPLATES,
        topic_loader=lambda _: {"id": 101, "title": "Alpha", "tags": []},
        post_matcher=lambda _: "",
        draft_guard=lambda *_: {"selected": False, "requires_confirmation": True,
                                "warnings": ["已有人工修改，将保留并新建"]})["items"][0]
    self.assertFalse(row["selected"])
    self.assertTrue(row["requires_confirmation"])
    self.assertEqual(row["action"], "generate")
```

Also test linked and unique-name matches, ambiguous and invalid URLs, unreadable topics and absent-tag warnings with concrete loader/matcher lambdas; each assertion must identify the row's `action`, `selected` and `error`/`warnings` value.

- [x] **Step 2: Run the new tests and confirm the module is missing**

Run: `python -m unittest tests.test_meeting_drafts -v`

Expected: FAIL during import with `ModuleNotFoundError: No module named 'spark_web.meeting_drafts'`.

- [x] **Step 3: Implement the focused planning module**

Use only `hashlib`, `hmac`, `json`, `re` and typing helpers. Canonicalize the complete resolution with sorted JSON before SHA-256 hashing together with meeting ID and index. Use this exact target mapping:

```python
DECISION_TEMPLATES = {
    "通过": "Approved (通过通知)",
    "待定": "Pending (打回待完善)",
    "拒绝": "Rejection (拒绝通知)",
    "关闭": "关停通知",
}
SIMPLE_TEMPLATE = "简洁决议通知"
NO_REPLY = re.compile(r"本次无需回复|暂不回复|无需回复|no\s+reply\s+needed", re.I)
FOLLOW_UP = re.compile(r"简单催促|催更|提醒更新|催促|进度提醒|weekly\s+reminder|remind", re.I)
```

Select reminder strength only from explicit `最后通牒/最后期限/最终期限/deadline` or `升级施压/压力提醒/加强催促/升级提醒`. Apply completion and pre-review rules after target decisions. A nonformal pre-review row must have decision `预审` or `反馈` plus explicit `预审反馈/联络员预审` in the note. All other nonempty decisions fall back to `简洁决议通知` when no specialized rule applies. If a preferred template is absent, fall back to `简洁决议通知` and append a warning; if that is absent too, block the row.

Resolve `main_post_url` first, then `post_matcher(project)`. Parse only Nervos Talk `/t/.../<digits>` URLs or bare digits. Fetch the topic once, normalize its tags, and retain its title. Topic fetch failure is blocked; an absent `tags` field adds a warning but does not override a valid decision. Call `draft_guard(topic_id, template)` only for otherwise generatable rows. Merge its `selected`, `requires_confirmation` and `warnings` into the row without turning protected drafts into hard blocks.

- [x] **Step 4: Run planner tests and verify they pass**

Run: `python -m unittest tests.test_meeting_drafts -v`

Expected: all tests PASS, including Pending-current/Approved-target, no-reply isolation, ambiguity blocking and stale fingerprints.

---

### Task 2: Single-Resolution Prompt Isolation and Concise Built-in Template

**Files:**
- Modify: `spark_web/legacy.py:289-307,407-526,638-723`
- Modify: `tests/test_legacy.py`
- Test: `tests/test_meeting_drafts.py`

**Interfaces:**
- Consumes: Task 1 `validated_resolution`, `unique_resolution_for_topic`, `topic_tags`, `SIMPLE_TEMPLATE`.
- Produces: `ai_draft_plan(payload)` returns existing fields plus `draft_basis: dict | None` and `resolution_index: int | None`.
- `draft_basis` contains server-derived `{meeting_id, meeting_date, meeting_title, resolution_index, resolution, current_tags, match_reason}`; pre-review analysis remains separate.

- [x] **Step 1: Write failing prompt and template tests**

Patch `legacy.load_data`, `legacy.ai_settings`, `legacy.topic_text`, `legacy.fetch_topic`, `legacy.parse_post_from_topic`, `legacy.tracker_module` and `legacy.get_ckb_usd_rate` so no network or real credentials are used. Use two resolutions with distinct note sentinels. Assert:

```python
plan = legacy.ai_draft_plan({
    "template": "Approved (通过通知)", "topic_url": "https://talk.nervos.org/t/alpha/101",
    "meeting_id": "m1", "resolution_index": 0,
    "resolution_fingerprint": resolution_fingerprint("m1", 0, meeting["resolutions"][0]),
    "match_reason": "测试：唯一主帖",
})
prompt = plan["stages"][0]["prompt"]
self.assertIn("ALPHA_ONLY_REASON", prompt)
self.assertNotIn("BETA_PRIVATE_POSITION", prompt)
self.assertEqual(plan["draft_basis"]["resolution_index"], 0)
self.assertEqual(plan["draft_basis"]["current_tags"], ["Pending"])
```

Add tests that manual meeting association requires exactly one Topic-linked resolution, a stale fingerprint raises `ValueError`, the simple template survives `merged_templates()`, `_standard_prompt()` contains `只能忠实压缩、整理和格式化已有委员会意见` and no longer contains `针对帖子内容，补充具体的评审意见或反馈`, and `pre_review_format_prompt()` requires concise final output without new opinions or internal analysis.

- [x] **Step 2: Run tests and observe the old leakage**

Run: `python -m unittest tests.test_legacy tests.test_meeting_drafts -v`

Expected: new prompt tests FAIL because both meeting resolutions are injected and the built-in concise template is absent; Task 1 tests remain PASS.

- [x] **Step 3: Add the built-in template and isolate one resolution**

In `merged_templates()`, before custom overrides, add:

```python
merged.setdefault(SIMPLE_TEMPLATE, {
    "desc": "只整理单项委员会决议、已有理由和必要下一步的简短通知",
    "template": """Hi [申请人],\n\nThe Spark Committee has reviewed [项目名称]. Decision: [本次决议].\n\n[委员会意见：最多三条，仅使用决议备注中的信息；无补充意见时删除本节]\n\n[下一步：仅填写决议或备注中明确要求的动作；无明确要求时删除本节]\n\nBest regards,\nXingtian Chunyan\nSpark Program Liaison""",
})
```

Import Task 1 as `from . import meeting_drafts`. In `ai_draft_plan`, after loading the meeting and topic, branch as follows:

```python
resolution = None
resolution_index = None
if meeting:
    if any(key in payload for key in ("resolution_index", "resolution_fingerprint")):
        if "resolution_index" not in payload or "resolution_fingerprint" not in payload:
            raise ValueError("批量起草必须同时提供决议索引和指纹")
        resolution_index = int(payload["resolution_index"])
        resolution = meeting_drafts.validated_resolution(
            meeting, str(meeting["id"]), resolution_index,
            str(payload["resolution_fingerprint"]), topic["id"])
        match_reason = str(payload.get("match_reason") or "会议匹配清单确认")
    else:
        resolution_index, resolution = meeting_drafts.unique_resolution_for_topic(meeting, topic["id"])
        match_reason = "单帖按 Topic 唯一匹配会议决议"
    scoped = dict(meeting, resolutions=[resolution])
    resolution_info, meeting_date = format_resolution_info(scoped)
else:
    resolution_info, meeting_date = "", ""
```

Build `draft_basis` only when a meeting exists, using `resolution` and tags from the freshly fetched `topic_full`, never a client-supplied resolution body. Limit `match_reason` to 1000 characters. Return `resolution_index` and `draft_basis` in the plan.

Replace the old free-comment requirement with these explicit rules: committee decision/note are the sole committee-opinion source; the main post supplies existing facts only; AI may only faithfully compress, organize and format; ordinary replies contain a short conclusion, at most three recorded points and a necessary next step; knowledge, style and supplements cannot introduce new committee positions. Preserve approved-budget CKB conversion, template-required sections, language and placeholders.

For pre-review stage two, retain mandatory headings but cap the final reply at 350 English words, remove repeated background and strengths not needed for the applicant, prohibit opinions absent from the analysis, and output no internal analysis.

- [x] **Step 4: Run prompt and planner tests**

Run: `python -m unittest tests.test_legacy tests.test_meeting_drafts -v`

Expected: all PASS; no prompt includes the other project's sentinel and no real network call occurs.

---

### Task 3: Review Evidence Persistence and Regeneration Guard

**Files:**
- Modify: `spark_web/storage.py:75-86,195-205,281-329`
- Modify: `spark_web/server.py:204-213`
- Modify: `tests/test_review_queue.py`

**Interfaces:**
- Produces: `Store.review_regeneration_guard(topic_id: str, template: str) -> dict` with `{selected, requires_confirmation, warnings}`.
- Extends: `Store.save_review_draft(..., analysis: str = "", basis: dict | None = None) -> int`; existing positional callers remain valid.
- Produces: review document field `basis: dict`; `analysis` remains unchanged.
- `_cache_review_draft` passes `plan.get("draft_basis")` into storage.

- [x] **Step 1: Write failing persistence and protection tests**

Add tests that save a basis containing meeting date, one resolution, `current_tags=["Pending"]` and match reason, then assert `review_document()["basis"]` round-trips while `analysis=="separate analysis"`. Assert regeneration of an untouched draft replaces it and updates basis. Add:

```python
protected = self.store.save_review_draft("123", "例", "url", "模板", "人工稿")
document = self.store.review_document(protected, "hanssen")
self.store.edit_review_draft(protected, document["revision"], "人工修改", actor="hanssen")
guard = self.store.review_regeneration_guard("123", "模板")
self.assertFalse(guard["selected"])
self.assertTrue(guard["requires_confirmation"])
fresh = self.store.save_review_draft("123", "例", "url", "模板", "新稿")
self.assertNotEqual(fresh, protected)
self.assertEqual(self.store.review_document(protected)["draft_content"], "人工修改")
```

Also cover no existing draft (`selected=True`), untouched replaceable draft (`selected=True`, no confirmation), annotated and reviewed drafts (confirmation required). Extend `CacheReviewDraftTests` to verify `_cache_review_draft` stores `draft_basis` without changing analysis.

- [x] **Step 2: Run review tests and confirm missing API/column**

Run: `python -m unittest tests.test_review_queue -v`

Expected: FAIL with unexpected `basis` argument or missing `review_regeneration_guard`.

- [x] **Step 3: Add additive schema and guarded metadata writes**

Add `basis_json TEXT NOT NULL DEFAULT '{}'` to `review_drafts` in `SCHEMA`. In `_init()`, use `PRAGMA table_info(review_drafts)` and `ALTER TABLE` only when absent, preserving legacy databases. Serialize basis using `json.dumps(basis or {}, ensure_ascii=False, sort_keys=True)`. Include it in both INSERT and untouched-draft UPDATE. In `_review_view`, parse valid JSON objects into `basis`, use `{}` for empty/invalid/non-object data, and remove raw `basis_json` from the API document.

Implement `review_regeneration_guard` with read-only queries: no matches means selected; an existing row satisfying the current untouched/no-comments/no-decisions predicate means selected with an informational replacement warning; any other same Topic/template history means unselected plus `requires_confirmation=True` and an explicit new-draft warning. Do not modify `save_review_draft`'s existing protection predicate.

Change `_cache_review_draft` to call:

```python
return STORE.save_review_draft(
    topic_id, title, url, str(plan.get("template_name") or ""),
    content, analysis or "", basis=plan.get("draft_basis"))
```

- [x] **Step 4: Run storage and server cache tests**

Run: `python -m unittest tests.test_review_queue tests.test_review_journey -v`

Expected: all PASS, including old-schema migration and the two-member review journey.

---

### Task 4: Read-only Planning API and Audited Sequential Generation

**Files:**
- Modify: `spark_web/server.py:22-29,1568-1615,2228-2243`
- Create: `tests/test_meeting_draft_api.py`

**Interfaces:**
- Produces: `POST /api/ai/meeting-drafts/plan` with body `{"meeting_id": "..."}` and Task 1 plan result.
- Extends: `POST /api/ai/draft` accepts `resolution_index`, `resolution_fingerprint`, `match_reason`; successful responses include `draft_id` and `draft_basis` when present.
- Both routes pass through existing `require_auth()` and `require_csrf()` before route-specific work.

- [x] **Step 1: Write an HTTP API test with mocked AI and Talk**

Use `ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)` and a temporary `Store`, following `test_review_journey.py`. Insert a local operator session with a known token and CSRF value. Patch `legacy.load_data`, `legacy.public_state`, `legacy.fetch_topic`, `legacy.topic_text`, `legacy.parse_post_from_topic`, `legacy.merged_templates`, `legacy.find_post_by_project_name`, `tracker_module().call_ai_api`, and unrelated workbench loaders. No AI or Talk request may escape the mocks.

Verify unauthenticated planning returns the existing POST permission response 403, and missing/wrong CSRF also returns 403. Verify a valid plan returns structured rows and performs no AI call. Configure AI to return a draft for row 0 and raise for row 1; make the same sequential calls the browser will make. Assert row 0 returns a nonzero `draft_id`, row 1 returns 500 without an empty queued draft, the store contains only row 0 with the correct basis, and audit entries include meeting ID, resolution index, template and error category without API keys. Change the stored resolution after preview and assert the old fingerprint returns 400 and does not call AI.

- [x] **Step 2: Run the API test before wiring the route**

Run: `python -m unittest tests.test_meeting_draft_api -v`

Expected: planning returns 404 in the old router; the test fails before any real network call.

- [x] **Step 3: Add the route and batch audit fields**

Import `meeting_drafts` in `server.py`. Immediately after the shared auth/CSRF checks, add the planning branch before `/api/ai/draft`:

```python
if path == "/api/ai/meeting-drafts/plan":
    data = self.body_json()
    meeting_id = str(data.get("meeting_id") or "")
    meeting = next((m for m in legacy.load_data().get("meetings", [])
                    if str(m.get("id")) == meeting_id), None)
    if not meeting:
        raise KeyError("会议不存在")
    result = meeting_drafts.plan_meeting_drafts(
        meeting, templates=legacy.merged_templates(),
        topic_loader=legacy.fetch_topic,
        post_matcher=legacy.find_post_by_project_name,
        draft_guard=STORE.review_regeneration_guard)
    STORE.audit(session["username"], "ai_meeting_draft_planned", meeting_id,
                {"total": result["total"], "ready": result["ready"],
                 "skipped": result["skipped"], "blocked": result["blocked"]})
    self.json(200, result)
    return
```

Keep the existing AI generation control flow. Add meeting ID, resolution index and provider/model to success audit details. Wrap the draft branch so exceptions for meeting-associated requests write `ai_draft_failed` with only `meeting_id`, `resolution_index`, `template` and `type(exc).__name__`, then re-raise for existing HTTP mapping. Never audit prompts, note bodies, API keys or access codes. Check nonempty content before saving; an empty successful-looking response raises `RuntimeError("AI 返回空草稿")`.

Capture the return value of `_cache_review_draft` and include `draft_id` and `draft_basis` in both pre-review and normal successful responses. Do not cache the pre-review analysis-only fallback as a final draft.

- [x] **Step 4: Run API and regression tests**

Run: `python -m unittest tests.test_meeting_draft_api tests.test_review_queue tests.test_review_journey -v`

Expected: all PASS; partial failure does not erase or create empty drafts, and stale fingerprints are rejected before AI.

---

### Task 5: Matching Table, One-click Generation and Review Evidence UI

**Files:**
- Modify: `spark_web/static/index.html:18,41-54`
- Modify: `spark_web/static/app.js:1-3,96-102,183-238,388-435`
- Modify: `spark_web/static/style.css`
- Modify: `tests/test_review_frontend.py`
- Create: `tests/test_meeting_draft_frontend.py`

**Interfaces:**
- Consumes: Task 4 planning response and `/api/ai/draft` response with `draft_id`/`draft_basis`.
- Produces: browser state `meetingDraftPlan`, `meetingDraftBusy`; functions `loadMeetingDraftPlan()`, `renderMeetingDraftPlan()`, `generateSelectedMeetingDrafts()` and `renderReviewBasis(value)`.
- Each generation request includes row `topic_url`, selected `template`, `meeting_id`, `resolution_index`, `resolution_fingerprint`, `match_reason`, current character/model and an empty supplement.

- [x] **Step 1: Write frontend contract tests**

Assert the HTML contains `meetingDraftPlan`, `meetingDraftRows`, `generateMeetingDrafts`, `meetingDraftProgress`, `openMeetingReview`, `reviewBasis`, and table headers for project/topic/decision/note/budget/current tags/template/reason/status. Assert JavaScript contains the plan route, sequential `for (... of ...)` execution with `await`, `resolution_fingerprint`, per-row success/error retention, `loadReviewBadge()`, disabled blocked rows and an explicit protected-duplicate confirmation checkbox path. Assert review basis uses `textContent`, not injected HTML. Assert no new code calls `/api/forum/post` or a tag-update endpoint.

- [x] **Step 2: Run frontend tests before adding controls**

Run: `python -m unittest tests.test_meeting_draft_frontend tests.test_review_frontend -v`

Expected: new contract test FAILs on missing IDs and functions; existing review contracts remain PASS.

- [x] **Step 3: Implement the matching and generation workflow**

Replace the old `加载决议` behavior with `读取会议纪要并匹配`. Add a full-width panel below the existing draft grid, initially hidden, containing a scrollable table and the actions `一键生成选中草稿` and `进入待审队列`. Keep single-topic generation intact.

`loadMeetingDraftPlan()` validates the selected meeting, disables its button, POSTs only the meeting ID, stores the returned plan and renders it. Render each row with escaped values and stable `data-index`. Blocked/skipped checkboxes are disabled. Reliable rows use the server `selected` value. Template selects contain all current templates and preserve the row choice on rerender. A protected row may be checked only after `confirm()` explains that a new draft will be created and the protected draft retained.

`generateSelectedMeetingDrafts()` selects checked, generatable, not-yet-successful rows, then uses a sequential loop:

```python
# JavaScript equivalent, one request at a time:
for (const row of selectedRows) {
    row.status = "generating";
    renderMeetingDraftPlan();
    try {
        const result = await api("/api/ai/draft", {method: "POST", body: JSON.stringify(payloadFor(row))});
        if (!result.content || !result.draft_id) throw new Error("未生成可入队草稿");
        row.status = "success";
        row.draft_id = result.draft_id;
        row.selected = false;
    } catch (error) {
        row.status = "failed";
        row.error = error.message;
        row.selected = true;
    }
    renderMeetingDraftPlan();
}
```

Do not stop after a single failure. Disable checkboxes/template controls and both generation buttons while busy. Display `正在生成第 i/n 项` and final success/failure/skip counts. Preserve failed rows for retry; successful rows cannot be regenerated by the retry button. Refresh the review badge and show the review-queue button after at least one success. Never auto-open the publisher.

Add `<details id="reviewBasis">` above the review editor with `<summary>起草依据</summary>` and a `<div id="reviewBasisContent">`. `renderReviewBasis(value)` hides it when basis is absent, otherwise builds text-only lines for meeting date/title, resolution index, project, target decision, round, budget, original note, current-tag snapshot and match reason. Call it from `applyReviewDocument()` and clear it when changing/emptying review items. It is read-only and independent of the pre-review analysis report.

Add only focused CSS for the wide matching table, warning/error/success row states and compact evidence block; preserve the shared topbar and responsive review layout.

- [x] **Step 4: Run frontend contracts and JavaScript syntax check**

Run: `python -m unittest tests.test_meeting_draft_frontend tests.test_review_frontend -v`

Expected: all PASS.

Run: `node --check spark_web/static/app.js`

Expected: exit code 0 with no output.

---

### Task 6: Full Verification and Controlled Acceptance

**Files:**
- Verify all modified files; no additional production module is planned.
- Update only test expectations if a pre-existing contract was intentionally tightened by this feature.

**Interfaces:**
- Consumes: all previous task interfaces.
- Produces: verified working tree and observable acceptance results; no commit.

- [x] **Step 1: Run the complete automated suite**

Run: `python -m unittest discover -s tests`

Expected: all tests PASS with no unmocked AI or Talk generation call.

- [x] **Step 2: Run static and whitespace checks**

Run: `node --check spark_web/static/app.js`

Expected: exit code 0.

Run: `git diff --check`

Expected: exit code 0 and no whitespace errors.

- [x] **Step 3: Review the exact change set and confirm no accidental loss**

Run: `git status --short --branch`

Expected: branch `feature/meeting-batch-drafts`; all pre-existing modifications remain, plus the new planning module, tests, design and this plan. No runtime database, secret file, generated access-code file or analysis output is staged or delivered.

Run: `git diff --stat`

Expected: changes are limited to the intended existing files; untracked new files are inspected separately with Read.

- [x] **Step 4: Fully restart through the existing launcher and verify health**

Use the existing launcher/runtime-control path to stop old service and tunnel processes, restart the current workspace version, and wait for local health. Do not print the public hostname or access codes. Verify the served `CLIENT_BUILD` and server `BUILD_VERSION` match. If a tunnel is restarted, verify public health without exposing its URL in the response.

- [x] **Step 5: Browser acceptance with read-only real meeting matching**

Open the authenticated workbench in the built-in browser. On AI 起草, select a real meeting and click `读取会议纪要并匹配`. Verify visible rows contain project, topic, target decision, note, budget, current tags, selected template, reason and status; verify no-reply/blocked rows cannot be generated and protected duplicates require explicit selection. Do not click final batch generation for real meeting rows.

Use a controlled test meeting/test topic with mocked AI for generation acceptance, or rely on Task 4's end-to-end HTTP mock for generation and use the browser only for rendering/interaction with non-real fixture responses. Verify sequential progress, failure retention, successful review entry, retry behavior and the read-only 起草依据 panel. Do not publish or alter real Talk tags.

- [x] **Step 6: Final security and scope check**

Confirm no hostname, access code, API key, password or prompt-sensitive committee note is included in the user-facing summary. Confirm no automatic commit, merge, publish or tag mutation occurred. Report concise implemented behavior, test counts and any unverified real-browser limitation.

Expected: a complete, reviewable working tree; the user can generate selected real rows only by explicitly confirming them in the page.
