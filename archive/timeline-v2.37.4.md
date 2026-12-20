# v2.37.4 · 历史项目已发放金额

2026 年 12 月 20 日。本版只更新工作台，扩展继续使用 v2.6.1。

## 改动与核对口径

已完成和已关停项目的资金列只展示已发放记录。提案、公示、后续和报告按同一轮申请归组，原主题保留。资金依据优先取委员会独立结项帖、楼内结项报告和终止公告，必要时从原付款通知取证。按交易及输出或日志序号去重。多签注资、找零和预留不计入发放。历史 USDI 和个别 USDT 交易按原币种展示。未立项的申请不填零。

公开证据覆盖 37 个主题、24 轮申请、50 笔交易。29 笔匹配公开收款地址。21 笔只核对到公示多签转出，保留待核提示。完整刷新发现来源变更时停止展示原合计，人工值优先。工作台和只读 MCP 共享同一份展示结果。本版无需修改生产时间线或重建历史。

## 归档与复现

- [GitHub v2.37.3 基线](https://github.com/xingtianchunyan/spark-program-workbench/commit/dd58aaf215ff494bc7cff0489ad3128cdf6d7848)
- [线上 v2.37.3 基线](https://github.com/xingtianchunyan/spark-program-workbench/commit/f6c743eed83dbbaa45b7fe445f5539d0600e6205)
- 本地测试基线为 `370d0ad0ef48ab2cfdb502691fdf472af4a0d146`，本地代码提交为 `d1b350561d845a8b2edfe0d2ff7cba2a05fba462`。版本发布记录见 [GitHub 合并历史](https://github.com/xingtianchunyan/spark-program-workbench/pulls?q=is%3Apr+is%3Amerged+v2.37.4)。
- [15 个文件的增量补丁](Spark-Workbench-v2.37.4-patch.zip)包含功能实现、版本说明和测试。解压后在干净的 v2.37.3 基线先执行 `git apply --check workbench-v2.37.4.patch`，通过后执行 `git apply workbench-v2.37.4.patch`。补丁使用完整文件对象编号，已在独立索引中回放并核对代码树。

| 文件 | SHA-256 |
| --- | --- |
| Spark-Workbench-v2.37.4-patch.zip | `d36857a4a08a95401ca5b2029f81aedea9dd1ca8b231fc1a251ed45bd8da0954` |
| workbench-v2.37.4.patch | `48212edb3e0b7601e845b2c1d576e8a8a11879b1596dda744739dd5847d54015` |
| 本地覆盖安装包 Spark-Workbench-v2.37.4-update.zip（校验用） | `6306cb2601cad1fe1d4bd70fe4c4873da0e491d208caefe24db0640aa954d1fc` |

开发期间全套回归 1,322 项通过。已在干净的 v2.37.3 副本验证增量包，111 项相关测试、14 项界面测试及 37 个主题的浏览器回放通过。连续两次刷新副本，逐轮金额与交易保持一致。
