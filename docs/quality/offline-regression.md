# 本地回归与版本升级检查

适用于 main，Python 3.12、Node 24、Linux。使用干净 checkout，勿将持久卷、.env 或真实凭据放入仓库。依赖和构建命令见 .github/workflows/workbench-checks.yml。PR 工作流仅针对目标 main，读取仓库，不发布、不调用 Railway。要在 GitHub 上自动运行，需将工作流放入仓库并启用 Actions。来自 fork 的工作流可能需要维护者批准。

1. 在仓库根目录执行 python tools/check_tracked.py。检查已跟踪路径和常见密钥模式。它不能识别全部凭据或压缩包内容。
2. 在 deploy/railway/wallet-auth 执行 npm ci --ignore-scripts、npm run build 和 npm test。返回根目录，按工作流执行 JavaScript 语法检查。
3. 将 SPARK_TEST_CHROMIUM 指向可用 Chromium，运行 python tools/check_regression.py。每个模块使用独立进程和临时状态目录，最多并行四个模块。失败、超时、无测试或跳过均会使检查失败。只在隔离环境运行受信任的测试代码，脚本本身不提供系统级沙箱。
4. 完整回归通过后运行 python tools/check_regression.py --detached。它在新的子进程中显式设置 SPARK_NOTION_MODE=off，重跑独立模式、四个身份、审计、备份、MCP、审稿和会议场景。两个旧客户端单元测试仅在假网络中模拟启用后逐请求拒写，另有专门的禁用构造测试。两组测试有重合，不累计。
5. 用本地 HTTP 测试覆盖四个身份并发、旧页面、投票、个人 AI、草稿冲突及接口样例。交互演练可另用 python Launch-Meeting-Demo.pyw --no-browser。测试账号不代表真实钱包签名。

完整套件通过 `tests/offline_notion_fixtures.py` 在独立进程中回放旧作业与连接器用例，只允许回环网络。旧架构检查另建临时目录，使用假配置并拒绝网络。此兼容路径只用于回归，应用和部署进程均不能通过配置开启同步。

## 私有备份回放

在本地单独恢复已停止写入、已完成 WAL checkpoint 的备份。只需 spark_workbench.db、spark_task_data.json、project_tracking.json、spark_project_cache.json、spark_pre_review_reference.json。不要把备份加入 Git 或上传给 CI。

    python tools/check_upgrade.py /path/to/offline/state --baseline /path/to/trusted-previous-source

工具在临时副本上运行旧版 Store 初始化一次和当前版两次，禁用子进程内的网络访问。每轮检查完整性、外键、表结构及逐行摘要多重集、JSON 字节。遇到非空 WAL 或 journal 应重新制作一致性副本，禁止通过删文件绕过。未指定旧源码时直接比较原备份与当前两次初始化。

默认仅验证 Store 初始化，不执行决议建档。含版本治理的候选包还必须执行下面的检查。

    python tools/check_upgrade.py /path/to/offline/state --baseline /path/to/trusted-previous-source --decision-baseline

检查器先在另一份副本上独立计算每份历史纪要、顺序索引、摘要和版本号。初次启用只允许新增这些精确匹配的 meta 行，现有历史版本不得重建，第二次启动不得产生任何额外差异。缺失文件、恢复日志未清除、重复非空纪要编号、审计无效或两份记录不符都应中止。这里不检查整个容器启动、外部服务、定时扫描或上线后的新增记录。

## 待办识别离线诊断

从仓库根目录运行。时间必须带时区，并使用备份当时的时间。把输出留在仓库外的私有目录。

    python tools/trace_committee.py /private/offline/state --at 2026-12-27T15:52:00+08:00 > /private/trace.json

工具先执行带决议版本的升级检查，再在独立副本上完成建档，随后按联络员和三名表决成员模拟 v1 视图。按 topic_id 合并时间线、上会轮次、草稿、项目表、同步作业和执行历史。它不启动网络服务，不执行扫描、定时任务或同步。结果包含内部工作状态，仅供本地核对。备份时刻用于工作台周次与待办投影，不会还原所有历史系统时钟。

- cache 标注来源和完整性。complete 只表示采集时的缓存标记。未缓存、缺楼、时间不一致都不能推断为没有待办。
- tasks 按身份和队列列出实际任务与关联事项。published 只表示草稿已登记的公开楼层，不能用它直接判断某项请款已经支付。
- floors 按楼层对照 raw 文本匹配、recorded 历史信号与 matters 业务结论。replies 只保留有关联依据的楼层。主帖可以记录在历史事件中，不计入跟帖缺项。
- text_signal_without_matter 是需核对的跟帖，不代表漏办。报价、引用、讨论和历史阶段都可能使两者不同。check_addressee 是包含 @ 的提问待核。different_rendering_or_revision 表示摘要校验不同，可能涉及链接、引文、脱敏或后续编辑，不能据此断言数据遭篡改。
- open_without_current_action、open_but_waiting 与 check_liaison_focus_* 分别检查缺少相应队列、仅在等待和联络员缺少具体楼层或事项。同一项目可有多个问题，请勿直接累计为项目数。
- weekly_overlap 统计落入交叠区间的周报作业，不能用作删除或批量确认的依据。
