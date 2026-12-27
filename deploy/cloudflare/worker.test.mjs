// Isolated workerd tests. Every upstream request is intercepted by a local function.
import {Miniflare, Response, convertV4MiniflareOptions} from 'miniflare';
import {readFileSync} from 'node:fs';
import test, {after} from 'node:test';
import assert from 'node:assert/strict';

const WEB = 'https://workbench.nervospark.org';
const RAIL = 'https://spark-workbench-pilot-production.up.railway.app';
const captured = [];
async function fakeRailway(r) {
  const data = new Uint8Array(await r.arrayBuffer());
  const {origin, pathname, search} = new URL(r.url);
  captured.push({origin,pathname,search,headers:r.headers,method:r.method,data});
  if (pathname === '/api/back') return Response.redirect(RAIL + '/?from=login#ok',302);
  if (pathname === '/api/away') return Response.redirect('https://example.org/',307);
  if (pathname === '/api/expired') return Response.json({error:'登录过期'},{status:401});
  if (pathname === '/api/conflict') return new Response('conflict',{status:409});
  if (pathname === '/api/offline') return new Response('busy',{status:503});
  const response = new Response(r.method==='HEAD'? null:'ok',
    {headers:{'Cache-Control':'public, max-age=900','Content-Security-Policy':"default-src 'self'"}});
  response.headers.append('Set-Cookie','spark_session=test; Secure; HttpOnly; SameSite=Strict; Path=/');
  response.headers.append('Set-Cookie','__Host-spark_wallet_challenge=fixture; Secure; HttpOnly; Path=/');
  return response;
}
const config = convertV4MiniflareOptions({
  modules:true, script:readFileSync(new URL('./worker.mjs',import.meta.url),'utf8'),
  compatibilityDate:'2026-12-01',cf:false,outboundService:fakeRailway
});
assert.equal(config.workers[0].dev.outboundService.type,'fetcher');
const mf = new Miniflare(config);
after(async()=>mf.dispose());
const send=(path,init={})=>mf.dispatchFetch(WEB+path,{redirect:'manual',...init});
const post=(body,headers={})=>({method:'POST',headers:{origin:WEB,...headers},body});
test('Web page, assets and health use the fixed Railway host, with query and no caching',async()=>{
  for(const path of ['/', '/api/health','/static/app.js','/notion-view/abc','/api/state?key=a%2Bb&v=2']){
    const res=await send(path);
    assert.equal(res.status,200);
    assert.equal(await res.text(),'ok');
    const req=captured.at(-1);
    assert.equal(req.origin,RAIL);
    assert.equal(req.pathname+req.search,path);
    assert.equal(res.headers.get('Cache-Control'),'private, no-store');
    assert.equal(res.headers.get('Content-Security-Policy'),"default-src 'self'");
  }
  assert.equal(await (await send('/',{method:'HEAD'})).text(),'');
});
test('Wallet JSON, Origin, challenge, session, CSRF and response cookies survive',async()=>{
  const body=JSON.stringify({address:'ckb-test',note:'委员'});
  const res=await send('/api/login/wallet/challenge',post(body,{
    'Content-Type':'application/json','X-CSRF-Token':'test','X-Forwarded-Host':'untrusted.invalid',
    'Cookie':'extra=discard; spark_session=test; __Host-spark_wallet_challenge=fixture'
  }));
  assert.equal(res.status,200);
  const req=captured.at(-1);
  assert.equal(req.headers.get('origin'),WEB);
  assert.equal(req.headers.get('content-length'),String(Buffer.byteLength(body)));
  assert.equal(req.headers.get('x-csrf-token'),'test');
  assert.equal(req.headers.get('cookie'),'spark_session=test; __Host-spark_wallet_challenge=fixture');
  assert.equal(req.headers.get('x-forwarded-host'),null);
  assert.equal(new TextDecoder().decode(req.data),body);
  const cookies=res.headers.getSetCookie();
  assert.equal(cookies.length,2);
  assert.match(cookies[0],/Secure; HttpOnly; SameSite=Strict/);
  assert.match(cookies[1],/^__Host-spark_wallet_challenge=/);
});
test('Preserve If-Match and the upstream conflict for DELETE',async()=>{
  const tag='"'+'1'.repeat(64)+'"';
  const res=await send('/api/conflict',{method:'DELETE',headers:{origin:WEB,'If-Match':tag}});
  assert.equal(res.status,409);
  assert.equal(captured.at(-1).headers.get('if-match'),tag);
  assert.equal(captured.at(-1).method,'DELETE');
});
test('No second MCP/OAuth entry or alternate public hostname',async()=>{
  const n=captured.length;
  for(const path of ['/mcp','/mcp/','/mcp/'+'1'.repeat(32),'/authorize/'+'1'.repeat(32),'/.well-known/oauth-protected-resource/mcp','/.well-known/oauth-authorization-server',
    '/authorize','/token','/register','/revoke','//example.org','/mcp%2F']){
    assert.equal((await send(path)).status,404,path);
  }
  for (const url of ['https://preview.example.org/','http://workbench.nervospark.org/']) {
    assert.equal((await mf.dispatchFetch(url)).status,403);
  }
  assert.equal(captured.length,n);
});
test('Only same-origin writes, no forwarded bearer credentials or unsupported methods',async()=>{
  const n=captured.length;
  for(const opt of [{method:'POST',body:'{}'}, post('{}',{origin:RAIL}),post('{}',{origin:'null'}),
    post('{}',{origin:WEB+'.example'}),{headers:{Authorization:'Bearer fixture'}},{method:'DELETE'}]){
    assert.equal((await send('/api/tasks',opt)).status,403);
  }
  assert.equal((await send('/',{method:'PUT'})).status,405);
  assert.equal(captured.length,n);
});
test('Preserve login failure and upstream maintenance status',async()=>{
  assert.equal((await send('/api/expired')).status,401);
  assert.equal((await send('/api/offline')).status,503);
});
test('Rewrite internal redirects without sending a request to a third party',async()=>{
  const n=captured.length;
  const local=await send('/api/back');
  assert.equal(local.status,302);
  assert.equal(local.headers.get('location'),WEB+'/?from=login#ok');
  assert.equal((await send('/api/away',post('{}'))).status,502);
  assert.equal(captured.length,n+2);
});
test('Binary uploads retain bytes and length up to the ZIP limit',async()=>{
  const data=new Uint8Array(50_000_000);
  data[7]=84; data[data.length-1]=255;
  const res=await send('/api/import',post(data,{'Content-Type':'application/zip'}));
  assert.equal(res.status,200);
  const {data:received,headers}=captured.at(-1);
  assert.equal(headers.get('content-length'),String(data.length));
  assert.deepEqual(received,data);
});
test('Oversized bodies never reach the origin',async()=>{
  const n=captured.length;
  assert.equal((await send('/api/import',post(new Uint8Array(50_000_001)))).status,413);
  assert.equal(captured.length,n);
});
test('Unknown length upload is bounded and gets a real Content-Length',async()=>{
  const stream=n=>new ReadableStream({start(c){c.enqueue(new Uint8Array(n));c.close();}});
  const res=await send('/api/voice',{...post(stream(7000)),duplex:'half'});
  assert.equal(res.status,200);
  assert.equal(captured.at(-1).headers.get('content-length'),'7000');
  assert.equal(captured.at(-1).data.length,7000);
  const n=captured.length;
  const overflow=await send('/api/import',{...post(stream(2_000_001)),duplex:'half'});
  assert.equal(overflow.status,411);
  assert.equal(captured.length,n);
});
test('Only approved store panel operations pass, with no identity rewrite',async()=>{
  const origin='chrome-extension://fkdbkeddijpafgflnjnmapilkhnagkca';
  const path='/api/meeting-items/opinions';
  const headers={origin,'X-CSRF-Token':'fixture'};
  assert.equal((await send('/api/review-panel?summary=1',{headers:{origin}})).status,200);
  assert.equal((await send(path,post('{}',headers))).status,200);
  assert.equal(captured.at(-1).headers.get('origin'),origin);
  assert.equal(captured.at(-1).headers.get('x-csrf-token'),'fixture');
  const n=captured.length;
  for(const p of ['/api/login/wallet','/api/ai/manage','/api/logout','/api/tasks',
    '/api/review-panel','/api/meeting-items/opinions/']){
    assert.equal((await send(p,post('{}',headers))).status,403);
  }
  assert.equal((await send(path,post('{}',{origin}))).status,403);
  assert.equal((await send(path,post('{}',{...headers,origin:origin+'x'}))).status,403);
  assert.equal((await send('/api/drafts',{method:'DELETE',headers})).status,403);
  assert.equal(captured.length,n);
});
