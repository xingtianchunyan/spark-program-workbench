# Spark Program Workbench（本地浏览器版）

审阅队列默认打开「仅草稿」。可直接编辑正文并点「保存修改」（Ctrl / ⌘ + S），也可选中文字后点「添加批注」；同事可从侧栏查看批注和定位原文。添加批注或标记已阅前会先保存当前修改。若其他成员已更新正文，旧版本不会覆盖新版本。正文和批注仅保存在工作台，不会发到 Talk。

## 现在已经实现的功能

回复模板默认按段编辑，原文可在下方展开对照。AI 独立判断开场和收尾，收尾区分首次委员会回复、申请人已回复后的跟进、尚无申请人新回复，以及历史不明四种情况。审阅队列可核对当时选用的收尾和署名。

- 浏览器任务页，默认只监听 `127.0.0.1`，不会暴露到局域网。
- 第一次启动时从 `spark_task_data.json` 导入现有任务，之后使用 SQLite 防止并发覆盖。
- 刷新 Nervos Talk 看板，检测新进入 `In-Progress`、`Completion`、`Closure` 的项目。
- 新项目自动提取并执行：资金分配、交易记录、进行中项目页和初始化模板。
- 已记录项目自动检测新回复，生成并追加每周更新。
- Completion / Closure 自动创建已完成项目页、复制页面内容、逐字段填写，并更新原项目与资金池状态。
- 所有创建操作先按 Talk Topic ID、提案 URL、已保存页面 ID 查重；标题仅作为唯一候选时的兼容回退。
- 只有创建后重新读取且字段一致，才会勾选“更新项目列表”和“更新资金池状态”。
- Dashboard 与联系人任务继续创建和保留；因尚无业务规则，不会假装完成。
- 团队模式提供工作台账号、角色、会话、CSRF 防护和审计记录。
- 四位委员会成员各自使用一次性密钥登录并审阅草稿。正式发布需要有权限的成员再次确认并单次输入本人 Talk 密码，无需个人 API Key。
- 浏览器版同时提供原工作台的任务、项目看板、时间线、项目跟踪、回复模板、AI 起草、常用链接、知识库、会议纪要和上会项目模块。
- 时间线的“项目跟踪”页以 Nervos Talk Topic ID 为稳定主键，合并导入项目字段与帖子阶段；每条委员会 Pending 回复都单独保留楼层与日期。默认显示 In-Progress，所有分类按最初发帖日期倒序。
- Notion 导出的 ZIP（包含子页面文件夹和 CSV）可直接拖入“项目跟踪”页，或点击“拖入 Notion ZIP 导出”选择文件；最多 50 MB。帖子时间线另有独立的“刷新帖子时间线”按钮，仅抓取论坛并更新本地缓存，不执行 Notion 同步。
- 可用“粘贴表格导入”导入从 Notion/Excel 复制的制表符表格、CSV 或 Markdown 表格，再点击“刷新在跑项目”从 Talk 补全阶段记录。资金表通过本机 Notion Token 只读同步：资金分配表的分配金额为通过项目的拟资助金额；前期提案仅从主帖识别申请预算，不从 Notion 取该列。In-Progress 的实际资助列原样显示进行中项目表的“已发放”（如原表为百分比，这里也显示百分比）；Completion/Closure 显示已完成项目表的“资助金额”，不会回退到总资助金额。打开项目跟踪时及页面保持打开期间每 5 分钟读取一次，亦可手动点“同步资金表（只读）”。读取失败或多行金额冲突时保留来源可信的原值；“约定更新”可选择每周星期，保存在本地，不会写回 Notion。
- 拟资助金额以资金分配表为先；没有匹配值时读取进行中项目表的“总资助金额”。点击帖子时间线中的提案行或看板项目卡片，可按帖子当前标签跳转到项目跟踪并定位 Topic；点击旁边 ↗ 仍打开论坛原帖。
- 无生命周期标签、由非委员会作者发布且被手动放进状态白名单的相关帖子，在项目跟踪中归为“申请人有话说”，保留白名单关联状态，不作为独立提案触发 Notion 自动写入。回复模板可新增或编辑，只有保存后才更新本地自定义模板。
- 刷新会先对账并认领手工维护的 Notion 行，再续跑旧的未完成步骤；对账失败时整轮停止写入。
- 手工非空字段优先，自动化只补空字段；重复候选和重复交易进入冲突状态，不会自动删除。

## 第一次使用

1. 安装 Python 3.11 或更新版本。
2. 在 Notion 的 Developer 页面创建启用了 **Notion API** 的 **Personal Access Token**。不要使用另一个工作区连接 token 或 OAuth Client Secret。
3. 双击 `spark_launcher.pyw`，选择“本机快速”，勾选“启动前先配置 Notion”，再点“完全重启”并粘贴 token。程序会检查四张目标表，并按需补齐 Topic ID/提案 URL 字段。
4. 在浏览器中打开 `http://127.0.0.1:8765/`。勾选自动打开时，启动器会代为打开。
5. 点击“刷新并自动同步”。

### Windows 11 25H2 / Smart App Control

如果系统阻止 `.bat`，可直接双击 `spark_launcher.pyw`。选择“本机快速”时，关闭所有工作台网页后会自动释放端口。

如果电脑没有关联 `.pyw` 文件，请在项目根目录打开 Windows Terminal，依次运行：

```powershell
py -3 -m spark_web.setup
py -3 -m spark_web.server --auto-shutdown
```

第二条命令运行期间不要关闭终端窗口；工作台会自动打开浏览器。

从旧浏览器版升级时请先阅读 `UPGRADE_BROWSER_V2.md`；升级包不会覆盖 `.env`、任务 JSON、SQLite 数据库、看板缓存或知识库。

真实 token 只写入本机 `.env`，不要把 `.env` 发送给其他人。

## 自动提取

自动从论坛文字提取金额、钱包、交易和日期需要 `.env` 中已有以下任意一项：

- `SPARK_AI_API_KEY`
- `SPARK_KIMI_API_KEY`

字段缺失或相互冲突时，作业会停在 `needs_input` 或 `conflict`，不会写入猜测数据。可在“手动执行”页修正 JSON 后继续。

## 与 Notion MCP 的关系

项目保留了 `notion_mcp_config.toml.example`，可供 Codex 等交互式客户端连接官方 Notion MCP。
但 Notion 官方 MCP 目前要求交互式 OAuth，官方尚不支持无人值守授权。因此本地自动任务使用同一家公司提供的 Notion REST API；两者写入的是同一个复制版 Dashboard。

## 团队模式

本机单人使用时保持：

```dotenv
SPARK_TEAM_MODE=0
```

团队部署前，在同一主机使用私有 HTTPS 反向代理（工作台监听本机 `127.0.0.1`）。代理需保留浏览器的 Origin 并覆盖设置 `X-Forwarded-Proto: https`。将浏览器访问的网址（仅协议、域名和可选端口）填入 `SPARK_TEAM_HTTPS_ORIGIN`。不要把服务直接暴露在局域网 HTTP 或公网。

团队登录不再使用 Talk 账号密码。快速隧道取得 HTTPS 域名后，启动器会更新 `SPARK_TEAM_HTTPS_ORIGIN`，并为 `xingtianchunyan`、`zz_tovarishch`、`Hanssen`、`yixiu.ckbfans.bit` 各生成一把不同的访问密钥。密钥在当前隧道周期内有效、最长 5 天、只能使用一次，新批次会使旧批次全部失效。数据库只保存 HMAC-SHA256 哈希，登录过程不会请求 Talk 校验密码。

服务与隧道进程必须在 `.env` 中共享一个持久、随机的 `SPARK_SESSION_SECRET`。缺少该配置时，隧道和手动签发命令都会拒绝生成密钥，避免签发无法登录的密钥。此值不是成员登录密钥，不要使用 Talk 密码，也不要发送给成员。

```dotenv
SPARK_TEAM_MODE=1
SPARK_TEAM_HTTPS_ORIGIN=https://review.example.org
SPARK_SESSION_SECRET=由管理员在本机生成的长随机值
```

### 一键完全重启与复制访问信息

双击 `spark_launcher.pyw` 或 `启动工作台.bat`，选择“团队服务”并勾选“启动新公网隧道”，然后点击“完全重启”。启动器会先关闭当前项目已有的服务和隧道，并等团队服务启用登录后再开放隧道。它通过项目路径、服务端口和经身份校验的 PID 文件识别进程。

本次隧道和密钥就绪后，启动器显示一个域名和四把成员密钥，可在面板复制或查看本机 `current_access.txt`。完全重启共用约一分钟时限，公网隧道未及时就绪时会保留已启动的本机团队服务并提示原因。每次成功重建隧道都会更换域名并签发新批次。

请把域名和对应成员的密钥分别私下发送；不要把五行全部发给每一位成员或发到群里。该文件已排除 Git 并限制为当前 Windows 用户可访问。无需重建隧道时，可在项目根目录重新签发：

```powershell
python -m spark_web.access_codes --url https://review.example.org
```

已明确绑定四个 Talk 身份之一的工作台用户保留原角色；首次登录的其他成员默认取得审阅权限。旧本地密码、Talk 密码和旧 `SPARK_TEAM_ALLOWED_TALK_USERS` 均不能用于团队登录。

如需为委员会成员配置额外角色，管理员可显式绑定对应的 Talk 用户名：

```powershell
python -m spark_web.manage_users xingtianchunyan --role administrator --forum-username xingtianchunyan
```

上述命令仍会要求输入一个本地密码以维护数据库兼容性；请使用独立随机密码，不要输入 Talk 密码。如旧 `spark_task_data.json` 存有 `nervos_password`，可停服后删除该字段并保留其余数据。

草稿审阅不会发帖。正式发布由绑定论坛身份且有发帖角色的成员单独确认，输入的论坛密码只用于该次请求。如果论坛要求双因素验证，可从确认窗口打开原帖，在 Talk 网页手动发布。

### Netlify 固定网址

Netlify 提供一个可长期收藏的 `*.netlify.app` 入口。成员打开入口会跳到当前 Cloudflare 隧道，并在工作台页面照常输入本人一次性访问密钥。保活进程会在公网检查成功后同步隧道地址，重建隧道时也会自动更新。电脑休眠、断网或停止团队服务期间，入口可能暂时无法访问。

首次连接时，在新版启动器点击“固定网址设置”，输入 Netlify 项目网址，以及该项目环境变量 `SPARK_NETLIFY_PUBLISH_TOKEN` 的值。随后选择“团队服务”，勾选“启动新公网隧道”并完全重启。可以把固定网址发给成员，四把访问密钥仍按成员分别发送。同步令牌只在 Netlify 项目设置和本机配对时使用。

自行部署时，将 `deploy/netlify` 作为独立 Netlify 项目。先在项目环境变量中设置 `SPARK_NETLIFY_PUBLISH_TOKEN`，值为随机生成的 64 位小写十六进制字符串，再在该目录执行 `npm ci` 和 `netlify deploy --prod`。

## 运行测试

```powershell
python -m unittest discover -s tests -v
```

不要同时运行旧 Tkinter 版和浏览器版修改任务数据。浏览器版启用后，应以它作为唯一写入端。
