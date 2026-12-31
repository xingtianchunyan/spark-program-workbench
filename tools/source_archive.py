"""Offline evidence store. One folder per observation, never overwrite a response."""
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Lock
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 8 * 1024 * 1024
VERSION = 1
ALLOWED = {
    'talk.nervos.org': r'/uploads/default/(?:original|optimized)/[0-9]+X/[a-f0-9]/[a-f0-9]{40}(?:_[0-9_x]+)?\.(?:png|jpe?g|webp|gif|svg|pdf)|/(?:categories|c/[^?]+|tag[s]?/[^?]+|search|t/[^?]+|posts/[0-9]+(?:/revisions/[0-9]+)?|u/[\w.%-]+(?:/activity)?|user_actions)\.json',
    'mainnet-api.explorer.nervos.org': r'/api/v1/[a-zA-Z0-9_./-]+',
    'github.com': r'/[\w.-]+/[\w.-]+(?:/(?:commit|releases/tag|tree|blob|issues|pull|releases|milestone|milestones|discussions|wiki|actions/runs)(?:/[\w./%-]+)?)?',
    'www.youtube.com': r'/oembed',
    'etherscan.io': r'/tx/0x[0-9a-fA-F]{64}',
}

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def private_path(folder):
    path = Path(folder).resolve()
    for base in (ROOT, Path('/data'), *(Path(os.environ[k]).resolve() for k in
                 ('SPARK_DATA_DIR', 'RAILWAY_VOLUME_MOUNT_PATH') if os.environ.get(k))):
        if path.is_relative_to(base.resolve()):
            raise ValueError('private output cannot be inside the repository or service data')
    return path

def exclusive(path, data):
    """Publish a completed file atomically, including when different processes race."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temp.unlink()
            raise
    try:
        os.link(temp, path)
    finally:
        temp.unlink()

def validate(url):
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc not in ALLOWED or parsed.fragment
            or not re.fullmatch(ALLOWED[parsed.netloc], parsed.path)
            or '..' in parsed.path.split('/') or '\\' in url or not url.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in url) or len(url) > 4096):
        raise ValueError('unsupported public URL')

def download(url):
    """No user configuration, cookies, tokens or redirects. URLs constructed by adapters."""
    validate(url)
    args = ['curl', '-q', '--proto', '=https', '-sS', '--connect-timeout', '8',
            '--max-time', '30', '--max-filesize', str(LIMIT), '--write-out', '%{http_code}']
    if os.getenv('CODEX_PROXY_CERT'):
        args += ['--cacert', os.environ['CODEX_PROXY_CERT']]
    host = urlsplit(url).netloc
    if host == 'mainnet-api.explorer.nervos.org':
        args += ['-H', 'Accept: application/vnd.api+json', '-H', 'Content-Type: application/vnd.api+json']
    elif host == 'talk.nervos.org' and '/uploads/' not in url:
        args += ['-H', 'Accept: application/json']
    for attempt in range(3):
        try:
            p = subprocess.run([*args, '--url', url], capture_output=True, timeout=35)
            status = int(p.stdout[-3:]) if not p.returncode else 0
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            raise ValueError('transport failure') from exc
        if status == 200 and 3 < len(p.stdout) <= LIMIT + 3:
            return p.stdout[:-3]
        if status not in (0, 408, 429, 500, 502, 503, 504) or attempt == 2:
            raise ValueError('HTTP ' + str(status) if status else 'transport or size limit')
        time.sleep((5 if status == 429 else 1) * (attempt + 1))

def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key')
    return obj


def _invalid_number(value):
    raise ValueError('non-finite number')


def decode(raw):
    try:
        obj = json.loads(raw, object_pairs_hook=_unique, parse_constant=_invalid_number)
    except (ValueError, RecursionError) as exc:
        raise ValueError('invalid JSON') from exc
    if not isinstance(obj, dict):
        raise ValueError('expected an object')
    return obj

class Archive:
    def __init__(self, folder, *, offline=False):
        self.root = private_path(folder)
        self.offline = offline
        self.used = set()
        if not offline:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.root.is_dir() or (os.name != 'nt' and self.root.stat().st_mode & 0o077):
            raise ValueError('use an existing private folder (0700) or a new batch path')
        self._locks = [Lock() for _ in range(64)]

    def read(self, url, *, as_json=False):
        validate(url)
        key = digest(url.encode())
        index = self.root / (key + '.json')
        with self._locks[int(key[:2], 16) % len(self._locks)]:
            self.used.add(key)
            if not index.exists():
                failed = self.root / (key + '.failure')
                if self.offline:
                    if failed.exists():
                        raise ValueError(self._failure(failed, url)['reason'])
                    raise ValueError('missing offline response')
                try:
                    raw = download(url)
                    if as_json:
                        decode(raw)
                except ValueError as exc:
                    meta = dict(url=url, reason=str(exc)[:100], schema=VERSION,
                                captured_at=datetime.now(timezone.utc).isoformat())
                    # Preserve the first observation for reproducible replay, allow recovery.
                    try:
                        exclusive(failed, json.dumps(meta, sort_keys=True).encode())
                    except FileExistsError:
                        raise ValueError(self._failure(failed, url)['reason']) from exc
                    raise
                sha = digest(raw)
                metadata = dict(url=url, sha256=sha, bytes=len(raw), schema=VERSION,
                                captured_at=datetime.now(timezone.utc).isoformat())
                try:
                    exclusive(self.root / (sha + '.raw'), raw)
                except FileExistsError:
                    pass
                try:
                    exclusive(index, json.dumps(metadata, sort_keys=True).encode())
                except FileExistsError:
                    pass
            return self._verify(index, url)

    def _verify(self, index, url):
        try:
            meta = decode(index.read_bytes())
            sha = meta['sha256']
            if (index.is_symlink() or meta['url'] != url or meta['schema'] != VERSION
                    or index.name != digest(url.encode()) + '.json'
                    or not re.fullmatch('[0-9a-f]{64}', sha)
                    or not datetime.fromisoformat(meta['captured_at']).tzinfo):
                raise ValueError('invalid provenance')
            path = self.root / (sha + '.raw')
            if path.is_symlink() or path.stat().st_size > LIMIT:
                raise ValueError('invalid response path')
            raw = path.read_bytes()
            if digest(raw) != sha or len(raw) != meta['bytes']:
                raise ValueError('evidence digest mismatch')
            return raw
        except (OSError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError('incomplete archive') from exc

    def fetch(self, url):
        return decode(self.read(url, as_json=True))

    def _failure(self, path, url):
        info = decode(path.read_bytes())
        if (path.is_symlink() or path.stem != digest(url.encode()) or info.get('url') != url
                or info.get('schema') != VERSION or not isinstance(info.get('reason'), str)
                or not datetime.fromisoformat(info['captured_at']).tzinfo):
            raise ValueError('invalid failure provenance')
        return info

    def manifest(self, *, used_only=False):
        records = []
        for index in sorted(self.root.glob('*.json')):
            meta = decode(index.read_bytes())
            validate(meta['url'])
            self._verify(index, meta['url'])
            if not used_only or index.stem in self.used:
                records.append(meta)
        return records

    def failures(self):
        records = []
        for path in sorted(self.root.glob('*.failure')):
            if path.stem in self.used:
                url = decode(path.read_bytes())['url']
                validate(url)
                records.append(dict(self._failure(path, url), recovered=path.with_suffix('.json').exists()))
        return records
