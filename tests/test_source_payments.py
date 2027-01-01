"""Test separation of an observation, a historical label, and an actor claim."""
import unittest
from unittest.mock import patch

from tools import source_payments as audit


def row():
    return dict(topic_id='9700', tx_hash='tx', output=0, unit='CKB', value='161960', status='payer')


def network(target='x'):
    cell = dict(address=target, amount='161960', asset='CKB', index=0, kind='external')
    return dict(transactions={'tx': dict(outputs=[cell, dict(cell, index=1, kind='change')],
                                         source='wallet', issues=[])},
                forum_links=dict(linked_only={},context_only={'parent':{}}), ethereum_events=[])


def claim(kind='tx', tid='9700', role='committee', **fields):
    return dict(kind=kind, topic_id=tid, floor=13, user_id=22, role=role, post_id=424,
                digest='abc', created_at='2026', updated_at='2026', url='url', **fields)


class Payments(unittest.TestCase):
    def test_independent_reference_and_later_disclosure_never_confirm_recipient(self):
        data = dict(facts=[claim(value='tx', network='ckb'),
                           claim('address', '10100', 'starter', value='x'),
                           claim('amount', value='160000', unit='CKB', nearby_tx='tx')])
        trace = audit.observe(data, network())
        self.assertEqual(len(trace['records']), 2)
        old = dict(rounds=[dict(round_id='9700', members=[dict(topic='9700')])], receipts=[row()])
        with patch.object(audit.source_chain, 'compare_history', return_value={}):
            result = audit.compare(trace, network(), old, {'funds':{'capture':{}}},
                                   authors={'9700': {22}}, related_topics={'10100':['9700']})
            self.assertEqual(result['summary']['payer_only_mentions'], 1)
            self.assertEqual(result['summary']['amount_claims_differ'], 1)
            record = result['records'][0]
            self.assertEqual(record['prior'], 'payer')
            self.assertEqual(record['status'], 'same')
            self.assertEqual(record['same_round_address_refs'], [])
            self.assertEqual(len(record['related_author_refs']), 1)
            old['receipts'].append(row())
            with self.assertRaises(ValueError):
                audit.compare(trace, network(), old, {'funds':{'capture':{}}})

    def test_no_double_count_and_unresolved_hash(self):
        chain = network()
        data = dict(facts=[claim(value='unknown',network='unknown')])
        self.assertIn('unknown',audit.observe(data,chain)['unmatched_mentions'])
        chain['forum_links']['linked_only']['tx'] = chain['transactions']['tx']
        with self.assertRaises(ValueError):
            audit.observe(data, chain)

    def test_changed_missing_and_unverified_do_not_match(self):
        data = dict(facts=[])
        origin = network()
        old = dict(rounds=[], receipts=[dict(row(), value='2'),dict(row(),output=8)])
        with patch.object(audit.source_chain, 'compare_history', return_value={}):
            def statuses():
                return audit.compare(audit.observe(data, origin), origin, old,
                                     {'funds':{'capture':{}}})['summary']['statuses']
            self.assertEqual(statuses(), {'different':1,'missing':1})
            origin['transactions']['tx']['issues'] = ['bad_input']
            self.assertEqual(statuses(), {'unverified':1,'missing':1})

    def test_context_claim_and_other_network_not_silently_merged(self):
        net = network()
        data = dict(facts=[claim(value='tx',network='eth')])
        public = audit.observe(data,net)
        self.assertIn('tx',public['unmatched_mentions'])
        old = dict(rounds=[], receipts=[row(),dict(row(),tx_hash='parent')])
        with patch.object(audit.source_chain, 'compare_history', return_value={'changed':['tx']}):
            result = audit.compare(public, net, old, {'funds':{'capture':{}}})
        self.assertEqual(result['summary']['statuses'], {'context_only':1,'transaction_changed':1})
        self.assertEqual(len(public['records']),2)
