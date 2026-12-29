# Spark Program 工作台｜委员端接口与前后端分工

**协作基线**　工作台 v2.45.0 · 接口 v1 · 2026-12-28 · 委员接口 r2 · 含手动纪要与个人 AI 更新

**对应仓库**　[工作台 main](https://github.com/xingtianchunyan/spark-program-workbench/tree/main) · [本次修复前 3e20226](https://github.com/xingtianchunyan/spark-program-workbench/tree/3e20226c1281961cb4b6b97951ebc01f16f5554f) · [初始基线 7fd81fb](https://github.com/xingtianchunyan/spark-program-workbench/tree/7fd81fb48f3f4d1110a7c73779eff43f6a7e8cdc) · [扩展 v2.11.0 兼容基线](https://github.com/xingtianchunyan/spark-program-workbench/tree/dd2854eeb7fce81c4bae4b70ceda3625268dd4c8)

**行天负责业务判定、数据保护和接口，kydchen 负责委员看到的内容、操作路径和独立验收。** 建议先用仓库中的模拟响应做首页和项目阅读，再接核稿和资金提醒。本轮补齐首页信息、纪要入口与核对提示，保留原有表决、核稿、请款和台账规则。

**从首页试做继续。** 工作台沿用 v2.45.0，接口参数仍用 `contract=v1`。r2 标记本轮协作接口。合并后先将个人 Fork 的 `main` 与上游 `xingtianchunyan/spark-program-workbench` 同步，再在本地从更新后的 `main` 开功能分支。已有试做分支先保存改动，再合入最新基线。每次提交界面改动时向上游 `main` 发起 PR，说明验证过的身份、页面和异常场景。

| 首页试做后的建议 | 处理方式 | 界面侧下一步 |
|---|---|---|
| 看懂当前事项、楼层和去向 | 复用详情的 `focus.code`、`execution` 和 `funds`。新增待办的同楼摘要、各楼未结事项、材料周和 `target` | 先用第 3 节的首页字段做卡片，点开再取详情 |
| 暂缓、内部讨论与申请人跟进分开 | 保留五组，新增 `followup_kind`、纪要定位键、内部理由、会议暂缓标记和仅留言名单 | 优先用五案样例核对，确认没有双计、催票或错误跳转 |
| 核稿、账号切换和旧响应 | 沿用原写入保护，增加只读核稿轮次和身份复核 | 在仓库中已接好的请求和跳转上调整布局，保留失败时的本地输入 |
| 周报识别、Notion 和项目总表 | 四种周报措辞均可识别。独立任务区保留 | 对照第 8 节验证提示与楼层，Notion 和总表调整单独排期 |

**联调起点**　先读 [接口样例](committee-v1/) 与 [响应校验规则](committee-v1/schema.json)。第 8 节提供本地 HTTP 演练方法。仓库已包含接口与两阶段修复，无需叠加旧补丁或接入生产数据。

| 先做什么 | 阅读位置 | 可先使用的模拟响应 |
|---|---|---|
| 首页分组与跳转 | 第 2、3 节 | `tasks-member.json` 和 `tasks-liaison.json` |
| 会议和跨周 | 第 3、8 节 | `tasks-deferred-day.json` 和 `tasks-deferred-next-week.json` |
| 项目阅读与资金提醒 | 第 4 节 | `tasks-acceptance.json` 和 `detail-acceptance.json` |
| 核稿联动和编辑保护 | 第 5、7 节 | `drafts-pending.json` |
| 纪要和 AI 设置 | 第 7 节与[个人和共用 AI 说明](ai-settings-permissions.md) | `tests/test_minutes_authority.py` 和 `tests/test_personal_ai.py` |
| 扫描警告与验收 | 第 6、8 节 | `scan-partial.json` |

**阅读示例**　某项目第 7 楼同时申请验收与请款，第 8 楼委员会只回复验收，第 9 楼申请人致谢。界面应定位第 7 楼，保留请款提醒，允许查看第 8 楼依据。第 9 楼仅展示为最新发言。

## 1　工作边界与交接顺序

| 工作 | 行天负责 | kydchen 负责 | 一起验收 |
|---|---|---|---|
| 首页待办 | 有效票、跨周归属、缺票、跟进和暂缓、个人权限 | 分组、计数、空状态、进入精确项目或稿件 | 同项目可有两类待办。普通致谢不应无故重开评审 |
| 项目阅读 | 确定本轮事项、原始楼层、材料周、警告和证据 | 新案、补件、在研、验收四种阅读顺序，原帖定位和长文展开 | 最新发言与待处理楼层不同时仍能找对依据 |
| 核稿 | 正文与整轮版本、并发校验、个人审阅和超期规则 | 队列、原帖、批注、浮窗一致，冲突时保留输入 | 重排、切账号和迟到响应不串稿，旧页不能覆盖新批注 |
| 资金提醒 | 立项额、已批未付、已付、可用额、交易去重及冲突 | 分列显示申请、拟批、批准和支付，提示缺证并链接来源 | 验收通过后仍可存在待处理请款，未知金额不得显示为零 |
| 纪要与 AI 配置 | 校验联络员、确认依据、个人密钥隔离及模型选择 | 区分草案和正式记录，保留独立的个人与共用设置表单 | 换账号后不重放旧请求，个人 AI 失败不使用共用额度 |
| 数据来源 | 论坛扫描、日历、AI、MCP、扩展、Notion 与版本发布 | 展示扫描范围、数据时间、异常和重试入口 | 普通浏览无副作用，局部更新不得清除其他环节的警告 |

**建议拆成三个界面 PR**，每个都附截图、操作步骤和至少一个失败场景。原计划的序号仅用于分工。

1. 首页待办与阅读，覆盖计划 10、11。先用 JSON 样例开发，业务规则问题交行天，特别是计划 6、8、9。
2. 核稿联动与状态文案，覆盖计划 4、12。先复现现版，已有保护保留为回归测试。#142、#143、#144 已在基线中，分别保护切账号、旧页表态和删除草稿。
3. 资金提醒，覆盖计划 13。先实现只读展示。金额计算、业务状态迁移、批量起草和决议校验由行天维护。

双方都可以提交独立的复现测试。发现数据不对时提供脱敏的 `topic_id`、归属周、楼层或 `draft_id`、接口返回片段和预期，避免在页面另写一套关键词或金额规则。不要在 PR 中附会话、钱包材料、真实草稿、生产备份或内部批注。

## 2　联调入口

所有路径均相对当前工作台源。复用现有 `api()` 和当前会话，避免硬编码域名。下表只读，不需要接入真实 Talk、外部写入或生产账号即可用样例开发。

| GET 请求 | 返回主体 | 开发用途 |
|---|---|---|
| `/api/committee-tasks?contract=v1` | `week, tasks` | 首页一次取齐五组，无需为计数逐个读详情 |
| `/api/committee-tasks/detail?contract=v1&topic_id=900` | 直接返回项目详情 | 选中项目后加载，包含展示依据、执行事项和资金 |
| `/api/committee-tasks/drafts?contract=v1&status=pending` | `status, drafts[]` | 个人核稿摘要。仅此新路径必须指定 v1。状态可省略，默认 `pending`，另支持 `reviewed`、`published` |
| `/api/refresh/status?contract=v1` | `scan` | 读取扫描与快照状态。单独请求，避免每个项目重复携带 |
| `/api/review-panel?contract=v1` 与 `/api/review-panel/detail?contract=v1&topic_id=900` | 同前两项 | 钱包侧栏只读投影。扩展现有完整面板仍使用无参数旧版 |

**页面权限。** `GET /api/workbench` 提供工作台会话、写入权限和 AI 配置。第 7 节列出对应字段。它沿用页面接口，不要求委员 v1 只读响应新增设置字段，无需变更 `contract=v1` 或扩展协议。

**接入范围。** 网页首页待办和阅读依据已请求 v1。个人核稿摘要与扫描状态提供给后续界面接入。完整编辑器、会议控制、扩展和 MCP 沿用原接口。

已有界面改动请保留在自己的分支。同步上游 `main` 后逐块合并布局和样式，跳过旧开发包和本地补丁。`spark_web/static/committee_tasks.js` 已接 v1 列表、选中后的详情、纪要定位、关轮请款核对和稿件跳转。`spark_web/static/app.js` 已接会话比对、队列刷新、核稿轮次复核与按已读快照打开页面。无需再写一套请求逻辑。界面的文案、视觉层次和交互细节仍由 kydchen 负责。

**会话与版本。** 网页 v1 需要登录并绑定委员会 Talk 身份，访客不可用。侧栏别名还需要钱包会话。禁止传 `member`、`username` 或 `week` 切换身份或归属周。v1 只接受表中参数各一次。每个成功响应都包含四个公共字段。

| 字段 | 类型 | 约定 |
|---|---|---|
| `contract` | 字符串 | 固定 `v1`。未升级的 v2.45.0 可能忽略参数并返回旧结构。先检查响应版本 |
| `member` | 字符串 | 经服务端规范化的当前 Talk 账号。与打开页面时的会话不符就丢弃结果 |
| `can_vote` | 布尔 | 本人具备委员表决资格。具体项目能否提交仍取决于原表态接口和轮次 |
| `is_liaison` | 布尔 | 联络员视图，包括跟进和缺席名单。角色不等于后台管理权限 |

**谁在看。** `member` 是 Talk 身份。个人核稿队列按当前工作台登录账号读取。请求前调用 `captureReadSession()`，响应回来时再次执行返回的校验函数，核对会话对象、`username`、规范化后的 `forum_username`、`draft_identity.account` 和当前视图。项目和稿件还要核对目标与请求次序。切换账号、签署身份或页面时使旧请求失效。仅比较 `member` 无法识别同一 Talk 绑定下的账号变化。若另一个标签页静默更换 Cookie 且本页尚未获知新会话，仅凭这些只读字段无法即时察觉，提交仍须走原有会话与并发校验。

未带 `contract` 的既有路径保持原样。旧网页待办只有 `member, week, tasks`，旧侧栏还有 `projects`、会议数据和 CSRF 令牌。网页对无版本的旧待办和旧详情保留兼容。其他显式版本应停止使用并提示更新。新摘要路径在旧服务上可能返回 404，回到原核稿工作区。旧扫描接口的响应是 `{refresh_status}`。不要按页面版本号猜接口能力。

**处理失败。** 400 核对版本、筛选和编号。401 重新登录。403 核对绑定或权限。404 先确认接口版本，再检查项目或草稿是否存在。503 且 `recovery_required=true` 时停止写入并交维护者处理。失败和空数组要有不同提示，切换账号必须清除上一人的内容。

## 3　首页待办

`week` 是当前工作周的周三日期，按北京时间计算。每条记录自己的 `week` 才是归属周。五组均为数组，无项返回 `[]`。保持服务端顺序，角标直接用该组长度。

| `tasks` 下的键 | 界面建议 | 判读 |
|---|---|---|
| `vote` | 待我表决 | 可能已有留言，或有因材料变化需重新确认的继承票 |
| `review` | 待我核稿 | 本人尚未完成审阅，包括只点过同意措辞的稿件 |
| `waiting` | 等待他人 | 按 `kind` 区分等待表决和等待核稿 |
| `followup` | 联络员跟进 | 表决委员为空。联络员的跟进项优先放本组，避免再计入等待 |
| `reviewed` | 本周已阅 | 本周未发布稿，本人已阅且有表决权的委员均已阅，可能含超期自动已阅。完整个人历史另查核稿队列 |

| 字段 | 类型与含义 |
|---|---|
| `topic_id, title, week, kind` | Talk 主题 ID 始终按字符串处理，1 至 15 位正整数且无前导零。标题可回退为 `#编号`。`kind` 为 `vote` 或 `review` |
| `status, next` | 当前状态与下一步的展示文本。逻辑分支只看分组和机器字段 |
| `kind=vote` | `round_number` 为表决轮次，正整数或 `null`。`vote_state` 取 `none` 未表态、`commented` 仅留言、`voted` 已有表态。`inherited` 表示继承历史意见。`followup_deferred` 只表示申请人跟进暂缓，表决委员为 `false`。是否应再表态看服务端分组 |
| `kind=review` | `draft_id` 正整数，精确打开稿件。`reply_number` 正整数或 `null`，是本周该项目回复序号。`review_round_number` 是当前稿的核稿轮次。`review_state, wording_approved` 见第 5 节 |
| `missing[], automatic[]` | 仅联络员收到，元素为 Talk 账号。前者按类型表示待表决或待审阅成员，后者仅核稿项提供，列出超期自动已阅成员。表决委员响应中字段缺省 |

表决项按 `topic_id + week + round_number` 区分，核稿按 `draft_id` 区分并核对 `topic_id`。旧版 `number` 在两类记录中分别对应 `round_number` 和 `reply_number`。不同组的记录不能按主题合并。以下两条可同时出现，示例省略展示字段。

```json
[
  {"kind":"vote","topic_id":"500","week":"2026-12-23","round_number":1,"vote_state":"commented"},
  {"kind":"review","topic_id":"500","week":"2026-12-23","draft_id":1,"reply_number":1,"review_state":"pending","wording_approved":true}
]
```

### 3.1　不请求详情也能显示的材料

`kind=vote` 表示项目评审这类记录，也用于只读跟进。是否要投票按 `tasks.vote` 判定。`kind=review` 使用稿件字段，不附项目摘要。摘要和楼层可以缺失，不能据此推断事项已处理。

| 项目行字段 | 读取方法 |
|---|---|
| `week, material_week, continuation` | 原评审归属周、当前取材周、可直接展示的跨周说明。无说明时为空串。跨周后按原归属周和轮次打开。取材周不表示当周一定有新帖 |
| `focus.code, focus.stale` | `proposal / supplement / progress / acceptance` 分别为新案、补件、在研、验收。取材受限时保留警告，引用原楼。`false` 不保证实时 |
| `focus.floor, focus.excerpt` | 本条任务优先展开的楼层和该楼的短摘。楼层正整数或 `null`，摘录缺失时为空串。只对有楼层的条目生成原帖链接 |
| `focus.matters[]` | 遍历详情全部 `execution.review_items[].matters` 后列出的未结事项。同一楼可有多项，同一类也可跨楼。空数组不能替代任务状态 |
| `matters[].kind, status` | `review` 验收、`payment` 请款、`question` 问题、`change` 变更。`open` 待处理、`waiting` 待补件、`acknowledged` 已回应待后续。已处理项回详情查 |
| `matters[].floor, excerpt, origin_floor` | 此事项所在楼、同楼短摘和承接的原始楼。楼层未知为 `null`，不借用最新发言 |
| `matters[].review_reply_floor, funding_reply_floor` | 验收结果与资金决定的回复楼层，分别可空。实付依据仍查详情 `funds` |

### 3.2　联络员与委员的差异

以下字段只在联络员的项目行出现。核稿的 `missing`、`automatic` 沿用上表。表决委员看不到他人的缺席名单和内部纪要理由。

| 字段 | 界面处理 |
|---|---|
| `comment_only[]` | `missing[]` 中仅留言而无决定的账号，两者均为 Talk 账号字符串。其余缺票成员还可能有因材料变化需重核的继承票 |
| `followup_kind` | `null` 未归入跟进。`applicant` 跟进申请人。`minutes` 委员会内部处理。`both` 两者都有，仅计一次，保留申请人下一步并优先打开纪要。`payment` 为已关闭表决轮次的在研项目补充只读请款核对 |
| `meeting_deferred, minutes_reason` | 分别表示会议暂缓和允许展示的内部处理理由。无理由为空串。`meeting_deferred` 与申请人跟进的 `followup_deferred` 可以同时为真 |

会议暂缓沿用 `minutes_view` 的判定。未变的暂缓轮次从委员 v1 待表决和等待项移出，联络员从原周纪要找回。票齐无多数时提示讨论。逾期无票无决议时展示已有的核对提醒，已确认后改票导致结论失效时提示复核。后两项按纪要建议显示，首页不独立判断期限或改动决议。不会自动催票、起草或重开轮次。

### 3.3　按 `target` 打开

| `target.type` | 识别和复核 |
|---|---|
| `project` | `topic_id + week + round_number`。取 v1 详情，校验身份、主题、周、轮次和归档状态。普通入口遇关轮即停止。仅 `payment` 在已关轮、未归档且仍有匹配的未结请款时，留在首页展示只读详情与原帖链接 |
| `minutes` | 同上三个定位字段及 `target.key`。在 `GET /api/business-records` 返回的 `weeks[].rows[]` 中按原周精确匹配唯一条目，并核对主题和轮次。键是不可拆分的字符串，不能自行生成或用标题匹配 |
| `draft` | `topic_id + draft_id`。复核队列、归属周、回复序号及行内 `review_round_number`。读取后对象缺失或移位要重新匹配，不能默认选第一项 |

目标不唯一、轮次为空、对应楼层变化或权限不匹配时，停止跳转，提示更新并保留输入。不得以 `status`、`next`、标题或数组顺序推导去向。

## 4　项目详情和资金

### 4.1　先定位，再展示

| 字段 | 语义与使用方式 |
|---|---|
| `topic_id, title, author, bucket` | 主题、标题、作者和项目阶段。`bucket` 为业务阶段，不能据此推断当前一定要投票 |
| `week, material_week, round_number` | 归属周、当前材料所在周、实际表决轮次。补评可能归回上一周。轮次未同步时为 `null`，不要自行填 1 |
| `archived, closed` | 是否仅历史记录、该轮是否关闭。不能据此判断钱已付清 |
| `body, update, floor, summary` | 主帖正文、申请人更新、该更新楼层、摘要。可能缺文或缺楼。最新发言与本轮请求可来自不同楼层 |
| `warning, focus.warning, focus.stale` | 轮次或缓存提醒、阅读依据提醒、该项目跟帖未完整获取标记。`stale=false` 只代表未标记，不能保证数据实时 |
| `opinions[]` | `username, decision, note, counted_as` 分别是成员、原表态、留言、计票口径。另有 `budget, budget_basis, review_scene, origin_week, updated_at`，均按文本展示，可为空 |
| `history[]` | `week, outcome, text` 分别为历史归属周、结论、可展示记录。切勿将历史结论复制为当前选择 |

`focus.code` 取 `proposal` 新案、`supplement` 补件、`progress` 在研、`acceptance` 验收。`focus.scene` 是中文标题。`focus.items[]` 和 `focus.funds[]` 都是有序展示行，包含 `key, label, value, floor`。`floor` 为正整数或 `null`。有楼层时按 `https://talk.nervos.org/t/{topic_id}/{floor}` 定位。相同键可出现多次，保留顺序。论坛正文、意见和摘要用纯文本展示。

| 展示行 `key` | 内容 |
|---|---|
| `proposal, budget_quote` | 提案和预算原文 |
| `previous_request, applicant_reply, supplement_status, new_material` | 上次要求、后续发言、补件进度、新增材料 |
| `latest_post, current_request, acceptance_type` | 最新发言、本轮申请、阶段或最终验收 |
| `deliverables, terms, checklist, followup, update_agreement, archive` | 待验交付、原约定、上次清单、跟进提示、更新约定、归档提醒 |
| `grant, previous_payment, payment_request, suggestion` | 批准总额、原请款、本次申请、拟批说明。申请可能仅有原文，不能提取数字直接入账 |
| `reserved_ckb, paid_ckb, available_ckb, proof` | 已批未付、实付、可用余额、付款凭证的展示行 |

### 4.2　区分验收与请款

当前在研项目可带 `execution` 和 `funds`，不适用时为 `null`。`execution.scene` 为生效的评审场景，取 `progress` 日常、`milestone` 阶段、`final` 最终。`suggested_scene` 是系统建议，`manual` 标记人工指定。界面阅读布局用 `focus.code`，评审场景用 `execution.scene`。

| `execution` 字段 | 含义 |
|---|---|
| `reason, warning, needs_reply, waiting` | 判定说明、风险提醒、当前回复信号、是否等待补件。信号不等于正式决议或已拨款 |
| `request_floor, request_hash, primary_summary` | 当前主请求的楼层、内容指纹、单楼摘要。前两项可为空。不得把多楼汇总或最新一楼当成主请求，指纹不能用作写入令牌 |
| `payment_requested` | 主请求的请款标记。全项目展示还要遍历所有 `review_items`，避免漏掉其他楼层 |
| `review_items[]` | `floor, origin_floor` 为本条及承接来源楼。`summary, scene, resolution` 为摘要、场景和处理说明。`kind` 取 `progress, supplement, review, payment, question` |
| `review_items[].status, matters` | 整楼状态可为 `reference` 参考项或下列处理状态。`matters` 按 `review, payment, change, question` 分别记录验收、请款、变更和问题。缺键表示没有该项判定 |
| `reply_floor, review_reply_floor, funding_reply_floor, payment_floor` | 一般回复、验收回复、资金决定回复和实际付款相关楼层。均可为 `null`，不能互相代填 |

事项状态取 `open` 待处理、`waiting` 等补件、`acknowledged` 已回应待后续、`handled` 已处理。下例第 8 楼只回答了验收，第 7 楼的请款仍需跟进。`handled` 只表示相关事项已有处理结果，拒绝也可能属于已处理。

```json
{"floor":7,"review_reply_floor":8,"funding_reply_floor":null,"payment_floor":null,
 "matters":{"review":"handled","payment":"open"}}
```

**请款与金额。** “请验收本阶段，并按原约定拨付 30,000 CKB”在同一楼产生验收和请款两个事项，分别读取 `execution.review_items[].matters.review` 和 `.payment`。仅回复验收时，原请款仍待核对。“申请发放 20,000 CKB”在摘要和金额卡中应保留完整数字与币种，不能按逗号断句。申请文本不可回填批准额、已付额或交易凭证。

**连着看两个样例。** `tasks-acceptance.json` 和 `detail-acceptance.json` 来自同一次本地演练。第 8 楼已在工作台关联发布，表决轮次 1 已关闭。第 9 楼是致谢。联络员仍能从第 7 楼的请款核对第 8 楼验收回复，表决委员无新增票。另一组 `tasks-other-floor.json` 和 `detail-other-floor.json` 的主请求在第 6 楼，`payment_requested=false`，第 5 楼仍有待处理请款。核对入口优先指向第 5 楼。仅看主请求会漏掉这一项。

### 4.3　账目只从 `funds` 取值

| 字段 | 含义 |
|---|---|
| `grant_usd, grant_ckb` | 经确认的立项总额，独立币种口径。保留原值，不按当前价格互算 |
| `paid_ckb, reserved_ckb` | 已实际支付、已批未支付 |
| `approved_ckb` | 本轮已确认的批准额，已经计入账目。不要重复扣减 |
| `available_ckb` | 服务端核算的可用余额。编辑器的本轮前快照另有用途，禁止互相回填 |
| `proofs[]` | `tx` 为交易哈希，`amount_ckb` 为对应 CKB 金额。空数组仅说明无可展示凭证 |
| `incomplete, warning` | 账目冲突或不完整标记和说明。标记为真时 v1 隐藏结构化金额与凭证。标记为假时个别金额仍可能未知 |

金额为十进制字符串或 `null`。`"0"` 才是已知零，`null` 显示“待核对”。保留八位小数精度，避免用浮点数重算。委员建议、申请人请款、已批承诺和实付分别展示。单笔付款哈希仅用于追溯，关联凭证的存在不代表已完成全部对账。时间线另用 `GET /api/project-tracking/preview`，按 `funding.round_id` 核对跨帖记录，保留来源、币种与冲突标记。结项和关停项目仅显示已发放。

## 5　个人核稿和原工作区

`GET /api/committee-tasks/drafts?contract=v1&status=pending` 返回该登录账号的个人列表。已绑定的 Talk 身份用于表决，个人核稿按工作台账号读取。摘要不包含正文、生成依据、私人批注或写入版本。

| 摘要字段 | 含义 |
|---|---|
| `draft_id, topic_id, title` | 正整数稿件 ID、字符串主题 ID、标题。同一主题可有多稿，不能靠标题、排序或首行定位 |
| `reply_week, reply_number` | 归属周和本周该主题的回复序号，可空。与核稿待办的 `week, reply_number` 对应 |
| `review_round_number` | 只读核稿轮次，从 1 开始。与同一稿编辑器的 `round_number` 对应，不随每次文字编辑增加，不可替代 `revision` 或 `round_token` |
| `viewer_status` | `pending` 待本人核稿、`reviewed` 本人已阅、`published` 已关联发布。与本次顶层 `status` 筛选相同 |
| `review_state` | `pending` 待审、`reviewed` 主动完成、`endorsed` 附议他人、`expired` 到期自动已阅。发布优先决定所在队列，不伪造个人审阅 |
| `wording_approved` | 本人是否同意措辞，与是否已阅、是否投票独立 |
| `review_due_at` | 带时区的个人截止时间。当前窗口七天，重新打开后按服务端新时间显示 |
| `publish_on, publish_due, published_floor` | 计划发布日期或 `null`、排期展示文案、发布楼层或 `null`。超期已阅不触发发帖 |

**精确打开核稿。** 首页点 `draft_id=17` 后，重新加载所在队列并按 `id=17` 和 `topic_id` 复核。若原稿移出队列，提示更新并保留本地输入。正文、原帖、浮窗加载都校验当前账号、稿件 ID、主题 ID、请求序号和视图。任何一项变化均丢弃迟到结果。现有 `spark_web/static/app.js` 中的 `sameReviewItem` 和 `reviewTicket` 可复用。

| 现有 GET 路径 | 适用范围 |
|---|---|
| `/api/drafts?work=1` | 工作区返回 `drafts[]` 和 `undrafted[]`，后者是尚可起草的决议，不计入待核稿。沿用 `publish_stage, reviewed_members, publication_alerts` |
| `/api/drafts?status=pending` | 旧版个人队列，仍支持 `reviewed, published`。管理角色可收到 `publication_due` |
| `/api/drafts/item?id=17&proposal=0` | 快速读正文、批注和版本。去掉 `proposal=0` 按需加载原帖。200 也可能伴随 `proposal_error`，此时保留正文、单独提示原帖不可用 |

原稿 `id` 对应摘要 `draft_id`。原稿 `round_number` 是核稿轮次，与项目的表决轮次分别管理。批注 `start_offset, end_offset` 按 Unicode 码点计，左闭右开。锚点失效可为 `null`，保留 `quote`，遇同文不能自动迁移。

## 6　扫描异常与数据验收

**看到“论坛快照已更新，部分后续处理未完成”时，界面开发和本地模拟可以继续。** 当前可读取已保存的论坛快照。自动任务、上会名单、项目建档、周报或结项同步作业可能尚未处理完整，不能仅凭快照时间验收数量和资金状态。该提示本身不能证明 Notion 写入失败、域名故障或历史数据丢失。

`GET /api/refresh/status?contract=v1` 返回 `scan`。校验接口返回不需要触发扫描。

| 字段 | 如何使用 |
|---|---|
| `running, has_snapshot, snapshot_at` | 是否正在扫描、是否有可用快照、快照时间或 `null`。扫描进行中保留旧结果并标明时间 |
| `last_source, last_status, snapshot_updated` | 最近结束的扫描来自 `manual, scheduler, timeline` 或未知 `null`。状态为 `never, ok, partial, failed`。此次是否保存新快照取 `true, false, null` |
| `last_full_at, last_full_status, last_full_snapshot_updated` | 最近一次完整扫描的结束时间、状态、是否保存快照。手动完整扫描和定时扫描都计入，单独刷新时间线不覆盖。旧记录未知项为 `null` |
| `schedule_reason, next_eligible_at, client_online` | 分别为 `busy, no_client, outside_hours, cooldown, ready` 中的一项、最早符合时间条件的时刻或 `null`、是否有在线页面。默认北京时间 08:00 至 20:00 前，至少间隔两小时，需页面在线 |

| 最近完整扫描 | 新快照 | 建议文案与验收动作 |
|---|---|---|
| `partial` | `true` | “论坛已更新，后续处理待核对”。按扫描时间核对任务、同步记录以及审计中的 `board_refreshed`，有异常的项目单独比对 |
| `partial` 或 `failed` | `false` | “本次未更新”。有旧快照时显示其时间，无快照时显示数据暂不可用 |
| `ok` | `true` | 本次完整扫描完成。先前需要人工处理的作业仍要核对，不能推断旧问题都已修复 |
| 未知 | `null` | “历史记录未提供该信息”。禁止从时间接近、旧报错文案或 `has_snapshot` 猜测 |

新版仅在原有扫描完成记录中追加范围和结果标记，无需迁移旧数据。读取不启动扫描，也不写入 Notion。界面保留“更新跟帖”“更新时间线”“扫描新提案和更新”的区别。只更新已知项目跟帖或只扫描时间线都不能代替完整流程。若项目 `focus.stale`、资金 `incomplete` 或任务状态异常，即使全局扫描正常也要保留局部警告。

## 7　写入继续走原接口

以下用于避免 UI 改动绕过已有保护。v1 只读返回不具备提交所需的版本凭据。沿用当前会话、原 `api()` 封装和 `X-CSRF-Token`。切换账号、绑定或签署身份后停止旧请求。普通版本冲突返回 409 时保留输入，重新读取同一对象并让用户比对，禁止在后台换新令牌重放。成功后更新详情并重读相关列表。

**团队模式的权限。** 从 `GET /api/workbench` 逐项读取下表字段。字段缺失时关闭对应写入。不要根据 `operator`、菜单可见性或另一项权限猜测。服务端会在每次写入时重新校验。

| 字段 | 页面操作 |
|---|---|
| `can_vote` | 三名表决委员按原轮次规则投票，联络员不计票 |
| `can_confirm_week` | 可写联络员新建、修改、删除、导入正式手动纪要，或修改关联与周纪要条目 |
| `can_manage_ai_settings` | 联络员与三名表决委员都可以管理同一套共用 AI 设置 |
| `can_manage_personal_ai` | 上述四人可分别维护自己的个人配置，无权指定其他人的身份 |

**手动纪要。** 表决委员可解析材料、下载本地草案。403 时保留输入，不将草案计为决议或批准金额。若联络员提交通过、验收通过或拨款决定时缺少相应的线上多数，409 响应会带 `minutes_confirmation`。按 `items` 逐项核对，并用 `voters` 展示可选表决委员。确认确有线下决议后才在原请求中附带 `minutes_confirmation`，包含原 `fingerprint`、决议日期 `held_on`、至少两名实际同意的不同表决委员账号 `participants`、决议来源 `source` 和确认依据 `reason`。取消就停止，不补造线上选票。复用 `app.js` 的确认对话框，不自动重提。

**两套 AI 设置。** 共用表单回填 `ai`，提交到 `POST /api/settings/ai`。个人表单仅回填本人的 `personal_ai`，提交到 `POST /api/settings/ai/personal`。起草页按 `effective_ai.scope` 显示当前使用个人或共用配置，选中生效模型。密钥框始终留空，不把密钥放入浏览器存储。切换账号时清空输入并停止旧请求。首次设置个人服务商或更换服务商须填写自己的密钥。个人调用失败时不重试共用密钥。停用、清除和异常恢复流程见[配置说明](ai-settings-permissions.md)。

**表决。** `GET /api/meeting-items/opinions?topic_id=500&week=2026-12-23` 读取本人最新表态、`ballot_rules`、`closed`、`number` 和 `material`。对同一路径 POST，携带原 `topic_id, week, number`。异步提交原样回传 `material`。会中按现有路径回传 `meeting` 的 `session_id, revision, expected_own`。在研票沿用 `review_scene, budget, budget_basis`。

**只改留言。** 保留上述原对象与并发校验，提交非空 `note`，同时省略 `decision`、`review_scene`、`budget`、`budget_basis`。显式传 `decision: ""` 并附非空留言表示撤票。表态与留言都为空时返回 400。

**草稿。** `revision` 保护正文和发布关联，`round_token` 还覆盖批注、同意与审阅。`decision_stamp` 表示决议依据，可为 `null`。以下 POST 均以 `/api/drafts` 开头并携带草稿 `id`。权限沿用原界面与服务端判定。

| 相对路径 | 关键参数与边界 |
|---|---|
| `/edit` | `revision, content`。若返回 `manual_save`，保留编辑，由有权限者确认全文后使用 `manual_full_text, round_token, decision_stamp` |
| `/comment` | `revision, start, end, body, kind`。类型为 `note, replace, rewrite`。明确确认撤回同意后才能传 `withdraw=true` |
| `/comment/update`、`/comment/delete` | `revision, round_token, comment_id`。只处理本人可编辑的批注。更新另带 `body, kind` |
| `/comment/apply` | `revision, round_token, decision_stamp, comment_id, kind`。遇 `usd_change` 让有权限者核对金额，按原流程确认 |
| `/reviewed`、`/endorse` | 带 `revision`，附议另带 `target_username` |
| `/approve`、`/reopen` | 带 `round_token`。同意或撤回同意另带 `revision, approved`。退回只改变本人审阅状态 |
| `/comment/resolve`、`/round` | 管理角色带 `round_token`。不采纳批注另传 `comment_id, disposition`，新一轮另传 `decision_stamp` |
| `/publication`、`/publication/revoke` | 管理角色带 `revision, previous_post_id`。未关联时后者传 `null`。关联另带 `url`，只登记现有 Talk 回帖 |

管理角色移入回收站使用 `DELETE /api/drafts/{id}`，请求头 `If-Match` 的值为带双引号的整轮 `round_token`。同事新增批注后旧页应收到 409。不得退化为仅比较正文。

**MCP 和扩展。** 同身份、同一材料和归属周下，分别核对 `my_pending` 的项目、核稿和联络员跟进分页。`list_tasks` 是普通任务台账。不要用两者总数直接对账，也不要把 MCP 版本值当作网页写入令牌。扩展暂用 v2.11.0 原协议，侧栏 v1 只提供精简读视图，无法替代完整会议面板。

## 8　联调与交付清单

**快速开始。** 只设计页面时可直接用仓库 `docs/committee-v1/` 的 JSON。需要本地 HTTP 时在本地隔离副本的仓库根目录运行 `python Launch-Meeting-Demo.pyw --no-browser`，访问 `http://127.0.0.1:18765/`。演练使用隔离示例，四种身份通过演练页切换。真实服务按正常登录校验。演练只提供本机模拟流程，不能由此判定正式服务的真实数据完整。

| 文件 | 用途 |
|---|---|
| `schema.json` | JSON Schema 2020-12。分别校验 `$defs.tasks, detail, drafts, scan`，也可校验整个成功响应 |
| `tasks-member.json`、`tasks-liaison.json` | 委员和联络员的可见性、同主题的不同任务类型 |
| `drafts-pending.json` | 同意措辞后仍待审阅 |
| `tasks-acceptance.json`、`detail-acceptance.json`、`tasks-closed-member.json` | 同一场景的联络员首页、详情、表决委员空待办。已关联第 8 楼验收回复，按第 7 楼查请款 |
| `tasks-other-floor.json`、`detail-other-floor.json` | 第 6 楼是主请求，第 5 楼另有请款 |
| `detail-unlinked.json` | 与 `tasks-member.json` 的 900 对照，模拟执行信号，未在本地关联发布。与已关轮样例分开使用 |
| `tasks-deferred-day.json`、`tasks-deferred-next-week.json` | 提前结束会议后的联络员首页，隔周无新帖再次同步 |
| `tasks-continuation.json` | 同一批项目下一周的委员 C 首页，待表决仅余 505 |
| `tasks-cached-week.json`、`detail-cached-week.json` | 续评尚无新缓存。保留原周第 23 楼，首页与详情均为 `stale=true` |
| `tasks-split-no-majority.json` | 503 已收齐三票、无多数，联络员通过纪要安排讨论 |
| `comparison/` | 三份四身份对照，含 v1 完整首页、旧侧栏 `tasks` 及 MCP 精简项。仅 `v1` 子对象按本包 Schema 校验 |
| `scan-partial.json` | 模拟快照已更新但后续处理不完整。仅为构造数据，不代表某次线上诊断 |

以上样例按各自场景独立使用，编号与账号仅用于演练。不同组的相同主题号可能代表不同模拟状态，勿拼成一条生产时间线。

### 8.1　先验收提前散会和跨周

在原周 2026-12-16 建五个新申请，三位委员分别投票，主持人开始会议后未讨论任何项目就结束。再在 2026-12-23 不新增帖子同步一次。两次均保留原周和第 1 轮，联络员可找回五项，`followup` 4 项加 `waiting` 1 项。表决委员 v1 只保留 505 待投。

| 主题 | 初始意见 | 联络员 v1 | 打开位置 |
|---|---|---|---|
| 501 | 三票通过 | 会议暂缓，缺票 0 | 原周纪要 501 |
| 502 | 两票通过 | 会议暂缓，缺票 1 | 原周纪要 502 |
| 503 | 一票通过、一票拒绝 | 会议暂缓，缺票 1 | 原周纪要 503 |
| 504 | 一票待定 | 会议暂缓，缺票 2 | 原周纪要 504 |
| 505 | 无人投票 | 仍等待 3 人，未伪造会议结论 | 原周项目 505 |

对照 `comparison/deferred-day.json` 和 `comparison/deferred-next-week.json`。`liaison_demo`、`voter_a`、`voter_b`、`voter_c` 分别是联络员与三位委员。每个对象有 `v1`、`review_panel_tasks` 和 `my_pending`。按相同身份、归属周、材料周、主题和轮次对照。MCP 同周时可能省略 `material_week`。旧响应已去除会话及无关内容。

| 角色 | v1 首页 | 无版本旧侧栏 | MCP 的 `my_pending` |
|---|---|---|---|
| 联络员 | 501–504 待核纪要，505 等待 | 等待 502–505 | 无申请人跟进 |
| 委员 A | 待投 505 | 待投 505 | 待投 505 |
| 委员 B | 待投 505 | 待投 504、505 | 待投 504、505 |
| 委员 C | 待投 505 | 待投 502–505 | 待投 502–505 |

另用 `comparison/split-no-majority.json` 在散会前让 503 的第三人投待定，三种意见各一票。v1 联络员收到内部讨论提示，旧侧栏与 MCP 均无相应申请人跟进。内部纪要入口和暂缓后的提醒过滤目前只适用于 v1，网页已接入。扩展 v2.11.0 实际调用无参数路径，MCP 也沿用原口径，不能强求三端总数一致。

### 8.2　独立验收与待跟进事项

**独立验收。** 先跑三个有表决权的委员和一个联络员，分别检查各自可见字段。优先复现以下情况。

- 表决委员仅有一票时，保存本地草案不改变正式纪要或资金记录。联络员缺少多数依据时取消确认，验证没有写入。
- 四人分别保存不同的模拟模型和密钥，并发翻译后核对调用身份。调整共用模型，个人启用者继续使用自己的设置。切账号后旧页不能把个人密钥交给新账号。
- A 仅留言，B 已投票，C 尚未表态。联络员看到缺票名单，表决委员拿不到该名单。材料跨周变动时，继承票和当前待办可同时出现。
- 两个标签页打开同一稿，另一人新增批注后旧页删除失败。让 A 稿原帖延迟返回，重排队列并切换到 B，正文、原帖与浮窗都应停在 B。
- 同楼有验收与请款，处理验收后仍保留请款。重复交易只计一次，冲突隐藏金额，`"0"` 与 `null` 分开显示。
- 分别模拟抓取不完整、快照保存后失败、时间线单独成功。最后一次完整扫描的异常仍可见。断线、未登录、空列表分开展示。

**第一阶段 · 周报与上会材料。** 扫描只对来源一致、同起点嵌套且未经外部尝试的旧周报计算合并覆盖范围。已有作业和确认进度保持不变。原同步界面遇到 `weekly_overlap` 应提示逐楼核对，并保留发布和忽略限制。对于缺楼、跨越已确认范围或回执冲突，不自动补发。上会材料独立检查当前周在研项目。遇到作者、主帖、旧材料不一致，或已有表决、草稿、人工处理及跨周归并时保留原轮，交给联络员核对。

**第二阶段 · 待办识别。** 首页使用服务端分组和 `focus.floor`，最新进展楼层可能晚于仍需答复的问题。明确答复只作用于对应问题，修复后的复测请求单独跟进。正式发布的结项不会因跨周查看旧轮次重新催回复，独立付款与核稿事项继续保留。下列公开样本用于核对界面，不作为历史数据写入指令。

| 公开样本 | 重点 |
|---|---|
| [FiberContinuity #12](https://talk.nervos.org/t/11396/12) | 设备连接文案中的问号不等于对委员会提问 |
| [CellCat #10](https://talk.nervos.org/t/11308/10) 与 [#20](https://talk.nervos.org/t/11308/20) | 分别对照 #11、#22，已回答的事项不应再提醒 |
| [NNCBN #28](https://talk.nervos.org/t/10653/28) | 识别反问，保留 #19 人工核对。“暂无沟通”不能永久关闭后续请求 |
| [Seedsong #21](https://talk.nervos.org/t/10997/21) | 重新测试请求要与 #15、#20 的旧事项区分，保留修正要求 |
| [Corven #48](https://talk.nervos.org/t/10807/48) | 连同 #46 核对最终验收与 256 美元请款。请款不代表批准 |

**周报识别回归。** 在本轮工作台代码中，以空 `flags` 和默认 `supplement=False` 调用 `report_periods.report_evidence`。四句均含已完成的工作。下次更新日期不取代本期进展日期。单纯承诺、致谢、到账和未完成事项需作为反例。

| 输入 | 实测 `report_kind` | 是否识别为进展 |
|---|---|---|
| 第 4 周更新：压测脚本完成。 | `report` | 是 |
| 第 4 周更新：已完成压测脚本。 | `report` | 是 |
| 周报：已完成压测脚本，下次更新在 1 月 2 日。 | `report` | 是 |
| 周报：已完成压测脚本。下次更新在 1 月 2 日。 | `report` | 是 |

**独立待办与 Notion。** 本轮保留独立待办、Notion 入口和数据。后续建议只在网站能承接对应功能且完成对账后，逐项取消重复的手工维护 Notion 提醒。独立待办保留。个人首页可以默认“需要我处理”。联络员若要默认“全部在办”，需单独接完整在办项目清单，再叠加待办，禁止直接合并五组推导全量项目。

**维护约定。** 服务端字段由 `spark_web/committee_contract.py` 汇总，分组在 `committee_tasks.py`，纪要入口在 `committee_minutes_tasks.py`，首页材料和关轮请款核对在 `committee_task_evidence.py`，详情在 `panel_details.py` 和 `project_focus.py`，金额取 `execution_funds.overview`，扫描状态取 `forum_refresh.py`。界面入口为 `spark_web/static/committee_tasks.js`、`app.js` 和 `forum_scan.js`。同一版本内新增字段需同步更新文档、样例和严格的服务端输出校验。客户端忽略不认识的新增字段，对未知状态保留原文并提示核对。改名、单位、空值语义或权限变化要另开版本并保留旧调用。

**本次权限和请款回归。** 在隔离副本中完成 1,914 项工作台测试和 12 项架构检查。覆盖模拟会话、个人与共用设置、同楼请款和金额摘录。未调用真实 AI，未操作生产环境。

**API v1 r2 初始验收。** 本地跑通 660 项工作台回归、89 项扩展配对回归、12 项架构检查。另以演练页 4 种身份校验 48 个 HTTP 响应，覆盖正常返回结构及网页与侧栏的一致性。逾期无票场景使用模拟逾期信号验证纪要和首页一致。结果只针对隔离环境和模拟材料，不含生产验收、真实钱包签名或 Chrome 商店发布。

工作台 PR 以 `main` 为目标。`railway-pilot` 关联自动部署，待单独确认上线后由行天处理。`review-extension` 只维护扩展。本轮不需要生产写入、同步 Notion 或提交扩展审核。
