# 评审机制合并前的归档

[committee-review-v2.32.3.zip](committee-review-v2.32.3.zip) 保留工作台 v2.32.3 和评审侧栏 v2.3.1 合并前的 36 个原始文件，含旧流程、模板、界面、说明和测试。包内 manifest.json 记录来源提交、目录树和每个文件的 SHA-256。压缩包的 SHA-256 为 `301fbaa48703dcaa6428deffe0e1e4af05c9721104ab1f93fa62cbca78123eb6`。生产镜像不会复制这个目录。

| 原始版本 | 完整源码 |
| --- | --- |
| 工作台 v2.32.3 | [3bbee2c](https://github.com/xingtianchunyan/spark-program-workbench/tree/3bbee2c3197690dd0adf456e4228e6d7ea48ea38) |
| 评审侧栏 v2.3.1 | [251002d](https://github.com/xingtianchunyan/spark-program-workbench/tree/251002d60e52732483418f19ebf68f42a62085ce) |

## 取舍与历史数据

- 保留提案识别、周报摘要、看板手动选择、委员个人意见、正式表决和纪要起草。项目以北京时间周三起算的周次和 Talk Topic ID 定位。正式项目阶段优先。预审项目列只展示尚未进入正式阶段的候选提案。
- 停用个人 AI 预审决议、按结论分组、生成和重试任务、自动创建预审反馈任务、旧个人预审起草模板。旧客户端请求生成决议时返回 HTTP 410。历史分析可从上会项目的折叠存档查阅。
- 现有数据库的 `pre_review_decision:` 两种历史键和 `pre_review_import:` 任务原样保留。导入看板选择只新增 `agenda_candidate:<周三日期>:<Topic ID>`。替换论坛周报前将原文按原始内容的 SHA-256 存入 `forum_weekly_archive:<散列值>`，重复内容只保留一次。历史意见、会议决议、手工草稿和已发回复不做批量改写。
- 联络员用相同的选项模拟表决，预览在页面内结束。正式留言、主持会议的操作仍会生效，投票权限与个人待办计算规则不变。

## 如何回查

在独立目录解压，按 manifest.json 逐项校验。完整重演可在独立工作区检出上表对应提交并用临时数据库运行。压缩包仅含代码和文档，不含业务数据。查阅历史数据请使用只读存档或数据库副本，避免用旧程序连接生产库。
