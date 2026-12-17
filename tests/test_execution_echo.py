"""One formal decision per scope, plus all the evidence and requests."""
import unittest

from spark_web import execution_echo


class ExecutionEchoTests(unittest.TestCase):
    def test_only_remove_a_full_matching_outcome(self):
        evidence = "The demo used two signers. All 40 tests passed."
        for row, echo in [
            (dict(decision="通过评审", milestone_id="M2"), "**We’ve approved M2.**"),
            (dict(decision="通过评审"), "The committee accepted the deliverables for this milestone."),
            (dict(decision="通过评审"), "委员会已通过本次里程碑。"),
            (dict(decision="未通过评审"), "The milestone did not pass review."),
            (dict(decision="同意拨款"), "The payment has been approved."),
            (dict(decision="完成"), "The project is complete."),
            (dict(decision="通过并结项"), "We approved project completion."),
            (dict(decision="关停且不再拨款"), "The committee has decided to terminate the project."),
            (dict(decision="关闭", closure_scope="funding"), "We have discontinued funding."),
        ]:
            with self.subTest(row=row, echo=echo):
                self.assertEqual(execution_echo.clean(echo + " " + evidence, {}, row), evidence)
                with self.assertRaisesRegex(ValueError, "草稿待核对"):
                    execution_echo.validate(echo, {}, row)

    def test_approval_and_deferral_are_separate_and_preserve_next_steps(self):
        row = dict(decision="通过评审", milestone_id="M2", funding_action="defer")
        body = "M2 has passed. We deferred the payment. Please share a walkthrough for M3."
        self.assertEqual(execution_echo.clean(body, {}, row), "Please share a walkthrough for M3.")
        for extra in ("We accepted M3.", "We approved the payment.", "M2 has passed because the demo works.",
                      "We approved the installment of 500 CKB.", "We approved a 40% installment."):
            with self.subTest(extra=extra), self.assertRaisesRegex(ValueError, "待核对"):
                execution_echo.clean(extra, {}, row)

    def test_preserve_technical_claims_and_block_scope_changes(self):
        for text in ("M2 passed all unit tests.", "The payment SDK was accepted upstream.",
                     "We approved the payment interface.", "The project documentation was updated.",
                     "We accepted the proposed test plan.", "Please send the test results for M3."):
            self.assertEqual(execution_echo.clean(text, {}, dict(decision="通过评审")), text)
        for row, text in [(dict(decision="关闭", closure_scope="funding"), "The project is closed."),
                          (dict(decision="部分通过并结项"), "The project is complete."),
                          (dict(decision="待补充说明"), "We’ve approved M2.")]:
            with self.assertRaisesRegex(ValueError, "待核对"):
                execution_echo.clean(text, {}, row)

    def test_conditional_offer_must_not_become_unconditional(self):
        ctx = {"approval": {"conditional": True}}
        terms = "Include the CLI."
        self.assertEqual(execution_echo.clean("Your application is conditionally approved. " + terms, ctx, {}), terms)
        with self.assertRaisesRegex(ValueError, "待核对"):
            execution_echo.clean("We approved your proposal.", ctx, {})
