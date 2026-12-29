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
