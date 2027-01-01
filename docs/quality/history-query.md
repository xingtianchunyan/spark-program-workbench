# 委员会历史资料查询 v1

两个只读入口用于查阅已入库的历史快照，供项目阅读和资料复核按需使用。现有委员 API v1 r2、工作台待办、资金金额、核稿、扩展和 MCP 的行为保持不变。没有新增页面或导航要求。旧版本返回 404 时，保留原有项目详情即可。

## 按主题查阅

| 请求 | 适用场景 |
|---|---|
| `GET /api/history/projects?topic_id=900` | 精确查询单个 Talk 主题。使用原始主题号，不能把同一轮的其他主题替代进来 |
| `GET /api/history/projects?scope=tracked` | 查看迁移时已在项目跟踪表中的主题 |
| `GET /api/history/projects?scope=board_only` | 查看当时只在看板中的提案。保留独立身份，不计作在册项目 |
| `GET /api/history/unassigned` | 查看当时未归属的原始项目页。每页一条，排除重复来源行、子页、附件和旧进度表 |

项目查询默认 `scope=all`。与 `topic_id` 同时传入时取交集，主题号必须为 1 至 18 位、不带前导零的正整数。没有结果只代表该批次没有匹配项。项目列表按主题号升序排列。项目名称取归档时的跟踪名称，可能为空。名称作为纯文本展示。

项目行示例使用虚构的主题及楼层。

```json
{
  "topic_id": "900",
  "scope": "tracked",
  "name": "Example",
  "proposal_url": "https://talk.nervos.org/t/900/1",
  "project_pages": 1,
  "child_pages": 1,
  "attachments": 1,
  "contact": {
    "state": "unverified",
    "hint_count": 2,
    "source_floors": [1, 3],
    "posts_checked": 2,
    "complete": true
  }
}
```

- `project_pages`、`child_pages`、`attachments` 只统计已有明确归属的资料。多页不等于多次立项。
- `contact.state` 为 `unverified` 表示主帖作者在公开帖中自述过联系方式，`unknown` 表示无法确认。`hint_count` 按每楼内去重后的线索计数，同一人可有多条。`source_floors` 是有线索的楼层。可按 `https://talk.nervos.org/t/{topic_id}/{floor}` 回看出处。
- `posts_checked` 包括申请人主帖和回复。`complete` 只表示采集时主帖标记全帖已取齐且已保存的本人帖子均完整。即使为真也不能推定资料仍是最新、联系方式已经验证或可用于付款。没有 Talk 采集依据时，链接、帖子数和线索数为 null。
- `counts.tracked` 和 `counts.board_only` 分列两类主题个数。`with_hints` 和 `incomplete` 统计当前筛选中有线索、采集完整性未确认的主题，可重叠。

## 核对未归属项目页

`page_id` 是用于区分历史项目页的不透明标识。`name` 是当时录入的标题，可能为空。`reason` 为 `missing_topic`、`unknown_topic` 或 `topic_conflict`，分别表示缺少主题、主题不在跟踪范围、来源字段冲突或无效。

仅在缺少主题时，读取项目正文中唯一明确标为「项目申请案」的 Talk 主帖链接。链接须对应归档时已在册且有本人主帖记录的主题。忽略代码块、正文中另行引用的公示、回复、站外链接、冲突的链接文字和目标。项目名、钱包、同一作者均不参与匹配。证据不足时 `candidate` 为 null。

```json
{
  "topic_id": "900",
  "proposal_url": "https://talk.nervos.org/t/900/1",
  "assigned_pages": 1,
  "other_candidates": 0
}
```

上例为 `candidate` 对象。`assigned_pages` 表示已有归档页数，`other_candidates` 表示其他未归属页面也指向此主题的数量。任一非零时应先核对重复来源。`counts.with_candidate` 和 `counts.without_candidate` 按项目页统计。候选仅供人工核实，不会建立关联、合并身份、记账、关闭资金提醒或改变待办。资金复核继续使用[资金接口](fund-query.md)。

## 分页、权限与一致性

- 两个入口均支持 `limit`、`offset`、`revision`。每页默认 25 条，最多 100 条。非零偏移必须携带同一历史批次的版本值并保持筛选条件一致。用 `next_offset` 翻页，为 null 时结束。`total` 和 `counts` 覆盖所有符合条件的记录。资金批次使用独立版本。
- `state=not_imported` 表示尚未导入，`counts=null`，不应显示为零异常。`state=ready` 表示已核验归档。接口不拉取新帖子，也不代表工作台已完成最近一次扫描。
- 团队模式沿用四委员身份和会话绑定检查，本机模式仅限直连管理员。仅支持 GET。响应为 `no-store`。不返回归档正文、附件、原始联系人值、钱包或内部页面链接。不要把结果持久化到客户端。切换身份或项目后丢弃旧请求的响应。
- 400 核对过滤条件及重复参数。401、403 停止读取并清空旧身份显示。405 表示不接受写入。409 表示版本有变，重新从第一页读取。503 且 `recovery_required` 为真时停止展示旧统计，按[迁移与恢复验收](history-store.md)核对备份。
