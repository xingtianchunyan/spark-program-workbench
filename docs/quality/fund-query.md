# 资金查询与复核提醒 v1

## 与现有界面的关系

这是两个可选的委员会内部 GET 接口。原有委员 API v1 r2、六入口、个人任务计数和资金展示保持不变。项目页继续从 v1 详情的 `funds` 取立项额、实付、已批未付、可用余额和凭证。新的 `observed` 只反映选定离线批次内的链上记录，**不与项目页金额相加，也不据此判断已结清、尚欠或可付款**。工作台不连接外部支付系统。

| 场景 | 一次读取 | 可以显示什么 |
|---|---|---|
| 资金复核入口 | `GET /api/funds/alerts?limit=1` | 用 `counts.attention` 表示待核及有争议的提示条数。不要按首页事项、交易数或当前页长度解释 |
| 资金列表 | `GET /api/funds/overview?attention=yes` | 有提示的项目，按同一轮归并，先列有争议的项目。另查无法归属的记录 |
| 项目阅读 | `GET /api/funds/overview?topic_id=9731` | 同轮的历史观察和提示数。原项目状态和决议金额仍由原接口负责 |
| 查证据 | `GET /api/funds/alerts?topic_id=9731` | 以 issue_id 识别每个提示，详情沿用 [复核与台账接口](fund-ledger.md)。复核完成不会改变付款状态 |
| 暂未归属 | `GET /api/funds/alerts?scope=unassigned` | 不能唯一归到一轮的提示。明细需按 issue_id 核对未加 topic_id 的原复核接口 |

不要求首页接入或轮询。无新接口时沿用原页面。返回 not_imported 时显示「尚未导入复核批次」，不要显示 0 项异常。ready 只表示有批次，max_block 仅是样本最高区块。无匹配项返回空列表，不推断交易完整。

## 共同约定

四名已绑定且有权限的委员会成员可读。沿用原台账会话校验，本地管理员限直连。返回 no-store。查询使用单个 SQLite 读快照，不取外部资料、不写入、不触发作业。policy.payment_execution 为 external，payment_authorized 与 posting_allowed 均为 false。资金提醒只在查询时返回，未增加推送渠道。

- `topic_id` 使用最长 18 位的正整数，不带前导零。同轮异帖会得到同一组结果。列表保留实际的 topic_id 供定位，round_id 只用于归并。
- `q` 对已收录的项目名称及主题号作不区分大小写的子串匹配。长度 1 至 80，使用 URL 编码。与 topic_id 同时给出时取交集。
- `limit` 默认 25，可取 1 至 100。`offset` 默认 0。翻页沿用相同条件并传回上一页的 next_offset 和 revision。非零 offset 必须附带 revision。最后一页 next_offset 为 null。total 为当前筛选后的全部行数。跨接口对照时也可传同一 revision。
- 400 检查参数、重复项与分页。401 或 403 停止并核对身份。409 表示版本已改变，丢弃旧分页并从头读取，保留尚未提交的人工输入。503 携带 recovery_required 时停止显示旧合计并核对备份。查询入口不接受 POST。
- [合成响应](fund-query-example.json) 可直接用于界面开发。样例记录均属测试输入，不包含真实钱包或委员批注。

## 两个列表的差别

**overview** 的 attention 缺省 all，可选 yes 或 no。total 是轮次数，observed_rounds 是其中有钱包观察的轮次数。未筛选时 counts 包含无法归属的提示，unassigned 是其中的子集，不能再加一次。按项目、搜索或有无提醒筛选后只统计匹配的轮次，unassigned 为 null。未归属项不会被塞进某个项目。无观察的项目 observed 为 null，没有提醒不代表有完整证据。

observed 的 grant_ckb 是登记的参考立项额，balance_ckb 是样本中地址的容量，reserve_ckb 是超额入金预留，fees_ckb 是手续费。funding、paid、advances、refund、external_deposits、unassigned 分列主钱包入金、多签直付、历史垫付、回款、其他入金与用途未定转出。每类包含 count、ckb、usdi 与 token_capacity_ckb。代币占用容量不计作实付。十进制金额按文本显示，null 保留未知。历史处置说明与外部回执不累加。

**alerts** 的 scope 可选 all、assigned、unassigned。unassigned 不能与项目号或名称同时使用。可按 code 精确筛选，也可用含 0x 的完整交易哈希 tx_hash 查询。code 取值及默认提示见 [LABELS](../../spark_web/fund_query.py)。每条保留源主题、交易哈希和输出序号，个别字段可空。按争议、待核、已核排序，同级按 code 和 issue_id 固定排序。一个交易可有多条提示。

status 默认 attention，即 open 和 disputed。也可取 open、disputed、confirmed 或 all。counts 统计同一范围内切换状态前的数量，by_code 与 total 统计状态筛选后的数量，均不受分页影响。confirmed 仍能回查，重新打开后恢复提醒。新批次不得沿用旧 issue_id。

## 资金分配小计

在现有只读 `GET /api/funds/overview` 增加 `allocation_totals`。先按轮次归并，再应用 `topic_id`、`q` 和 `attention` 筛选，最后计算小计并分页。只复用同一快照中的观察数据，不增加网络请求、写入或权限。验证时对照整批与分页、重复主题、混合币种、旧批次缺项和无效金额。

| 字段 | 范围 |
|---|---|
| `funding`、`refund` | 主钱包拨入项目多签、项目多签退回主钱包。各含 `count` 输出个数和 `ckb`、`usdi` 两个十进制文本。一次交易可产生多个输出。 |
| `net` | 每种资产分别用拨入减退回，`ckb` 和 `usdi` 可为负值。不换算币种。 |
| `coverage.filtered_rounds` | 当前筛选命中的全部轮次数，等于 `total`。 |
| `coverage.included_rounds` | 拨入和退回两侧均有有效输出数和两项金额的轮次数。缺项或无效的轮次整体排除。 |
| `coverage.batch_unregistered_wallets` | 整个离线批次未登记的钱包数量，与筛选和分页无关。没有可靠计数时为 `null`。 |

未导入、没有匹配轮次或所有轮次均缺少完整数据时，`allocation_totals` 为 `null`。有明确的零值才能显示零。已核 CKB 和 USDI 分别按 8 位和 6 位小数转为整数求和。只汇总已归属轮次的拨入与退回，不计手续费、代币承载容量、批准金额、对申请人实付、个人垫付或兑换。即使所有筛选轮次都已纳入，也不能据此断言主钱包全量交易已覆盖。

界面可标为「已登记项目分配小计」，同时列出纳入轮次数及筛选轮次数。每页返回同一份小计，翻页时不要重复累加。旧服务未提供该字段时保持原有展示。`/api/funds/alerts` 保持原有响应。

合成样例中的已付记录缺少入金和退款资料，故小计仍为空。若筛选出 3 轮，只有 1 轮确认入金 697,834 CKB、退款 199.99985318 CKB，则接口片段如下。净调拨包含费用，与已核实实付 697,634 CKB 分开显示。概览读取已登记批次，不会自动载入离线候选或改变详情卡。

```json
{
  "allocation_totals": {
    "funding": {"count": 1, "ckb": "697834", "usdi": "0"},
    "refund": {"count": 1, "ckb": "199.99985318", "usdi": "0"},
    "net": {"ckb": "697634.00014682", "usdi": "0"},
    "coverage": {"filtered_rounds": 3, "included_rounds": 1, "batch_unregistered_wallets": null}
  }
}
```
