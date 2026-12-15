# Spark Workbench · Talk 跟随 — 隐私说明 / Privacy Policy

适用于浏览器扩展 Spark Workbench · Talk 跟随（v1.1，2026-12-15）。

## 使用范围

本扩展仅用于让 Spark Program Workbench 的项目浮窗跟随当前 Nervos Talk 帖子，并从工作台打开相应帖子或楼层。安装扩展不会授予工作台访问权限。

- 在打开项目浮窗并启用「跟随 Talk」时，扩展根据标签页、窗口焦点和网址变化检查浏览器允许读取的当前标签页 URL。它只解析 https://talk.nervos.org/t/ 下的主题编号与楼层，不读取帖子正文，不查询浏览历史。离开帖子时可能发送清空跟随状态的通知。
- 只有本次浏览器会话内已订阅的工作台标签页会收到主题编号和楼层。支持的工作台为 https://spark-workbench-pilot-production.up.railway.app 以及本机 http://127.0.0.1:8765 和 http://localhost:8765 。同时打开多个跟随浮窗时，各自都会收到。工作台可据此向其服务端请求对应的项目记录。扩展不传送完整浏览记录、网址参数或页面内容。
- 在浮窗点击帖子链接时，扩展校验目标并打开 Nervos Talk，由浏览器正常访问该论坛。点击工具栏图标时，扩展仅在当前页检查是否为受支持的工作台并尝试重新连接。
- 扩展只在浏览器会话存储中保存订阅标签页的编号和开关状态。取消勾选、关闭浮窗或关闭工作台标签页会移除对应订阅，浏览器会话结束后清除。扩展不保存帖子访问日志，不读取钱包、私钥、密码或 Cookie，不含广告、分析或独立数据收集服务。
- 数据仅用于上述用户可见的跟随和导航功能，不出售、不用于广告或信用评估，也不提供给数据经纪商。扩展遵守 Chrome 网上应用店用户数据政策中的有限使用要求。论坛和工作台自身的登录、业务数据与记录由各自服务管理。
- 可在浮窗中取消「跟随 Talk」停止同步，或在浏览器扩展管理中停用或卸载扩展。隐私问题可通过 Chrome 网上应用店中开发者的联系渠道提出。请勿公开提交凭证或委员会内部资料。

## English

Spark Workbench · Talk Follow links the Spark Program Workbench project window to the active Nervos Talk topic. It grants no access to the workbench itself.

While a floating window has Talk following enabled, the extension checks the active tab URL available to it when tabs, focus or URLs change. It extracts only the topic and post numbers from Nervos Talk topic URLs. It sends those numbers, or a reset notification, to each subscribed workbench tab in this browser session. Supported origins are listed above. The workbench can request matching project records from its own server. The extension does not read post text or browse the history database. It does not forward full browsing logs, query strings or page contents.

When you open a forum link in the floating window, the extension validates the destination and opens the topic on Nervos Talk. Clicking the toolbar icon checks the current page and reconnects only a supported workbench. Session storage holds only subscribed tab IDs and flags. Subscriptions are removed on unsubscribe, floating window closure or tab closure and cleared on browser session end. No topic log, password, wallet key or cookie is collected by the extension. The workbench and forum manage their own account and business records.

Data use is limited to the visible following and navigation features, in compliance with the Chrome Web Store User Data Policy including its Limited Use requirements. No sale, advertising, credit profiling, data brokers, analytics or separate collection service is involved. Uncheck 跟随 Talk to stop following, or disable or remove the extension through your browser. Contact the developer via the Chrome Web Store listing with privacy questions. Do not include credentials or internal committee information in public reports.
