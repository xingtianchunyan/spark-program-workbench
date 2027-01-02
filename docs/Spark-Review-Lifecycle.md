# Spark Program 工作台 · 提案全生命周期与委员协作开发规范

<a name="current"></a>

[业务规则](spec/review-rules.md)　·　[接口契约](spec/review-api.md)　·　[核稿手册](runbooks/draft-review.md)　·　[验收矩阵](acceptance/review-matrix.md)　·　[如何维护](#maintenance)　·　[查历史](#archive)

**先找这次要做的事。** 同一楼里的验收、请款、提问可以属于三个事项。查决定前先对齐项目、评审期、事项和材料版本。遇到不同说法，规则看现行章节，实际能力按对应分支和证据判断，发布状态查部署或商店记录。

<a name="behavior"></a>
<a name="principles"></a>

| 想解决的问题 | 先看哪里 | 怎样确认 |
| --- | --- | --- |
| 结项申请出现后，之前的提醒更新算哪一轮 | [意见与材料变化](spec/review-rules.md#votes) | [按事项重查本人意见](spec/review-api.md#api-opinions)，保留历史意见 |
| 都显示拒绝 3 票，为什么只有一组有决议 | [CellCat 三组对照](spec/review-rules.md#vote-summary) | [区分留言、确认和撤票](spec/review-rules.md#carry)，再看纪要 |
| 首页显示已有一票，是不是我投的 | [Tranfr 三人不同缺项](spec/review-rules.md#inbox) | [按本人权限读明细](spec/review-api.md#api-focus) |
| 会议取消后，补评和新一周如何并存 | [结期时刻与两期重叠](spec/review-rules.md#period) | [日程、版本和待办](spec/review-api.md#api-calendar) |
| 跨周没有面板，能否判定没有新材料 | [四种显示结果](spec/review-rules.md#compare-week) | [整帖请求](spec/review-api.md#api-thread)与[引用版本](spec/review-api.md#references-api) |
| 先看草稿会不会覆盖原文 | [四种保存路径与样例请求](spec/review-api.md#draft-api) | [保存与读回](runbooks/draft-review.md#review-page) |
| 草稿能否直接发，拨款是否已付 | [五步核稿](runbooks/draft-review.md#drafts) | 区分[实际支付和批准](spec/review-rules.md#lifecycle)，回到原意见逐项比对 |

<a name="index"></a>
<a name="builds"></a>
<a name="open-items"></a>

## 哪些地方还要留意

下列短号是各端最后登记的核对基线。每个编号指向该事项最近一次的证据，可能早于分支基线。只改文档时保留原功能提交。查看[全部验收项及其余缺口](acceptance/review-matrix.md)或[本次隔离复核](verification/review-verification-log.md)。

<!-- review-summary:start -->

main [98c41ff](https://github.com/xingtianchunyan/spark-program-workbench/commit/98c41ffc1a994e43cf1e88b23f2d5f2f93e2d0ff)　·　railway-pilot [2fd261a](https://github.com/xingtianchunyan/spark-program-workbench/commit/2fd261a969d71920e612d79c9a32db2355ea71b5)　·　review-extension [dd2854e](https://github.com/xingtianchunyan/spark-program-workbench/commit/dd2854eeb7fce81c4bae4b70ceda3625268dd4c8)

| 需优先核对的事项 | 适用分支 | 最近记录 |
| --- | --- | --- |
| [D-02](acceptance/review-matrix.md#c-d-02) | main | 可在服务端预览，网页无生成前检查按钮。编辑器能先生成候选，队列再生成会更新原 ID。 |
| [D-03](acceptance/review-matrix.md#c-d-03) | main | 三条刻意写反的模拟回复仍能保存和读回，未新增针对反向含义的警告。发帖前逐条比对原意见。 |
| [D-04](acceptance/review-matrix.md#c-d-04) | main | 连续编号缺项可拦截，自然段仍可能漏写。重建意见还可能弱化 Tranfr 的前端要求或丢失 MeterNet 的比例。 |
| [D-06](acceptance/review-matrix.md#c-d-06) | main | 会议详情的“本周继续”漏传 confirm_carried，原批次返回 409，旧票不变。 |
| [D-07](acceptance/review-matrix.md#c-d-07) | main | 首页按项目提醒，个人缺项要另读明细。阅读器初次可选中首个必填独立项，未检查它是否唯一。 |
| [T44](acceptance/review-matrix.md#c-t44) | main | 迁移、升级、中断恢复与退回缺少同批完整记录，T43 的增量核对不能替代。 |

<!-- review-summary:end -->

<a name="collaboration"></a>

## 前后端怎么配合

**用现有 PR 或讨论交接一次。** 先说用户现在能做什么，再说另一端有没有影响，最后附上实测和没测的范围。标题或提交链接已有的内容无需重抄。只改样式且没有接口影响，写明影响范围即可。共同调整规则时，先把分歧和正反例放到相关章节讨论。

[阅读器联合验收 T29–T34](acceptance/review-matrix.md#tests-29) · [待办、定位与余额](spec/review-api.md#api-focus) · [原始界面对接背景 §14.7](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-7)

**后端给 UI/UX 的例子**　[单帖替换候选的隔离复验](verification/review-verification-log.md#candidate)

> 这次补齐了单帖替换候选的接口说明。现有编辑器已经传齐字段，页面无需配合修改。用同一份草稿试过，漏掉手动目标标记返回 400，传齐返回候选，两次原稿都没变。实际按钮到确认保存这段仍需网页联调。

**UI/UX 给后端的例子**　以沿用票为例，下面演示如何描述问题。

> 希望“只补留言”保留来源周，“本周继续”明确计入本周。可以用 CellCat 同一份材料分别点两个动作，对照实际请求、本人保存结果、另一位委员读回和纪要。若页面收到 409，先保留输入，区分确认标记缺失与材料过期。

| 变化发生在哪里 | 有用的信息 | 另一端如何核对 |
| --- | --- | --- |
| 后端改字段或行为 | 请求、响应、缺省值、冲突条件和旧客户端兼容性 | 对照实际按钮发出的参数，核对失败时输入是否保留 |
| 页面改入口或请求 | 用户动作、预期结果、最小复现及脱敏请求 | 查权限、计算、保存与跨身份读回。数据不足时明确缺哪一项 |
| 双方观察不一致 | 对齐同一主题、楼层、评审周、身份、版本和提交 | 在原讨论留下差异和复验结果。接口、组件、真实按钮、跨端各说到测过的那一步 |

**分工不改变业务权限。** UI/UX 负责交互和页面，后端负责数据、接口、权限和一致性。正式权限与计票规则变动遵循[委员会决定](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18)。付款须有正式依据。技术验收完成可以继续保留发布待定，合入 `main` 不触发上线、送审、发帖、付款或历史替换。

优先核对 UI/UX 变更能否在生产对应基线上单独验证，无需捎带未批准的其他功能。同步生产和扩展送审各按[仓库协作约定](../AGENTS.md)另行授权。T44 仅验证迁移、升级、恢复与退回。历史覆盖、退出 Notion 或启动后续阶段仍要核对[前置条件](spec/review-rules.md#data-boundary)并另行决定。

<a name="maintenance"></a>

## 下次升级改哪里

| 这次改了什么 | 维护位置 |
| --- | --- |
| 业务含义、接口或核稿步骤 | 在顶部对应文件原位改写规则，其他文件按稳定锚点引用。不要并排堆叠新旧说法 |
| 某一端有新的验证结果，或撤回一项功能 | 在 `docs/acceptance/runs/` 增加一份[批次记录](verification/review-verification-log.md#how)，同批可记多项。同一编号、同一分支的新记录生效，其他端保持原结论 |
| 测试文件更名或新增验收项 | 修改[目录](acceptance/review-status.json)中的 `paths`。新项使用下一空闲编号，填标题、路径和空的 `initial`，同时提交首份记录。原编号不可改义 |
| 纠正过去的判断 | 在新记录写明纠正依据。保留上批结论、样本和失败记录，原始快照不回写 |

在仓库根目录执行以下命令。第一条生成入口摘要和矩阵，第二条只检查，第三条验证检查器本身。

```sh
python tools/review_docs.py --write
python tools/review_docs.py
python -m unittest discover -s tests -p test_review_docs.py
```

两人并行时先合并原始记录，生成文件冲突直接重新生成。若入口正文也变了，先保留双方的手写段落。两份记录涉及同一分支同一编号时，先核对证据和先后顺序，必要时追加一份整合结论。合并人在原 PR 复核受影响的分支、旧入口和实际可见结果，无需再填看板。

检查能发现路径和锚点失效、漏生成、缺失验收材料和历史改写。对事实真伪及自然语言相互矛盾仍需人工判断。交付前从入口、矩阵和实际页面各查一次同一问题。若只验证了接口，明确指出页面待验。未公开评审原文、私有明细、完整提示和密钥不进仓库。

**交接时按改动挑一个反例。** 若撤回按钮，确认接口是否仍可调用。若显示拒绝三票，确认纪要是否实际形成。若生成候选，去掉手动目标标记后应拒绝请求，原稿须保持不变。用相同材料只改变一个条件，记录在哪一层开始出现差异。

<a name="verify"></a>
<a name="archive"></a>

## 回看旧决定

[本次复核与复验命令](verification/review-verification-log.md) · [旧版完整快照](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md) · [原提交中的原文](https://github.com/xingtianchunyan/spark-program-workbench/blob/4e4ccb3f02a3d3bf2b68a26157c248087552657f/docs/Spark-Review-Lifecycle.md)

旧版的第 1–8 节记录起点和初始目标，第 9–22 节记录实现、纠偏与验证。历史中“当前”“已上线”只适用于该批。查阅[原架构](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-3)、[六入口](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-5)、[阶段顺序](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-6)或[历史资金核对](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15)。

<details>
<summary>旧链接索引 · 原有 80 个锚点继续可用</summary>

- <a name="drafts"></a>[草稿生成与人工核稿](runbooks/draft-review.md#drafts)
- <a name="draft-api"></a>[联调时怎样确认保存结果](spec/review-api.md#draft-api)
- <a name="clarification"></a>[补件起草的检查范围](runbooks/draft-review.md#clarification)
- <a name="inbox"></a>[首页提醒能定位到哪一步](spec/review-rules.md#inbox)
- <a name="carry"></a>[跨周保留旧票、补留言和重新表态](spec/review-rules.md#carry)
- <a name="period"></a>[评审材料变更与取消会议后的结期](spec/review-rules.md#period)
- <a name="compare-week"></a>[跨周对照如何判读](spec/review-rules.md#compare-week)
- <a name="references"></a>[结构化引用与兼容复验](spec/review-rules.md#references)
- <a name="draft-checks"></a>[草稿专项验收](acceptance/review-matrix.md#named-specials)
- <a name="semantic-check"></a>[语义反例与人工判定](acceptance/review-matrix.md#c-d-03)
- <a name="tests-01"></a>[T01–T13 · 评审与多端](acceptance/review-matrix.md#tests-01)
- <a name="tests-14"></a>[T14–T28 · 资料、资金与待办](acceptance/review-matrix.md#tests-14)
- <a name="tests-29"></a>[T29–T34 · 阅读器联合验收](acceptance/review-matrix.md#tests-29)
- <a name="tests-35"></a>[T35–T44 · 历史资料与增量处理](acceptance/review-matrix.md#tests-35)
- <a name="tests-45"></a>[T45–T52 · 评审接口与版本对照](acceptance/review-matrix.md#tests-45)
- <a name="draft-replay-20270102"></a>[2027-01-02　草稿后端精简与公开回帖回归](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#draft-replay-20270102)
- <a name="template-counts"></a>[历史模板计数与口径](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#template-counts)
- <a name="public-sample"></a>[公开回帖逐项回放](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#public-sample)
- <a name="writing-evidence"></a>[固定回放、独立试写和核稿差异](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#writing-evidence)
- <a name="replay-steps"></a>[怎样复验公开样本](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#replay-steps)
- <a name="alignment-20270102"></a>[2027-01-02 文档对齐复核](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#alignment-20270102)
- <a name="verification-20270101"></a>[2027-01-01 文档整理时的定向复验](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#verification-20270101)
- <a name="verify-references"></a>[旧版本的引用接口复验](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#verify-references)
- <a name="sec-1"></a>[1. 起点与必须解决的问题](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-1)
- <a name="sec-2"></a>[2. 三项已确认的业务规则](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-2)
- <a name="sec-2-1"></a>[2.1 何时结束本期](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-2-1)
- <a name="sec-3"></a>[3. 业务架构与数据边界](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-3)
- <a name="sec-4"></a>[4. 多端联动](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-4)
- <a name="sec-5"></a>[5. 六入口与协作影响](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-5)
- <a name="sec-6"></a>[6. 严格执行的开发顺序](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-6)
- <a name="sec-7"></a>[7. 验收矩阵](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-7)
- <a name="sec-8"></a>[8. 发布边界和变更约定](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-8)
- <a name="sec-9"></a>[9. 实施记录](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-9)
- <a name="sec-10"></a>[10. 第三、四阶段实施约定 · 2026-12-29](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-10)
- <a name="sec-11"></a>[11. 第五阶段前的必要补充 · 2026-12-29](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-11)
- <a name="sec-11-5"></a>[11.5 实施结果与后续接口约束](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-11-5)
- <a name="sec-12"></a>[12. 第五阶段暂停期间的公共数据基础 · 2026-12-30](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12)
- <a name="sec-12-5"></a>[12.5 本批验证与未完成事项](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)
- <a name="sec-13"></a>[13. 第五阶段前置 · 委员评审接口与待办修正（2026-12-30）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13)
- <a name="sec-13-1"></a>[13.1 T25 · 多事项待办](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-1)
- <a name="sec-13-6"></a>[13.6 本批实施和验收记录](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-6)
- <a name="sec-14"></a>[14. 会议内对照评审 · 开发计划（2026-12-30 讨论稿）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14)
- <a name="sec-14-2"></a>[14.2 从原处展开，评完回到原处](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-2)
- <a name="sec-14-4"></a>[14.4 中栏如何看材料、看变化、回原帖](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-4)
- <a name="sec-14-7"></a>[14.7 接口复用与需要补齐的两处能力](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-7)
- <a name="sec-14-8"></a>[14.8 开发顺序与协作安排](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-8)
- <a name="sec-14-9"></a>[14.9 联合验收与交付边界](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-9)
- <a name="sec-15"></a>[15. 统一公开资料采集、业务关联与差异核对 · 2026-12-30](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15)
- <a name="sec-15-3"></a>[15.3 五阶段与 T 编号](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-3)
- <a name="sec-15-8-1"></a>[15.8.1 第一阶段 T35、T36 · 2026-12-30](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-1)
- <a name="sec-15-8-2"></a>[15.8.2 第二阶段 T37 至 T39 · 2026-12-30](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-2)
- <a name="sec-15-8-3"></a>[15.8.3 第三阶段 T40 至 T42 · 实施与验收](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-3)
- <a name="sec-15-8-4"></a>[15.8.4 第四阶段 T43 · 可恢复增量与业务核对](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-4)
- <a name="sec-16"></a>[16. 委员留言、换周比较与材料更新 · 2026-12-31](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-16)
- <a name="sec-16-2"></a>[16.2 第一步 · 留言不代替本人确认（P0）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-16-2)
- <a name="sec-16-5"></a>[16.5 验收与交付](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-16-5)
- <a name="sec-16-6"></a>[16.6 评审界面联调约定](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-16-6)
- <a name="sec-17"></a>[17. 委员评审专项升级（候选，2026-12-31）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-17)
- <a name="sec-17-9"></a>[17.9 实际发布及独立事项留言热修复](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-17-9)
- <a name="sec-18"></a>[18. PR2 对照阅读协作与后端开发计划（2026-12-31）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18)
- <a name="sec-18-2"></a>[18.2 T45、T46 · 发布前兼容核对（P0）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-2)
- <a name="sec-18-8"></a>[18.8 实施记录和复验入口](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)
- <a name="sec-19"></a>[19. CellCat 专项 · 历史意见参与起草与材料核对（2027-01-01）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-19)
- <a name="sec-20"></a>[20. 文本 AI 服务与周纪要起草可靠性（2027-01-01）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-20)
- <a name="sec-21"></a>[21. 让模型直接根据本轮意见写回复（2027-01-01）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-21)
- <a name="sec-21-4"></a>[21.4 验收和协作](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-21-4)
- <a name="sec-21-5"></a>[21.5 本次实施与复验记录](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-21-5)
- <a name="sec-22"></a>[22. 补件核稿、材料变化和跨周留言的后端约束（2027-01-01）](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-22)
- <a name="sec-22-2"></a>[22.2 业务规则与验收条件](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-22-2)
- <a name="sec-22-3"></a>[22.3 无需后端改动的界面事项](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-22-3)
- <a name="sec-22-5"></a>[22.5 实施记录与对接边界](archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-22-5)

</details>
