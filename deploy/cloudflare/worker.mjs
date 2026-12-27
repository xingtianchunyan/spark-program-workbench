// Workbench web entry. OAuth and MCP remain on the original Railway hostname.
const WEB = 'https://workbench.nervospark.org';
const UPSTREAM = 'https://spark-workbench-pilot-production.up.railway.app';
const MAX_BODY = 50_000_000; // Same ceiling as the workbench ZIP import.
const MAX_UNKNOWN = 2_000_000;
const WEB_PREFIXES = ['/api/', '/static/', '/notion-view/', '/_assets/', '/_next/',
  '/_notion/', '/images/', '/statsig/', '/print.', '/f/', '/katex/'];

// The store panel already enforces the same endpoint list. It cannot initiate
// login, logout or AI authorization on behalf of a workbench tab.
const PANEL = 'chrome-extension://fkdbkeddijpafgflnjnmapilkhnagkca';
const PANEL_GET = new Set(['review-panel','review-panel/detail','drafts','meeting-items/opinions',
  'live-meeting','voice','voice/vocabulary']);
const PANEL_POST = new Set(['meeting-items/opinions','meeting-items/scene','meeting-items/continuity',
  'meeting-items/refresh','live-meeting','live-meeting/suggest','voice','voice/polish','voice/vocabulary']);
function panelAllowed(origin, method, path, headers) {
  if (origin !== PANEL || !path.startsWith('/api/')) return false;
  const key = path.slice(5);
  if (method === 'GET') return PANEL_GET.has(key);
  return method === 'POST' && PANEL_POST.has(key) && !!headers.get('X-CSRF-Token');
}

function webPath(path) {
  if (/^\/(?:mcp|\.well-known|authorize|token|register|revoke)(?:\/|$)/i.test(path)) return false;
  if (path.startsWith('//') || /%2f|%5c/i.test(path)) return false;
  return path === '/' || path === '/notion-view' ||
    WEB_PREFIXES.some(prefix => path.startsWith(prefix)) ||
    /^\/[A-Za-z0-9_~%/-]*[a-f0-9]{32}$/.test(path);
}

function fail(status, message) {
  return Response.json({error: message}, {status, headers: {'Cache-Control': 'no-store'}});
}

function upstreamHeaders(input) {
  const result = new Headers();
  for (const name of ['Origin', 'Content-Type', 'X-CSRF-Token', 'If-Match', 'Accept', 'Accept-Language']) {
    if (input.has(name)) result.set(name, input.get(name));
  }
  const cookies = (input.get('Cookie') || '').split(';').map(item => item.trim())
    .filter(item => /^(spark_session|__Host-spark_wallet_challenge)=/.test(item));
  if (cookies.length) result.set('Cookie', cookies.join('; '));
  return result;
}

// Python's request handler reads Content-Length, not chunked HTTP bodies.
// Let workerd derive the length. Never unconditionally buffer an upload.
async function upload(request, ctx) {
  const raw = request.headers.get('Content-Length');
  if (raw !== null && !/^[0-9]+$/.test(raw)) return fail(400, '请求长度无效');
  if (Number(raw) > MAX_BODY) return fail(413, '上传内容过大');
  if (!request.body) return Number(raw) ? fail(400, '请求内容不完整') : null;
  if (raw !== null) {
    if (Number(raw) === 0) return null;
    const fixed = new FixedLengthStream(Number(raw));
    ctx.waitUntil(request.body.pipeTo(fixed.writable).catch(() => {}));
    return fixed.readable;
  }
  const reader = request.body.getReader();
  const data = new Uint8Array(MAX_UNKNOWN);
  let count = 0;
  for (;;) {
    const {value, done} = await reader.read();
    if (done) return data.subarray(0, count);
    if (value.length > MAX_UNKNOWN - count) {
      ctx.waitUntil(reader.cancel().catch(() => {}));
      return fail(411, '较大上传需要明确的请求长度');
    }
    data.set(value, count);
    count += value.length;
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.origin !== WEB || url.username || url.password) return fail(403, '请使用工作台 HTTPS 域名');
    if (!webPath(url.pathname)) return fail(404, '此入口只提供工作台网页');
    const {method, headers} = request;
    const writing = method === 'POST' || method === 'DELETE';
    if (!writing && method !== 'GET' && method !== 'HEAD') return fail(405, '请求方法不支持');
    const origin = headers.get('Origin');
    if ((writing || origin !== null) && origin !== WEB &&
        !panelAllowed(origin, method, url.pathname, headers)) return fail(403, '请求来源不匹配');
    if (headers.has('Authorization') || headers.has('Upgrade')) return fail(403, '请使用原服务入口');

    const target = new URL(UPSTREAM);
    target.pathname = url.pathname;
    target.search = url.search;
    try {
      const body = writing ? await upload(request, ctx) : null;
      if (body instanceof Response) return body;
      const upstream = await fetch(target.href, {
        method, headers: upstreamHeaders(headers), body, redirect: 'manual', cache: 'no-store'
      });
      const response = new Response(upstream.body, upstream);
      response.headers.set('Cache-Control', 'private, no-store');
      response.headers.delete('CDN-Cache-Control');
      response.headers.delete('Cloudflare-CDN-Cache-Control');
      const location = response.headers.get('Location');
      if (location) {
        const to = new URL(location, target);
        if (to.origin !== UPSTREAM || to.username || to.password || !webPath(to.pathname)) {
          return fail(502, '工作台返回了意外的跳转目标');
        }
        response.headers.set('Location', WEB + to.pathname + to.search + to.hash);
      }
      return response;
    } catch {
      return fail(502, '工作台请求未完成，请先核对操作结果');
    }
  }
};
