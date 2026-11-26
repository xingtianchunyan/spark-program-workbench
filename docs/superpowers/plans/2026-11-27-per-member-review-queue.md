# Per-Member Review Queue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将审阅队列升级为每位成员独立的待审／已阅、七天到期、批注删改审计和直接同意／附议流程。

**Architecture:** `storage.py` 负责持久化、迁移和每用户状态计算，`server.py` 只传递会话身份并执行 HTTP 校验，前端只渲染当前用户的队列和允许的操作。七天到期在读取时计算，退回待审通过 `pending_since` 开启新窗口，不引入后台任务。

**Tech Stack:** Python 3.13 标准库、SQLite、原生 JavaScript/HTML/CSS、`unittest`、实际浏览器验证。

## Global Constraints

- 新队列不得使用旧全局 `review_drafts.status` 过滤或授权。
- 旧草稿、批注和可识别审阅人的旧审阅记录必须保留，迁移幂等。
- 已审阅和超期状态只读；退回仅影响本人并重算本人七天期限。
- 批注仅作者可删改，删除使用 tombstone，所有写接口保留登录和 CSRF 校验。
- 不新增第三方运行依赖，不修改发布、访问密钥、隧道或无关业务模块。
- 先写失败测试再实现；每个任务独立运行测试并提交。

---

### Task 1: 每用户审阅存储与到期计算

**Files:**
- Modify: `spark_web/storage.py:75-94,144-152,221-333`
- Test: `tests/test_review_queue.py`

**Interfaces:**
- Produces: `Store.review_drafts(status: str | None = None, username: str = "local-admin") -> list[dict]`。
- Produces: `Store.review_document(draft_id: int, username: str = "local-admin") -> dict`。
- Produces: `Store.mark_review_draft(draft_id: int, reviewer: str, note: str = "", revision: str | None = None, decision: str = "reviewed", target_username: str | None = None) -> dict`。
- Produces: `Store.reopen_review_draft(draft_id: int, reviewer: str = "local-admin") -> dict`。
- Produces: `Store.edit_review_draft(draft_id: int, revision: str, content: str, actor: str = "local-admin") -> dict`。
- 列表和详情包含 `viewer_status`、`my_review`、`other_reviews`、`pending_since`、`review_due_at`。

- [ ] **Step 1: 将旧全局状态测试改为双用户失败测试**

```python
def test_review_state_is_independent_per_member(self):
    draft_id = self.store.save_review_draft("10338", "Wallet", "url", "预审", "v1")
    self.store.mark_review_draft(draft_id, "hanssen", decision="approved")
    self.assertEqual(self.store.review_drafts("pending", "hanssen"), [])
    reviewed = self.store.review_drafts("reviewed", "hanssen")
    self.assertEqual(reviewed[0]["my_review"]["decision"], "approved")
    other = self.store.review_drafts("pending", "zz_tovarishch")
    self.assertEqual(len(other), 1)
    self.assertEqual(other[0]["other_reviews"][0]["username"], "hanssen")
    self.store.reopen_review_draft(draft_id, "hanssen")
    self.assertEqual(len(self.store.review_drafts("pending", "hanssen")), 1)
    self.assertEqual(self.store.review_drafts("reviewed", "hanssen"), [])


def test_expiry_is_per_member_and_reopen_starts_new_window(self):
    draft_id = self.store.save_review_draft("10338", "Wallet", "url", "预审", "v1")
    with self.store.transaction() as db:
        db.execute("UPDATE review_drafts SET created_at=? WHERE id=?",
                   ("2026-11-20T00:00:00+00:00", draft_id))
    with patch("spark_web.storage.utcnow", return_value="2026-11-27T00:00:00+00:00"):
        expired = self.store.review_drafts("reviewed", "hanssen")
        self.assertTrue(expired[0]["my_review"]["automatic"])
        self.store.reopen_review_draft(draft_id, "hanssen")
        self.assertEqual(len(self.store.review_drafts("pending", "hanssen")), 1)


def test_direct_approval_and_endorsement(self):
    draft_id = self.store.save_review_draft("10338", "Wallet", "url", "预审", "v1")
    self.store.mark_review_draft(draft_id, "hanssen", decision="approved")
    result = self.store.mark_review_draft(
        draft_id, "zz_tovarishch", decision="endorsed", target_username="hanssen")
    self.assertEqual(result["my_review"]["target_username"], "hanssen")
    with self.assertRaises(ValueError):
        self.store.mark_review_draft(draft_id, "yixiu", decision="endorsed", target_username="yixiu")
```

同时保留旧批注锚点和版本冲突测试；将编辑调用传入 `actor="hanssen"`，将 `_check_review_version` 的断言从全局已阅改为当前用户已阅。

- [ ] **Step 2: 运行测试并确认缺少每用户状态而失败**

Run: `python -m unittest tests.test_review_queue.ReviewDraftStoreTests -v`
Expected: FAIL，出现 `my_review` 缺失、他人待审仍被全局状态吞掉或 `decision` 不受支持。

- [ ] **Step 3: 增加表、列和幂等迁移**

在 `SCHEMA` 增加：

```sql
CREATE TABLE IF NOT EXISTS review_draft_reviews (
  draft_id INTEGER NOT NULL REFERENCES review_drafts(id) ON DELETE CASCADE,
  username TEXT NOT NULL,
  decision TEXT,
  target_username TEXT,
  pending_since TEXT,
  reviewed_at TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(draft_id, username)
);
CREATE INDEX IF NOT EXISTS review_draft_reviews_draft ON review_draft_reviews(draft_id);
```

初始化时在既有事务中执行：

```python
conn.execute("""INSERT OR IGNORE INTO review_draft_reviews
    (draft_id,username,decision,target_username,pending_since,reviewed_at,updated_at)
    SELECT id,COALESCE(NULLIF(TRIM(reviewed_by),''),'legacy'),'reviewed',NULL,NULL,
           COALESCE(reviewed_at,created_at),COALESCE(reviewed_at,created_at)
    FROM review_drafts WHERE status='reviewed'""")
```

- [ ] **Step 4: 实现统一的每用户视图**

```python
REVIEW_DECISIONS = {"reviewed", "approved", "endorsed"}
REVIEW_WINDOW = dt.timedelta(days=7)


def _review_time(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


def _review_view(row, reviews, username, now=None):
    own = next((dict(r) for r in reviews if r["username"] == username), None)
    pending_since = (own or {}).get("pending_since") or row["created_at"]
    due_at = (_review_time(pending_since) + REVIEW_WINDOW).isoformat()
    current = _review_time(now or utcnow())
    if own and own.get("decision"):
        my_review = {key: own.get(key) for key in
                     ("decision", "target_username", "reviewed_at")}
        my_review["automatic"] = False
        viewer_status = "reviewed"
    elif _review_time(due_at) <= current:
        my_review = {"decision": "expired", "target_username": None,
                     "reviewed_at": due_at, "automatic": True}
        viewer_status = "reviewed"
    else:
        my_review = None
        viewer_status = "pending"
    other_reviews = [
        {key: review[key] for key in
         ("username", "decision", "target_username", "reviewed_at")}
        for review in map(dict, reviews)
        if review["username"] != username and review["decision"]
    ]
    return {**dict(row), "status": viewer_status, "viewer_status": viewer_status,
            "my_review": my_review, "other_reviews": other_reviews,
            "pending_since": pending_since, "review_due_at": due_at}
```

`review_drafts()` 一次读取草稿和全部审阅记录，在 Python 中分组并调用 `_review_view`，仅允许 `None/pending/reviewed` 三种过滤值。`_review_document()` 使用同一辅助函数，保证列表和详情语义一致。

- [ ] **Step 5: 实现决定、附议和退回**

`mark_review_draft()` 先调用 `_check_review_version`，再校验决定；`endorsed` 必须有另一用户的明确审阅记录。使用以下 upsert 保留本人唯一状态：

```python
now = utcnow()
conn.execute("""INSERT INTO review_draft_reviews
    (draft_id,username,decision,target_username,pending_since,reviewed_at,updated_at)
    VALUES(?,?,?,?,NULL,?,?)
    ON CONFLICT(draft_id,username) DO UPDATE SET
    decision=excluded.decision,target_username=excluded.target_username,
    pending_since=NULL,reviewed_at=excluded.reviewed_at,updated_at=excluded.updated_at""",
    (draft_id, reviewer, decision, target_username, now, now))
return self._review_document(conn, draft_id, reviewer)
```

退回仅 upsert 当前用户的 `decision=NULL,target_username=NULL,pending_since=now,reviewed_at=NULL`。`_check_review_version` 检查 `document["viewer_status"] == "pending"`；编辑方法把 `actor` 传入 `_review_document`。草稿删除同步删除 `review_draft_reviews`。重新生成候选查询增加 `NOT EXISTS` 明确审阅记录，防止覆盖已审阅草稿。

- [ ] **Step 6: 运行存储测试并提交**

Run: `python -m unittest tests.test_review_queue -v`
Expected: PASS。

```bash
git add spark_web/storage.py tests/test_review_queue.py
git commit -m "feat: make draft review state member-specific"
```

---

### Task 2: 批注修改、删除与操作审计

**Files:**
- Modify: `spark_web/storage.py:87-93,144-152,252-315`
- Test: `tests/test_review_queue.py`

**Interfaces:**
- Produces: `Store.update_review_comment(draft_id: int, comment_id: int, revision: str, body: str, actor: str) -> dict`。
- Produces: `Store.delete_review_comment(draft_id: int, comment_id: int, revision: str, actor: str) -> dict`。
- 批注字段新增 `updated_by/updated_at/deleted_by/deleted_at`，原 `author/created_at/body/quote` 保留。

- [ ] **Step 1: 写作者权限、tombstone 和修改人失败测试**

```python
def test_comment_edit_delete_audit_and_permissions(self):
    draft_id = self.store.save_review_draft("123", "例", "url", "模板", "原稿")
    document = self.store.review_document(draft_id, "hanssen")
    annotated = self.store.comment_on_review_draft(
        draft_id, document["revision"], 0, 2, "第一版", "hanssen")
    comment_id = annotated["comments"][0]["id"]
    with self.assertRaises(PermissionError):
        self.store.update_review_comment(
            draft_id, comment_id, annotated["revision"], "越权", "zz_tovarishch")
    updated = self.store.update_review_comment(
        draft_id, comment_id, annotated["revision"], "第二版", "hanssen")
    self.assertEqual(updated["comments"][0]["updated_by"], "hanssen")
    deleted = self.store.delete_review_comment(
        draft_id, comment_id, updated["revision"], "hanssen")
    self.assertEqual(deleted["comments"][0]["deleted_by"], "hanssen")
    self.assertEqual(deleted["comments"][0]["body"], "第二版")
    with self.assertRaises(ReviewConflict):
        self.store.delete_review_comment(
            draft_id, comment_id, deleted["revision"], "hanssen")
```

另写迁移测试：先按旧表结构建库，再实例化 `Store`，确认四个新列存在且原批注内容不变。

- [ ] **Step 2: 运行测试并确认方法或字段不存在**

Run: `python -m unittest tests.test_review_queue.ReviewDraftStoreTests.test_comment_edit_delete_audit_and_permissions -v`
Expected: FAIL，提示没有 `update_review_comment`。

- [ ] **Step 3: 添加列和最小删改实现**

新库字段直接写入 `SCHEMA`；旧库初始化逐列执行：

```python
comment_columns = {row["name"] for row in conn.execute("PRAGMA table_info(review_draft_comments)")}
for column in ("updated_by", "updated_at", "deleted_by", "deleted_at"):
    if column not in comment_columns:
        conn.execute(f"ALTER TABLE review_draft_comments ADD COLUMN {column} TEXT")
```

共用私有读取方法，校验批注属于草稿、未删除、作者等于操作者，再调用 `_check_review_version`。修改执行：

```python
conn.execute("""UPDATE review_draft_comments
    SET body=?,updated_by=?,updated_at=? WHERE id=?""",
    (body.strip(), actor, utcnow(), comment_id))
```

删除执行：

```python
conn.execute("""UPDATE review_draft_comments
    SET deleted_by=?,deleted_at=? WHERE id=?""", (actor, utcnow(), comment_id))
```

正文编辑移动锚点时跳过已删除批注，避免无意义更新；返回仍包含 tombstone，供界面显示删除审计。

- [ ] **Step 4: 运行测试并提交**

Run: `python -m unittest tests.test_review_queue -v`
Expected: PASS。

```bash
git add spark_web/storage.py tests/test_review_queue.py
git commit -m "feat: audit review comment edits and deletion"
```

---

### Task 3: 会话感知的 HTTP 接口和双人流程

**Files:**
- Modify: `spark_web/server.py:1296-1325,1756-1786`
- Test: `tests/test_review_journey.py`

**Interfaces:**
- Consumes: Task 1 和 Task 2 的全部 `Store` 方法。
- Produces: `POST /api/drafts/approve`、`/endorse`、`/reopen`、`/comment/update`、`/comment/delete`。
- 所有列表和详情以 `session["username"]` 计算状态。

- [ ] **Step 1: 将单人 HTTP 测试扩展为两个独立客户端**

使用两个 `urllib.request.HTTPCookieProcessor` opener，分别以 `codes["hanssen"]` 和 `codes["zz_tovarishch"]` 登录。核心断言：

```python
self.assertEqual(hanssen_call("/api/drafts/reviewed",
    {"id": draft_id, "revision": edited["revision"]}, hanssen_csrf)[0], 200)
self.assertEqual(hanssen_call("/api/drafts?status=pending")[1]["drafts"], [])
other_pending = zz_call("/api/drafts?status=pending")[1]["drafts"]
self.assertEqual(other_pending[0]["other_reviews"][0]["username"], "hanssen")
status, endorsed = zz_call("/api/drafts/endorse",
    {"id": draft_id, "revision": edited["revision"], "target_username": "hanssen"}, zz_csrf)
self.assertEqual(status, 200)
self.assertEqual(endorsed["my_review"]["decision"], "endorsed")
self.assertEqual(hanssen_call("/api/drafts/reopen", {"id": draft_id}, hanssen_csrf)[0], 200)
self.assertEqual(len(hanssen_call("/api/drafts?status=pending")[1]["drafts"]), 1)
self.assertEqual(zz_call("/api/drafts?status=pending")[1]["drafts"], [])
```

增加批注修改／删除接口的 CSRF 403、非作者 403、作者 200，以及退回后恢复编辑的断言。

- [ ] **Step 2: 运行 HTTP 测试并确认新路由 404**

Run: `python -m unittest tests.test_review_journey -v`
Expected: FAIL，新端点返回 404，或列表没有按用户隔离。

- [ ] **Step 3: 传递用户并实现路由**

GET 改为：

```python
session = self._session()
self.json(200, {"drafts": STORE.review_drafts(status or None, session["username"])})

draft = STORE.review_document(draft_id, session["username"])
```

写接口统一验证 `type(id) is int` 和 `revision` 字符串，编辑调用增加 `actor=session["username"]`。决定路由映射：

```python
if path in {"/api/drafts/reviewed", "/api/drafts/approve", "/api/drafts/endorse"}:
    decision = {"reviewed": "reviewed", "approve": "approved", "endorse": "endorsed"}[path.rsplit("/", 1)[1]]
    target = str(data.get("target_username") or "").strip() or None
    result = STORE.mark_review_draft(draft_id, session["username"],
        revision=revision, decision=decision, target_username=target)
elif path == "/api/drafts/reopen":
    result = STORE.reopen_review_draft(draft_id, session["username"])
```

批注删改路由传入 `comment_id`、`body`（仅修改）和会话用户名。响应返回最新完整文档；审计详情包含 `decision/target_username/comment_id`，不记录 Talk 密码或访问密钥。

- [ ] **Step 4: 运行接口与存储测试并提交**

Run: `python -m unittest tests.test_review_queue tests.test_review_journey -v`
Expected: PASS。

```bash
git add spark_web/server.py tests/test_review_journey.py
git commit -m "feat: expose member-aware review API"
```

---

### Task 4: 空队列、双列表、只读复看和批注操作界面

**Files:**
- Modify: `spark_web/static/index.html:30`
- Modify: `spark_web/static/app.js:272-462`
- Modify: `spark_web/static/style.css:84-128`
- Modify: `spark_web/server.py` 的版本常量
- Test: `tests/test_review_frontend.py`

**Interfaces:**
- Consumes: Task 3 的列表／详情字段和全部 POST 路由。
- Produces: `reviewQueueMode = "pending" | "reviewed"`、`reviewQueues = {pending: [], reviewed: []}`、`refreshReviewQueues()`、`selectReviewQueue(mode)`。

- [ ] **Step 1: 写前端结构失败测试**

新建 `tests/test_review_frontend.py`，读取静态文件并断言：

```python
for element_id in ("reviewPendingTab", "reviewReviewedTab", "reviewEmpty",
                   "reviewApprove", "reviewPeers"):
    self.assertIn(f'id="{element_id}"', self.html)
for route in ("/api/drafts/approve", "/api/drafts/endorse", "/api/drafts/reopen",
              "/api/drafts/comment/update", "/api/drafts/comment/delete"):
    self.assertIn(route, self.javascript)
self.assertNotIn("if(!v.drafts.length)return toast", self.javascript)
self.assertIn('reviewEditor().readOnly=!editable', self.javascript)
```

- [ ] **Step 2: 运行结构测试并确认失败**

Run: `python -m unittest tests.test_review_frontend -v`
Expected: FAIL，缺少双列表和批注删改元素。

- [ ] **Step 3: 实现始终可打开的队列框架**

在覆盖层顶部加入两个标签及计数、`reviewPeers` 和 `reviewEmpty`；新增 `reviewApprove`，待审显示“完成审阅／同意草稿”，已阅显示“退回我的待审”。`openReviewQueue()` 无论列表是否为空都执行：

```python
await refreshReviewQueues()
$("#reviewOverlay").hidden = false
setReviewMode("draft")
await selectReviewQueue(reviewQueueMode)
```

`showReviewItem()` 在空列表时清空详情、隐藏窗格、显示空框架并保持覆盖层打开；不得自动关闭或弹“全部审阅完毕”。切换标签只切换当前用户的 `reviewQueues[mode]`。

- [ ] **Step 4: 实现决定、附议和只读控制**

```python
const editable = !!reviewDocument && !reviewBusy &&
    reviewQueueMode === "pending" && reviewDocument.viewer_status === "pending"
reviewEditor().disabled = !reviewDocument
reviewEditor().readOnly = !editable
```

`renderReviewPeers()` 用 DOM `textContent` 展示 `other_reviews` 的用户名、决定和时间，并为每条记录绑定附议按钮。直接同意和附议成功后刷新两个队列，从待审移除本人当前项；退回从已阅移除但不改变他人状态。

- [ ] **Step 5: 实现批注编辑和删除**

未删除批注计数使用 `comments.filter(item => !item.deleted_at)`。作者且 `editable` 时显示“编辑／删除”；编辑复用对话框并以 `reviewEditingCommentId` 区分新增和修改。删除确认后 POST `comment_id/id/revision`。卡片 meta 分别显示：

```javascript
item.deleted_at
    ? `${item.author} 创建 · ${item.deleted_by} 删除 · ${fmtDate(item.deleted_at)}`
    : item.updated_at
        ? `${item.author} 创建 · ${item.updated_by} 修改 · ${fmtDate(item.updated_at)}`
        : `${item.author} · ${fmtDate(item.created_at)}`
```

已删除卡片不显示操作按钮，正文位置显示“批注已删除，记录保留用于审计”。将客户端与服务端版本统一升级为 `2.11.0`，防止旧缓存页面调用新接口。

- [ ] **Step 6: 运行前端结构、语法及回归测试并提交**

Run: `python -m unittest tests.test_review_frontend tests.test_review_queue tests.test_review_journey -v`
Expected: PASS。

Run: `node --check spark_web/static/app.js`
Expected: 退出码 0，无语法错误。

```bash
git add spark_web/static/index.html spark_web/static/app.js spark_web/static/style.css spark_web/server.py tests/test_review_frontend.py
git commit -m "feat: add complete member review queue UI"
```

---

### Task 5: 全量回归、真实数据备份与实际服务验收

**Files:**
- Verify: 全部修改文件
- Runtime only: 数据库备份和启动器生成的 `.runtime/` 状态，不提交运行数据

**Interfaces:**
- Consumes: 前四项任务的完整功能。
- Produces: 可重启的实际服务和已验证的两位成员审阅流程。

- [ ] **Step 1: 运行完整自动化测试**

Run: `python -m unittest discover -s tests -v`
Expected: 所有测试 PASS；基线曾为 177 项，新增测试后总数应增加，不得通过删除旧场景掩盖回归。

- [ ] **Step 2: 检查差异和版本管理**

Run: `git diff --check && git status --short --branch`
Expected: 无空白错误，只保留计划内的已提交改动或明确的运行忽略文件；分支为 `feature/per-member-review-queue`，不合并 `master`。

- [ ] **Step 3: 备份实际数据库并通过启动器完全重启**

先定位 `spark_web.config.DB_PATH`，将实际 SQLite 数据库及 WAL/SHM（如存在）复制到项目 `.runtime/` 下带时间戳的备份目录。使用现有 `Launch-Web.pyw` 的完全重启入口，关闭本项目旧服务和隧道后启动新服务；禁止按进程名全局结束无关进程。

- [ ] **Step 4: 用两个成员会话验证真实页面**

验证空队列覆盖层可打开；创建测试草稿后，成员 A 完成审阅，成员 B 仍看到待审及 A 的审阅信息；B 附议，A 可复看并退回；A 修改和删除自己的批注，页面显示操作人，B 不能删改 A 的批注；直接同意进入本人已阅。验证完成后删除仅用于验收的草稿，保留数据库备份。

- [ ] **Step 5: 最终提交并报告**

若有测试修复，只提交对应源码和测试并再次运行完整测试。最终报告实际通过数量、功能分支、真实页面验收结果和任何未完成项，不宣称未执行的验证。
