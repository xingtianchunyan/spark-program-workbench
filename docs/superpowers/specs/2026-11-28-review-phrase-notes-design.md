# 审阅常用句式便签设计

日期：2026-11-28

## 目标

在审阅队列页面提供一组可拖动的“常用句式”便签，让成员沉淀、共享并快速插入委员会标准回复。默认便签归个人私有；成员可将单张便签长期公开，也可用总开关临时公开自己的整个便签库，供其他成员协同维护。

## 已确认规则

- 每张便签都有独立公开开关。
- 每个用户还有一个“公开我的整个便签库”总开关。
- 实际公开状态 = 单张公开，或因所有者总开关而公开。
- 关闭总开关后，单独公开的便签继续公开；其余便签恢复私有。
- 私有便签只有所有者可见；公开便签所有登录成员可见、复制、插入和编辑。
- 只有所有者能删除便签、修改单张公开状态或自己的总开关。
- 插入到草稿只改变当前编辑器并标记未保存，不自动保存、不发布。

## 数据模型

新增 `review_phrase_notes`：

- `id`：主键。
- `owner_username`：所有者用户名。
- `title`：便签标题，可为空，界面显示“未命名句式”。
- `content`：句式正文，必填，最多 10000 字符。
- `shared`：单张公开开关。
- `revision`：从 1 开始，内容或公开状态每次成功修改后递增。
- `updated_by`、`created_at`、`updated_at`：修改人和时间。

新增 `review_phrase_settings`：

- `username`：主键。
- `share_all`：该用户是否公开整个便签库。
- `updated_at`：修改时间。

可见性查询统一由存储层计算：本人所有便签，或其他用户 `shared=1` / `share_all=1` 的便签。界面展示“个人私有”“单独公开”“因总开关公开”以及“来自某成员”。

## API 与权限

所有接口沿用登录和 CSRF；委员会 `viewer` 可以创建和维护自己的便签、编辑公开便签，不受普通任务/发布只读限制影响。

- `GET /api/review-phrases`：返回当前用户可见便签及本人 `share_all` 状态。
- `POST /api/review-phrases`：创建本人私有便签，返回完整记录。
- `POST /api/review-phrases/update`：按 `id + revision` 更新标题和正文；本人可改私有或公开便签，其他成员只能改当前实际公开的便签。成功后递增版本并记录 `updated_by`。
- `POST /api/review-phrases/share`：仅所有者按 `id + revision` 修改单张 `shared`。
- `POST /api/review-phrases/share-all`：仅修改当前用户自己的 `share_all`。
- `POST /api/review-phrases/delete`：仅所有者删除，删除前由前端二次确认。

版本不匹配返回 409，前端提示内容已被他人更新并重新加载。非法 ID、空正文、越权修改和不存在记录分别映射到现有 400/403/404 错误。

审计记录：`review_phrase_note_created`、`review_phrase_note_updated`、`review_phrase_note_shared`、`review_phrase_note_deleted`、`review_phrase_share_all_changed`。审计保留操作者和目标，不记录完整旧正文。

## 页面行为

审阅操作区新增“常用句式”按钮。打开后显示浮动便签层：

- 顶部提供“新建句式”、本人“公开整个便签库”开关和关闭按钮。
- 每张便签是独立可拖动卡片，使用标题栏拖动；拖动位置以“用户名＋便签 ID”为键保存到本机 `localStorage`，并限制在可视窗口内。
- 卡片显示所有者、共享状态、最后修改人和时间。
- 卡片操作：插入到草稿光标处、复制、保存、单张公开开关、删除；删除只对所有者显示。
- 保存必须提交当前 `revision`。冲突时保留本地文本，显示错误并刷新可见列表。
- 插入使用 `setRangeText`，插入后聚焦草稿并触发既有输入状态；不调用 `persistReviewEdit()`。
- 便签功能不影响草稿编辑、批注、审阅、退回、全局删除或发布。

不做富文本、分类、版本历史或跨设备同步拖动位置。

## 文件边界

- `spark_web/storage.py`：表结构、迁移、可见性、版本更新、共享和删除。
- `spark_web/server.py`：句式 API 路由、登录/CSRF/权限和审计。
- `spark_web/static/index.html`：句式入口和浮动层结构。
- `spark_web/static/app.js`：加载、渲染、拖动、编辑、共享、复制和插入；客户端版本升至 `2.12.0`。
- `spark_web/static/style.css`：浮动层、卡片、状态与响应式样式。
- `spark_web/config.py`：服务端版本同步升至 `2.12.0`。
- `tests/test_review_phrases.py`：存储层覆盖。
- `tests/test_review_phrase_journey.py`：真实本地 HTTP 权限、共享、并发和审计覆盖。
- `tests/test_review_frontend.py`：前端契约和版本断言。

## 测试与验收

- 默认私有；单张公开和总开关公开的可见性正确。
- 关闭总开关只恢复未单独公开的便签。
- 非所有者不能看私有、改私有、删公开或改他人开关。
- 公开便签可被其他成员编辑，版本冲突返回 409。
- 插入不会自动保存草稿；拖动位置仅写本机存储。
- 删除写入审计，相关创建、更新和共享操作也可追溯。
- 新增测试先失败再实现；最终运行完整 Python 测试、`node --check` 和 `git diff --check`。
- 在当前 `feature/meeting-batch-drafts` 分支实施；不修改 E 盘旧备份。
