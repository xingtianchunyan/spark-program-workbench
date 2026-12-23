# v2.38.3 · 跨周评审归并与周纪要

2026 年 12 月 23 日。工作台基于 [main v2.37.8](https://github.com/xingtianchunyan/spark-program-workbench/commit/56360202197d31bb76ce1a67c45494b613bb4b53)。配套[评审侧栏 v2.7.0](https://github.com/xingtianchunyan/spark-program-workbench/tree/review-extension/browser-extension) 在 review-extension 分支维护。

## 开发记录

- [v2.38.2 原始开发包](Spark-Workbench-v2.38.2-update.zip) 将素材周期、共享例会时间、异步评审、草稿计划和实际发布时间分开处理。增加 Pending 超时关停与提醒、部分结项金额核算和 AI 建议复核。该包仅用于追溯中间版本。
- v2.38.3 包含上述改动。联络员从原期会议纪要查看相邻两期的对照，逐项决定是否继续原期、归并补评或将迟同步的原期新材料另开一轮。材料、独立决议或草稿有冲突时保留分期。归并保留原话与提交时间，同一委员的重复意见不重复计票。变更后撤销须检查后续编辑。取消会议不会自动归并。
- 首次启动在 review_drafts 补齐三个可空字段 publish_on、publication_linked_at 和 publication_anchor。无需批量改写历史业务记录。升级本身不自动归并、发帖或拨款。

## 验证与回退

工作台已分批运行回归测试，覆盖周界、改期、撤销、并发冲突、意见去重、草稿发布与金额校验。评审侧栏与工作台另完成 6 项配套测试。相邻两期回放用于核对业务口径，线上执行仍须以原始版本和逐项确认结果为准。归档不含生产数据和核对报告。

[增量补丁](Spark-Workbench-v2.38.3-patch.zip) 适用于干净的 v2.37.8 基线，解压后依次执行 `git apply --check workbench-v2.38.3.patch` 和 `git apply workbench-v2.38.3.patch`。已验证正反向应用，回放所得 57 个文件与发布源码一致。相较测试覆盖包，仅更新了 README_BROWSER.md 的版本和升级说明。使用补丁无需叠加 v2.38.2。回退前先备份并保留数据目录，恢复 v2.37.8 程序并暂停使用新增功能，扩展可单独回到 v2.6.3。

| 文件 | SHA-256 |
| --- | --- |
| Spark-Workbench-v2.38.2-update.zip | `271057376e9873787dc605a174ebd89bb446aa9e784fdd05c9d7f44cf2983949` |
| Spark-Workbench-v2.38.3-patch.zip | `cca542cb7dd43045c818235dff26f76d8800d079a35380b7ddb290dcb93a4598` |
| workbench-v2.38.3.patch | `84d187ced47ccff242a20294973deb3539687574adf6f751eb8398e54cb20626` |
| Spark-Workbench-v2.38.3-update.zip | `b16b33c714010e5c782e3e04609f457a91ecdd8598ff0a86f7244a2559837e09` |
| spark-review-panel-v2.7.0.zip | `c52aff8c667e681257ef73b779d3a72e445b526ef3ad970e74d63a0bc843f3af` |
