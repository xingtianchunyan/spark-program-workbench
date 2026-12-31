"""Conservative anonymous evidence retrieval. Never fetch user-supplied URLs verbatim."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit

from spark_web.forum import TALK_TOPIC_PATH
from tools.source_archive import digest


def target(url):
    """Only emit known read-only resources, stripping trackers and sharing parameters."""
    try:
        p = urlsplit(url)
        host, path = p.hostname, p.path.rstrip('/')
        if (p.scheme not in ('http', 'https') or host != p.netloc or '..' in path.split('/')
                or not host or not path.isascii()):
            return 'unsupported', None
    except ValueError:
        return 'unsupported', None
    if host == 'talk.nervos.org':
        match = re.fullmatch(r'/uploads/default/(?:optimized|original)/([0-9]+X/[a-f0-9]/[a-f0-9]{40})(?:_[0-9_x]+)?(\.(?:png|jpe?g|webp|gif|svg|pdf))', path)
        if match:
            return 'attachment', 'https://talk.nervos.org/uploads/default/original/' + match[1] + match[2]
        if path.startswith('/u/'):
            return 'profile_reference', None
    if host == 'github.com':
        m = re.fullmatch(r'/([A-Za-z0-9-]+)/([\w.-]+)(/(?:commit|releases/tag|tree|blob|issues|pull|releases|milestone|milestones|discussions|wiki|actions/runs)(?:/[\w./-]+)?)?', path)
        if m and m[1] not in {'orgs', 'users', 'settings', 'search', 'topics', 'features', 'marketplace'}:
            repo = m[2].removesuffix('.git')
            if repo and repo not in {'.', '..'}:
                return 'github', 'https://github.com/' + m[1] + '/' + repo + (m[3] or '')
    if host in {'docs.google.com', 'drive.google.com'}:
        return 'document_reference', None
    if host in {'www.notion.so', 'notion.so', 'app.notion.com'} or host.endswith('.notion.site'):
        return 'notion_reference', None
    if host in {'youtube.com', 'www.youtube.com', 'youtu.be'}:
        vid = path[1:] if host == 'youtu.be' else parse_qs(p.query).get('v', [''])[0]
        if re.fullmatch(r'[a-zA-Z0-9_-]{11}', vid):
            return 'video_metadata', 'https://www.youtube.com/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D' + vid + '&format=json'
    if host == 'talk.nervos.org' and re.fullmatch(TALK_TOPIC_PATH + r'(?:/[0-9]+)?', path):
        return 'forum', None
    tx = re.fullmatch(r'/(?:[a-z]{2}/)?(transaction|tx)/0x[a-fA-F0-9]{64}', path)
    if tx and ((host == 'etherscan.io' and tx[1] == 'tx') or
               (host in {'explorer.nervos.org', 'explorer.app5.org'} and tx[1] == 'transaction')):
        return 'transaction', None
    if host in ('discord.gg', 'discord.com'):
        return 'discord_reference', None
    return 'unsupported', None


def _inspect(archive, job):
    kind, url = job
    try:
        raw = archive.read(url)
        if kind == 'attachment':
            # Compare Discourse's object identifier as well as our own independent
            # SHA-256. Never render, execute or interpret the attachment.
            claimed = url.split('/')[-1].split('.')[0]
            ok = hashlib.sha1(raw, usedforsecurity=False).hexdigest() == claimed
            return dict(status='attachment_bytes' if ok else 'attachment_mismatch', sha256=digest(raw))
        data = raw.decode('utf-8-sig').strip()
        # A sign-in page, client-side shell or anti-bot screen isn't the document.
        status = 'unconfirmed_content'
        if kind == 'github':
            repo = '/'.join(urlsplit(url).path.split('/')[1:3])
            if re.search(r'name="octolytics-dimension-repository_nwo"\s+content="' + re.escape(repo) + '"', data, re.I):
                status = 'repository_page'
        elif kind == 'video_metadata':
            obj = json.loads(data)
            if isinstance(obj, dict) and obj.get('provider_name') == 'YouTube' and obj.get('title'):
                status = 'metadata_only'
        return dict(status=status, sha256=digest(raw))
    except (ValueError, RecursionError) as exc:
        return dict(status='unavailable', reason=str(exc)[:80])


def collect(archive, facts, *, limit=1000, workers=3):
    """Preserve every citation, including destinations with no safe adapter."""
    if limit < 0 or not 1 <= workers <= 6:
        raise ValueError('invalid limits')
    links = defaultdict(set)
    for fact in facts:
        if fact['kind'] == 'link':
            links[fact['value']].add(fact['url'])
    queue = []
    jobs = set()
    for link, refs in sorted(links.items()):
        kind, dest = target(link)
        item = dict(link=link, refs=sorted(refs), kind=kind, resource=dest)
        if not dest:
            item['status'] = 'separate_check' if kind in {'forum', 'transaction'} else 'reference_only'
        else:
            jobs.add((kind, dest))
        queue.append(item)
    chosen = sorted(jobs)[:limit]
    with ThreadPoolExecutor(workers) as pool:
        results = dict(zip(chosen, pool.map(lambda j: _inspect(archive, j), chosen)))
    for item in queue:
        if item['resource']:
            item.update(results.get((item['kind'], item['resource']), dict(status='deferred_limit')))
    return dict(items=queue, unique_resources=len(jobs),
                counts=dict(Counter(item['status'] for item in queue)),
                issues=[dict(code=i['status'], link=i['link'], refs=i['refs']) for i in queue
                        if i['status'] not in {'repository_page', 'attachment_bytes', 'separate_check'}])


def resolve(result, topics, ledger):
    """A routed hyperlink is not necessarily a successfully resolved target."""
    ckb = {tx for rows in (ledger['transactions'], ledger['forum_links']['linked_only'])
           for tx, row in rows.items() if not row['issues']}
    eth = {e['tx_hash'] for e in ledger['ethereum_events']}
    for row in result['items']:
        if row['status'] != 'separate_check':
            continue
        parts = urlsplit(row['link'])
        path = parts.path.rstrip('/')
        if row['kind'] == 'transaction':
            found = path.split('/')[-1].lower() in (eth if parts.hostname == 'etherscan.io' else ckb)
        else:
            match = re.fullmatch(TALK_TOPIC_PATH + r'(?:/(?P<floor>[0-9]+))?', path)
            topic = topics.get(match['topic'])
            found = topic and any(not (p.get('hidden') or p.get('user_deleted') or p.get('deleted_at'))
                                  and p.get('post_type', 1) == 1
                                  and str(p['post_number']) == (match['floor'] or '1')
                                  for p in topic['post_stream']['posts'])
        row['status'] = 'target_observed' if found else 'target_unresolved'
        if not found:
            result['issues'].append(dict(code=row['status'], link=row['link'], refs=row['refs']))
    result['counts'] = dict(Counter(i['status'] for i in result['items']))
