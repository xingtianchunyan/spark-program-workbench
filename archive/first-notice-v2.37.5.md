# v2.37.5 · 立项后首款通知与周决议分开记录

2026 年 12 月 20 日。本版更新本地工作台 main 和线上工作台 railway-pilot。扩展沿用 v2.6.1。

## 会议操作

立项后的首笔打款属于执行通知，无需另作评审决议。起草和发布独立首款通知均保留审阅记录。周纪要在项目名下单列通知，发布后可点楼层回看。若通知正文与起草凭据不一致，仅标注待核，保留资金核对提示。未决项目可继续表态、编辑本周决议和按需生成回复。

本轮正式决议回复发布后仍锁定。立项审批、后续拨款、混有评审意见的通知和证据不充分的旧稿仍按原规则处理。防重同时检查通知正文和起草凭据中的交易。沿用原有数据表，无需重发通知、重开轮次、改账或重建历史。

## 验证

- 在隔离数据库验证首款发布前后、同周立项切换、跨周防重、金额冲突与后续正式回复。核对周纪要、会议队列、委员表态、联络员手动编辑及 MCP 只读视图。
- 离线浏览器验证桌面和窄屏布局、通知链接、冲突隐藏金额、手工编辑和批量选择。四份脱敏通知回放均单独归类，追加评审文字仍受保护。
- 全套回归分组运行并复跑超时用例，合计 1,347 个不同测试通过。覆盖包在干净的 v2.37.4 副本另跑 40 项测试通过。

## 版本与回退

- [main 的 v2.37.4 基线](https://github.com/xingtianchunyan/spark-program-workbench/commit/2a823c02f556bfa978d4613f0959ce183742f3e7) 和 [railway-pilot 的 v2.37.4 基线](https://github.com/xingtianchunyan/spark-program-workbench/commit/cefe7d616a4f1479d6e628ed4198b2c127c79ea6)。
- 本地验证基线 `11b16293e29d152b4aa0517a041dc2485f63ed81`，代码提交 `56b5ce3d9ebd7a4ba03faf5220f4d0d72eef5887`。临时分支 `first-notice-2375` 的源提交与两个合并记录见 [GitHub 发布历史](https://github.com/xingtianchunyan/spark-program-workbench/pulls?q=is%3Apr+is%3Amerged+v2.37.5)。
- [19 个文件的增量补丁](Spark-Workbench-v2.37.5-patch.zip)已在独立 Git 索引中回放并核对代码树。解压后在干净的 v2.37.4 基线上先执行 `git apply --check workbench-v2.37.5.patch`，通过后执行 `git apply workbench-v2.37.5.patch`。需要回退时可恢复上列版本的程序文件，保留数据目录。两种版本使用同一数据结构，回退后首款仍按旧规则处理。

| 文件 | SHA-256 |
| --- | --- |
| Spark-Workbench-v2.37.5-patch.zip | `d361fcda42b8da35e8f6837a85bdd5f126b4a1c5f86b3019c602a93ac660f272` |
| workbench-v2.37.5.patch | `cb8633d315e067543ea31090ef7a6ad39eb075f3dcfa33e4db4cf54cf8c79a4c` |
| 本地覆盖包 Spark-Workbench-v2.37.5-update.zip（校验用） | `92d1a939e43ee60518ecf182b110aa043a85084264d0fabf0773956f676bafe1` |
