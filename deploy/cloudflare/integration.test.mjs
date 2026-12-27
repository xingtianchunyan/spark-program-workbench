// Pass SPARK_TEST_APP pointing to a disposable checkout with the patch and wallet build.
// The only socket destination in the upstream fixture is a local HTTP server.
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {Miniflare, Response, convertV4MiniflareOptions} from 'miniflare';
import {createRequire} from 'node:module';
import {readFileSync,mkdtempSync,rmSync} from 'node:fs';
import {randomBytes} from 'node:crypto';
import {spawn} from 'node:child_process';
import {tmpdir} from 'node:os';
import {resolve,join} from 'node:path';
import {createInterface} from 'node:readline';
import {once} from 'node:events';
import {request} from 'node:http';

const WEB = 'https://workbench.nervospark.org';
const RAIL = 'https://spark-workbench-pilot-production.up.railway.app';
assert(process.env.SPARK_TEST_APP, 'Select a disposable checkout');
const app = resolve(process.env.SPARK_TEST_APP);
const {ccc}=createRequire(join(app,'deploy/railway/wallet-auth/package.json'))('@ckb-ccc/shell');
const members = ['hanssen','xingtianchunyan','zz_tovarishch','yixiu.ckbfans.bit'];
const serverCode = `
from http.server import ThreadingHTTPServer
from spark_web import server
assert len(server.WALLET_BINDINGS) == 4
httpd = ThreadingHTTPServer(("127.0.0.1",0),server.Handler)
print(httpd.server_port,flush=True)
httpd.serve_forever()
`;

test('four ephemeral CCC signers, two origins, CSRF, replay, isolation and logout', {timeout:45000},async t=>{
  const dir=mkdtempSync(join(tmpdir(),'spark-local-'));
  const client=ccc.ClientPublicTestnet.open({urls:['http://127.0.0.1:1/']});
  let child, mf;
  try{
    const signers=members.map(()=>new ccc.SignerCkbPrivateKey(client.value,randomBytes(32).toString('hex')));
    const addresses=await Promise.all(signers.map(s=>s.getRecommendedAddress()));
    const mapping=Object.fromEntries(members.map((m,i)=>[m,addresses[i]]));
    child=spawn('python3',['-Bu','-c',serverCode],{cwd:app,stdio:['ignore','pipe','inherit'],env:{
      PATH:process.env.PATH,HOME:dir,LANG:'C.UTF-8',SPARK_DATA_DIR:dir,SPARK_TEAM_MODE:'1',
      SPARK_SESSION_SECRET:randomBytes(32).toString('hex'), SPARK_MCP_ENABLED:'1',
      SPARK_NOTION_AUTO_EXECUTE:'0',SPARK_WALLET_ONLY_LOGIN:'1',SPARK_TEAM_HTTPS_ORIGIN:RAIL,
      SPARK_WEB_ALIAS_ORIGIN:WEB,SPARK_CKB_WALLET_BINDINGS:JSON.stringify(mapping)
    }});
    const io=createInterface({input:child.stdout});
    const {value}=await io[Symbol.asyncIterator]().next();
    const port=Number(value);
    assert(port>0 && port<65536,'Local Python fixture must be ready');

    // Mimic Railway and Caddy setting Host and forwarded protocol. Do not fix
    // Content-Length here: the Python handler must see the Worker's real value.
    async function loopback(r){
      const url=new URL(r.url);
      assert.equal(url.origin,RAIL);
      const headers={'host':url.host,'x-forwarded-proto':'https'};
      for(const name of ['origin','cookie','x-csrf-token','content-type','content-length']){
        if(r.headers.has(name))headers[name]=r.headers.get(name);
      }
      const body=Buffer.from(await r.arrayBuffer());
      if(body.length)assert.equal(headers['content-length'],String(body.length));
      return await new Promise((ok,fail)=>{
        const req=request({hostname:'127.0.0.1',port,method:r.method,path:url.pathname+url.search,headers},res=>{
          const pieces=[];
          res.on('data',c=>pieces.push(c));
          res.on('end',()=>{
            const reply=new Response(Buffer.concat(pieces),{status:res.statusCode});
            for(const c of res.headers['set-cookie']||[])reply.headers.append('set-cookie',c);
            ok(reply);
          });
        });
        req.on('error',fail);req.end(body);
      });
    }
    const options=convertV4MiniflareOptions({modules:true,script:readFileSync(new URL('./worker.mjs',import.meta.url),'utf8'),
      compatibilityDate:'2026-12-01',cf:false,outboundService:loopback});
    assert.equal(options.workers[0].dev.outboundService.type,'fetcher');
    mf=new Miniflare(options);
    const api=async(path,body,cookie,csrf,origin=WEB)=>{
      const headers={'origin':origin,'content-type':'application/json'};
      if(cookie)headers.cookie=cookie;
      if(csrf)headers['x-csrf-token']=csrf;
      const text=body===undefined?undefined:JSON.stringify(body);
      const options={method:body===undefined?'GET':'POST',headers,body:text};
      let response;
      if(origin===WEB)response=await mf.dispatchFetch(WEB+path,options);
      else {
        if(text)headers['content-length']=String(Buffer.byteLength(text));
        response=await loopback(new Request(RAIL+path,options));
      }
      return {status:response.status,body:await response.json(),
        cookie:(response.headers.get('set-cookie')||'').split(';')[0]};
    };
    const challenge='/api/login/wallet/challenge',login='/api/login/wallet',state='/api/workbench';
    const sessions=[];
    for(const origin of [WEB,RAIL]){
      for(const [i,signer] of signers.entries()){
        const ticket=await api(challenge,{address:addresses[i]},null,null,origin);
        assert.equal(ticket.status,200);
        assert(ticket.body.message.includes('Website: '+origin+'\n'));
        const proof={signature:await signer.signMessage(ticket.body.message)};
        const signed=await api(login,proof,ticket.cookie,null,origin);
        assert.equal(signed.status,200);
        assert.equal((await api(login,proof,ticket.cookie,null,origin)).status,403);
        sessions.push({origin,i,cookie:signed.cookie,csrf:signed.body.csrf_token});
      }
    }
    assert.equal(new Set(sessions.map(s=>s.cookie)).size,8);
    for(const {origin,i,cookie,csrf} of sessions){
      const stateResult=await api(state,undefined,cookie,null,origin);
      assert.equal(stateResult.status,200);
      assert.equal(stateResult.body.session.forum_username,members[i]);
      assert.equal(stateResult.body.mcp_endpoint,RAIL+'/mcp');
      assert.equal((await api('/api/logout',{},cookie,sessions[(i+1)%4].csrf,origin)).status,403);
      assert.equal((await api('/api/logout',{},cookie,csrf,origin)).status,200);
      assert.equal((await api(state,undefined,cookie,null,origin)).status,401);
    }
    t.diagnostic('8 successful logins with real offline signatures, all session checks passed');
  }finally{
    if(mf)await mf.dispose();
    if(child && child.exitCode===null){const exited=once(child,'exit');child.kill();await exited;}
    await client.dispose();
    rmSync(dir,{recursive:true,force:true});
  }
});
