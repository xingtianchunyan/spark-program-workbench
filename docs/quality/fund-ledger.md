# 独立资金台账与凭证核对

本地开发版，基于独立采集和决议治理。保留 v2.45.0 与 API v1 r2。正式账目仍按现行程序维护。新模块供离线复核，未替换现有资金页、MCP、扩展、历史金额或普通任务。

## 业务规则

| 项目 | 口径 |
|---|---|
| 项目和轮次 | 按 Talk 主题和已有资助轮归并规则定位。标题、金额、短地址、缺编号页面或同号哈希都不能单独决定归属。不同轮次不可直接抵扣。 |
| 批准和未匹配金额 | 以有编号、非自动的整份纪要及其摘要为依据，核对周、轮次、批准动作、预算、立项总额及重新计算出的 CKB 金额。仅对符合这些字段要求的拨款决定开放匹配。旧版缺字段、同轮重复批准、凭证争议和来源过期须人工确认。未匹配额只说明这次尚缺多少凭证，不能生成付款指令。 |
| 主钱包转项目多签 | funding 单列。多打的手续费或取整预留不增加批准额，超出部分可随余款退回主钱包。不能当作申请人已收款。 |
| 项目多签到申请人 | payout 按网络、交易、输出序号去重，要求申请人原楼、原文摘要、唯一收款地址、独立确认的钱包映射、正式批准和已核对的前序输出。一次交易允许多个不同输出，各自匹配。按收款输出原值登记，公示值单独保留。 |
| 多签退主钱包 | refund 须有符合当前登记条件的终止决定和足够的已登记入金。单纯退款要求、个人垫资、代付、多签之间调拨、跨资产与地址分期变更只能保留线索。 |
| 其他资金 | 手续费、找零按整笔交易展示一次。未认领的其他输出不计入实付。币种分开。可按已登记脚本和精度离线检查标准 16 字节代币数量。只有主网 CKB 可登记匹配，USDI、以太坊 USDT 等保留原始资产类别。 |

## 本地演练

只读冻结输入。用没有生产凭据的隔离进程执行。脚本禁止套接字及子进程，拷贝数据库和 4 个业务 JSON 到临时目录，关闭 Notion 和 MCP。不要传线上挂载目录。业务备份经过脱敏仍有内部信息，不能用于公开样例。

    python -I -B tools/rehearse_funds.py /private/frozen/state /private/inputs
    python -I -B tools/check_upgrade.py /private/frozen/state --baseline /offline/v2.45.0 --decision-baseline
    python -B tools/check_regression.py --detached
    python -B tools/check_regression.py

第一条默认只输出数量、差异和校验结果。可加 --review-copy /private/new-review 写入一个全新、空缺的私有路径，不能在源码或输入目录中。该副本使用业务备份恢复流程，不恢复登录或令牌。原始备份和导入源始终分开保留。重做时从同一冻结输入另建副本。切勿用它替换运行中的卷。

以下四类文件使用 UTF-8 JSON 数组。Notion 适配只接收本地归一化结果。独立运行仅需已复核的 local-wallets.json 和本地业务数据。测试样例见 tests/test_ledger_import.py、tests/test_ledger_proof.py、tests/test_fund_ledger.py。

| 文件 | 字段与约束 |
|---|---|
| tables.json | source_id、kind、parent_id、count。保留空表，六类为 fund_allocations、transactions、ongoing_projects、completed_projects、fund_usage、adjustments。每个项目两张明细表。 |
| rows.json | source_id、row_id、kind、parent_id、fields，可选 raw 用于摘要。项目字段含 topic_id、proposal_url、wallet 等，交易编号取 title 中的完整哈希，amount 必须保留单位。逐表检查行数、父级和重复编号。两份表格文件配套提供。 |
| link-candidates.json | 可选。page_id、hash、url，校验链接内哈希。仅作为线索。 |
| local-wallets.json | topic_id、wallet、source、source_digest、reviewer。独立复核后提供来源标识和对应的 64 位小写十六进制摘要。程序检查格式、同轮、同钱包和可用页面的冲突，来源真实性依赖复核人。缺少该文件可做历史盘点，不能登记匹配。 |

## 数据与恢复

- 首次显式导入才建立 fund_sources_v1 和 fund_events_v1。前者保存最小业务字段和摘要，后者保存有序事件和审计编号。账户信息、联系人库、签名请求和 RPC 网络访问均不需要。来源投影包含项目钱包和内部业务依据，按私有数据保管。
- 一个副本一个完整批次。来源、批次和审计同事务提交。相同资料重放不追加记录。变更的批次必须另建副本，不覆盖旧来源。演练验证中断回滚、逐表差异、重启重放、两次恢复、原备份重新复制。校验摘要和关联审计用于检测意外损坏，不能代替独立留档。
- 仅本地受信任程序可调用 fund_ledger.post 与 void。提交时复核调用者提供的独立快照摘要、主交易、前序输出、钱包和收款原楼，使用最新事件摘要进行并发校验。经确认的原始快照须在外部私有归档中保存。台账保存提取结果及摘要，不能还原原始 RPC 响应。未重建链上交易或验证签名，无法证明数据来自主网或仍在有效链上。
- 更正追加 void，原凭证与审计保留。决议版本、申请人原楼变更，后续地址调整或不可见楼层会暂停对应汇总。旧凭证不转给新地址。未确定生效楼层时保留人工复核。损坏时启动转为恢复状态，暂停业务接口、定时任务和配套启动器的 MCP。具体步骤见 decision-storage.md 与 continuity-coverage.md。
- 试运行结束可丢弃隔离副本。正式环境若已有增量，先冻结写入并保全整卷、日志和待核凭证，再核对增量并重演恢复。旧程序无法自动识别新台账，不能仅回切程序。

## 凭证台账接口（只读）

GET /api/funds/ledger?topic_id=900，单个正整数。团队沿用现有四名委员的身份及工作台角色校验。本机直连管理员可读。拒绝访客、非委员、重复参数和无效主题格式。无 HTTP 或 MCP 记账入口。响应不含原始钱包、联系方式或 Notion 正文。

| 字段 | 使用说明 |
|---|---|
| state、revision | not_imported 未导入，needs_review 待核，matched_offline 有离线匹配且未触发当前警告。均不代表项目已经结清。revision 是本批次最新事件摘要。 |
| approvals | 有可复算依据的正式决定列表。grant 是该次引用的立项总额，同轮不能相加。amount 是该次批准金额。current 标识版本是否仍有效。unmatched_ckb 是该次批准减已登记且有效的对应实付，来源过期或存疑时返回 null。 |
| matched_funding、matched_payout、matched_refund | 仅汇总当前可复核的对应输出，十进制 CKB 文本。没有匹配则为 null。不能据此推断可用余额、已批未付或历史累计总额。 |
| transactions、proofs | 交易层给出整笔手续费、找零、总输出数和已匹配的输出位置。凭证层列交易号、网络、输出序号、区块高度、方向、资产、金额和失效状态。过期凭证保留，退出本次合计。 |
| sources、historical_references、review | 同轮来源数量、原报告或公告对应的历史引用、复核原因。历史匹配标签单独展示，不能再次加入已登记付款。未归属的资料仅见离线报告。 |

接入 UI 时保留当前六入口安排。资金页可先展示来源、凭证缺口、失效和待核项。空值显示为“待核”，不要展示为零或据此产生催付。进一步切换需新鲜备份、独立的受益人及多签映射、原始输出证据、跨轮与跨币种复核、增量演练和单独上线授权。

## 实收、取整和预留

- 按主网输出保留申请人实收，不拿帖子金额覆盖。当前仅将正的非整数 CKB 参考值与相邻正整数实收（差小于 1 CKB）标作取整，保留正负差额。不对整数、不相邻金额和其他币种套用容差。正式匹配按一项批准累计判断，向下取整结清后也不能再补差。向上取整仍须满足项目总额和原始批准的已付、占用约束。
- 台账的 approvals[].paid_ckb 是已匹配实付，rounding_delta_ckb 是取整差额。取整时 unmatched_ckb 为 "0"。funding_above_grant_ckb 是有效入金超过唯一有效资助总额的部分，project_fees_ckb 只汇总有效实付或退回交易的手续费，同一交易只算一次。所有 CKB 金额用十进制文本，null 表示缺依据。
- 历史上的 USDI → USDT → CKB 为委员会说明。当前按 CKB 管理，用原币种追溯旧账。未逐笔证明的兑换不补汇率、不生成交易、不把历史余额强制置零。代币所在 Cell 的 CKB 容量与发给申请人的代币量分开。

## 历史复核输入与边界

不需要 Notion 连接。将以下两个本地 JSON 对象成对放在演练输入目录中。可与前述表格合用。仅盘点原始快照时也可以单独运行第一条命令。不要提交任何真实输入、结果或恢复副本。

    python -IB tools/reconcile_history.py /private/inputs/capture.json
    python -IB tools/reconcile_history.py /private/inputs/capture.json --registry /private/inputs/registry.json
    python -IB tools/rehearse_funds.py /private/frozen/state /private/inputs --review-copy /private/new-review

前两条返回 0 表示未触发所检查的项目，1 表示有待核项，2 表示输入不可用。第三条在隔离副本上加入跟踪状态和决议检查。测试入口为 tests/test_history_reconciliation.py、test_fund_registry.py、test_fund_review.py、test_fund_review_http.py，均纳入全量和独立运行回归。

| 对象 | 含义 |
|---|---|
| capture.json | spark.ckb-history.v1。treasury 为主钱包，wallets 为项目钱包，recipients 为已知收款地址。transactions、previous_outputs 和 observations 用于核对前序输出、手续费、找零、代币、未花费输出及余额。claims 为首款证据，此格式仅接受单一输入花费入金第 0 号输出且收款在第 0 号输出的模式。references 可选，逐条比对历史资料。 |
| registry.json | projects 登记 topic_id、wallet 和可选 grant_shannons。可选 recipients 登记 address 及生效区间 from_block 和 to_block，双端包含，结束可为 null。可选 advances 标识垫付人 address、tx_hash、index。三类均要求字符串 topic_id、source、source_digest 和 reviewer。摘要为 64 位小写十六进制，真实性依赖独立复核。 |
| 归属限制 | 同轮只对应一个项目钱包，收款有效期不重叠。未确认归属的外部输出、外部入金和垫付分开。复核登记不授予正式匹配权限，与 local-wallets.json 冲突时终止导入。快照的内部一致性不能证明覆盖全部网络和历史交易。 |

## 复核接口（委员会内部）

与只读台账使用同一身份范围。此接口允许追加复核意见，不能记账、发起转账、修改决议或改变旧任务。样例见 [完整合成数据](fund-review-example.json)，依次提供未导入、就绪、请求、回执及重载后的响应。示例 ID 仅适合模拟请求。

- GET /api/funds/reviews 返回整批，包含无法归属项目的事项。可加唯一的 ?topic_id=1 筛选同轮项目和事项。counts 按筛选结果统计，batch 和 revision 仍属于整批。state 为 not_imported 或 ready。后者仅表示有资料。batch.max_block 是样本中最高交易区块，不能当成当前链高。
- projects 按主题编号索引。paid 为可归属的多签直付，advances 为外部垫付，unassigned 为未归属转出。funding、refund、external_deposits、change 分列。reserve_ckb 是累计入金超出总额部分，balance_ckb 是快照容量，均非可追加支付的额度。first_payment 为可选首款对照，已含于 paid。不要把这里的合计再加到台账中。policy.posting_allowed 固定为 false。
- issues 按 issue_id 识别，保留原始 detail 和追加的 history。全局项 topic_id 可为空。缺历史索引、同周同轮重复决议、同一交易被多次引用、同区块相同收款与金额、超过总额、结项仍有余额和高额手续费等只提示核查。手续费预警默认单笔达到 1 CKB，可在输入指定正整数 fee_warning_shannons。未命中不保证没有重复或缺失。
- POST /api/funds/reviews 不带查询参数，使用现有会话、X-CSRF-Token 和 application/json。仅提交 revision、issue_id、action、reason 及可选 evidence。版本与编号取自 GET。理由必填，confirm 和 supplement 还要求依据，每栏最多 500 字符。身份由服务端决定。open 可 confirm 或 dispute，confirmed、disputed 须先 reopen 才能改判，supplement 不改状态。响应为 revision、issue_id、status、posting_allowed。
- 409 表示版本或状态冲突。保留输入，重读并请人确认，不自动重试。400 / 415 检查格式，401 / 403 检查会话、身份与 CSRF，503 暂停复核并核查备份。旧版本缺少路由时隐藏增强功能。原因、依据和外部引用按纯文本展示，勿放入公共视图。

## 追加历史依据和增量核对

在本地分别准备前后两个完整目录。每个目录都需要 capture.json 和 registry.json。dispositions.json 与 receipts.json 可选，不能把上一批已经核过的记录从下一批抽走。核对使用本地文件，不访问区块浏览器、钱包、Notion 或运行中数据库。输出包含地址和内部复核编号，不应公开。

    python -IB tools/check_fund_increment.py /private/before /private/after
    python -IB tools/rehearse_funds.py /private/frozen/state /private/after --review-copy /private/review-next

两条命令分工不同。第一条比较完整快照、登记、处置依据和外部执行凭证。第二条使用冻结的业务数据，补充项目状态和决议检查，验证隔离导入、重启、回滚和恢复。只用旧版 reconcile_history.py 检查链上原始资料时，不会读取新增的两个可选文件。现有业务库不做原地追加或覆盖。

| 增量结果 | 判断和后续处理 |
|---|---|
| unchanged | 未找到实质增量。原始列表重排可使文件内容摘要变化。 |
| advanced | 增加的交易均高于旧样本最大区块。不能据此证明当前链高或中间区块已全部覆盖。 |
| backfill / mixed | 有旧区间补录。mixed 还包含更高区块的交易。不能把补录算作本期支出。 |
| evidence_only | 只增补身份、说明、引用或回执。没有新增链上交易。 |

- 第一条命令退出 0 表示未变且无提示。1 表示有变化或仍有待核事项，应读报告。2 表示证据不兼容或输入无效，不输出部分结论。删除旧交易、篡改旧输入输出或凭证、缺少前序输出、重复认领和钱包快照不一致都会阻断核对。
- chain.wallet_changes 给出交易记录有变化的钱包。capacity_delta_ckb 包括代币占用容量，新增钱包原值未知时差额为 null。changed_projects 列出项目变动字段。alerts 分开给出 remaining、appeared、no_longer_flagged。某提示消失仅说明检测结果变了，不能据此认定委员已确认。
- 保留旧副本、来源和审计。新批次有自己的 revision 和 issue_id，确认记录不跨批自动迁移。历史更正若需要删除或替换旧证据，应另建独立基线再人工核对。不能用新批次替换运行中的数据卷。

### 历史依据

dispositions.json 为对象，schema 固定为 spark.fund-dispositions.v1，items 为数组。每条必须有 kind、topic_id、tx_hash、index、block、asset、amount、source、source_digest、reviewer。区块和输出序号使用整数，amount 使用与该输出一致的规范十进制文本。来源由操作者独立核实。全批不允许同一输出被重复处置。没有全局豁免。

| kind | 额外字段 | 对复核的影响 |
|---|---|---|
| chain_payout | recipient | 需匹配本轮多签、区块有效期内的收款地址和同位置、同金额的历史凭证。实收已在 paid 中，仅追加事实说明，不重复计入。不回写公示。 |
| committee_handled | recipient、handler | 仅限有明确转出记录、未被收款凭证或申请人地址认领的历史 USDI。原始转出仍保留。经办人归属来自委员会说明，不能由此推断损耗、退款或兑换。 |
| recorded_excess | grant_ckb、basis | basis 是当时所有适用 CKB 输出组成的数组，每项仅有 tx_hash、index。按区块、交易号和输出序号重算多签直付和垫付，入口绑定首次超额输出。集合不同则 current 为 false，当前告警仍保留。历史差额不生成应收或追加授权。 |

导入后，委员可在 GET /api/funds/reviews 的 projects[主题编号].historical_facts 查看事实，缺少该字段按空数组处理。batch.historical_facts 为说明条数，batch.archived_alerts 为由说明直接归档的提示数，两者不可相加。不要把说明中的金额再加进 paid。前一批资料没有这些字段仍能读取。

### 外部执行回执

付款由外部执行，工作台只校验回传的证据。policy.payment_execution 为 external，payment_authorized 与 posting_allowed 均为 false。未开通付款、签名、转账、外部账号或代付写接口。

- receipts.json 为对象，schema 固定为 spark.execution-receipts.v1，items 为累计的完整回执数组。每条包含 receipt_id、topic_id、tx_hash、index、recipient、amount_ckb、source、source_digest、reviewer。receipt_id 为 1 至 64 个英数字、点、下划线或连字符，首位为英数字，忽略大小写去重。amount_ckb 是精确实收，最多 8 位小数，不能用公示金额替代。
- 本项目多签出款无需额外字段。实际出款方是独立地址时，另需 payer、payer_source、payer_source_digest，须有独立于回执的出款人证明。个人垫付、找零、其他项目多签、主钱包、跨项目地址归属不明确、输出重复、金额不符或收款地址失效均拒绝。地址所属人和执行授权需在工作台外核实。
- execution_outputs[].state 为 output_verified 仅表明该笔输出吻合。批次只固定回执的数量和摘要，不计入申请人实付，不新增付款状态，也不抵消其他警告。原始完整回执需在私有目录留存。

可运行 tests/test_fund_dispositions.py、test_fund_delta.py、test_fund_increment.py、test_execution_receipts.py 中的合成样例。这四个模块也加入了关闭 Notion 后的回归测试。
