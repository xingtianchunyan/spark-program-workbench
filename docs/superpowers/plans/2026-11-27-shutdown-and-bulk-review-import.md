# Shutdown and Bulk Review Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. This session must use superpowers:executing-plans because the owner forbids subagents.

**Goal:** Add a safe complete-shutdown launcher action and a deterministic parse-preview-select-save workflow for manually importing multiple review drafts.

**Architecture:** Reuse project-scoped runtime control for shutdown. Add a pure standard-library review draft parser, a read-only authenticated parse endpoint, and a browser preview that saves selected rows sequentially through the existing manual draft endpoint. Manual saves always create new records while AI regeneration keeps its existing replacement behavior.

**Tech Stack:** Python 3 standard library, Tkinter, SQLite, vanilla JavaScript, HTML, CSS and `unittest`; no new dependencies.

## Global Constraints

- Work only in `D:\Backup\Documents\Kimi\Workspaces\Spark Program\service_runtime\Spark Program v2.9.4` on `feature/meeting-batch-drafts`.
- Preserve all existing modified and untracked files. Do not reset, clean, stash, commit, merge, push or discard automatically.
- Do not use subagents. Do not add packages or replace `unittest`.
- Stop only processes identified by the existing project path, port and PID rules; never kill by generic process name.
- Manual creation never overwrites an existing draft. AI regeneration retains `replace_untouched=True` by default.
- Batch import uses no AI or Talk request and never publishes or mutates tags.
- Raw draft titles/content and access codes must not appear in audit details, test output or the user-facing summary.
- Real pages may be used for parsing/rendering acceptance with synthetic text only; do not batch-save real drafts during acceptance.

---

### Task 1: Complete Shutdown Workflow and Launcher Button

**Files:**
- Modify: `spark_launcher.pyw`
- Modify: `tests/test_launcher.py`

**Interfaces:**
- Produces: `shutdown_workflow(root: Path = ROOT) -> list[int]`.
- Produces: launcher methods `shutdown()`, `_shutdown_worker()` and `_shutdown_failed(message)`.
- Consumes: `runtime_control.stop_existing(root)` and project runtime files.

- [ ] **Step 1: Write failing shutdown tests**

Add tests that create `tunnel.url`, `tunnel.log`, `current_access.txt` and three `.runtime/*.pid` files. Mock `runtime_control.stop_existing` and assert it runs before cleanup, all six ephemeral files are removed, and the returned PID list is unchanged. Add a failure test whose stop mock raises `RuntimeError`; assert every file remains. Extend the mocked `LauncherApp` test to assert `shutdown_btn` exists and the existing keep-running button remains distinct.

- [ ] **Step 2: Run tests and verify the workflow is absent**

Run: `python -m unittest tests.test_launcher -v`

Expected: FAIL with `AttributeError` for `shutdown_workflow` or missing `shutdown_btn`.

- [ ] **Step 3: Implement the minimal headless workflow**

Add:

```python
def shutdown_workflow(root: Path = ROOT) -> list[int]:
    stopped = runtime_control.stop_existing(root)
    for name in ("tunnel.url", "tunnel.log", "current_access.txt"):
        (root / name).unlink(missing_ok=True)
    for role in ("service", "tunnel", "cloudflared"):
        (root / ".runtime" / f"{role}.pid").unlink(missing_ok=True)
    return stopped
```

Add a confirmed `shutdown()` action that disables launch/shutdown/copy controls, clears displayed access lines and starts a daemon worker. The worker calls `shutdown_workflow()` and schedules `root.destroy` only on success. On exception, schedule `_shutdown_failed`, which restores action buttons and displays the error without restoring stale access lines.

- [ ] **Step 4: Run launcher regression tests**

Run: `python -m unittest tests.test_launcher -v`

Expected: all PASS, including existing restart and access restoration tests.

---

### Task 2: Pure Multi-draft Regex Parser

**Files:**
- Create: `spark_web/review_import.py`
- Create: `tests/test_review_import.py`

**Interfaces:**
- Produces: `parse_review_drafts(text: str) -> list[dict]`.
- Each row is `{title: str, topic_url: str, content: str, selected: bool, error: str}`.
- Valid Nervos Talk URLs and bare Topic IDs normalize to `https://talk.nervos.org/t/<id>`.

- [ ] **Step 1: Write failing parser tests**

Use two blocks separated by a line containing only `---`. Assert Chinese and English field aliases, optional title, Markdown and blank-line preservation. Cover empty blocks, duplicate fields, unknown pre-content fields, missing content marker, empty content, invalid hosts, missing Topic IDs and duplicate Topic IDs. Assert every error row has `selected=False` and a concrete error; valid rows have `selected=True` and `error=""`.

Representative assertions:

```python
rows = parse_review_drafts("标题：A\n链接：https://talk.nervos.org/t/a/101\n正文：\nHi,\n\n**Body**\n---\nURL: 202\ncontent:\nSecond")
self.assertEqual([r["topic_url"] for r in rows],
                 ["https://talk.nervos.org/t/101", "https://talk.nervos.org/t/202"])
self.assertEqual(rows[0]["content"], "Hi,\n\n**Body**")
self.assertTrue(all(r["selected"] for r in rows))
```

- [ ] **Step 2: Run parser tests before adding the module**

Run: `python -m unittest tests.test_review_import -v`

Expected: FAIL with `ModuleNotFoundError: No module named 'spark_web.review_import'`.

- [ ] **Step 3: Implement deterministic block and field parsing**

Split on `(?m)^\s*---\s*$`. Before the content marker, recognize only `标题名称/标题/title`, `帖子链接/帖子 URL/链接/URL/topic_url`, and `正文/内容/回复草稿/content`, case-insensitively with Chinese or English colons. Preserve every line after the content marker until the block separator. Trim only boundary blank lines from content. Validate links using an anchored Nervos Talk `/t/.../<digits>` expression or bare digits. After parsing all blocks, mark every row whose normalized Topic occurs more than once as unselected with `同一批次存在重复 Topic`.

- [ ] **Step 4: Run parser tests**

Run: `python -m unittest tests.test_review_import -v`

Expected: all PASS with no network, filesystem or database access.

---

### Task 3: Parse API and Manual-draft Insert Protection

**Files:**
- Modify: `spark_web/server.py`
- Modify: `spark_web/storage.py`
- Create: `tests/test_review_import_api.py`
- Modify: `tests/test_review_queue.py`

**Interfaces:**
- Consumes: `parse_review_drafts(text)`.
- Produces: `POST /api/drafts/parse` with `{"text": str}` returning `{items, total, valid}`.
- Extends: `Store.save_review_draft(..., basis=None, replace_untouched: bool = True)`.
- Existing `POST /api/drafts` passes `replace_untouched=False` and still returns `{ok: True, id: int}`.

- [ ] **Step 1: Write failing storage and HTTP tests**

In storage tests, save a manual row with `replace_untouched=False` twice and assert distinct IDs and preserved contents; call the default twice and assert the existing untouched replacement remains intact. In an isolated HTTP server, insert an operator session and CSRF token. Test unauthenticated/forbidden behavior, missing CSRF, viewer rejection, empty input, a synthetic two-row parse and a 200,001-character rejection. Patch `legacy.fetch_topic` and AI functions to raise if called. Assert responses contain parsed rows but no audit detail contains raw title/content.

- [ ] **Step 2: Run tests and confirm missing behavior**

Run: `python -m unittest tests.test_review_import_api tests.test_review_queue -v`

Expected: FAIL on the unexpected parameter or 404 parse route; no real AI or Talk call occurs.

- [ ] **Step 3: Implement additive storage and route behavior**

Add `replace_untouched` after `basis` in the storage signature. Execute the existing replaceable-row query only when it is true; otherwise set `existing=None` and use the existing INSERT. Keep all AI callers unchanged.

Import `review_import` in `server.py`. Before the existing manual `/api/drafts` branch, add `/api/drafts/parse`, reject viewers, require nonempty text of at most 200,000 characters, return parser rows and counts, and audit only `{total, valid}`. In the existing manual save call, pass `replace_untouched=False`.

- [ ] **Step 4: Run API and review regressions**

Run: `python -m unittest tests.test_review_import_api tests.test_review_queue tests.test_review_journey tests.test_meeting_draft_api -v`

Expected: all PASS; manual rows always insert and AI/mock generation contracts remain unchanged.

---

### Task 4: Batch Parse, Editable Preview and Sequential Save UI

**Files:**
- Modify: `spark_web/static/index.html`
- Modify: `spark_web/static/app.js`
- Modify: `spark_web/static/style.css`
- Create: `tests/test_review_import_frontend.py`

**Interfaces:**
- Produces: `setManualDraftMode(mode)`, `parseManualImport()`, `renderManualImport()`, `validateManualImportItems()` and `saveSelectedManualImports()`.
- Browser state: `manualImportItems`, `manualDraftBusy` and `manualDraftMode`.
- Consumes: `/api/drafts/parse` and existing `/api/drafts` response `id`.

- [ ] **Step 1: Write failing frontend contract tests**

Assert the dialog has `manualSinglePane`, `manualBatchPane`, `manualImportRaw`, `manualImportParse`, `manualImportRows`, `manualImportSummary`, `manualImportSave` and `manualImportProgress`. Assert JavaScript uses the parse route, a sequential indexed `for` loop with `await api('/api/drafts'`, per-row success/error state, retry filtering and `refreshReviewQueues()`. Assert editable title/link/body controls and disabled controls while busy. Assert dynamic body text is assigned through `.value` or `textContent`, never `innerHTML`. Assert this workflow contains no `/api/forum/post`, `publishDraft` or tag-update call.

- [ ] **Step 2: Run frontend tests before implementation**

Run: `python -m unittest tests.test_review_import_frontend tests.test_review_frontend -v`

Expected: new tests FAIL on absent controls/functions; existing review contracts remain PASS.

- [ ] **Step 3: Implement dialog modes and safe editable preview**

Keep the existing single form in `manualSinglePane`. Add a batch pane with format guidance, raw textarea, parse button, summary, preview container, save button and progress status. Build preview cards with `document.createElement`; assign title/link/body through input/textarea `.value` and errors through `textContent`. Update model values on input and revalidate on change. Valid rows are selectable; errors and successful rows are disabled. Revalidate required fields, canonical Talk links and batch duplicates before saving.

- [ ] **Step 4: Implement guarded sequential saving**

Use one shared busy flag for single and batch saves. While busy, disable mode tabs, parse, edit, select, save and cancel; prevent the dialog's native cancel event. Save selected, valid, not-yet-successful rows in index order. Store each returned draft ID, clear selection and lock success. On error, retain the row error and selection, then continue. Retry excludes successful rows. Refresh review queues once after any success and leave the dialog open for batch result review.

- [ ] **Step 5: Run frontend tests and syntax check**

Run: `python -m unittest tests.test_review_import_frontend tests.test_review_frontend -v`

Run: `node --check spark_web/static/app.js`

Expected: all tests PASS and Node exits 0.

---

### Task 5: Full Verification and Controlled Acceptance

**Files:**
- Verify all Task 1–4 files and the approved design.
- No automatic commit or merge.

- [ ] **Step 1: Run the complete automated suite**

Run: `python -m unittest discover -s tests`

Expected: all tests PASS with no unmocked AI or Talk call.

- [ ] **Step 2: Run static and whitespace checks**

Run: `node --check spark_web/static/app.js`

Run: `git diff --check`

Expected: both exit 0 with no errors.

- [ ] **Step 3: Review the exact change set**

Run: `git status --short --branch`

Run: `git diff --stat`

Expected: current branch remains `feature/meeting-batch-drafts`; no database, `.env`, access-code file or runtime log appears as a deliverable.

- [ ] **Step 4: Restart and verify service health without exposing access details**

Use the existing launcher `restart_workflow('team', False, True)` to load the new server code and recreate the tunnel. Verify local and public HTTP status without printing the hostname or access codes. Do not call `shutdown_workflow` against the real running service during acceptance; its behavior is covered by isolated temporary-directory tests.

- [ ] **Step 5: Browser acceptance with synthetic import text**

Open the authenticated workbench and the new-draft dialog. Verify single/batch modes, parse two synthetic drafts, inspect editable preview and duplicate/invalid errors. Do not save those drafts into the real queue. Verify the launcher source exposes both complete-shutdown and keep-running actions. Verify no real publish, tag mutation or batch save occurred.

- [ ] **Step 6: Final security and scope check**

Confirm no hostname, access code, API key, password or sensitive draft body is included in the final summary. Report implemented behavior, exact test count and any acceptance limitation. Keep the working tree reviewable and uncommitted.
