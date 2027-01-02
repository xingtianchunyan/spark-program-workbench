# 评审验收记录

[回到入口](../Spark-Review-Lifecycle.md) · [如何更新](../Spark-Review-Lifecycle.md#maintenance) · [基线复核](../verification/review-verification-log.md)

本页自动生成。每项按分支读取最近一次记录。**历史有据**只指原批次留有相应记录，核对范围见链接。**限定通过**只覆盖所列正反例。部分覆盖、已复现缺陷和待验证均列出下一步。历史批次不随分支头自动升级。技术结果不授予上线、付款、计票变更或替换历史的权限。

复验文件指向现行代码，历史样本及原命令请从对应批次读取。

<a name="named-specials"></a>
## 草稿、表态与个人待办

<a name="c-d-01"></a>
### D-01　公开回复入队与规则暂停

- **main · 历史有据**　历史公开回放 44 条入队、6 条暂停。只统计规则结果，发帖质量另核。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#draft-replay-20270102)

复验　[test_spark_public_replies](../../tests/test_spark_public_replies.py)

<a name="c-d-02"></a>
### D-02　生成前检查与候选替换

- **main · 历史有据**　可在服务端预览，网页无生成前检查按钮。编辑器能先生成候选，队列再生成会更新原 ID。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#draft-api)
- **railway-pilot · 待验证**　该基线未引入 #191 的生成前检查。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#builds)
  - 还需验证　切换前在目标提交验证参数及无写入行为。

[核对候选、再生成与重试的隔离结果](../verification/review-verification-log.md#candidate)

复验　[test_draft_generation](../../tests/test_draft_generation.py) · [test_draft_destination](../../tests/test_draft_destination.py) · [test_completion_picker](../../tests/test_completion_picker.py) · [test_payment_edits](../../tests/test_payment_edits.py)

<a name="c-d-03"></a>
### D-03　草稿语义保真：方向反转要求须被明确检出

- **main · 已复现缺陷**　三条刻意写反的模拟回复仍能保存和读回，未新增针对反向含义的警告。发帖前逐条比对原意见。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#semantic-check)
  - 还需验证　同源正例仍可入队，反例逐条业务拒绝或明确指出反向要求。排除鉴权、冲突和服务故障。

复验　[test_spark_public_replies](../../tests/test_spark_public_replies.py) · [test_review_basis](../../tests/test_review_basis.py)

<a name="c-d-04"></a>
### D-04　输入重建保真与自然段漏项/限定条件缺失拦截

- **main · 部分覆盖**　连续编号缺项可拦截，自然段仍可能漏写。重建意见还可能弱化 Tranfr 的前端要求或丢失 MeterNet 的比例。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#writing-evidence)
  - 还需验证　分别比对原意见、组装输入、候选与保存结果，验证动作、比例和限定条件。

复验　[test_clarification_coverage](../../tests/test_clarification_coverage.py) · [test_deferred_funds](../../tests/test_deferred_funds.py) · [test_review_basis](../../tests/test_review_basis.py)

<a name="c-d-05"></a>
### D-05　核稿时可追溯的来源与模型输入

- **main · 部分覆盖**　实际调用模型时生成响应可见写作输入，固定通知可能只返回说明。事后依据已存来源核稿，不能靠重算还原当时全文。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#draft-api)
  - 还需验证　核对旧稿的实际依据与页面提示。若另议全文留存，先明确访问、删除和旧稿兼容边界。

复验　[test_draft_generation](../../tests/test_draft_generation.py)

<a name="c-d-06"></a>
### D-06　沿用票的主动确认与仅留言

- **main · 已复现缺陷**　会议详情的“本周继续”漏传 confirm_carried，原批次返回 409，旧票不变。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#carry)
  - 还需验证　从实际按钮核对请求、本人及他人读回和纪要。阅读器、独立事项另验。
- **railway-pilot · 历史有据**　会议详情网页已有显式确认标记，历史按钮回放成功。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#carry)
- **review-extension · 部分覆盖**　旧侧栏可能随留言带回预选值。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#carry)
  - 还需验证　区分留言、确认、改投和撤票。实测后台重连与保存后读回。

复验　[test_ballot_provenance](../../tests/test_ballot_provenance.py) · [test_matter_note_integration](../../tests/test_matter_note_integration.py)

<a name="c-d-07"></a>
### D-07　首页本人缺项提示与阅读器首次定位

- **main · 部分覆盖**　首页按项目提醒，个人缺项要另读明细。阅读器初次可选中首个必填独立项，未检查它是否唯一。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#inbox)
  - 还需验证　源码限主项可选或无需复核的日常跟进，语音或未提交时不自动选。实测三人缺项、切换账号、多项并存和人工选择。

复验　[test_committee_tasks](../../tests/test_committee_tasks.py) · [test_review_thread](../../tests/test_review_thread.py) · [review_reader](../../spark_web/static/review_reader.js) · [test_review_focus](../../tests/test_review_focus.py)

<a name="tests-01"></a>
## 评审与多端

<a name="c-t01"></a>
### T01　CellCat 第 23 楼纠错，原意见可见，不转投

- **main · 历史有据**　历史意见起草另验，勿把读到的旧意见重新计票。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-9)

复验　[test_cellcat_replay](../../tests/test_cellcat_replay.py) · [test_history_drafts](../../tests/test_history_drafts.py)

<a name="c-t02"></a>
### T02　两人基于旧材料，一人基于新材料

- **main · 历史有据**　三份可见，两人待复核，一票有效　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-9)

复验　[test_cellcat_replay](../../tests/test_cellcat_replay.py) · [test_week_material_baseline](../../tests/test_week_material_baseline.py)

<a name="c-t03"></a>
### T03　单纯致谢不重启评审

- **main · 历史有据**　保留真实原楼　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-7)

复验　[test_cellcat_replay](../../tests/test_cellcat_replay.py) · [test_matters_replay](../../tests/test_matters_replay.py)

<a name="c-t04"></a>
### T04　同楼编辑未加楼，按影响范围复核

- **main · 历史有据**　另测金额用途与分句　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#period)

复验　[test_delivery_impact](../../tests/test_delivery_impact.py)

<a name="c-t05"></a>
### T05　同楼验收和拨款互不消除

- **main · 历史有据**　先验收、先拨款两种顺序均需覆盖　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-6)

复验　[test_matters_replay](../../tests/test_matters_replay.py)

<a name="c-t06"></a>
### T06　取消会议后继续异步评审

- **main · 历史有据**　取消与结束分开　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#period)

复验　[test_review_deadlines](../../tests/test_review_deadlines.py)

<a name="c-t07"></a>
### T07　补评跨周，新旧两期并存

- **main · 历史有据**　区分材料周和评审归属　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-9)

复验　[test_review_deadlines](../../tests/test_review_deadlines.py)

<a name="c-t08"></a>
### T08　提前结束前预览，变化后重核，保留未决项

- **main · 历史有据**　检查日程及待办版本　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-9)

复验　[test_review_deadlines](../../tests/test_review_deadlines.py)

<a name="c-t09"></a>
### T09　到期重启补执行，重复调度只结束一次

- **main · 部分覆盖**　旧取消无自动标记时仍计算截止。相邻周可自动结束，更早记录跳过调度补结，过期仍拒写。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#period)
  - 还需验证　实测进程重启与长时间休眠唤醒后的补执行和去重。
- **railway-pilot · 历史有据**　历史取消记录缺少自动结期标记时保留手动结期。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#period)

复验　[test_review_deadlines](../../tests/test_review_deadlines.py)

<a name="c-t10"></a>
### T10　旧标签页、版本变化及换账号不能覆盖意见

- **main · 历史有据**　旧标签页或身份变化后不能沿用原意见版本。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#carry)

复验　[test_ballot_provenance](../../tests/test_ballot_provenance.py)

<a name="c-t11"></a>
### T11　主持人跟随和本人独立浏览不抢占

- **review-extension · 部分覆盖**　消息桥仅模拟，未覆盖原生多窗口。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-10)
  - 还需验证　实机切换主持与跟随，独立阅读位置不被抢占。

复验　[test_review_focus](../../tests/test_review_focus.py)

<a name="c-t12"></a>
### T12　双域名、多窗、浮窗重连，保护未提交输入

- **review-extension · 部分覆盖**　已覆盖隔离联调。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-10)
  - 还需验证　实机验证 MV3 后台重连、双域授权及多窗未提交输入。

复验　[test_review_window](../../tests/test_review_window.py) · [test_talk_follow](../../tests/test_talk_follow.py)

<a name="c-t13"></a>
### T13　升级、主档案关联、恢复，保留原始记录

- **main · 历史有据**　未归属项单列，完整迁移另验 T44　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-10)

复验　[test_backup_recovery](../../tests/test_backup_recovery.py) · [test_upgrade_guard](../../tests/test_upgrade_guard.py) · [check_upgrade](../../tools/check_upgrade.py)

<a name="tests-14"></a>
## 资料、资金与待办

<a name="c-t14"></a>
### T14　按帖子 ID 查漏，区分跳号与缺件

- **main · 历史有据**　单项目采集失败要可定位　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-11-5)

复验　[test_forum_intake](../../tests/test_forum_intake.py)

<a name="c-t15"></a>
### T15　对照跟踪、看板及正式终态

- **main · 历史有据**　保留来源冲突　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-11-5)

复验　[test_stage_consistency](../../tests/test_stage_consistency.py)

<a name="c-t16"></a>
### T16　同一资助轮不重复汇总，金额分口径

- **main · 历史有据**　未核实金额不能当零　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-11-5)

复验　[test_funds_summary](../../tests/test_funds_summary.py)

<a name="c-t17"></a>
### T17　校验源副本、全量离线对账与恢复

- **main · 部分覆盖**　历史明细仍有单边付款依据。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-11-5)
  - 还需验证　逐笔对账并重跑私有报告，核对源副本摘要。

复验　[test_history_coverage](../../tests/test_history_coverage.py) · [check_history_coverage](../../tools/check_history_coverage.py)

<a name="c-t18"></a>
### T18　原件、修订、损坏、重试、离线恢复

- **main · 历史有据**　原件与私有报告隔离　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)

复验　[test_source_archive](../../tests/test_source_archive.py) · [check_public_sources](../../tools/check_public_sources.py)

<a name="c-t19"></a>
### T19　全论坛发现、分页终点、与旧清单差集

- **main · 历史有据**　332 个候选，331 个可读　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)

复验　[test_source_talk](../../tests/test_source_talk.py) · [check_public_sources](../../tools/check_public_sources.py)

<a name="c-t20"></a>
### T20　按材料类别核验正文版本及附件

- **main · 历史有据**　可取得与语义确认分开　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)

复验　[test_source_facts](../../tests/test_source_facts.py) · [check_public_sources](../../tools/check_public_sources.py)

<a name="c-t21"></a>
### T21　钱包流水独立重建，按资产和上界核验

- **main · 历史有据**　回流、找零不算实付　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)

复验　[test_source_chain](../../tests/test_source_chain.py) · [test_source_payments](../../tests/test_source_payments.py)

<a name="c-t22"></a>
### T22　公开来源与历史副本双向逐项对照

- **main · 历史有据**　保留遗漏、候选和冲突　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)

复验　[test_source_compare](../../tests/test_source_compare.py)

<a name="c-t23"></a>
### T23　私有报告可重跑，分母和未覆盖项可追溯

- **main · 部分覆盖**　私有报告可重跑，资料和阶段差异待核实。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)
  - 还需验证　逐项保留核实与处置记录，重跑应一致。

复验　[test_source_compare](../../tests/test_source_compare.py) · [check_public_sources](../../tools/check_public_sources.py)

<a name="c-t24"></a>
### T24　四身份、升级、恢复和重复执行

- **main · 历史有据**　限当批数据与测试动作　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-12-5)

复验　[test_backup_recovery](../../tests/test_backup_recovery.py) · [test_standalone_core](../../tests/test_standalone_core.py)

<a name="c-t25"></a>
### T25　主项已齐、独立请款零票仍有待办

- **main · 历史有据**　按主项和独立事项分别判断，个人定位见 D-07。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-6)

复验　[test_committee_tasks](../../tests/test_committee_tasks.py) · [test_matters_replay](../../tests/test_matters_replay.py)

<a name="c-t26"></a>
### T26　委员只读整帖，校验分页、身份和材料

- **main · 历史有据**　首帖降级与引用另验　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-6)

复验　[test_review_thread](../../tests/test_review_thread.py)

<a name="c-t27"></a>
### T27　区分周报中的问题、请求及日常更新

- **main · 历史有据**　保留人工纠错　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-6)

复验　[test_question_marks](../../tests/test_question_marks.py)

<a name="c-t28"></a>
### T28　建议金额按独立拨款事项保存

- **main · 历史有据**　未填不表示全额，建议不触发付款　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-13-6)

复验　[test_review_suggestions](../../tests/test_review_suggestions.py) · [test_payment_advice](../../tests/test_payment_advice.py)

<a name="tests-29"></a>
## 阅读器联调

<a name="c-t29"></a>
### T29　同一批样例对齐角色、楼层、字段与缺件

- **main · 部分覆盖**　有接口样例。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-8)
  - 还需验证　两个界面对照同一批样例，核实角色、字段、楼层和缺件。

复验　[test_pr2_contract](../../tests/test_pr2_contract.py)

<a name="c-t30"></a>
### T30　原位展开、定位、阅读、跳楼并返回

- **main · 部分覆盖**　已有页面，尚缺完整操作证据。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-2)
  - 还需验证　原位展开、跳楼、返回后核对筛选、焦点和输入。

复验　[test_review_reader_ui](../../tests/test_review_reader_ui.py)

<a name="c-t31"></a>
### T31　区分原始约定、正式要求、变更与候选

- **main · 部分覆盖**　可参照 T41 的依据读取。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-3)
  - 还需验证　页面逐项回到原楼，候选不得标作正式要求。

复验　[test_review_evidence](../../tests/test_review_evidence.py)

<a name="c-t32"></a>
### T32　原位编辑、独立意见、撤回与冲突保稿

- **main · 部分覆盖**　独立留言有分项验证。主项沿用票按 D-06 分端核对。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#carry)
  - 还需验证　在会议详情和阅读器用四身份验证编辑、留言、撤回、冲突保稿。

复验　[test_ballot_provenance](../../tests/test_ballot_provenance.py) · [test_matter_note_integration](../../tests/test_matter_note_integration.py)

<a name="c-t33"></a>
### T33　引用随本人意见保存、更新、删除

- **main · 部分覆盖**　T42 有接口验证。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#references)
  - 还需验证　阅读器新增、更新、显式清空后读回，跨人和跨事项拒写。

复验　[test_review_references](../../tests/test_review_references.py)

<a name="c-t34"></a>
### T34　扩大场景、窄屏、跟随、无扩展及退回

- **main · 部分覆盖**　分项验证未覆盖完整联调矩阵。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-14-9)
  - 还需验证　按 §14.9 联测窄屏、扩大场景、跟随、无扩展及退回。

复验　[test_review_reader_ui](../../tests/test_review_reader_ui.py)

<a name="tests-35"></a>
## 迁移与增量

<a name="c-t35"></a>
### T35　同额项目互换钱包须报警，批准、入金、实付与退款分列

- **main · 历史有据**　不能按同名同额自动归属　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-1)

复验　[test_treasury_attribution](../../tests/test_treasury_attribution.py) · [treasury_review](../../tools/treasury_review.py)

<a name="c-t36"></a>
### T36　用途分级、凭证重试，防重复记账

- **main · 历史有据**　备注不升格为实付证据　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-1)

复验　[test_receipt_retry](../../tests/test_receipt_retry.py)

<a name="c-t37"></a>
### T37　归档原件、日常资料与业务记录分开管理

- **main · 历史有据**　统一来源键，不随包分发原件　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-2)

复验　[test_evidence_store](../../tests/test_evidence_store.py)

<a name="c-t38"></a>
### T38　按轮次、事项、要求和版本关联多来源

- **main · 历史有据**　错楼或缺版本留候选　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-2)

复验　[test_evidence_links](../../tests/test_evidence_links.py)

<a name="c-t39"></a>
### T39　新旧并行核对，差异逐项处置

- **main · 历史有据**　两路均缺的历史版本仍待核　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-2)

复验　[test_evidence_business](../../tests/test_evidence_business.py) · [check_evidence_parallel](../../tools/check_evidence_parallel.py)

<a name="c-t40"></a>
### T40　定义游标、四个时间与可恢复边界

- **main · 历史有据**　增量处理实测见 T43　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-3)

复验　[test_increment_journal](../../tests/test_increment_journal.py)

<a name="c-t41"></a>
### T41　按事项读取原约定、有效变更与正式要求

- **main · 历史有据**　供 T31 使用，线索单列　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-3)

复验　[test_review_evidence](../../tests/test_review_evidence.py)

<a name="c-t42"></a>
### T42　同一版本选段绑定本人意见修订

- **main · 历史有据**　供 T33 使用，改帖后重新核对　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-3)

复验　[test_review_references](../../tests/test_review_references.py) · [test_reference_text](../../tests/test_reference_text.py)

<a name="c-t43"></a>
### T43　增量恢复、重放，逐业务对照全量结果

- **main · 部分覆盖**　隔离技术对照通过，64 个对外输出中 28 个待核，另有 56 个历史版本缺依据。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-8-4)
  - 还需验证　逐条处置差异或明确保留边界。

复验　[test_increment_outcomes](../../tests/test_increment_outcomes.py) · [test_increment_sources](../../tests/test_increment_sources.py) · [check_increment](../../tools/check_increment.py)

<a name="c-t44"></a>
### T44　完整历史迁移、升级模拟、中断恢复与退回

- **main · 待验证**　迁移、升级、中断恢复与退回缺少同批完整记录，T43 的增量核对不能替代。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-15-3)
  - 还需验证　在新鲜副本做迁移、升级、中断恢复、退回，核对业务表、审计、附件及重复执行并留签认依据。

复验　[test_backup_recovery](../../tests/test_backup_recovery.py) · [test_upgrade_guard](../../tests/test_upgrade_guard.py) · [check_upgrade](../../tools/check_upgrade.py) · [check_lifecycle](../../tools/check_lifecycle.py)

<a name="tests-45"></a>
## 接口与跨周

<a name="c-t45"></a>
### T45　独立事项只补留言保留原票和建议金额

- **main · 历史有据**　主项跨周确认另验　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-17-9)

复验　[test_matter_note_integration](../../tests/test_matter_note_integration.py)

<a name="c-t46"></a>
### T46　按构建核对接口、引用和冲突处理

- **main · 历史有据**　旧 `pilot` 预期不适用于 #189　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#references)

复验　[test_pr2_contract](../../tests/test_pr2_contract.py)

<a name="c-t47"></a>
### T47　正式依据的定位、登记、更正与替代

- **main · 部分覆盖**　只有只读候选和隔离演练。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)
  - 还需验证　经委员会确认权限后验并发更正、审计及计票隔离。

复验　[test_review_clauses](../../tests/test_review_clauses.py) · [test_review_evidence](../../tests/test_review_evidence.py)

<a name="c-t48"></a>
### T48　申请误报、退出与撤销的影响

- **main · 部分覆盖**　仅内存影响演练。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)
  - 还需验证　经委员会确认权限与主项规则后验四身份退出和撤销。

复验　[test_request_rehearsal](../../tests/test_request_rehearsal.py)

<a name="c-t49"></a>
### T49　首帖归档与读取降级

- **main · 历史有据**　首帖可读不表示整帖完整　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)

复验　[test_review_opening](../../tests/test_review_opening.py)

<a name="c-t50"></a>
### T50　待采用楼层只读预览

- **main · 历史有据**　不可引用或计票，安全查新仍可能同步　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)

复验　[test_safe_material_refresh](../../tests/test_safe_material_refresh.py)

<a name="c-t51"></a>
### T51　阅读器取格式副本、回退与原文引用

- **main · 部分覆盖**　开发端有可选格式接口，未见阅读器请求结构化副本。偏移按原文计算。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)
  - 还需验证　核对调用、缺副本降级和原文选段。
- **railway-pilot · 部分覆盖**　未见该分支阅读器请求格式副本。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#sec-18-8)
  - 还需验证　单独核实请求与降级。

复验　[test_review_format](../../tests/test_review_format.py) · [test_review_format_http](../../tests/test_review_format_http.py)

<a name="c-t52"></a>
### T52　同人同事项跨周独立比较

- **main · 历史有据**　0/0/19 指新增 0、编辑 0、19 个楼层无法核对。另验三项为空、不可比和无面板。组件模拟与实际点击分开。　[原批记录](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#compare-week)

复验　[test_review_cross_week](../../tests/test_review_cross_week.py) · [review_compare](../../spark_web/static/review_compare.js)
