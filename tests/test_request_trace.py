import unittest

from spark_web.execution_signals import _intent
from test_review_requests import observe, post, replay, index


class RequestTrace(unittest.TestCase):
    demo = 'Ask: “Start Fiber with 3 nodes in a line and send a multi-hop payment from node 1 to node 3.”'

    def test_demo_only(self):
        self.assertEqual(_intent(self.demo)[0], [])

    def test_demo_before_actual_request(self):
        text = self.demo + '\nI ask the committee to release the $256 balance once this report passes review.'
        flags, quote = _intent(text)
        self.assertEqual(flags, ['payment', 'review'])
        self.assertIn('$256', quote)
        self.assertNotIn('node', quote)

    def test_direct_funding_not_filtered(self):
        self.assertIn('payment', _intent('Ask: “Please release the next payment of 20,000 CKB.”')[0])

    def test_real_amounts_and_separate_matters(self):
        row = replay(observe(post(2, '请验收本阶段，并按原约定拨付 30,000 CKB')))
        self.assertEqual(index(row)[2]['matters'], {'payment': 'open', 'review': 'open'})
        self.assertIn('30,000 CKB', row['request_summary'])
        self.assertIn('20,000 CKB', _intent('申请发放 20,000 CKB')[1])

    def test_legacy_excerpt_keeps_real_amount_without_rewriting_evidence(self):
        from spark_web import project_focus
        actual = 'Please release the $256 balance.'
        self.assertEqual(project_focus._brief(self.demo + ' · ' + actual), actual)
        self.assertEqual(project_focus._brief(self.demo), self.demo)
        self.assertEqual(project_focus._brief('Please review · ' + actual), 'Please review · ' + actual)
