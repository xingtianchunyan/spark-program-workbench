# Review Phrase Notes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add persistent private/shared draggable phrase notes to the review queue, with per-note and per-user sharing controls.

**Architecture:** Store phrase notes and each user's share-all flag in SQLite, with visibility and optimistic locking enforced in `Store`. Expose JSON endpoints through the existing authenticated server. Render a separate `review_phrases.js` floating-card module that communicates with `app.js` only through `window.reviewPhraseHost`.

**Tech Stack:** Python 3, SQLite, `unittest`, Vanilla JavaScript, HTML, CSS.

## Global Constraints

- Actual public state is `note.shared OR owner_settings.share_all`.
- Private notes are visible only to their owner; public notes can be edited by every signed-in member.
- Only owners delete notes, toggle a note's `shared` flag, or change their own share-all flag.
- Updates require the current integer `revision`; stale writes return 409.
- Inserting a phrase never calls `persistReviewEdit()` and never publishes a post.
- Drag positions are browser-local only; note content and share state are server-side.
- Add no rich text, categories, version history, or cross-device position sync.
- Client and server build versions become `2.12.0`.
- Execute inline on `feature/meeting-batch-drafts`; do not modify the E-drive backup or push without a later explicit request.

---

### Task 1: Phrase Storage and Sharing Semantics

**Files:**
- Modify: `spark_web/storage.py:18-113,496-506`
- Test: `tests/test_review_phrases.py`

**Interfaces:**
- Consumes: `Store(path)`, `utcnow()`, existing `transaction()` and `query()`.
- Produces: `PhraseConflict`, `create_review_phrase()`, `review_phrases()`, `review_phrase_share_all()`, `update_review_phrase()`, `set_review_phrase_shared()`, `set_review_phrase_share_all()`, `delete_review_phrase()`.

- [ ] **Step 1: Write the failing storage tests**

Create `tests/test_review_phrases.py` with:

```python
from pathlib import Path
import tempfile
import unittest

from spark_web.storage import PhraseConflict, Store


class ReviewPhraseStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(path=Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_private_notes_are_visible_only_to_owner(self):
        note = self.store.create_review_phrase(
            "hanssen", "拒绝超范围", "The committee has completed its review.")
        self.assertEqual(note["owner_username"], "hanssen")
        self.assertFalse(note["shared"])
        self.assertEqual(note["revision"], 1)
        self.assertEqual(self.store.review_phrases("hanssen")[0]["id"], note["id"])
        self.assertEqual(self.store.review_phrases("zz_tovarishch"), [])

    def test_individual_share_survives_share_all_toggle(self):
        shared = self.store.create_review_phrase("hanssen", "公开", "shared text")
        private = self.store.create_review_phrase("hanssen", "私有", "private text")
        shared = self.store.set_review_phrase_shared(shared["id"], shared["revision"], True, "hanssen")
        self.store.set_review_phrase_share_all("hanssen", True)
        visible = {note["id"]: note for note in self.store.review_phrases("zz_tovarishch")}
        self.assertEqual(visible[shared["id"]]["share_scope"], "shared")
        self.assertEqual(visible[private["id"]]["share_scope"], "share_all")
        self.store.set_review_phrase_share_all("hanssen", False)
        visible = self.store.review_phrases("zz_tovarishch")
        self.assertEqual([note["id"] for note in visible], [shared["id"]])
        self.assertEqual(visible[0]["share_scope"], "shared")

    def test_public_note_supports_collaborative_versioned_edit(self):
        note = self.store.create_review_phrase("hanssen", "套话", "第一版")
        note = self.store.set_review_phrase_shared(note["id"], note["revision"], True, "hanssen")
        edited = self.store.update_review_phrase(
            note["id"], note["revision"], "套话", "第二版", "zz_tovarishch")
        self.assertEqual(edited["content"], "第二版")
        self.assertEqual(edited["revision"], 2)
        self.assertEqual(edited["updated_by"], "zz_tovarishch")
        with self.assertRaises(PhraseConflict):
            self.store.update_review_phrase(note["id"], 1, "套话", "旧版本", "hanssen")

    def test_private_edit_share_and_delete_permissions(self):
        note = self.store.create_review_phrase("hanssen", "私有", "private")
        with self.assertRaises(PermissionError):
            self.store.update_review_phrase(note["id"], note["revision"], "私有", "改", "zz_tovarishch")
        with self.assertRaises(PermissionError):
            self.store.set_review_phrase_shared(note["id"], note["revision"], True, "zz_tovarishch")
        shared = self.store.set_review_phrase_shared(note["id"], note["revision"], True, "hanssen")
        with self.assertRaises(PermissionError):
            self.store.delete_review_phrase(shared["id"], "zz_tovarishch")
        self.store.delete_review_phrase(shared["id"], "hanssen")
        self.assertEqual(self.store.review_phrases("hanssen"), [])

    def test_validation_limits(self):
        with self.assertRaises(ValueError):
            self.store.create_review_phrase("hanssen", "空", "   ")
        with self.assertRaises(ValueError):
            self.store.create_review_phrase("hanssen", "长", "x" * 10001)
        with self.assertRaises(ValueError):
            self.store.create_review_phrase("hanssen", "t" * 201, "content")


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify RED**

Run: `python -m unittest tests.test_review_phrases -v`

Expected: failures/errors because `PhraseConflict` and phrase methods do not exist.

- [ ] **Step 3: Add the schema**

In `SCHEMA`, immediately after the `review_draft_reviews` index, add:

```sql
CREATE TABLE IF NOT EXISTS review_phrase_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  owner_username TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL,
  shared INTEGER NOT NULL DEFAULT 0,
  revision INTEGER NOT NULL DEFAULT 1,
  updated_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS review_phrase_notes_owner ON review_phrase_notes(owner_username);
CREATE TABLE IF NOT EXISTS review_phrase_settings (
  username TEXT PRIMARY KEY,
  share_all INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
```

After `class ReviewConflict`, add:

```python
class PhraseConflict(Exception):
    pass
```

- [ ] **Step 4: Implement storage methods**

Insert before `audit()`:

```python
    @staticmethod
    def _phrase_dict(row) -> dict:
        value = dict(row)
        value["shared"] = bool(value["shared"])
        value["owner_share_all"] = bool(value.pop("owner_share_all", 0))
        value["share_scope"] = "shared" if value["shared"] else (
            "share_all" if value["owner_share_all"] else "private")
        return value

    @staticmethod
    def _phrase_row(conn, note_id: int):
        row = conn.execute("""SELECT n.*,COALESCE(s.share_all,0) AS owner_share_all
            FROM review_phrase_notes n
            LEFT JOIN review_phrase_settings s ON s.username=n.owner_username
            WHERE n.id=?""", (note_id,)).fetchone()
        if row is None:
            raise KeyError("句式便签不存在")
        return row

    @staticmethod
    def _phrase_can_edit(row, username: str) -> bool:
        return row["owner_username"] == username or bool(row["shared"] or row["owner_share_all"])

    @staticmethod
    def _check_phrase_revision(row, revision: int) -> None:
        if int(row["revision"]) != revision:
            raise PhraseConflict("句式便签已被其他成员更新。请先保留本地改动，再刷新查看最新版。")

    @staticmethod
    def _phrase_input(title: str | None, content: str) -> tuple[str, str]:
        if title is not None and not isinstance(title, str):
            raise ValueError("句式标题必须为文本")
        if not isinstance(content, str):
            raise ValueError("句式正文必须为文本")
        title = (title or "").strip()
        content = review_text(content).strip()
        if len(title) > 200:
            raise ValueError("句式标题不能超过 200 个字符")
        if not content or len(content) > 10000:
            raise ValueError("句式正文须为 1–10,000 字符")
        return title, content

    def create_review_phrase(self, owner: str, title: str | None, content: str) -> dict:
        owner = owner.strip()
        if not owner:
            raise ValueError("缺少便签所有者")
        title, content = self._phrase_input(title, content)
        now = utcnow()
        with self.transaction() as conn:
            cursor = conn.execute("""INSERT INTO review_phrase_notes
                (owner_username,title,content,shared,revision,updated_by,created_at,updated_at)
                VALUES(?,?,?,0,1,?,?,?)""", (owner, title, content, owner, now, now))
            return self._phrase_dict(self._phrase_row(conn, int(cursor.lastrowid)))

    def review_phrases(self, username: str) -> list[dict]:
        username = username.strip()
        if not username:
            raise ValueError("缺少当前用户")
        rows = self.query("""SELECT n.*,COALESCE(s.share_all,0) AS owner_share_all
            FROM review_phrase_notes n
            LEFT JOIN review_phrase_settings s ON s.username=n.owner_username
            WHERE n.owner_username=? OR n.shared=1 OR COALESCE(s.share_all,0)=1
            ORDER BY n.updated_at DESC,n.id DESC""", (username,))
        return [self._phrase_dict(row) for row in rows]

    def review_phrase_share_all(self, username: str) -> bool:
        rows = self.query("SELECT share_all FROM review_phrase_settings WHERE username=?", (username,))
        return bool(rows and rows[0]["share_all"])

    def update_review_phrase(self, note_id: int, revision: int, title: str | None,
                             content: str, actor: str) -> dict:
        title, content = self._phrase_input(title, content)
        with self.transaction() as conn:
            row = self._phrase_row(conn, note_id)
            if not self._phrase_can_edit(row, actor):
                raise PermissionError("不能修改其他成员的私有句式便签")
            self._check_phrase_revision(row, revision)
            if row["title"] == title and row["content"] == content:
                return self._phrase_dict(row)
            conn.execute("""UPDATE review_phrase_notes
                SET title=?,content=?,revision=revision+1,updated_by=?,updated_at=?
                WHERE id=? AND revision=?""",
                (title, content, actor, utcnow(), note_id, revision))
            return self._phrase_dict(self._phrase_row(conn, note_id))

    def set_review_phrase_shared(self, note_id: int, revision: int,
                                 shared: bool, actor: str) -> dict:
        with self.transaction() as conn:
            row = self._phrase_row(conn, note_id)
            if row["owner_username"] != actor:
                raise PermissionError("只有所有者能修改句式便签的公开状态")
            self._check_phrase_revision(row, revision)
            if bool(row["shared"]) != bool(shared):
                conn.execute("""UPDATE review_phrase_notes
                    SET shared=?,revision=revision+1,updated_by=?,updated_at=?
                    WHERE id=? AND revision=?""",
                    (int(bool(shared)), actor, utcnow(), note_id, revision))
            return self._phrase_dict(self._phrase_row(conn, note_id))

    def set_review_phrase_share_all(self, username: str, enabled: bool) -> bool:
        username = username.strip()
        if not username:
            raise ValueError("缺少当前用户")
        with self.transaction() as conn:
            conn.execute("""INSERT INTO review_phrase_settings(username,share_all,updated_at)
                VALUES(?,?,?)
                ON CONFLICT(username) DO UPDATE SET share_all=excluded.share_all,updated_at=excluded.updated_at""",
                (username, int(bool(enabled)), utcnow()))
        return bool(enabled)

    def delete_review_phrase(self, note_id: int, actor: str) -> None:
        with self.transaction() as conn:
            row = self._phrase_row(conn, note_id)
            if row["owner_username"] != actor:
                raise PermissionError("只有所有者能删除句式便签")
            conn.execute("DELETE FROM review_phrase_notes WHERE id=?", (note_id,))
```

- [ ] **Step 5: Run focused tests**

Run: `python -m unittest tests.test_review_phrases tests.test_review_queue -v`

Expected: PASS.

- [ ] **Step 6: Commit storage layer**

Run:

```bash
git add spark_web/storage.py tests/test_review_phrases.py
git commit -m "feat: add shared review phrase storage"
```

### Task 2: Authenticated Phrase API

**Files:**
- Modify: `spark_web/server.py:29,1290-1305,1758-1785,2295-2301`
- Test: `tests/test_review_phrase_journey.py`

**Interfaces:**
- Consumes: all `Store` methods from Task 1 and existing session/CSRF helpers.
- Produces: `GET /api/review-phrases`; POST `/api/review-phrases`, `/update`, `/share`, `/share-all`, `/delete`.

- [ ] **Step 1: Write the failing journey test**

Create `tests/test_review_phrase_journey.py` with a real `ThreadingHTTPServer`, two access-code viewer sessions, and this behavior sequence:

1. Unauthenticated `GET /api/review-phrases` returns 401.
2. Hanssen creates a private note with CSRF; ZZ cannot see or update it.
3. Hanssen toggles the note public; ZZ sees `share_scope == "shared"` and edits it to revision 3.
4. Hanssen's stale revision returns 409.
5. Hanssen creates a second private note, turns share-all on, and ZZ sees the new note as `share_all`; turning share-all off leaves only the individually shared note visible.
6. ZZ cannot delete Hanssen's note; Hanssen can. Delete is audited as `review_phrase_note_deleted` by Hanssen.

Use the client/login helper pattern from `tests/test_review_journey.py`; patch `server.STORE`, `server.TEAM_MODE`, `legacy.public_state`, `legacy.timeline`, `project_tracking.load`, and `access_codes._protect_file`.

- [ ] **Step 2: Run the journey test to verify RED**

Run: `python -m unittest tests.test_review_phrase_journey -v`

Expected: 404 responses because the routes do not exist.

- [ ] **Step 3: Import the conflict type**

Change the storage import to:

```python
from .storage import PhraseConflict, ReviewConflict, Store, utcnow
```

- [ ] **Step 4: Add the GET route**

Immediately before `if path == "/api/drafts":` in `do_GET`, add:

```python
        if path == "/api/review-phrases":
            session = self._session()
            if not session:
                self.json(401, {"error": "请先登录"})
                return
            self.json(200, {"notes": STORE.review_phrases(session["username"]),
                            "share_all": STORE.review_phrase_share_all(session["username"])})
            return
```

- [ ] **Step 5: Add the POST routes**

Immediately before `if path == "/api/drafts/parse":` in `do_POST`, add:

```python
            if path in {"/api/review-phrases", "/api/review-phrases/update",
                        "/api/review-phrases/share", "/api/review-phrases/share-all",
                        "/api/review-phrases/delete"}:
                data = self.body_json()
                details = {}
                if path == "/api/review-phrases":
                    result = STORE.create_review_phrase(
                        session["username"], data.get("title"), data.get("content"))
                    action, target = "review_phrase_note_created", str(result["id"])
                elif path == "/api/review-phrases/share-all":
                    enabled = data.get("share_all")
                    if type(enabled) is not bool:
                        raise ValueError("缺少有效的便签库公开开关")
                    result = {"ok": True, "share_all": STORE.set_review_phrase_share_all(
                        session["username"], enabled)}
                    action, target = "review_phrase_share_all_changed", session["username"]
                    details = {"share_all": enabled}
                else:
                    note_id, revision = data.get("id"), data.get("revision")
                    if type(note_id) is not int:
                        raise ValueError("缺少有效的句式便签编号")
                    if path == "/api/review-phrases/delete":
                        STORE.delete_review_phrase(note_id, session["username"])
                        result = {"ok": True, "id": note_id}
                        action = "review_phrase_note_deleted"
                    else:
                        if type(revision) is not int:
                            raise ValueError("缺少有效的句式便签版本")
                        if path == "/api/review-phrases/update":
                            result = STORE.update_review_phrase(
                                note_id, revision, data.get("title"), data.get("content"), session["username"])
                            action = "review_phrase_note_updated"
                        else:
                            shared = data.get("shared")
                            if type(shared) is not bool:
                                raise ValueError("缺少有效的单张便签公开开关")
                            result = STORE.set_review_phrase_shared(
                                note_id, revision, shared, session["username"])
                            action = "review_phrase_note_shared"
                            details = {"shared": shared}
                    target = str(note_id)
                STORE.audit(session["username"], action, target, details)
                self.json(200, result)
                return
```

- [ ] **Step 6: Map phrase conflicts to 409**

Change the existing conflict handler to:

```python
        except (PhraseConflict, ReviewConflict) as exc:
            self.json(409, {"error": str(exc)})
```

- [ ] **Step 7: Run API and storage tests**

Run: `python -m unittest tests.test_review_phrases tests.test_review_phrase_journey -v`

Expected: PASS.

- [ ] **Step 8: Commit API layer**

Run:

```bash
git add spark_web/server.py tests/test_review_phrase_journey.py
git commit -m "feat: expose shared review phrase API"
```

### Task 3: Floating Phrase Cards

**Files:**
- Modify: `spark_web/static/index.html:45-48,95`
- Modify: `spark_web/static/app.js:2,358-361`
- Modify: `spark_web/static/style.css`
- Create: `spark_web/static/review_phrases.js`
- Modify: `spark_web/config.py:10`
- Test: `tests/test_review_frontend.py`

**Interfaces:**
- Consumes: the Task 2 API and `window.reviewPhraseHost` from `app.js`.
- Produces: draggable cards, create/update/share/share-all/delete, copy, and cursor insertion without draft autosave.

- [ ] **Step 1: Write failing frontend contract tests**

Add to `ReviewFrontendContractTests`:

```python
    def test_review_phrase_notes_use_an_isolated_floating_module(self):
        for element_id in ("reviewPhrases", "phraseLayer", "phraseToolbar", "phraseNew",
                           "phraseRefresh", "phraseShareAll", "phraseCards", "phraseStatus"):
            self.assertIn(f'id="{element_id}"', self.html)
        self.assertIn('<script src="/static/review_phrases.js"></script>', self.html)
        module = (ROOT / "spark_web/static/review_phrases.js").read_text(encoding="utf-8")
        for route in ("/api/review-phrases", "/api/review-phrases/update",
                      "/api/review-phrases/share", "/api/review-phrases/share-all",
                      "/api/review-phrases/delete"):
            self.assertIn(route, module)
        self.assertIn("setRangeText", module)
        self.assertIn("localStorage", module)
        self.assertIn("pointerdown", module)
        self.assertNotIn("persistReviewEdit", module)
        self.assertIn("window.reviewPhraseHost", self.javascript)
        self.assertIn('CLIENT_BUILD="2.12.0"', self.javascript)
        self.assertIn('BUILD_VERSION = "2.12.0"', self.config)
        self.assertIn(".phrase-card", self.css)
```

- [ ] **Step 2: Run frontend tests to verify RED**

Run: `python -m unittest tests.test_review_frontend -v`

Expected: FAIL because the module, controls, and version do not exist.

- [ ] **Step 3: Add HTML structure**

In `.review-actions`, after `#reviewAddManual`, add:

```html
<button id="reviewPhrases">✎ 常用句式</button>
```

Immediately before `<section id="toast"...>`, add:

```html
<div id="phraseLayer" class="phrase-layer" hidden>
  <div id="phraseToolbar" class="phrase-toolbar">
    <strong>常用句式</strong><span id="phraseStatus" class="muted" role="status"></span>
    <button id="phraseNew" type="button">＋ 新建句式</button>
    <button id="phraseRefresh" type="button">刷新</button>
    <label class="inline-check"><input id="phraseShareAll" class="check" type="checkbox"> 公开我的整个便签库</label>
    <button id="phraseClose" type="button">收起</button>
  </div>
  <div id="phraseCards"></div>
</div>
```

After the `app.js` script, add:

```html
<script src="/static/review_phrases.js"></script>
```

- [ ] **Step 4: Add the host bridge and version**

Change `CLIENT_BUILD` to `2.12.0`. After `const reviewStatus=...`, add:

```javascript
window.reviewPhraseHost={api,esc,fmtDate,toast,reviewEditor,username:()=>state.session?.username||'local-admin'};
```

Change `BUILD_VERSION` to `2.12.0`.

- [ ] **Step 5: Add CSS**

Append:

```css
.phrase-layer{position:fixed;inset:0;z-index:8;pointer-events:none}
.phrase-layer[hidden]{display:none}
.phrase-toolbar{position:absolute;top:102px;right:24px;display:flex;align-items:center;gap:9px;flex-wrap:wrap;max-width:min(760px,calc(100vw - 48px));padding:10px 12px;background:#171b23f2;border:1px solid var(--line);border-radius:12px;box-shadow:0 18px 60px #0008;pointer-events:auto}
.phrase-toolbar strong{white-space:nowrap}
.phrase-toolbar label{display:flex;align-items:center;margin:0;font-size:12px}
#phraseStatus{min-width:80px;font-size:12px}
.phrase-card{position:absolute;width:min(360px,calc(100vw - 32px));background:#181d27;border:1px solid #3a4354;border-radius:12px;box-shadow:0 18px 60px #0009;padding:10px;pointer-events:auto}
.phrase-card.dragging{opacity:.9;cursor:grabbing}
.phrase-head{display:grid;gap:2px;margin-bottom:8px;cursor:grab;touch-action:none;user-select:none}
.phrase-head strong{font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.phrase-head small,.phrase-meta{color:var(--muted);font-size:11px}
.phrase-title{margin-bottom:7px;padding:7px 9px;font-size:12px}
.phrase-content{min-height:130px;max-height:42vh;font-size:12px}
.phrase-actions{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px}
.phrase-actions button{padding:5px 8px;font-size:11px}
.phrase-share{display:flex!important;align-items:center;gap:6px;margin:0!important;color:var(--muted);font-size:11px}
.phrase-error{min-height:16px;margin:6px 0 0;color:var(--red);font-size:11px}
.phrase-empty{position:absolute;top:178px;right:24px;width:300px;padding:18px;border:1px dashed var(--line);border-radius:12px;background:#171b23;color:var(--muted);text-align:center;pointer-events:auto}
@media(max-width:700px){.phrase-toolbar{top:86px;right:12px;left:12px}.phrase-card{left:12px!important;right:12px;width:auto}}
```

- [ ] **Step 6: Create the isolated frontend module**

Create `spark_web/static/review_phrases.js` implementing:

- `GET /api/review-phrases` on open and refresh.
- Card rendering with owner, status, `updated_by`, and `updated_at`.
- Explicit Save, Copy, Insert, owner-only Share and Delete controls.
- `setRangeText` insertion plus an `input` event on the draft editor.
- `pointerdown/move/up` dragging, z-order, viewport clamping, and per-user localStorage positions.
- Revision submissions for update/share and owner-only delete confirmation.
- Busy-state protection and conflict errors without clearing local card text.

- [ ] **Step 7: Run focused frontend checks**

Run: `python -m unittest tests.test_review_frontend -v`

Expected: PASS.

Run: `node --check spark_web/static/app.js && node --check spark_web/static/review_phrases.js`

Expected: exit code 0 with no output.

- [ ] **Step 8: Commit frontend**

Run:

```bash
git add spark_web/static/index.html spark_web/static/app.js spark_web/static/style.css spark_web/static/review_phrases.js spark_web/config.py tests/test_review_frontend.py docs/superpowers/plans/2026-11-28-review-phrase-notes.md
git commit -m "feat: add floating shared review phrases"
```

### Task 4: Full Regression and Final Verification

**Files:**
- Verify only.

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces: verified working tree on `feature/meeting-batch-drafts`, ready for user acceptance and later push.

- [ ] **Step 1: Run the complete suite**

Run: `python -m unittest discover -s tests -p "test_*.py"`

Expected: all tests PASS; count is the previous 264 plus the new storage, journey, and frontend tests.

- [ ] **Step 2: Check formatting and final diff**

Run: `git diff --check`, `git status --short --branch`, and `git log --oneline -4`.

Expected: no whitespace errors; only phrase-note commits ahead of origin and no unrelated files.

- [ ] **Step 3: Report without pushing**

Report behavior, test total, commits, and the fact that the branch has not been pushed. Ask whether to push only after implementation is accepted.
