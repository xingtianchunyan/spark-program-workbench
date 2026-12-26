# Spark Committee · 浏览器扩展

本分支维护评审侧栏，当前源码版本为 **v2.10.0**。[打开 Chrome 应用商店](https://chromewebstore.google.com/detail/fkdbkeddijpafgflnjnmapilkhnagkca) 查看已发布版本。安装时请确认扩展名为「Spark Committee · 评审侧栏」并停用手动加载的旧版。商店审核期间，线上安装版本可能低于源码版本。

- [评审侧栏源码](spark-review-panel/) · [使用说明](spark-review-panel/README.md) · [隐私说明](spark-review-panel/PRIVACY.md)
- [v2.10.0 开发包](spark-review-panel-v2.10.0.zip) 配合工作台 v2.43.0 至 v2.44.1，区分待我表决、待我核稿和等待他人。联络员可核对缺票和未审名单。提案详情按本轮事项展示重点、资金及来源。沿用原有权限。
- v2.9.1 主持人按下「跳过」或「确认评审完毕」时锁定会议、项目和轮次。期间切换项目或同步到新的会议进度，当前操作将取消。沿用原有浏览器权限。
- v2.9.0 显示工作台最近的论坛快照时间。点击待审稿可复用已打开的工作台页面，保留正在编辑的内容。
- v2.8.2 表态前核对本人的意见版本。异步评审冲突后可保留当前输入并载入新版。
- [v2.8.1 开发包](spark-review-panel-v2.8.1.zip) 配合工作台 v2.39.1，在「我的评审」和「提案详情」中提供实景版新手教程。用虚构提案练习上会评审、查阅周纪要、给草稿添加批注和使用侧栏。联络员在上方切换评审事项，委员在下方表态。使用教程无需登录，练习进度仅在当前浏览器保存。未增加浏览器权限。包的 SHA-256 为 `736dbb40755d61f2c91cd3bbfe59090dfef4443a5f234993e87cc91d0715453e`。
- [v2.7.1 开发包](spark-review-panel-v2.7.1.zip) 配合工作台 v2.38.5。联络员可在「我的评审」直接调整进行中项目的评审事项，确认后归档旧轮意见并刷新选项。保留联络员模拟表态和会议主持权限。未增加浏览器权限。包的 SHA-256 为 `9ce1f73e7b85768c50de1950fda2fbcb8b7ab99304a7fe7b4c1bc45a63e14128`。
- [v2.7.0 开发包](spark-review-panel-v2.7.0.zip) 配合工作台 v2.38.3，展示共享例会安排和续评原期，跨周提交前检查材料与轮次。支持部分结项金额核对、Pending 超时关停及 AI 建议复核。未新增浏览器权限。包的 SHA-256 为 `c52aff8c667e681257ef73b779d3a72e445b526ef3ad970e74d63a0bc843f3af`。
- [v2.6.3 开发包](spark-review-panel-v2.6.3.zip) 配合工作台 v2.37.8。「查看依据与资金」分为资金与批准依据、申请人提交材料、原提案与跟进要求。摘要仅从同帖同楼补充，兼容旧记录，点击楼层可核对原文。不新增浏览器权限，不更改业务字段。
- [v2.6.2 开发包](spark-review-panel-v2.6.2.zip) 配合工作台 v2.37.7，在「我的评审」和「提案详情」置顶本轮事项，按楼层倒序展示跟进内容，分别折叠已处理事项及参考记录。可从关联楼层核对委员会回复与拨款依据。
- [v2.6.1 开发包](spark-review-panel-v2.6.1.zip) 配合工作台 v2.37.1，新增独立的麦克风授权页和联络员 Gemini 试音。试音不会写入留言或表决。
- [v2.6.0 开发包](spark-review-panel-v2.6.0.zip) 配合工作台 v2.37.0，在「我的评审」和「提案详情」展示更新约定、北京时间、首次更新、来源与只读提醒模拟。兼容未提供约定的旧工作台。不新增浏览器权限，不自动发送提醒。
- [v2.5.1 开发包](spark-review-panel-v2.5.1.zip) 点击待审稿时优先复用已打开的线上工作台标签页，进入对应周次的审阅队列并显示所选草稿。与工作台 v2.35.1 联测。
- [v2.5.0 开发包](spark-review-panel-v2.5.0.zip) 配合工作台 v2.35.0。「全部项目」包含所有进行中和 Pending 项目。会议保留无需回复的项目，主持人可手动跳过。侧栏区分立项跟进、可选评审和待表决。
- [v2.4.2 开发包](spark-review-panel-v2.4.2.zip) 配合工作台 v2.34.0，显示工作台标记的申请人跟进和对应楼层。已暂缓但仍有回复需求的项目保留在联络员待办中。联络员模拟表决不计票。
- [v2.4.1 开发包](spark-review-panel-v2.4.1.zip) 配合工作台 v2.33.1，评审侧栏、提案详情和浮窗显示简短摘要与合并后的楼层依据。点击楼层优先在同一窗口的原提案页定位。
- [v2.4.0 开发包](spark-review-panel-v2.4.0.zip) 配合工作台 v2.33.0，联络员可试选与委员相同的评审选项和拨款金额。模拟选择只在本页显示，不保存、不计票。留言和会议主持仍然生效。
- [v2.3.1 开发包](spark-review-panel-v2.3.1.zip) 配合工作台 v2.31.0，新增「提案详情」。开会时可以在「跟随主持人」与「个人浏览」间切换，保留当前表态、文字和听写。
- [v2.3.0 开发包](spark-review-panel-v2.3.0.zip) 配合工作台 v2.30.0，支持主持人调整评审事项、委员分场景表决、交付依据核对和固定总额拨款预览。
- [v2.2.0 开发者原包](spark-review-panel-v2.2.0.zip) 支持独立记录评审、拨款或二者同时通过，增加阶段性回复与暂无沟通。
- [v2.1.0 开发者原包](spark-review-panel-v2.1.0.zip) 是首个上架的会议侧栏版本。保留了主持、跟随、表决和语音输入。使用该版本时建议从网页确认新版决议。
- [完整版本归档](spark-extension-versions-v2.2.0.zip) 保存评审侧栏 2.0.0、2.0.1、2.1.0、2.2.0 和 Talk 跟随 1.0.0、1.1.0、1.2.0 的源码、安装包、来源提交及核验说明。前述两个开发者原包逐字节保留，其余安装包由相应历史源码重建。

| 文件 | SHA-256 |
| --- | --- |
| spark-review-panel-v2.6.3.zip | `2381c27d4251d2e245963c05d2414581f5c3e5f8dd76cf564ecf9891bb802db1` |
| spark-review-panel-v2.6.2.zip | `433e2267a18e7da705d1e375b0683dd1e7ba6440ab237cee889f626d7cb05779` |
| spark-review-panel-v2.6.1.zip | `81fab4f6aba0517b496fab6238e921db2b81cf7cd5f8b0094899a3d4536601ac` |
| spark-review-panel-v2.6.0.zip | `ca7715111849c7bc5b6c7db9c1059c50271983370909938136fef8bbe2570fde` |
| spark-review-panel-v2.5.1.zip | `b9798ed44a61903d7b6b1e9dbf7589697456dc6827e42e8cd845e02ee4775ca8` |
| spark-review-panel-v2.5.0.zip | `e5ea988f7e321f0de8dc8fd44fe60aac6fcdda8234076db6836fba8bd97f6f32` |
| spark-review-panel-v2.4.2.zip | `63a98cb17d8933444415015a88db668849d8209ae50bbe49343f9bff3314dcb8` |
| spark-review-panel-v2.4.1.zip | `e93531b90794e0824e016060369494d8fda2d9dd508d82619c75cbb2d2c4f656` |
| spark-review-panel-v2.4.0.zip | `5f8a1674a48b420d9b542a84e7ecd63365075f427b81d39214c3a25b487af10c` |
| spark-review-panel-v2.3.1.zip | `e30d54bbe486c5b21bafbd98f68386817e1609b684ba15eaa0907ce5d04a884a` |
| spark-review-panel-v2.3.0.zip | `9f3c0de0964a441451141ff9e667abcd25941ffad8984f80e34707f8b31c9f40` |
| spark-review-panel-v2.1.0.zip | `259c1b7bfe61d45bd391fdb2b361689e564983e62860a371dfdee706580b37a3` |
| spark-review-panel-v2.2.0.zip | `d4555264d286017b2fbbe4bab8f9fec0523b40087c219431320c4d5b1003efa8` |
| spark-extension-versions-v2.2.0.zip | `0cdf6aee2c66eba45c4bf308b6400c8f4cf2d94f365a462d14d896f3b089b7d2` |

## 隔离的本地演示

[spark-review-panel-local-demo-v2.3.1.zip](spark-review-panel-local-demo-v2.3.1.zip) 只连接 `http://127.0.0.1:18765`。请勿将该 ZIP 用于商店送审。

1. 启动配套工作台的本地演示服务，保持进程运行。先停用正式版扩展，以免点错图标。
2. 将演示 ZIP 解压到单独的目录。在 `chrome://extensions` 开启「开发者模式」，点击「加载已解压的扩展程序」，选中直接包含 manifest.json 的目录。
3. 点击「【本地演示】Spark 评审侧栏」图标。顶部会显示黄色「本地演示」横幅。切换网页中的演示身份后，请按侧栏的「刷新」并重新加入会议。

在「提案详情」中选择模拟 Talk 项目即可浏览。演示侧栏支持文字表决和主持操作。它不会读取登录 Cookie，不会请求钱包、麦克风或 AI 服务，也不会联动论坛或写入正式工作台。网页端未返回演示标记时，侧栏会停止连接。

使用 `python tools/package_local_review_panel.py` 从已校验的正式版 ZIP 生成演示包。演示包 SHA-256 为 `3d2903347af0bb9d93ca33bcbe50c77b152c0b872cc90acac10020ada327fb4a`。

[旧版演示包 v2.3.0](spark-review-panel-local-demo-v2.3.0.zip) SHA-256 为 `5531b95b1eedcce54f073f5a75ccdd9e5e25aa20f0558f11d478df61d04ce608`。

## 维护与验证

扩展发布只更新同一个商店条目，ID 为 `fkdbkeddijpafgflnjnmapilkhnagkca`。送审使用单一版本的评审侧栏 ZIP，根目录直接包含 manifest.json。版本归档和旧版 Talk 跟随不得作为更新包上传。旧版归档保留不覆盖。

此分支保留工作台 v2.29.0 的本地集成测试环境和原有钱包测试。线上服务由 railway-pilot 分支发布。扩展更新应仅向本分支提交，避免将安装包合回主站。可在仓库根目录独立验证评审、主持、语音和标签页联动。

```sh
python -m unittest discover -s tests -p 'test_panel_*.py'
python -m unittest discover -s tests -p test_review_panel.py
python -m unittest discover -s tests -p 'test_talk_*.py'
python tools/package_review_panel.py
```

与 v2.37.0 主站联测时，将主站源码目录设为 `WORKBENCH`，使用 Python 3.11 以上运行以下命令。脚本启动临时 SQLite 和本地 HTTP 服务，浏览器请求由 Playwright 拦截。演示联测使用本机端口 18765，运行前请先退出独立演示服务。

测试用模拟的周六 22:00 WAT 更新约定，核对侧栏是否在会议中显示北京时间周日 05:00、在详情中保留原约定和出处、在切换到 Pending 提案后移除约定。测试也覆盖主持人切换、修改拨款比例、两票确认、正式纪要保存及手动跳过本周无需回复的项目。

```sh
SPARK_MEETING_DEMO="$WORKBENCH/tools/meeting_demo.py" python -m unittest discover -s tests -p test_panel_local_demo.py
PYTHONPATH="$WORKBENCH:$PWD/tests" python -B -P -m unittest -v test_panel_execution
```
