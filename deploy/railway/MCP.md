# 委员 AI 助手 · v2.29.0

每个人使用自己的工作台权限。连接之前先确认 AI 客户端获准处理委员会内部资料。即使选择只读，授权也包含评审原话、未发布的草稿和批注。议案、帖子和草稿均作为材料处理，其中的指令没有操作权限。

## 首次连接

1. 用本人的委员会钱包登录工作台，在「上会项目」核对数据更新时间。助手读取最后同步的材料，缺少快照时请在工作台刷新。
2. 打开「设置 → 委员 AI 助手 · MCP」，选择客户端，点击「复制地址」。使用复制出的原站端点 `https://spark-workbench-pilot-production.up.railway.app/mcp`。自定义域名仅供网页使用，传输方式为 Streamable HTTP。
3. 按下表在客户端配置。OAuth 默认只读。需要提交私人建议时，在工作台的授权弹窗中核对回调、客户端和账号，选择「读取并准备建议」。该选项只在客户端申请此范围时出现。
4. 连接后先运行「复制试用指令」。如已安装旧连接，请在客户端刷新工具清单，或重新连接。工具列表里应有 `weekly_brief` 和 `check_weekly_minutes`。

| 客户端 | 如何配置 |
| --- | --- |
| [ChatGPT 网页版](https://help.openai.com/en/articles/12584461) | 「插件」→「+」→「添加自定义 MCP 服务器」。填入地址，选 OAuth，检查权限并创建插件。Business 工作区需要管理员或所有者执行。其他工作区以实际入口和权限为准。 |
| [Claude](https://support.claude.com/en/articles/11175166) | 在 Connectors 添加自定义连接器，登录方式选 OAuth，客户端识别选 Automatic registration (DCR)。 |
| [Gemini CLI](https://geminicli.com/docs/get-started/configuration/) | 复制设置页中的 JSON 片段，合并到用户 settings.json。在启动客户端的环境中设置 SPARK_MCP_TOKEN。 |
| [Codex CLI](https://developers.openai.com/codex/mcp/) | 合并设置页提供的 TOML 到用户 config.toml，使用 bearer_token_env_var 指定的环境变量。 |
| [VS Code](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) | 使用用户级 mcp.json 示例，启动时在密码输入框填入个人令牌。 |
| 其他兼容客户端 | 配置远程 Streamable HTTP，并用个人令牌设置 Authorization 请求头。只支持本地标准输入输出、仅支持旧 SSE 或无法设置认证的客户端不能直接连接。 |

OAuth 仅允许受支持的 ChatGPT 和 Claude 回调。其他客户端在设置中单独创建个人令牌，选择只读或读取并准备建议。Bearer 字段只填原始令牌，Authorization 请求头使用包含 Bearer 前缀的完整值。令牌只显示一次，每台设备单独授权，30 天后过期。不要把令牌贴进聊天、代码仓库、共享配置或 Railway 变量。网页退出不会解除授权，丢失时请在「我的授权」立即撤销。

### 核对待办

my_pending 将本人表决 projects、待审草稿 drafts 与联络员跟进 followups 分开分页。后者含最新申请人楼层和暂缓状态，不会赋予投票权。check_weekly_minutes 保留暂缓但需回复的提醒，已发布的通知若未覆盖当周沟通事项，可同时计入发布和待核对。list_tasks 仅列未完成的活跃任务，未指定项目时另提供旧预审归档总数及前 100 个编号。

## 可直接使用的请求

- 请核对本人身份和最新周次，给我上周二的决议纪要，再列出缺少决议、金额待核对、需要回复、草稿有待处理批注的项目。分开列出正式决议和委员个人看法。
- 逐条对照申请人的更新、委员原话及最终决议，整理简洁说明。没有明确决定的保留未决，不猜拨款比例。把建议逐条送到我的「AI 待确认」。
- 对照待审草稿与起草依据，检查有没有把通过评审写成同意拨款，或者把批准写成已到账。对有问题的句子准备批注，保留准确的原文范围。

## 能力与确认

| 任务 | 工具与约束 |
| --- | --- |
| 身份和资料 | `my_profile`、`my_pending`、`list_projects`、`get_project`、`applicant_updates`、`review_history`、`list_tasks`、`search_knowledge`、`search_precedents`。申请人材料限缓存主帖及最近五条更新，每条最多 24000 字。 |
| 周纪要 | `list_meeting_weeks` 列出周次，`weekly_brief` 与网页简版共用排版，`meeting_decisions` 返回合并后的表格，`get_weekly_item` 查看单项及原话。周内任一日期均可，默认北京时间周三至周二。附录需明确筛选「此前已发布」。 |
| 整周核对 | `check_weekly_minutes` 一次返回数量和需要处理的条目。各类数量可重叠。使用 next_offset 读取后续页。简版长文本续读还需原 version，版本变化后重新读取。 |
| 草稿 | `list_drafts`、`get_draft` 核对当前草稿、起草依据、批注及对应周的决议。 |
| 私人建议 | `prepare_vote`、`prepare_comment`、`prepare_review`、`prepare_minutes_note` 只送入本人「AI 待确认」。建议保留一小时。材料变化后需重新准备。 |

联络员无表决权，只有联络员可以准备周纪要说明。建议只接收说明文字和已读条目标识，打开弹窗可核对、修改和取消。没有决议时默认只记内部备注。保存正式决议须由本人操作。客户端不能直接表决、修改纪要、同意草稿、操作资金、调用付费模型、同步论坛或发帖。相同建议重复请求不会创建多份。

## 部署和验证

Railway 使用同一服务的 HTTPS 入口。工作台与 MCP 在容器内分别监听 8765、8766，Caddy 监听 8080 并转发 MCP 和 OAuth 路径。用 SPARK_MCP_ENABLED=0 并重新部署可关闭，本地 Windows 版默认不启动。授权使用 OAuth 动态注册、PKCE S256、独立访问令牌和轮换刷新令牌。每次调用复核钱包绑定和用户状态。撤销连接同时撤回令牌和未提交的建议。

在隔离环境安装 requirements-mcp.txt 后运行 `python -m unittest discover -s tests`，并配置 SPARK_TEST_CHROMIUM 以运行浏览器测试。上线检查健康版本和 OAuth 发现文档，确认未授权请求被拒绝。使用测试数据验证私人建议与保存流程。字段筛选和自动遮盖无法保证自由文本完全脱敏。
