# Spark 网页入口

域名 workbench.nervospark.org 已由账户管理员绑定到 spark-workbench。使用模块 Worker，入口为 worker.mjs。只更新代码，不重新创建 Worker、路由或 DNS。workers.dev 和其他域名的请求将被拒绝。此目录内没有发布密钥。

## 依赖与顺序

1. 保留 Railway 公开域名和原有 HTTPS 来源。在工作台服务设置 SPARK_WEB_ALIAS_ORIGIN=https://workbench.nervospark.org，值不带尾斜线。新来源仅在团队纯钱包模式可用。没有此变量时默认只接受原来源。
2. 先发布工作台，核对原站版本。确认设置页给出的服务器地址仍为 https://spark-workbench-pilot-production.up.railway.app/mcp。MCP 授权、令牌、发现文档统一留在原站。
3. 记录原 Worker 版本，再更新现有 Worker 的代码。请求的 Host 随固定的 Railway 上游确定，Origin 保持浏览器原值。不要允许任意上游、通配来源、自动跟随外部重定向或缓存登录页面。不要记录请求体、Cookie、登录凭据或授权头。Worker 部署权限应仅授予信任的维护人员。
4. 新站应保持地址栏不变，首页、脚本和健康检查可读。未登录工作台返回 401。新站的 /mcp 与 OAuth 路径应返回 404。Worker 只为商店正式扩展的特定侧栏接口放行其来源，工作台继续检查会话和 CSRF。扩展与工作台独立发布。
5. 如有异常，先恢复前一个 Worker 版本，继续使用旧入口。移除 SPARK_WEB_ALIAS_ORIGIN 并重新部署可关闭额外登录来源。必要时回退工作台代码，不自动恢复卷或覆盖新记录。

控制台使用的兼容日期应覆盖 2026-12-01 的相关能力。上传使用 FixedLengthStream 传递长度，最大 50,000,000 字节。没有明确长度的请求超过 2,000,000 字节会被拒绝。工作台接口仍各自限制大小。

## 复验

使用一次性工作台目录及空白 SPARK_DATA_DIR。Python 需要 MCP、Playwright 和 Chromium 测试依赖，Node 使用 24。在工作台根目录执行以下命令。测试使用临时四个测试网地址、临时数据库和本地 HTTP 处理器。Miniflare 拦截全部 Worker 回源，不向线上发起测试写入。

```bash
export SPARK_DATA_DIR="$(mktemp -d)"
(cd deploy/railway/wallet-auth && npm ci --ignore-scripts && npm run build && npm test)
PYTHONPATH=.:tests python3 -m unittest -v test_wallet_auth test_mcp_client_ui test_committee_mcp test_security test_wallet_picker_frontend
cd deploy/cloudflare
npm install --ignore-scripts --no-audit --no-fund
SPARK_TEST_APP=../.. node --test worker.test.mjs integration.test.mjs
```

参考 [Cloudflare 请求处理](https://developers.cloudflare.com/workers/runtime-apis/request/) 与 [FixedLengthStream](https://developers.cloudflare.com/workers/runtime-apis/streams/transformstream/)。
