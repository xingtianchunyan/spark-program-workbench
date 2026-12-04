import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import test from 'node:test';
import { createHandler } from '../functions/workbench.mjs';

const token = 'a'.repeat(64);
const fingerprint = createHash('sha256').update(token).digest('hex');
const site = 'https://spark-workbench.netlify.app';
const oldTunnel = 'https://old-name.trycloudflare.com/';
const newTunnel = 'https://new-name.trycloudflare.com/';

function fixture() {
  let current;
  let time = 1000;
  const store = {
    get: async (key) => key === 'publisher-sha256' ? fingerprint : current,
    setJSON: async (key, value) => { current = value; },
  };
  const handler = createHandler({
    openStore: () => store,
    now: () => time,
  });
  const update = (url, authorization) => handler(new Request(site + '/_workbench/tunnel', {
    method: 'PUT', body: url, headers: authorization ? { Authorization: authorization } : {},
  }));
  return {
    update,
    open: (path = '/') => handler(new Request(site + path)),
    advance: (ms) => { time += ms; },
  };
}

test('the same Netlify address follows the latest healthy tunnel and clears accidental fragments', async () => {
  const gateway = fixture();
  assert.equal((await gateway.open()).status, 503);
  assert.equal((await gateway.update(oldTunnel, 'Bearer ' + token)).status, 204);
  const first = await gateway.open('/?unexpected=query');
  assert.equal(first.status, 302);
  assert.equal(first.headers.get('location'), oldTunnel + '#');
  assert.equal(first.headers.get('cache-control'), 'no-store');
  assert.equal(first.headers.get('referrer-policy'), 'no-referrer');
  assert.equal((await gateway.update(newTunnel, 'Bearer ' + token)).status, 204);
  assert.equal((await gateway.open()).headers.get('location'), newTunnel + '#');
  gateway.advance(10 * 60 * 1000);
  assert.equal((await gateway.open()).status, 503);
});

test('an update requires the publishing token and accepts only a Cloudflare tunnel root', async () => {
  const gateway = fixture();
  for (const auth of [undefined, 'Bearer ' + 'b'.repeat(64)]) {
    assert.equal((await gateway.update(oldTunnel, auth)).status, 401);
  }
  for (const url of [oldTunnel + 'path', oldTunnel + '?access_code=never', oldTunnel + '\n',
    'https://lookalike.trycloudflare.com.example.org/', 'http://test.trycloudflare.com/']) {
    assert.equal((await gateway.update(url, 'Bearer ' + token)).status, 400);
  }
  assert.equal((await gateway.open()).status, 503);
});

test('pairing verifies that the project can read its tunnel store', async () => {
  const request = () => new Request(site + '/_workbench/tunnel', {
    method: 'HEAD', headers: { Authorization: 'Bearer ' + token },
  });
  const available = createHandler({
    openStore: () => ({ get: async (key) => key === 'publisher-sha256' ? fingerprint : null }),
  });
  const unavailable = createHandler({
    openStore: () => { throw new Error('store is unavailable'); },
  });
  assert.equal((await available(request())).status, 204);
  assert.equal((await unavailable(request())).status, 503);
});
