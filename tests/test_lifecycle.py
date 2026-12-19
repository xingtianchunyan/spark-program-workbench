"""Offline, redacted decision excerpts. No forum or tracking cache required."""
import unittest

from spark_web import execution_replies, lifecycle


class Lifecycle(unittest.TestCase):
    def check(self, status, *cases):
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(lifecycle.event_status(text), status)

    def test_december_17_regressions(self):
        # Reduced examples of the five false Completion events, not full posts.
        for key, text in (
            ("11446/3", "We are pleased to inform you that the Spark Program Committee has conditionally "
             "approved the Example proposal for 400 USD. You may request the remaining 80% as work progresses "
             "or at completion."),
            ("11421/3", "The committee has conditionally approved your proposal. "
             "The final installment is payable upon completion."),
            ("11218/11", "Your proposal has been **conditionally approved**.\n"
             "You may request the balance at completion."),
            ("11396/6", "立项通过。申请人可在结项时申请尾款。"),
        ):
            with self.subTest(post=key):
                self.assertEqual(lifecycle.event_status(text), "In-Progress")
        with self.subTest(post="11041/20"):
            self.assertIsNone(lifecycle.event_status(
                "The committee has completed its review. The deliverables do not yet meet the acceptance criteria. "
                "There is insufficient evidence to approve the review. Fewer testers completed the survey."))

    def test_approval_including_terms(self):
        self.check("In-Progress",
                   "The committee has approved your proposal. M1 scope: demo",
                   "Your proposal has been conditionally approved.",
                   "Hi @reviewer, we are pleased to inform you that the Spark Program Committee has "
                   "conditionally approved the Sample: indexing for wallets proposal for 400 USD.",
                   "Hello, your proposal has been approved.",
                   "The Spark Program Committee has **conditionally approved** the Sample proposal, "
                   "with a funding amount of 580 USD (100% paid in CKB, at 0.000899 USD/CKB).",
                   "星火计划委员会已有条件通过《Example》，资助金额为 400 美元（100% 以 CKB 支付）。"
                   "启动时发放 20%，其余 80% 可按进展申请或在结项时领取。",
                   "委员会同意立项，申请人可在结项时申请尾款。",
                   "立项通过。", "有条件通过立项。", "您好，委员会有条件批准本提案。",
                   "该项目已正式立项。")

    def test_older_grant_notices_including_exchange_rate_parentheses(self):
        # Keep the grammar and punctuation of each notice without depending
        # on its project ID, wallet, amount or current forum classification.
        self.check("In-Progress",
                   "I’m glad to share that the Spark Program Committee has approved your Sample proposal "
                   "for a grant of 680 USD (paid in CKB).\n"
                   "The grant is approved under the following condition: please include user feedback.",
                   "I’m glad to share that the Spark Program Committee has approved your DemoName proposal "
                   "for a grant of 520 USD.",
                   "We are pleased to inform you that the Spark Project Committee has approved Sample’s "
                   "application, with a funding amount of $1,000 (paid entirely in CKB, at 0.001 USD per CKB). "
                   "The balance may be received after the project is completed.",
                   "We are pleased to inform you that the Spark Program Committee has approved the Example "
                   "proposal, with a funding amount of 1280 USD (100% paid in CKB, 0.001012 USD/CKB, "
                   "1,264,822.13 CKB; $1280 * 100% @0.001012 = 1,264,822.13 CKB).\n"
                   "The remaining costs will be paid upon successful project completion.")

    def test_older_pending_rounds(self):
        self.check("Pending",
                   "The review of the Example grant application remains pending, pending further clarification "
                   "and revision of the proposal.",
                   "经委员会讨论，提案目前为 Pending（待处理）。请在修订稿中说明以下两点。",
                   "After review by the Spark Program committee, your proposal’s status is Pending. "
                   "This is not a rejection, but an invitation to revise and resubmit.",
                   "After review by the Spark Program Committee, your proposal is currently pending. "
                   "This is not a rejection; rather, we invite you to revise your proposal.",
                   "After review by the Spark Program committee, your proposal’s status will remain Pending, "
                   "and they would like you to provide explanations regarding the following two issues.",
                   "Following a review by the Spark Program Committee, your proposal remains pending.")

    def test_phase_and_payment_decisions_do_not_change_project_status(self):
        self.check(None,
                   "The committee has approved your milestone proposal for a grant of 50 USD.",
                   "The committee has approved your revised budget proposal for 40 USD.",
                   "The committee approved your phase 2 proposal.",
                   "We approved your interim funding proposal.",
                   "We approved your final acceptance proposal.",
                   "The committee has approved your payment application for 50 USD.",
                   "The committee has approved the milestone payment for your project proposal.",
                   "The committee is prepared to approve the request for a 40% interim payment after review.",
                   "The committee has approved your proposal’s first installment.",
                   "Your proposal’s payment status is pending.",
                   "The review of the first installment remains pending.",
                   "Your proposal's status is not pending.",
                   "If your proposal’s status will remain Pending, please wait.",
                   "The committee has not approved your Sample proposal for a grant of 500 USD.",
                   "I’m glad to share that the committee has approved your Example proposal for a grant "
                   "of 300 USD (all in CKB; final amount to confirm); the project has been closed.",
                   "经委员会讨论，提案目前并非 Pending（待处理）。",
                   "经委员会讨论，拨款申请目前为 Pending（待处理）。")

    def test_legacy_completion_decisions(self):
        self.check("Completion",
                   "The committee has completed its final evaluation; therefore, the committee "
                   "has approved the project’s completion. Please explain the late application.",
                   "很高兴地与你分享， 委员会已经通过了 Sample Wallet 项目的结项评估。"
                   "文档同步后再支付余款。",
                   "最后一期款项：80%，123,456 CKB 已拨付完毕。请查收您的账户。\n"
                   "交易哈希：[已隐藏]\n恭喜您成功完成 sample-lock 提案！",
                   "The committee has completed its final review. Congratulations to Demo "
                   "on the successful completion of the proposal.\n"
                   "The final installment has been disbursed.")

    def test_legacy_project_and_funding_closures(self):
        self.check("Closure",
                   "经过委员会的慎重评估，我们遗憾地宣布，对 Demo 项目的资助已正式终止。\n"
                   "After careful evaluation by the committee, we regret to announce that "
                   "the funding for the Demo project has been officially terminated.",
                   "经过委员会的慎重评估，我们遗憾地宣布，对 Developer Guide 项目的资助已正式终止。"
                   "申请人声称已经完成全部工作。",
                   "However, after careful review and consideration, the committee has decided "
                   "to discontinue the project. The reasons are as follows:",
                   "经过委员会慎重评估，我们遗憾地宣布，对 Sample RGB++ Swap 项目的资助已正式终止。\n"
                   "结项交付物审核阶段\n申请人提交结项交付物后，委员会完成了审核。",
                   "The committee has decided to discontinue funding for this project.",
                   "委员会决定终止对该项目的资助。")

    def test_legacy_lookalikes_do_not_close_a_project(self):
        self.check(None,
                   "最后一期款项：80%，123,456 CKB 已拨付完毕。请查收您的账户。",
                   "恭喜您成功完成 sample-lock 提案！",
                   "最后一期款项：80%，123,456 CKB 已拨付完毕。恭喜您成功完成 M1 提案！",
                   "委员会已经完成了 Sample 项目的结项评估。",
                   "委员会尚未通过 Sample 项目的结项评估。",
                   "恭喜您完成结项报告。",
                   "Congratulations to Demo on the successful completion of the proposal.",
                   "The committee has completed its final review. Congratulations to Demo "
                   "on the successful completion of the M1 report.",
                   "The committee has completed its final evaluation; therefore, the committee "
                   "has not approved the project's completion.",
                   "Spark Program: Termination of Funding for Example Project",
                   "If no update is received, the committee has decided to discontinue the project.",
                   "The committee has decided to discontinue the current installment.",
                   "The committee has decided to close this matter.",
                   "经过委员会慎重评估，我们遗憾地宣布，对 Demo 项目的资助尚未正式终止。",
                   "委员会决定终止对该项目的资助。委员会同意项目结项。",
                   "委员会已经通过了 Sample 项目的结项评估。更正：该项目的结项评估并未通过。",
                   "委员会决定终止对该项目的资助。更正：委员会已撤回终止资助决定。",
                   "The committee approved the project’s completion. Correction: project completion "
                   "has not been approved.",
                   "The committee has decided to discontinue the project. "
                   "We have withdrawn the decision to discontinue the project.",
                   "The committee has decided to discontinue the project. "
                   "Correction: the project has not been terminated.")

    def test_final_notices(self):
        for zh in (True, False):
            for partial in (True, False):
                self.check("Completion", execution_replies.completion_notice(
                    "Example", "1,000 CKB", partial=partial, zh=zh, pending="500 CKB"))
        self.check("Completion",
                   "We approved project completion.",
                   "The committee has approved the project’s completion.",
                   "The committee has completed its final review and approved the project’s completion.",
                   "Based on the accepted portion of the work, the committee has approved the project’s completion.",
                   "This project has been successfully completed.",
                   "The project has passed final acceptance.",
                   "委员会已完成最终评审，同意项目结项。",
                   "委员会同意按已验收的部分结项。",
                   "该项目已正式结项。")

    def test_other_decisions(self):
        self.check("Closure", "委员会决定关停该项目。", "最终交付未达到约定的验收标准，委员会决定关停该项目。",
                   "The committee has decided to terminate the project.", "We have closed this project.")
        self.check("Rejection", "委员会决定拒绝该提案。", "Your proposal has been rejected.",
                   "The committee has completed its review and, after careful discussion, "
                   "regrets to reject the Example proposal at this time.")
        self.check("Pending", "The committee has moved this application to Pending status.",
                   "The proposal remains Pending while we review the update.", "This proposal is Pending.",
                   "Pending; do not treat this as Rejection.", "The status of your proposal is **Pending**.",
                   "After review by the Spark Program committee, your proposal has been assigned a status of **Pending**.")

    def test_no_decision_about_the_project(self):
        self.check(None,
                   "The committee has completed its final review.",
                   "The committee approved the milestone for this proposal.",
                   "The committee has approved a disbursement of 400 USD.",
                   "The committee has approved a final payment of 400 USD. The payment is pending.",
                   "Congratulations on the successful completion of the first milestone!",
                   "The committee has completed its final review. Congratulations on the successful completion of M1!",
                   "委员会已通过里程碑的交付评审。委员会已批准尾款 180 CKB。",
                   "项目结项后可申请剩余资助。请在结项时申请尾款。",
                   "The final installment is payable upon completion.", "We have closed the thread.",
                   "The committee has completed its review. The application needs clarification.")

    def test_negation_conditional_question_and_conflict(self):
        self.check(None,
                   "This project has not been completed.", "The committee has not approved this proposal.",
                   "This is not a rejection.", "We have not closed this project.",
                   "Hello, if your proposal has been approved, please update the thread.",
                   "尚未立项通过。", "有条件通过立项？", "待立项通过后再通知。",
                   "The project has been completed?", "The project will be closed upon completion.",
                   "If approved, the committee has decided to close this project.",
                   "该项目尚未结项。", "委员会并未批准项目结项。", "项目未完成验收。", "本次并非拒绝。",
                   "如未履约，委员会决定关停该项目。", "委员会决定关停该项目？",
                   "The committee has approved this proposal. The project has been completed.")
