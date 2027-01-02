# 评审与草稿接口契约

[返回评审规范](../Spark-Review-Lifecycle.md) · [业务规则](review-rules.md) · [草稿核稿](../runbooks/draft-review.md#drafts) · [按端查验收结果](../acceptance/review-matrix.md)

按动作查阅 [写主意见](#api-opinions) · [处理独立事项](#api-matters) · [读原帖与对照](#api-thread) · [引用](#references-api) · [日程、材料和待办](#api-calendar) · [起草](#draft-api) · [确认覆盖](#draft-storage)

<a name="api-principles"></a>

## 1. 身份、版本与失败恢复

团队模式下，身份来自会话，`POST` 提交 JSON 并带 `X-CSRF-Token`。草稿管理权限、投票权和联络员权限分开判断。按本人的响应组装请求，不跨账号复用版本或材料。权限和页面按钮状态分别核对。

| 信号 | 客户端处理 |
| --- | --- |
| 401 或 403 | 核对登录、身份绑定、权限和 CSRF。部分未登录的写请求也返回 403 |
| 400 | 读取 `error` 与专用确认字段。先校验类型、必填项和互斥字段 |
| 404 | 核对资源、楼层和版本是否仍可访问 |
| 409 | 保留输入。若要求明确确认，展示对应材料。若版本冲突，重读同一身份下的对象，比较后由本人选择。不要自动确认、移除版本号或直接重放写入 |
| 超时或 5xx | 不假设写入失败。先查原对象、同周队列或相关回执，再决定是否重试 |

旧版兼容细节见 [API v1 r2](../Spark-Workbench-v2.45.0-API-v1-r2.md)，模型配置单列在 [AI 设置权限](../ai-settings-permissions.md)。

<a name="api-opinions"></a>

## 2. 主事项意见

`GET /api/meeting-items/opinions?topic_id=…&week=…`。用归属周周三的日期（`YYYY-MM-DD`）和主题 ID 查询。异步写入用同路径 `POST`，带 `topic_id`、`week`、本次读到的 `number` 与 `material`。会议现场另有主持人和议程校验，不套用异步示例。

- `items` 是本轮意见，`period_reviews` 保留本期轮次，`pending_reviewers` 指出需复核的成员。`materials` 提示采纳楼层、变更、完整性和待同步情况。写入需回传单数 `material`。
- 顶层 `can_vote` 只反映身份资格。还须查 `closed`、`period_closed`，独立事项另看 `matters.can_vote`、`can_comment` 与该项 `read_only`。等待补件或已处理的事项、问题留言不能算缺票。[阅读器判定](../../spark_web/static/review_reader.js)。有本人沿用选择时可见 `carried_confirmation_required: true`。`votes` 与 `majority` 包含沿用选择的显示汇总，形成纪要须另查[决议条件和正反例](review-rules.md#vote-summary)。
- 执行中项目可返回 `matters`。主项与独立事项即使来自同楼，也分别写入。

| 本人意图 | 追加到公共字段的内容 | 需要核对 |
| --- | --- | --- |
| 只补留言 | 非空 `note`。省略 `decision`、`confirm_carried`、评审场景、金额及其口径 | 保留原表态、来源周与原表态时间，材料变化仍须复核 |
| 确认或改投沿用票 | 本人明确选择的 `decision` 和布尔 `confirm_carried: true` | 执行票还须按场景带回 `review_scene`，核对 `budget` 与 `budget_basis` |
| 撤回沿用票 | `decision: ""`、`confirm_carried: true` 和非空 `note` | 清除本人选择 |
| 普通当周表态 | 本人 `decision`，按场景带所需的 `review_scene`、`budget`、`budget_basis`。省略 `confirm_carried` | 核对返回的表态、场景与金额 |

沿用票提交选择却缺确认标记可返回 409，旧票保持。已无沿用票却仍带确认标记，也会冲突。执行表态缺少场景时可能返回 400，场景已变时返回 409。显式传 `false`、字符串 `"true"` 或仅传确认标记不传选择会返回 400。复验见[表态来源测试](../../tests/test_ballot_provenance.py)。

<a name="api-matters"></a>

## 3. 独立事项

`POST /api/meeting-items/matters` 传字符串 `topic_id`、`week`、`action`、`version` 及下表列出的动作字段。只提交对应动作允许的字段。成功返回更新后的意见详情。

| action | version 的来源 | 动作字段与权限 |
| --- | --- | --- |
| `discover` / `propose` | `matters.version` | 表决委员查找楼层时无附加字段。补充事项另传可用 `kind` 与已核实的整数 `floor` |
| `vote` | `matters.items[]` 中目标的 `version` | 带 `id` 与字符串 `note`，选择来自事项的 `choices`。表决委员可表态，联络员可留言 |
| `merge` | `matters.version` | 联络员传 `id` 和允许的 `target`。仅处理同楼交付分歧，拨款单独处理 |
| `dismiss_question` / `restore_question` | `matters.version` | 传整数 `floor`，仅按当前身份返回的 `question_corrections[]` 操作 |

**只留文字**时填写非空 `note`，省略 `decision` 和两项建议金额字段。保留本人既有选择、建议金额、材料摘要和原表态时间。**撤票**时传 `decision: ""` 与非空留言。已有拨款建议也需同时撤回，将 `suggested_amount`、`suggested_currency` 都传空字符串。

只有独立拨款事项选择“同意拨款”时可填写建议。金额用正的十进制字符串，可含规范千分位。以 `suggestion_scales` 为准，CKB 最多 8 位小数，USD 最多 2 位。材料未变且原建议仍有效时，同意票省略金额可以沿用旧值。材料变化或改投时须重新核对。

`suggestion_conflict` 表示存在不同金额或币种，`suggestion_missing` 统计未填金额的有效同意意见。不得把留空解释成全额，也不能用平均数、换汇值或个人建议代替正式付款决定。[建议金额用例](../../tests/test_payment_advice.py) · [仅留言与撤票](../../tests/test_matter_note_integration.py)

<a name="api-thread"></a>

## 4. 整帖、版本与对照

`GET /api/meeting-items/thread?topic_id=…` 仅限委员会身份，读取本地脱敏材料。查询本身不采集、不改票、不换轮。

| 目的 | 请求与读回 |
| --- | --- |
| 分页 | `limit` 默认 20，范围 1–50。续页保留查询条件并传 `snapshot` 和 `after=<上一页 next_after>`。`next_after=null` 结束。409 时从首页重读，保留未提交输入 |
| 还原楼层 | `posts[]` 可含 `floor`、`post_id`、`link`、`username`、`role`、时间、`revision`、`text`、`partial`、`restricted`。按纯文本展示 `text`。顶层 `text_format` 为 `redacted_plain_text` |
| 判读缺件 | 核对 `source`、`observed_at`、`available`、`complete`、`stale`、`gaps`、`restricted` 和 `total`。受限楼只显示占位，不回填旧缓存。缺件不能推出申请人未回复 |
| 单楼版本 | 传 `floor` 读取该楼的 `current_revision` 和可见版本 `revisions[]`，再带 `revision` 选取历史正文。单楼禁用 `after`、`limit` |
| 同周依据 | 传 `week` 读 `adopted`、`personal` 与 `evidence`。`subject` 默认 `primary`，独立事项使用下发 ID，如 `30/payment`。按 `evidence.items[].kind` 分开立项、变更、前次要求、本次提交及线索，`clause_candidates` 只供核对 |
| 跨周对照 | 同时传 `week`、`compare=previous`。分别检查 `cross_week.available` 及 `added`、`edited`、`unavailable` 三个数组。前两者为空时仍可能有无法比对的楼层。未请求对照时无 `cross_week`，详见[判读规则](review-rules.md#compare-week) |
| 格式副本 | `format=structured` 请求可选的 `format.text` 和 `format.blocks`。缺失时回退纯文本。格式副本的偏移不可写入引用 |

**展示跨周结果前**，还要核对 `cross_week.subject` 与 `personal.subject` 相同、材料没有过期、结束周匹配查询周且晚于起始周。两端版本均是整帖的 64 位小写十六进制标识，三组楼层都应为正整数数组。顶层 `available` 只说明有正文可读。校验失败时显示不可比。仅首次对照请求出现 400 且阅读器和原会话仍有效时，才会去掉比较参数重读。见[组件校验](../../spark_web/static/review_compare.js)和[阅读器请求](../../spark_web/static/review_reader.js)。

### 后续发言与原申请的关系

原生评审接口的 `execution.review_items[]` 按楼层返回。新增的关联字段均可缺省，楼号为字符串，旧快照缺少字段时仍须核对原文。固定版委员会接口、扩展与 MCP 沿用各自的字段白名单。

| 读到的字段 | 如何核对 |
| --- | --- |
| `change_type=supplement` 或 `replace` | `origin_floor` 指向上一次依据。前者是关联补件，后者是请款更正。沿原楼逐次回查，不把最近一楼当作整项交付 |
| `replaced_by.payment` 或 `replaced_by.review` | 对应事项已转到给定楼层。同楼其余事项看各自的 `matters` 状态。这里的 `handled` 只表示旧事项不再办理，不能据此判断已批准或已付款 |
| `change_type=clarify` 或原楼的 `pending_change` | 前者是待澄清的发言，后者指向该楼。不能拿其中数字计算新请款。原文明确后重新采集和核对 |

计票读 `matters.items[].votes`。保留 `items[].needs_review` 的原话，依 `read_only` 和 `hint` 判断能否提交。新旧页面提交失效事项都返回 409。存在请款变更限制时，新拨款需明确指向可处理的请款楼层。空楼号或借用讨论楼不能通过。见[多楼回放](../../tests/test_request_changes.py)和[四身份回放](../../tests/test_review_amendments.py)。

### 会议内对照阅读的原文线索

委员打开一个事项时，先核对已确认的要求和变更，再看委员发言、立项公告和首帖。直接复用 `thread` 返回的本事项、归档正文和依据。无需另外登记、填写提示或调用 AI。

- 先列已核实的要求和有效变更。提交前后的委员发言分组显示，各组从新到旧，立项前的讨论放在最后。后面另有事项时，仍列出后续发言的楼数，展开可读，提醒委员核对适用范围。
- 优先展开近期长发言。短帖直接显示。只有能确认是单笔、措辞均属例行通知的付款帖才会让位给较早的发言。预览从原文开头截取，长文注明剩余字数。申请人的前后答复在材料栏连续展示。
- 依据栏的跳转菜单只滚动本栏。刷新意见、提交、固定对照或载入后续楼层时保留同一事项、同一版本的展开状态。切换事项后重新定位。
- 立项总额取自本轮评审的资金登记。公告须匹配本事项、本帖、楼号、委员身份及归档版本。金额有争议时提示核对，付款记录缺失或有提醒时不显示确定的已付数额。这里不计算可用余额，金额和范围应核对立项公告及已确认的变更。

只在本事项的申请人提交与归档版本一致、来源完整、开头三行明确指出一个阶段时，才提前展示首帖的同名段落。遇到不同阶段、空标题或缺失材料时，不自动选段。保留编号交付清单、多处同名原文、编辑时间和回到原文的入口。原帖未保留标题结构时，段落边界可能不准，需核对上下文。

验收时回放终止催告、付款附带补件条件、跨行多阶段、双语交付清单、申请人复述委员问题和后续更正。按同一组公开项目比较首屏及翻查原文的成本。用一名联络员和三名委员检验引用、意见及回信归属。

阅读与跳转不改动事项、意见、票、金额、决议或起草素材。手动引用仍走已有的原文版本和位置校验。无数据迁移，不改浏览器扩展、服务端权限或部署。

<a name="references-api"></a>

### 4.1 选段引用

1. 在同周、同事项的整帖响应中确认 `reference_capabilities.schema` 为 `spark.review.references.v1`、`reference_context` 非空且本人有写权限。否则只提供预览和原楼跳转。
2. 随主意见或独立事项的 `vote` 一起提交 `reference_context` 和 `references`。省略整组字段保留原引用，显式空数组用于清空。每项只含字符串 `topic_id`、正整数 `post_id` 和 `floor`、`revision`、`start`、`end`。作者、正文、链接由服务端解析。
3. 对原始脱敏 `post.text` 使用 Unicode 码点左闭右开区间。浏览器从 UTF-16 偏移转换时可用 `Array.from(text.slice(0, utf16Offset)).length`。最多 12 段，每段最多 1,000 码点。
4. 明确保留已编辑原帖的旧选段时，`reference_confirmations` 与引用逐项等长。旧选段填刚核对的 `current_revision`，当前选段填 `null`。原文不可见、版本冲突或上下文过期时保留输入并重读。
5. `reference_reviews` 返回最新关联，`needs_confirmation` 只标识引文待核。查历史时传 `reference_revision=<reference_history 中的 id>`，读响应的 `reference_record`。这份记录只追溯引用关联，不能恢复每版留言。引用不自动进入决议、草稿或公开回复。参见[引用测试](../../tests/test_review_references.py)。

<a name="api-calendar"></a>

## 5. 日程、查新与本人待办

### 日程与结期

`GET /api/meeting-calendar` 从 `periods[]` 按归属周 `week` 定位，不能把会议日期或数组首项当归属周。取消期间核对 `status`、`window`、`auto_finish_at`，结束后查 `finished_at`、`auto_finished`。按 `can_manage` 判断能否管理。

由联络员在同路径 `POST` 提交 `action`、目标 `week` 和该期 `revision`。改期 `reschedule` 另传 `planned`。手动结期 `finish` 另传 `work_version`，保留事项 `keep` 由服务端重新计算。设置补评时段先用 `preview_window` 提交北京时间 `start`、`end`（`YYYY-MM-DDTHH:mm`），再以 `window` 提交相同区间和预览的 `fingerprint`。发生版本冲突要重新预览。[结期规则](review-rules.md#period)

### 材料检查与采用

以下均为 `POST`，从意见详情读取 `can_check_topic`、`can_refresh_topic`。单项操作只针对当前材料周。

- 四位成员使用 `/api/meeting-items/check-topic`，传 `topic_id`、`week`。读取 `topic_check.outcome`。安全变更可直接同步并返回 `updated`。返回 `review` 时仍需复核，保留 `version` 和 `changed_floors`。若有 `preview`，只作临时展示，注明 `partial` 与 `omitted`，不能据此引用或计票。
- 联络员明确采用刚核对的候选时，向 `/api/meeting-items/refresh-topic` 提交 `topic_id`、`week` 和该次检查的 `version`。服务端再抓取并比对。若返回 409，重新检查，不能省去版本号重试。
- 批量检查调用 `/api/meeting-items/refresh`，先核对 `status`。HTTP 200 且 `status=busy` 可能没有 `checks`，应提示已有任务在运行，不能当作全部成功。完成后逐项读取 `checks[topic_id].outcome` 的 `updated`、`review` 或 `failed`，保留已成功项目的回执。[材料查新测试](../../tests/test_review_topic_refresh.py)

<a name="api-focus"></a>

### 本人缺哪些意见，打开后定位到哪里

`GET /api/committee-tasks?contract=v1` 限已绑定的委员会成员。`tasks` 下有 `vote`、`review`、`waiting`、`followup`、`reviewed` 等组。`next` 是提示，`vote_state` 仅反映主项。`GET /api/committee-tasks/detail?contract=v1&topic_id=…` 的 `focus.items` 与 `focus.funds` 是有序线索。要逐项列出本人缺项，另读[同周意见](#api-opinions)，核对账号、轮次、材料和独立事项的有效意见。按 `username` 在主项 `items` 和独立项 `matters.items[i].items` 找本人表态，排除带 `original_kind` 的历史原项，核对 `needs_review` 和 `merged_reviews`，再按该项权限与状态判断。不能用汇总的 `pending_reviewers` 推出具体缺项。换账号后清空旧明细。[待办实例](review-rules.md#inbox)

**进入阅读器。** 通过 `GET /api/meeting-items/focus` 传 `topic_id`、`week`，默认选择主项。选择独立事项时用原始 `subject`，如 `30/payment`。若另传 `floor` 则须匹配，错楼会返回 400。定位 `version` 用于再次读取时检查变化，过期返回 409。它不能代替意见写入用的版本。查看[四身份定位样例](../../tests/test_review_focus.py)。

**详情与资金。** 对齐 `week` 和 `round_number` 再拼接待办摘要。按服务端的 `funds` 读 `grant_usd`、`grant_ckb`、`paid_ckb`、`reserved_ckb`、`available_ckb` 和 `proofs`。展示余额已计入本轮确认的承诺，不能再减 `approved_ckb`。若 `incomplete` 或金额为 `null`，保留 `warning` 和未知状态，不能按零展示。编辑用的快照另行排除本轮，见[资金计算](../../spark_web/execution_funds.py)与[详情序列化](../../spark_web/committee_contract.py)。

<a name="draft-api"></a>

## 6. 起草请求怎样影响队列

`POST /api/ai/draft` 先校验来源、身份和目标，按模板组装生成计划。**先确定写作依据，再选保存目标。** `standalone` 控制是否独立起草，`manual_destination` 控制是否手选保存位置。选择旧稿作正文替换目标不会把其原决议作为本次写作依据。

### 6.1 四条成功路径

下表只列决定保存方式的字段，另需传主题、模板和所选来源。标记均为 JSON 布尔值。目标三项是 `target_id`（整数）、`target_revision` 和 `target_round_token`，从同一目标的 `id`、`revision`、`round_token` 取得。

| 本次目的 | 请求差异 | HTTP 200 后核对 |
| --- | --- | --- |
| 生成前检查 | 在合法请求中设置 `preview_only: true`，此分支优先 | 读取 `generation`、`warnings`、`prompt` 和 `language`。不调用写作模型、不保存草稿。`generation.uses_model` 表示计划 |
| 只生成替换候选 | `manual_destination: true`、`replace_body_only: true` **与目标三项同时传** | 返回 `content`、`replacement`、`draft_context`、`prompt`，没有 `draft_id`。原稿未动，确认后另走[覆盖保存](#draft-storage) |
| 直接在原 ID 再生成 | 传目标 ID 和修订号，建议同时传轮次令牌。省略 `manual_destination` 和 `replace_body_only` | `draft_id` 等于目标 ID，旧轮正文与批注归档，沿用归属周，按本次生成结果更新正文和依据并重新待审。结项稿还须匹配原决议和文稿类型 |
| 常规新建 | 不传目标三项或替换标记。手选新建时传 `manual_destination: true` | 返回 `draft_id`、`content`、`prompt`、`draft_basis` 与 `draft_context`。通常新增，付款通知重试有复用例外 |

[单帖候选](https://github.com/xingtianchunyan/spark-program-workbench/blob/4e4ccb3f02a3d3bf2b68a26157c248087552657f/spark_web/static/app.js#L2333)强制要求令牌。[队列内再生成](https://github.com/xingtianchunyan/spark-program-workbench/blob/4e4ccb3f02a3d3bf2b68a26157c248087552657f/spark_web/static/app.js#L7089)只传目标 ID 与修订号，服务端兼容该省略。仅传目标而未声明手动候选可能直接改写原 ID。[再生成及版本冲突用例](../../tests/test_completion_picker.py) · [按端查预览与替换](../acceptance/review-matrix.md#c-d-02)

### 6.2 同一目标的正例与反例

以下是[隔离用例](../../tests/test_draft_destination.py)中的单帖场景。先以 `source` 调用 `POST /api/ai/drafts/choices`，由本人从 `drafts[]` 选择一条作为 `selected`。例中主题和材料只用于测试。

```js
const source = {
  topic_id: "101", template: "进展 · 日常回应", standalone: true,
  meeting_id: "", knowledge_mode: "off", supplement: "ONLY_USER_MATERIAL",
  manual_destination: true
}
const candidate = {
  ...source, replace_body_only: true,
  target_id: selected.id, target_revision: selected.revision,
  target_round_token: selected.round_token
}
```

- 以有草稿管理权限的身份提交 `candidate`。目标仍有效时返回 200 和候选。读回目标，正文与修订号均保持原值。
- 只删除 `manual_destination` 后提交，返回 400“请明确选择新建或覆盖目标草稿”，在调用写作模型前停止。若改为提交过期的目标轮次，返回 409。
- 对比[网页请求构造](../../spark_web/static/app.js)中的 `chooseDraftGeneration`、[服务端校验](../../spark_web/server.py)中的 `_manual_destination` 与 `_draft_target`。验证页面时另记录点击发出的实际载荷和保存后读回结果。

### 6.3 重复提交与保护条件

- **付款通知**。通过前置校验后，无目标的重试若命中同项目、同周、相同付款凭据和相同正文，已有待审稿未发布、未编辑、无批注且无审阅决定或批准，可返回旧 ID。遇到已处理或存在其他冲突的凭据会拒绝。用队列数量、原 ID、修订号与历史轮次区分复用、新增和替换。[存储逻辑](../../spark_web/storage.py) · [重试正反例](../../tests/test_payment_edits.py)
- **周纪要与结项**。周纪要批量通过 `minutes_selection` 校验后由服务端设定批量标记，不允许指定旧稿覆盖或手选保存位置。自动周稿、批量稿与结项稿已有同周决议稿时可能返回 409。非批量显式新建、同一结项决议分别生成短回复和正式报告有各自条件，不能用它们绕过已发布、材料变化或付款校验。
- **逐条查回执**。批量中途失败时，已成功项仍在队列。`weekly_skipped` 表示跳过，不算入队。确认同一目标、周次、文稿类型和来源后再判断是否仍需处理。

### 6.4 权限与确认

`preview_only` 传字符串、数字或空值会返回 400，`viewer` 请求预览返回 403。生成替换候选、确认覆盖和确认人工全文稿需会话角色为 `operator`、`approver` 或 `administrator`。这些是接口权限检查，不能据此推定表决权。

| 响应 | 本人确认后如何提交 |
| --- | --- |
| 400，`review_confirmation` | 核对委员意见，传 `draft_outcome`、`confirm_formal_review: true` 和本次 `opinion_fingerprint` |
| 409，`first_payment_confirmation` | 核对首款凭据，按确认表单传 `first_payment_confirmation` |
| 409，`approval_confirmation` | 核对金额、条件和汇率，在 `approval_terms` 中传本次指纹及确认内容 |
| 409，版本或归属冲突 | 保留当前输入，重新选取目标、轮次和材料。不得把冲突当成确认提示 |

### 6.5 核稿能查到的模型输入

预览的 `prompt` 是按本次请求组装的拟用输入。实际走模型的成功请求在生成响应顶层返回本次写作提示文本。固定通知在预览时可返回空串，实际生成时可返回模板说明，因此不能仅凭 `prompt` 非空推断调用过模型。[预览与固定通知测试](../../tests/test_draft_generation.py)

保存后按 `basis.draft_context` 的生成元数据、模板、来源以及存在时的 `basis.paragraph_evidence.sources` 对照正文。读回没有完整提示文本时，重新预览只能反映当下模板与材料。核稿记录应写明实际看到了哪些依据。[事后核稿范围](../acceptance/review-matrix.md#c-d-05)

<a name="draft-storage"></a>

## 7. 读回、普通编辑与确认覆盖

**警告从哪里读。** 生成响应取 `draft_context`，已保存草稿取 `basis.draft_context`。分别查 `writing.warnings`、`quality_warnings` 和 `reply_brief.warnings`。生成时的起草依据优先取写作提示，缺省时才回退到质量警告。核稿区另列质量警告，沟通提纲中的“需核对”来自提纲警告。只看顶层 `warnings` 会遗漏信息。见[生成展示](https://github.com/xingtianchunyan/spark-program-workbench/blob/4e4ccb3f02a3d3bf2b68a26157c248087552657f/spark_web/static/app.js#L2644)和[读回展示](https://github.com/xingtianchunyan/spark-program-workbench/blob/4e4ccb3f02a3d3bf2b68a26157c248087552657f/spark_web/static/app.js#L7124)。

`GET /api/drafts/item?id=<draft_id>&proposal=0` 读回 `draft_content`、`revision`、`round_token`、`status`、`history`、`basis` 和本人审阅状态。普通编辑用 `POST /api/drafts/edit` 提交 `id`、`revision` 和 `content`。替换候选另有以下步骤。

1. 本人核对目标和正文后，取候选响应 `replacement` 的 `id`、`revision`、`round_token`、`decision_stamp`。另传同一响应的 `topic_id`、确认后的 `content` 和 `replace_body_only: true` 至编辑接口。
2. 返回 400 且含 `manual_save` 时先逐条核对保护提示。本人明确认可后在原请求上加 `manual_full_text: true`。该确认无法跳过目标、决议版本及付款凭据校验。
3. 目标已发布、版本过期、批注或决议变化时返回 409，保留输入并重读。正文相同时无需开启新轮。正文有变化且通过校验时，原轮归档，原稿的会议与文稿类型保留，新正文回到待审。读回目标及同决议的另一份文稿，核对另一份未被改写。
