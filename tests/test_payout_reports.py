"""Report discovery is independent of the ledger, RPC and historical snapshots."""
import unittest
from spark_web import execution_signals, payout_reports


FIRST = "0x" + "a1" * 32
FINAL = "0x" + "b2" * 32
OTHER = "0x" + "c3" * 32


def post(text, floor=1, username="xingtianchunyan", **kw):
    return dict(cooked=text, username=username, post_number=floor, **kw)


class ReportSources(unittest.TestCase):
    def test_independent_topic_or_reply_and_card(self):
        body = (f'<p>启动资金 15 CKB</p><aside class="onebox" '
                f'data-onebox-src="https://explorer.nervos.org/transaction/{FIRST}">'
                f'Preview {OTHER}</aside><p>结项资金 60 CKB '
                f'<a href="https://explorer.nervos.org/en/transaction/{FINAL}">尾款凭据</a></p>')
        result = payout_reports.scan([post(body)], "Completion", "Spark Program | Foo 结项报告")
        self.assertEqual(result['hashes'], [FIRST, FINAL])
        self.assertFalse(result['incomplete'])
        notice = post('<h1>结项报告详情 / Detailed Final Report</h1>' + body, 23, "ZZ_tovarishch")
        result = payout_reports.scan([notice, post(body, 31)], "Completion", "结项报告")
        self.assertEqual(result, dict(kind="结项报告", floor=23, hashes=[FIRST, FINAL], incomplete=False,
                                      digest=execution_signals.request_digest(
                                          "zz_tovarishch " + execution_signals.applicant_text(notice))))

    def test_only_committee_reports_not_requests_quotes_or_approvals(self):
        body = f"<p>结项报告</p><p>已支付 150 CKB {FIRST}</p>"
        for p in [post(body, username="applicant"), post(body, hidden=True), post(body, user_deleted=True),
                  post(body, deleted_at="2026-12-20"), post(f'<aside class="quote">{body}</aside>'),
                  post(f'<blockquote>{body}</blockquote>'), post(f'<pre>{body}</pre>'),
                  post("[quote=reviewer]" + body + "[/quote]"),
                  post("委员会已批准项目，请在结项时提交结项报告。"),
                  post("The committee has completed its review of the project."),
                  post("We have approved this project. Please submit a final report."),
                  post("待发布的结项报告草稿"), post("并非结项报告")]:
            with self.subTest(p=p):
                self.assertIsNone(payout_reports.scan([p], "Completion"))
        for status in ["In-Progress", "Pending", "Closure"]:
            self.assertIsNone(payout_reports.scan([post(body)], status))

    def test_ignore_demonstrations_deposits_returns_and_unreleased_amounts(self):
        result = payout_reports.scan([post(f"""
           <h2>1. 结项评价 / Final Evaluation</h2>
           <p>https://pudge.explorer.nervos.org/transaction/{OTHER}</p>
           <p>主钱包已支付到项目多签 {OTHER}</p>
           <p>已发放 11 CKB {FIRST}</p>
           <p>退款交易 {OTHER}</p>
           <p>测试网演示 {OTHER}</p>
           <blockquote>尾款已发放 {OTHER}</blockquote>
           <p>尾款待支付 {OTHER}</p>
           <p>Final payment pending {OTHER}</p>
           <p>4. 委员会复盘</p>
           """, 9)], "Completion")
        self.assertEqual(result["hashes"], [FIRST])

    def test_incomplete_no_proof_and_repeated_transaction_across_installments(self):
        for body in ["项目总资金 1,500 USD", "已发放 800 CKB",
                     f"启动资金 {FIRST}\n中期资金 {FIRST}\n结项资金 {FINAL}",
                     f"启动资金 {FIRST}\n结项资金 2,000 CKB",
                     f'演示 <a href="https://pudge.explorer.nervos.org/transaction/{OTHER}">测试</a>']:
            result = payout_reports.scan([post("独立项目结项报告\n" + body)], "Completion")
            self.assertTrue(result['incomplete'])
        self.assertEqual(result['hashes'], [])

    def test_consecutive_payments_cannot_hide_unverified_parts(self):
        result = payout_reports.scan([post(f"结项报告\n首款已发放 {FIRST}\n尾款已发放给申请人 {FINAL}")], "Completion")
        self.assertFalse(result["incomplete"])
        self.assertEqual(result["hashes"], [FIRST, FINAL])
        for body in [f"First payment 10 CKB {FIRST}\nFinal payment 50 CKB",
                     f"First payment 10 CKB {FIRST} / Final payment 50 CKB",
                     f"First installment 10 CKB {FIRST}\nSecond installment 20 CKB\nFinal payment 50 CKB {FINAL}",
                     f"首款已发放 {FIRST}\n尾款由多签支付给申请人 {FINAL}",
                     f"首款已发放 {FIRST}\n尾款已发放给申请人",
                     f"已发放 10 CKB {FIRST}\n已发放 50 CKB"]:
            with self.subTest(body=body):
                result = payout_reports.scan([post("结项报告\n" + body)], "Completion")
                self.assertTrue(result["incomplete"])

    def test_ethereum_links_in_cards_anchors_and_visible_text_only(self):
        url = "https://etherscan.io/tx/" + FINAL
        for evidence in [f'<a href="{url}">付款链接</a>',
                         f'<aside class="onebox" data-onebox-src="{url}">Preview</aside>', url]:
            with self.subTest(evidence=evidence):
                result = payout_reports.scan([post(f'结项报告\n首款 {FIRST}\n尾款 {evidence}\n'
                                                   f'<blockquote>https://etherscan.io/tx/{FIRST}</blockquote>\n'
                                                   f'测试 https://etherscan.io/tx/{OTHER}')], "Completion")
                self.assertEqual(result["hashes"], [FIRST, FINAL])
                self.assertEqual(result["ethereum_hashes"], [FINAL])
                self.assertFalse(result["incomplete"])

    def test_table_layout_and_hash_deduplication(self):
        result = payout_reports.scan([post(f"""
           <h1>Completion Report: An example project</h1>
           <h2>1. 结项评价 / Final Evaluation</h2>
           <table><tr><th>发放 / Installment</th><th>交易哈希</th></tr>
           <tr><td>第一次 / 1st</td>
           <td>120 USDI</td><td><a href="https://explorer.app5.org/zh/transaction/{FIRST}">{FIRST}</a></td></tr>
           <tr><td>第二次 / 2nd</td><td>600 USDT</td><td>
           <a href="https://etherscan.io/tx/{FINAL}">Hash</a></td></tr></table>
           """)], "Completion")
        self.assertEqual(result['hashes'], [FIRST, FINAL])
        self.assertFalse(result['incomplete'])

    def test_termination_notice_only_transfers_to_recipient(self):
        result = payout_reports.scan([post(f"""
            <p>星火计划：终止对 CKB Tool 项目的资助</p>
            <h4>已发放资金 / Funds Already Disbursed</h4>
            <p>首笔资助 20%</p><p>交易哈希：{FIRST}</p>
            <p>剩余资金：不再发放，退回主钱包</p><p>交易哈希：{OTHER}</p>
            """, 19)], "Closure")
        self.assertEqual(result['kind'], "终止公告")
        self.assertEqual(result['hashes'], [FIRST])
        self.assertTrue(result['incomplete'])
