"""A milestone verdict, payment authorization and a grant are distinct."""
import unittest

from spark_web import execution_decisions as decisions, minutes_edit
from spark_web.storage import ReviewConflict


class ExecutionDecisions(unittest.TestCase):
    def test_allowed_phases(self):
        grant = {"通过", "有条件通过", "待定", "拒绝"}
        progress = {"通过评审", "未通过评审", "提醒更新", "同意拨款", "暂无沟通", "完成", "关闭",
                    decisions.COMBINED, decisions.INTERIM}
        for phase, options in [("in_progress", progress), ("pending", grant | {"暂无沟通"}),
                               ("pre_review", grant), ("submitted", grant)]:
            for action in grant | progress | {"预审", "反馈", "未知"}:
                with self.subTest(phase=phase, action=action):
                    self.assertEqual(decisions.allowed(phase, action), action in options)

    def test_explicit_funding_only(self):
        for budget in ("40%", "100.00%", "0.01%", "40 ％", "400", "$400", "400 USD", "USD 400.50", "0.01"):
            with self.subTest(budget=budget):
                self.assertTrue(decisions.valid_funding(budget))
        for value in ("", "0", "-1", "0.00%", "100.01%", "1000%", "40% 或 400", "1.999", "nan",
                      "1e2", "$20 USD", "$40%", "建议 400", "400 CKB", "400\nUSD", None, True, 400):
            with self.subTest(value=value):
                self.assertFalse(decisions.valid_funding(value))
                for action in decisions.FUNDING:
                    with self.assertRaises(ValueError):
                        decisions.check_execution(action, value, "同意拨款 400 USD")

    def test_host_is_bound_by_majority_except_for_communication(self):
        neutral = {"暂无沟通", "提醒更新"}
        for vote, options in [("通过", {"通过评审", decisions.COMBINED, "同意拨款", "完成", "反馈"}),
                              ("拒绝", {"未通过评审", "关闭", "反馈"}),
                              ("待定", {decisions.INTERIM, "反馈"}), ("", {decisions.INTERIM})]:
            for action in ("通过评审", "未通过评审", decisions.COMBINED, "关闭", "完成", "同意拨款",
                           "暂无沟通", "提醒更新", decisions.INTERIM, "通过", "拒绝", "反馈"):
                with self.subTest(vote=vote, action=action):
                    if action in neutral | options:
                        decisions.check_vote("in_progress", action, vote)
                    else:
                        with self.assertRaises(ValueError):
                            decisions.check_vote("in_progress", action, vote)

    def test_manual_edit_is_independent_of_votes_but_checks_phase_and_terms(self):
        row = dict(source="manual", phase="in_progress", project="Demo", decision="", budget="", majority="拒绝")
        for action, budget, note in [("通过", "400", ""), ("未通过评审", "", "仅供内部：未提交说明"),
                                     ("同意拨款", "", "拨款 400"), ("通过评审", "400", ""),
                                     ("反馈", "", ""), (decisions.INTERIM, "", "")]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                minutes_edit._fields(row, dict(decision=action, budget=budget, note=note))
        result = minutes_edit._fields(row, dict(decision=decisions.COMBINED, budget="40%"))
        self.assertEqual((result["decision"], result["budget"]), (decisions.COMBINED, "40%"))
        for old in ("反馈", decisions.INTERIM):
            row["decision"] = old
            self.assertEqual(minutes_edit._fields(row, {"note": "更正"})["decision"], old)
            self.assertEqual(minutes_edit._fields(row, {"decision": "完成"})["decision"], "完成")
        row.update(phase="pending", decision="")
        with self.assertRaises(ValueError):
            minutes_edit._fields(row, dict(decision="同意拨款", budget="40%"))
        row["reopen_required"] = True
        with self.assertRaises(ReviewConflict):
            minutes_edit.save(None, "2026-12-16", row, {"decision": "待定"})
