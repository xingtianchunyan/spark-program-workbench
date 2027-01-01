"""Public-source collection and isolated comparison. Never imports into the workbench."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import source_archive as archive, source_chain as chain, source_facts as facts
from tools import source_links as links, source_payments as payments, source_talk as talk


def gather(cache, *, workers=4, queries=talk.QUERIES):
    index = talk.discover(cache.fetch, queries=queries)
    candidates = index['topics']
    core = sorted((t for t, channels in candidates.items() if any(
        not x.startswith('search:') for x in channels)), key=int)
    topics = {}
    issues = list(index['issues'])

    def read(keys):
        ids = sorted(keys, key=int)
        with ThreadPoolExecutor(workers) as pool:
            topics.update(zip(ids, pool.map(lambda i: talk.collect(cache.fetch, i), ids)))

    read(candidates)
    issues.extend(talk.listing_issues(index, topics))
    related = defaultdict(list)
    for tid in core:
        for other in sorted(talk.links(topics[tid]), key=int):
            related[other].append(tid)
    read(related.keys() - topics.keys())
    for topic in topics.values():
        issues.extend(topic['issues'])
    blocked = {issue['topic'] for issue in issues if 'topic' in issue}
    valid = {i: t for i, t in topics.items() if i not in blocked}
    # Keep the frontier, but do not recursively turn a mention on a generic
    # community thread into permission to mirror an unrelated forum.
    frontier, citations = defaultdict(list), {}
    for key, topic in valid.items():
        citations[key] = sorted(talk.links(topic), key=int)
        for other in sorted(set(citations[key])-topics.keys(), key=int):
            frontier[other].append(key)
    index.update(core=core, citations=citations, linked=dict(related), frontier=dict(frontier), issues=issues,
                 summary=dict(core=len(core), seeds=len(candidates), linked_extra=len(topics)-len(candidates),
                              selected=len(topics), complete=len(valid), frontier=len(frontier),
                              post_ids=sum(len(t['post_stream']['stream']) for t in valid.values()),
                              core_post_ids=sum(len(valid[t]['post_stream']['stream']) for t in core if t in valid),
                              issues=len(issues)))
    return index, valid


def public_chain(cache, citations, workers, roots=()):
    ledger = chain.collect(cache.fetch, roots=roots, workers=workers)
    hashes = defaultdict(set)
    for ref in citations:
        if ref['kind'] == 'tx':
            hashes[ref['network']].add(ref['value'])
    ledger['forum_links'] = chain.verify_links(cache.fetch, hashes['ckb'], ledger, workers=workers)
    ledger['ethereum_events'] = []
    ledger['other_network_issues'] = []
    for tx in sorted(hashes['eth']):
        try:
            raw = cache.read('https://etherscan.io/tx/' + tx)
            ledger['ethereum_events'].extend(chain.verify_usdt(raw, tx))
        except (ValueError, KeyError, UnicodeError) as exc:
            ledger['other_network_issues'].append(dict(code='unverified_log', tx_hash=tx, reason=str(exc)[:100]))
    return ledger


def frozen(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


def compare(report, topics, prior):
    """This step receives local paths only after public-only discovery and replay."""
    from tools import source_compare
    from tools.reconcile_history import load_object
    from spark_web.history_store import read_package
    tracking, package, baseline = prior
    old = load_object(baseline)
    if old.get('schema') != 'spark.offline.coverage.v1':
        raise ValueError('expected a T17 report')
    origin = read_package(package, old['package'])
    before = {k: archive.digest(path.read_bytes()) for k, path in zip(('tracking', 'package', 'baseline'), prior)}
    data = json.loads(tracking.read_text(encoding='utf-8-sig'))
    results = source_compare.compare(topics, report['analysis'], data, origin, old)
    authors = defaultdict(set)
    for f in report['analysis']['facts']:
        if f['kind'] == 'post' and f['role'] in ('starter', 'participant'):
            authors[f['topic_id']].add(f['user_id'])
    neighbors = defaultdict(set)
    for t, related in report['forum']['citations'].items():
        for k in related:
            neighbors[t].add(k)
            neighbors[k].add(t)
    money = payments.compare(report['outputs'], report['ledger'], old, origin,
                             authors=authors, related_topics=neighbors)
    if list(before.values()) != [archive.digest(p.read_bytes()) for p in prior]:
        raise ValueError('comparison input changed')
    report['summary']['prior_transactions'] = {key: money['wallets'][key] for key in
                                               ('identical', 'matched_via_forum', 'matched_via_context', 'identical_all')}
    report.update(comparison=results, legacy_inputs=before, receipt_review=money)
    report['summary'].update(comparison=results['summary'], receipt_review=money['summary'])


def check(root, *, offline=True, prior=None, workers=4, queries=talk.QUERIES, roots=(), link_limit=1000):
    if not 1 <= workers <= 4 or (prior and not offline):
        raise ValueError('comparison is offline only, use 1-4 workers')
    stores = {name: archive.Archive(root/name, offline=offline) for name in ('talk', 'links', 'chain')}
    index, topics = gather(stores['talk'], workers=workers, queries=queries)
    core = {tid: topics[tid] for tid in index['core'] if tid in topics}
    analysis = facts.analyze(topics)
    selected = [r for r in analysis['facts'] if r['topic_id'] in core]
    revisions = talk.revisions(stores['talk'].fetch, core, workers=workers)
    external = links.collect(stores['links'], selected, limit=link_limit, workers=workers)
    ledger = public_chain(stores['chain'], selected, workers, roots)
    links.resolve(external, topics, ledger)
    outputs = payments.observe(analysis, ledger, revisions)
    manifests = {k: store.manifest(used_only=True) for k, store in stores.items()}
    failures = {k: store.failures() for k, store in stores.items()}
    summary = dict(forum=index['summary'], revisions={k: revisions[k] for k in ('expected', 'located', 'checked', 'missing')},
                   facts=analysis['counts'], core_facts=dict(Counter(r['kind'] for r in selected)),
                   fact_issues=dict(Counter(i['code'] for i in analysis['issues'])),
                   links=external['counts'], ledger=ledger['summary'], outputs=outputs['summary'],
                   linked_ckb=len(ledger['forum_links']['linked_only']), eth_events=len(ledger['ethereum_events']),
                   missing_chain_links=len(ledger['other_network_issues']) + len(ledger['forum_links']['issues']),
                   raw_responses={k: len(v) for k,v in manifests.items()})
    report = dict(schema='spark.source_review.v1', summary=summary, archive=manifests, failed_requests=failures, forum=index,
                  analysis=analysis, revisions=revisions, links=external, ledger=ledger, outputs=outputs,
                  actions_allowed=False, coverage='bounded_review_only',
                  scope=dict(queries=list(queries), roots=list(roots), tags=talk.TAGS, link_limit=link_limit,
                             revisions_links_chain='category_or_tag', related='one_hop_from_category_or_tag',
                             secondary_references='indexed_only', eth='publicly_linked_usdt_logs_only'))
    if prior:
        compare(report, topics, prior)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--collect', action='store_true', help='Enable anonymous GET. Default offline only.')
    parser.add_argument('--query', action='append', default=[], help='Extra search term, e.g. a public alias')
    parser.add_argument('--root-wallet', action='append', default=[], help='Additional public project multisig')
    parser.add_argument('--link-limit', default=1000, type=int)
    parser.add_argument('--workers', default=4, type=int)
    parser.add_argument('--prior', type=Path, nargs=3, metavar=('TRACKING', 'PACKAGE', 'T17'))
    parser.add_argument('--private-output', type=Path, required=True)
    args = parser.parse_args()
    if args.collect and args.prior:
        parser.error('private inputs are permitted only for offline replay')
    if not args.collect:
        from tools.migrate_history import offline
        sys.addaudithook(offline)
    root = archive.private_path(args.archive)
    dest = archive.private_path(args.private_output)
    if (dest.is_relative_to(root) or dest.exists() or not dest.parent.is_dir()
            or args.prior and any(dest.is_relative_to(p.resolve().parent) for p in args.prior)):
        parser.error('use a fresh output path outside every input directory')
    report = check(root, offline=not args.collect, prior=args.prior, workers=args.workers,
                   queries=(*talk.QUERIES, *args.query), roots=args.root_wallet, link_limit=args.link_limit)
    if not report['forum']['topics']:
        raise ValueError('no discovery index available')
    archive.exclusive(dest, frozen(report))
    print(json.dumps(report['summary'], sort_keys=True))


if __name__ == '__main__':
    main()
