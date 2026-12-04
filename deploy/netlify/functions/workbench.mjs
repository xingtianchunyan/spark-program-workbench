import { createHash, timingSafeEqual } from 'node:crypto';
import { getStore } from '@netlify/blobs';

const UPDATE_PATH = '/_workbench/tunnel';
const TUNNEL_URL = /^https:\/\/[a-z0-9-]{1,63}\.trycloudflare\.com\/$/;
const PUBLISH_TOKEN = /^[a-f0-9]{64}$/;
const KEEPALIVE_MS = 10 * 60 * 1000;
const headers = {
  'Cache-Control': 'no-store',
  'Referrer-Policy': 'no-referrer',
  'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
  'X-Content-Type-Options': 'nosniff',
  'X-Robots-Tag': 'noindex, nofollow',
};

function unavailable(method) {
  const page = '<!doctype html><html lang="zh-CN"><meta charset="utf-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1">' +
    '<title>Spark Program Workbench</title><h1>工作台暂未连通</h1>' +
    '<p>请稍后刷新此网址，或请主持人在运行工作台的电脑上检查团队服务和公网隧道。</p></html>';
  return new Response(method === 'HEAD' ? null : page, {
    status: 503,
    headers: { ...headers, 'Content-Type': 'text/html; charset=utf-8', 'Retry-After': '30' },
  });
}

function authorized(supplied, publishedHash) {
  const hash = publishedHash?.trim();
  return Boolean(hash?.length === 64 && PUBLISH_TOKEN.test(hash) &&
    timingSafeEqual(createHash('sha256').update(supplied, 'ascii').digest(), Buffer.from(hash, 'hex')));
}

function isTunnelUrl(url) {
  return typeof url === 'string' && url.endsWith('/') && TUNNEL_URL.test(url);
}

export function createHandler({ openStore, now = Date.now }) {
  return async function handle(request) {
    const path = new URL(request.url).pathname;
    const method = request.method;
    if (path === UPDATE_PATH) {
      if (method !== 'PUT' && method !== 'HEAD') {
        return new Response(null, { status: 405, headers: { ...headers, Allow: 'PUT, HEAD' } });
      }
      const authorization = request.headers.get('Authorization');
      const supplied = authorization?.startsWith('Bearer ') ? authorization.slice(7) : '';
      if (supplied.length !== 64 || !PUBLISH_TOKEN.test(supplied)) {
        return new Response(null, { status: 401, headers });
      }
      try {
        const store = openStore();
        if (!authorized(supplied, await store.get('publisher-sha256'))) {
          return new Response(null, { status: 401, headers });
        }
        if (method === 'HEAD') {
          await store.get('current', { type: 'json' });
        } else {
          const url = await request.text();
          if (!isTunnelUrl(url)) return new Response(null, { status: 400, headers });
          await store.setJSON('current', { url, expiresAt: now() + KEEPALIVE_MS });
        }
        return new Response(null, { status: 204, headers });
      } catch {
        return new Response(null, { status: 503, headers });
      }
    }

    if (path !== '/') return new Response(null, { status: 404, headers });
    if (method !== 'GET' && method !== 'HEAD') {
      return new Response(null, { status: 405, headers: { ...headers, Allow: 'GET, HEAD' } });
    }
    try {
      const current = await openStore().get('current', { type: 'json' });
      if (isTunnelUrl(current?.url) &&
          Number.isFinite(current.expiresAt) && current.expiresAt > now()) {
        // An explicit empty fragment prevents accidental forwarding of a bookmarked code.
        return new Response(null, { status: 302, headers: { ...headers, Location: current.url + '#' } });
      }
    } catch {
      return unavailable(method);
    }
    return unavailable(method);
  };
}

export default createHandler({
  openStore: () => getStore('workbench-gateway', { consistency: 'strong' }),
});

export const config = { path: ['/', '/_workbench/tunnel'] };
