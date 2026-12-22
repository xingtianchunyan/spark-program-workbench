# v2.37.7 · 本轮评审事项与帖子顺序

2026 年 12 月 22 日。工作台基线为 [main v2.37.6](https://github.com/xingtianchunyan/spark-program-workbench/commit/381201ddd0400fcf12a820f4fcf5527e7b93c706)，[线上基线](https://github.com/xingtianchunyan/spark-program-workbench/commit/ba6c9fa3d691d117dee22141c96422af34e760dc) 与其文件一致。配套扩展 [v2.6.2](https://github.com/xingtianchunyan/spark-program-workbench/tree/review-extension/browser-extension) 单独维护。

## 问题和修复

原先先按业务优先级分组，再按楼层倒序排列。侧栏统一标成「申请」，相邻两组之间会从早期楼层跳到最新楼层。新版本将本轮事项和帖子列表分开。已处理与参考记录各自折叠，并可从相关楼层核对答复和实付。

- 保留历史申请，先核对同一主题的定向答复、已发布决议和补件。只有期次、原帖、链上收款及项目归属能唯一对应的单纯拨款请求，才可根据实付归入已处理。首款、补差和不确定的证据不会替代阶段验收。
- 网址参数、未来意向和普通征求意见不单独触发评审。补件承诺不能代替实际补件。对旧缓存只在读取时保守核对。初次完整刷新上会项目后可补齐新证据。
- 决议默认只带入所选楼层摘要。保留既有表态和手填内容，提醒核对此前意见，防止把不同楼层的意见自动合成答复。MCP 的项目和周纪要详情提供过滤后的只读记录。

## 回放与回退

按新旧规则对比九个项目的 38 条缓存发言。Corven 的第 39、42 楼恢复为追问，第 41、44 楼归为补充材料。结合较早楼层摘录和已核期次进行离线回放，主事项为第 28 楼，第 18 楼对应第 19 楼实付。该回放不代替全帖复核。

工作台 1,406 项和扩展 67 项分批验证。浏览器并发超时及测试定时任务干扰的用例单独复测通过。覆盖安装后检查主卡、提案详情、历史折叠和跳转。未迁移数据库或改写历史记录。

[增量补丁](Spark-Workbench-v2.37.7-patch.zip) 包含程序、说明和测试。解压后在干净的 v2.37.6 基线上依次运行 `git apply --check workbench-v2.37.7.patch` 和 `git apply workbench-v2.37.7.patch`。补丁在独立索引回放，结果与本地代码树 `a20b6989611408d913c4ef6084d71c1b3e527e77` 一致。使用本地覆盖包时无需再应用该补丁。回退时恢复 v2.37.6 程序文件并保留数据目录，旧版会恢复旧的分类与排序。

| 文件 | SHA-256 |
| --- | --- |
| Spark-Workbench-v2.37.7-patch.zip | `94337916e4da964fcd509349bbeaafe00f9b14c6be631053ebc6c9d26445511a` |
| workbench-v2.37.7.patch | `894e0744160b0a89f14991f68909066e4b5c021db611c341be083a2b45563693` |
| Spark-Workbench-v2.37.7-update.zip | `d9cb1129d729e8ad1c9fff46125c703022f25a775fa53e9a12b89027cb856152` |
| spark-review-panel-v2.6.2.zip | `433e2267a18e7da705d1e375b0683dd1e7ba6440ab237cee889f626d7cb05779` |
