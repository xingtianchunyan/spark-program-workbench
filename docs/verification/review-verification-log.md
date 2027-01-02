# 复验记录与后续维护

[返回规范](../Spark-Review-Lifecycle.md) · [验收矩阵](../acceptance/review-matrix.md) · [历史批次原文](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#verify)

<a name="how"></a>

## 怎样记录下一次变更

**只改措辞或修正链接，无需新开一批。** 改动了行为，或有新的联调结论时，在 `docs/acceptance/runs/` 添加一个 `YYYY-MM-DD-NN.json`。日期按北京时间，NN 是当日两位顺序号。每批对应一个目标分支和一个实际核对的完整提交号。多项共用本批基线，已有 PR 直接链接该批，不再手填提交号或另写周报。

以下是填写示例，不是新增验证记录。复制后替换提交号和实测结果。样例使用的场景见[候选与直接保存](#candidate)。

```json
{
  "target": "main",
  "commit": "98c41ffc1a994e43cf1e88b23f2d5f2f93e2d0ff",
  "items": {
    "D-02": {
      "status": "partial",
      "result": "生成替换候选时，目标选项和版本须同时有效。",
      "positive": "主题 101，同一目标三项齐全，模拟模型返回候选，HTTP 200。",
      "negative": "只移除手动目标标记，HTTP 400，模型调用 0 次。",
      "storage": "两次读回原稿，正文和修订号均不变。",
      "ui": "只查源码，未复验真实按钮。",
      "next": "从编辑器选择原稿到确认保存，复验版本冲突时输入仍在。"
    }
  }
}
```

- 目标限 `main`、`railway-pilot` 或 `review-extension`。同一事项只替换本端上一条。无关端不动。分支短号代表最后登记的技术基线，查询某项时以该项批次为准。交付后发现旧批有误时，按新的复核日期追加更正。
- `result` 写影响和范围。正反例要能复现，注明样本、身份、材料和关键差异。写清实际读回、界面验证方式及限制。缺少证据时如实写“未测”。只查源码不能说明点击成功。JSON 各值用单行文字，表格分隔符请用中文顿号。
- `partial`、`blocked`、`unknown` 依次表示部分覆盖、已复现缺陷、未验证。均需 `next` 说明还差什么。`verified` 仅表示本范围通过，去掉 `next`。T44、T47、T48 还须有 `signoff` 指向仓库中**对应事项的签认原文**，可用 PR 或议题的具体评论链接。没有可公开引用的记录时保留待验，不上传内部材料。这里的链接仅是对公开登记的要求，不指定业务授权方式或人员。检查器只检查链接形式，合并人需核对原文、身份、范围和时间。
- 同一文件名冲突时保留两份证据并按实际顺序重新编号。若两批影响同端同项，后一批应写清哪些能力保留、哪些撤回。变更前应对照最近一批，防止并行修改丢失范围。历史批次文件保留在原处。矩阵保留全部批次链接与内容摘要。第一次生成前先核对输入，之后修正请追加新批。若生成时报批次丢失或改写，请先从版本库恢复原文件。若矩阵和原始记录同时被改动或删除，仍须从 Git 差异核查，不以校验通过代替历史审阅。
- 目录里的 `initial` 和三个初始提交是本次迁移快照，`recorded` 只用于该快照。历史记录不是对任意后续提交的全量通过声明。新编号只加 `title`、`paths` 与空对象 `initial`。测试改名时先更新现行路径，历史命令仍在原提交执行。
- [生成和校验](../Spark-Review-Lifecycle.md#maintenance)只使用 Python 标准库。新测试由仓库已有 PR 测试发现机制运行，直接推送须先在本地运行。检查器会提示部分缺少引用的版本状态语句。现行规则应写判断条件，变化中的客户端状态应引用矩阵里的具体编号。检查器不联网确认提交、部署或签认真实性。

## 2027-01-02　重整规范前的隔离核对

代码取自 [4e4ccb3](https://github.com/xingtianchunyan/spark-program-workbench/tree/4e4ccb3f02a3d3bf2b68a26157c248087552657f)，功能基线 [98c41ff](https://github.com/xingtianchunyan/spark-program-workbench/commit/98c41ffc1a994e43cf1e88b23f2d5f2f93e2d0ff)。每次使用临时数据目录，未连生产或在线模型。以下为本批记录，之后的变化看矩阵。

<a name="candidate"></a>

### 接口与页面相互核对

| 场景 | 正常操作和反例 | 观察与限制 |
| --- | --- | --- |
| 单帖替换候选 | 模拟主题 101，固定身份和草稿三项，保留或移除 `manual_destination: true` | 传齐返回 200，模型替身调用一次。漏传返回 400，未调用模型。两次原稿正文与修订号不变。[网页组包](https://github.com/xingtianchunyan/spark-program-workbench/blob/4e4ccb3f02a3d3bf2b68a26157c248087552657f/spark_web/static/app.js#L2756)已传标记 |
| 原 ID 再生成与付款重试 | 覆盖同一草稿、使用过期修订、付款通知重复请求 | 正常再生成保留原周和 ID，过期拒写。满足条件的相同付款通知可复用未处理的原稿，改过凭据再试会冲突。使用模拟交易，未证明真实支付 |
| CellCat 预审 | 取第 1、20、22、23 楼公开节选，模拟时钟和意见，使用联络员与三位表决委员各自独立的会话 | 22 楼两人只留言、同楼两人确认、材料到 23 楼两人确认。拒绝票均为 3，待复核分别为 0、0、1，只有中间一组形成拒绝纪要。[三组详细条件](../spec/review-rules.md#vote-summary) |
| 跨周 | 无面板、三项皆空、19 个楼层无法核对、整组不可比 | Node 模拟 DOM 验证组件，首次 400 后去参重读按源码核对。未验证真实浏览器点击 |
| 语义保真 | 以 Tranfr 10644/7、MeterNet 11041/13、CKB-VM 10562/27 的样例分别构造相反要求 | 三条反向模拟正文均返回 200、新增可读回，未新增指明方向错误的警告。不能将入队、通用警告或 5xx 当作保真通过。[原始差异与回放范围](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#semantic-check) |

### 本批复跑范围

在上述提交的隔离副本根目录执行，以下 112 项通过。试跑整模块时 3 个浏览器类因本机缺少 Chromium 可执行文件未能启动，命令中这三个模块仅列实际跑完的非浏览器类。另在同样的隔离条件下运行 `python -B -m unittest test_review_focus`，5 项通过，涵盖跨身份读取、错楼与过期版本。未执行全量工作台回归。

```sh
PYTHONPATH=.:tests SPARK_DATA_DIR="$(mktemp -d)" python -B -m unittest \
  test_payment_edits test_first_payment test_draft_generation test_ballot_provenance \
  test_payment_advice test_review_thread test_review_cross_week test_review_format_http \
  test_review_references test_review_calendar test_review_topic_refresh test_committee_contract_detail \
  test_draft_destination.ManualDestination test_completion_picker.CompletionPickerAPI \
  test_matter_note_integration.NoteGuards test_cellcat_replay test_spark_public_replies
```

额外使用交付包的四个临时模块做交叉核对，涉及投票摘要、跨周组件、模型输入和语义反例。共 6 项，5 项正常通过，1 项语义反转预期失败。这些临时模块未并入工作台。三组反向请求另逐条保存读回，不能用预期失败代替这一步。

本次采用仓库内置公开节选、模拟条件和模型替身。完整五份原抓件未在此环境复跑。复算原批须对齐[原批窗口和命令](../archive/Spark-Review-Lifecycle-legacy-4e4ccb3.md#replay-steps)，记录主题、楼层、帖子 ID、正文版本、抓取时间及指纹。换批次另记清单，缺件或未传抓件目录时明确写内置样例，不能沿用原批结果。
