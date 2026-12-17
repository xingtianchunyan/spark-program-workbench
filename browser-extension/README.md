# Spark Committee · 浏览器扩展

本分支维护评审侧栏，当前源码版本为 **v2.2.0**。[打开 Chrome 应用商店](https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca) 查看已发布版本。安装时请确认扩展名为「Spark Committee · 评审侧栏」并停用手动加载的旧版。商店审核期间，线上安装版本可能低于源码版本。

- [评审侧栏源码](spark-review-panel/) · [使用说明](spark-review-panel/README.md) · [隐私说明](spark-review-panel/PRIVACY.md)
- [v2.2.0 开发者原包](spark-review-panel-v2.2.0.zip) 支持独立记录评审、拨款或二者同时通过，增加阶段性回复与暂无沟通。
- [v2.1.0 开发者原包](spark-review-panel-v2.1.0.zip) 是首个上架的会议侧栏版本。保留了主持、跟随、表决和语音输入。使用该版本时建议从网页确认新版决议。
- [完整版本归档](spark-extension-versions-v2.2.0.zip) 保存评审侧栏 2.0.0、2.0.1、2.1.0、2.2.0 和 Talk 跟随 1.0.0、1.1.0、1.2.0 的源码、安装包、来源提交及核验说明。前述两个开发者原包逐字节保留，其余安装包由相应历史源码重建。

| 文件 | SHA-256 |
| --- | --- |
| spark-review-panel-v2.1.0.zip | `259c1b7bfe61d45bd391fdb2b361689e564983e62860a371dfdee706580b37a3` |
| spark-review-panel-v2.2.0.zip | `d4555264d286017b2fbbe4bab8f9fec0523b40087c219431320c4d5b1003efa8` |
| spark-extension-versions-v2.2.0.zip | `0cdf6aee2c66eba45c4bf308b6400c8f4cf2d94f365a462d14d896f3b089b7d2` |

## 维护与验证

扩展发布只更新同一个商店条目，ID 为 `fkdbkeddijpafgflnjnmapilkhnagkca`。送审使用单一版本的评审侧栏 ZIP，根目录直接包含 manifest.json。版本归档和旧版 Talk 跟随不得作为更新包上传。旧版归档保留不覆盖。

此分支保留工作台 v2.29.0 的本地集成测试环境和原有钱包测试。线上服务由 railway-pilot 分支发布。扩展更新应仅向本分支提交，避免将安装包合回主站。可在仓库根目录独立验证评审、主持、语音和标签页联动。

```sh
python -m unittest discover -s tests -p 'test_panel_*.py'
python -m unittest discover -s tests -p test_review_panel.py
python -m unittest discover -s tests -p 'test_talk_*.py'
```
