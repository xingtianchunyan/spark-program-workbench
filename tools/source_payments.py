"""Join public evidence by outpoint. Keep facts, claims and historical labels separate."""
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256

from tools import source_chain


def _location(fact):
    return {key: fact[key] for key in ('url', 'user_id', 'role', 'post_id', 'floor', 'created_at',
                                       'updated_at', 'topic_id', 'digest')}


def observe(analysis, chain, revisions=None):
    """Inventory independent outputs before consulting the receipt or wallet registry."""
    disclosures, mentions, amounts = defaultdict(list), defaultdict(list), defaultdict(list)
    versions = defaultdict(list)
    for diff in (revisions or {}).get('items', []):
        versions[diff['post_id']].append(diff)
    for fact in analysis['facts']:
        if fact['kind'] == 'tx':
            mentions[fact['value']].append(dict(_location(fact), network=fact['network']))
        elif fact['kind'] == 'address':
            address = fact.get('canonical', fact['value'])
            key = sha256(address.encode('ascii')).hexdigest()
            history = [dict(version=v['version'], url=v['url'], edited_at=v['edited_at'],
                            before=key in v['address_hashes']['before'], after=key in v['address_hashes']['after'])
                       for v in versions[fact['post_id']] if v.get('address_hashes') is not None]
            disclosures[address].append(dict(_location(fact), revisions=history))
        elif fact['kind'] == 'amount' and fact.get('nearby_tx'):
            amounts[fact['nearby_tx']].append(dict(_location(fact), unit=fact['unit'], value=fact['value']))
    records = []
    indexed = chain['transactions']
    rows = chain['forum_links']['linked_only']
    context = chain['forum_links'].get('context_only', {})
    if rows.keys() & indexed.keys() or context.keys() & (rows.keys() | indexed.keys()):
        raise ValueError('overlapping transaction sets')
    for tx, row in sorted({**indexed, **rows}.items()):
        for cell in row['outputs']:
            records.append(dict(network='ckb', tx_hash=tx, output=cell['index'], value=cell['amount'],
                                unit=cell['asset'], address=cell['address'], direction=cell['kind'],
                                source=row.get('source'), verified=not row['issues'],
                                provenance='wallet' if tx in indexed else 'forum'))
    for event in chain['ethereum_events']:
        records.append(dict(network='eth', tx_hash=event['tx_hash'], output=event['index'],
                            value=event['value'], unit=event['unit'], address=event['recipient'].lower(),
                            direction='transfer', source=event['sender'], verified=True, provenance='forum'))
    observed = defaultdict(set)
    keys = set()
    for rec in records:
        tx, net = rec['tx_hash'], rec['network']
        key = (net, tx, rec['output'])
        if key in keys:
            raise ValueError('duplicate public outpoint')
        keys.add(key)
        observed[tx].add(net)
        rec['mentions'] = [m for m in mentions[tx] if m['network'] in (net, 'unknown')]
        rec['address_refs'] = disclosures[rec['address']]
        # A transaction can have multiple outputs. Never assign a disclosure
        # to a particular output using amount, order or project name alone.
    # A connector is evidence about a path, never a second grant distribution.
    context_index = {tx: dict(paths=r.get('paths', []), outputs=len(r.get('outputs', [])),
                              verified=bool(r.get('paths')) and not r.get('issues')) for tx,r in context.items()}
    unresolved = {}
    for h, refs in sorted(mentions.items()):
        missing = [r for r in refs if not observed[h] or
                   (r['network'] != 'unknown' and r['network'] not in observed[h])]
        if missing:
            unresolved[h] = missing
    return dict(records=records, context=context_index, unmatched_mentions=unresolved,
                amount_claims=dict(amounts), summary=dict(
                    outputs=len(records), context_transactions=len(context_index), directions=dict(Counter(r['direction'] for r in records)),
                    no_public_hash_reference=sum(not r['mentions'] for r in records),
                    unmatched_hashes=len(unresolved)))


def compare(public, chain, baseline, package, *, authors=None, related_topics=None):
    """Offline only. No recipient attribution from a lock script match or a later post."""
    old = source_chain.compare_history(chain, package['funds']['capture'])
    outputs = {(r['network'], r['tx_hash'], r['output']): r for r in public['records']}
    topics = {g['round_id']: {str(m['topic']) for m in g['members']} for g in baseline['rounds']}
    by_address = defaultdict(set)
    seen, rows = set(), []
    for receipt in baseline['receipts']:
        tx = receipt['tx_hash']
        group = receipt['topic_id']
        key = ('eth' if receipt['unit'] == 'USDT' else 'ckb', tx, receipt['output'])
        if key in seen:
            raise ValueError('duplicate baseline outpoint')
        seen.add(key)
        rec = outputs.get(key)
        status = 'context_only' if tx in public.get('context', {}) else 'missing'
        item = dict(network=key[0], tx_hash=tx, output=key[2], group=group,
                    prior=receipt['status'], prior_amount=receipt['value'], prior_unit=receipt['unit'],
                    committee_references=[], same_round_address_refs=[], related_author_refs=[])
        if rec:
            status = 'unverified' if not rec['verified'] else (
                'same' if rec['unit'] == receipt['unit'] and Decimal(rec['value']) == Decimal(receipt['value'])
                else 'different')
            # Equal output values cannot clear a conflicting input, fee or block.
            item['output_comparison'] = status
            if tx in old.get('changed', []):
                status = 'transaction_changed'
            elif tx in old.get('unverified', []):
                status = 'transaction_unverified'
            related = topics.get(group, set()) | {group}
            refs = [r for r in rec['mentions'] if r['topic_id'] in related and r['role'] == 'committee']
            declared = [r for r in rec['address_refs'] if r['role'] in ('starter', 'participant')]
            other_posts = set().union(*((authors or {}).get(t, set()) for t in related))
            # Preserve cross-section leads only with a direct edge AND the same
            # observed Talk user ID in the original group. Still not proof of ownership.
            later = [r for r in declared if r['topic_id'] not in related and r['user_id'] in other_posts
                     and related.intersection((related_topics or {}).get(r['topic_id'], []))]
            claims = [r for r in public['amount_claims'].get(tx, []) if r['topic_id'] in related
                      and r['role'] == 'committee' and r['unit'] == rec['unit']]
            item.update(direction=rec['direction'], provenance=rec['provenance'],
                        value=rec['value'], unit=rec['unit'], committee_references=refs,
                        related_author_refs=later, amount_claims=claims, conflicting_claims=[c for c in claims
                        if Decimal(c['value']) != Decimal(rec['value'])],
                        same_round_address_refs=[r for r in declared if r['topic_id'] in related])
            by_address[rec['address']].add(group)
        if status == 'context_only':
            item['context'] = public['context'][tx]
        rows.append(dict(item, status=status))
    return dict(wallets=old, records=rows,
                shared_destinations=sorted([sorted(gs) for gs in by_address.values() if len(gs) > 1]),
                outside_old_receipts=[list(k) for k in sorted(set(outputs)-seen)],
                summary=dict(statuses=dict(Counter(r['status'] for r in rows)),
                             committee_mentions=sum(bool(r['committee_references']) for r in rows),
                             amount_claims_differ=sum(bool(r.get('conflicting_claims')) for r in rows),
                             payer_only_mentions=sum(bool(r['committee_references']) for r in rows
                                                     if r['prior'] == 'payer'),
                             independent_outputs_outside_receipts=len(set(outputs)-seen)))
