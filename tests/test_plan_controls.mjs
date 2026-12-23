import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import {Readable} from 'node:stream';
import {EventEmitter} from 'node:events';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const here=path.dirname(fileURLToPath(import.meta.url));
const data=fs.mkdtempSync(path.join(here,'test_plan_tmp-'));
const terra='gpt-6.1-terra';
const visible=['gpt-6.3-astra','gpt-6.2-astra','gpt-6.2-sol',terra,'gpt-6.1-sol','gpt-6-astra','gpt-6-sol','gpt-6-luna','gpt-5.6-luna'];
const general=[...visible,'gpt-4o','gpt-4o-mini-2024-07-18','gpt-4.1','gpt-4.1-mini','gpt-4.1-2025-04-14',
  'gpt-5.2','gpt-5-nano','gpt-5.6-terra','gpt-5.6-sol','gpt-5.5-mini-2026-04-01','gpt-6.3-astra-2026-10-01'];
const specialised=['gpt-5-healthcare','gpt-5-codex','gpt-5.5-pro','gpt-image-1','gpt-4o-audio-preview',
  'gpt-4o-realtime-preview','whisper-1','o3-deep-research','dall-e-3','text-embedding-3-small','gpt-5-search-api'];
const write=(name,value)=>fs.writeFileSync(path.join(data,name),typeof value==='string'?value:JSON.stringify(value),{mode:0o600});
const read=name=>JSON.parse(fs.readFileSync(path.join(data,name)));
const now=()=>Math.floor(Date.now()/1000);
const plan=(overrides={})=>write('subscription.json',{eligible:true,scope:'resource.invoke chatgpt.tokens.use.direct',expires:now()+3000,access_token:'local-sub',...overrides});
const config=(route,extra={})=>write('controls.json',{route,retry:true,cooldown:60,channelModel:'gpt-5.1',apiModel:'gpt-5-mini',...extra});
const body={model:terra,stream:false,max_tokens:1536,response_format:{type:'json_object'},messages:[{role:'system',content:'format'},{role:'user',content:'data'}]};
let listener, mode='ok';
const original={server:http.createServer,fetch:globalThis.fetch,argv:process.argv,umask:process.umask()};
const seen=[],refreshed=[];
async function rpc(url='/health',value,headers={}){
 const payload=value===undefined?'':JSON.stringify(value);
 const req=Readable.from(payload?[Buffer.from(payload)]:[]);
 Object.assign(req,{url,method:url==='/health'?'GET':'POST',headers:{host:'127.0.0.1:18766',authorization:'Bearer local-host','content-type':'application/json','content-length':String(Buffer.byteLength(payload)),...headers}});
 const res=new EventEmitter();
 res.writeHead=status=>{res.status=status};
 res.end=out=>{res.data=JSON.parse(out)};
 await listener(req,res);
 return [res.status,res.data];
}
const call=async(value=body)=>(await rpc('/v1/chat/completions',value))[0];
const health=async()=>(await rpc())[1];
try {
 write('model.secret','local-host');
 write('openai.secret','local-api');
 plan();
 http.createServer=fn=>{listener=fn;return{listen(port,host){assert.equal(port,18766);assert.equal(host,'127.0.0.1')}}};
 globalThis.fetch=async(url,opts)=>{
   assert.equal(opts.redirect,'error');
   if(url.endsWith('/oauth/token')){
     refreshed.push(opts.body.get('refresh_token'));
     if(mode==='token-down')throw new TypeError('fetch failed');
     if(mode==='token-spent')return Response.json({error:'invalid_grant'},{status:400});
     return Response.json({access_token:'local-sub',refresh_token:'second',expires_in:3600,scope:'resource.invoke chatgpt.tokens.use.direct',
       id_token:'x.'+Buffer.from(JSON.stringify({sub:mode==='other-person'?'b':'a'})).toString('base64url')+'.x'});
   }
   assert.ok(/^https:\/\/api\.openai\.com\/v1\/(models|chat\/completions|responses)$/.test(url));
   const sub=opts.headers.Authorization==='Bearer local-sub';
   assert.ok(sub||opts.headers.Authorization==='Bearer local-api');
   seen.push({url,sub,body:opts.body?JSON.parse(opts.body):null});
   if(url.endsWith('/models')){
     assert.equal(opts.body,undefined);
     if(mode==='catalog-error')return Response.json({error:'not for display'},{status:403});
     if(mode==='catalog-malformed')return Response.json({data:null,models:{}});
     if(mode==='catalog-empty')return Response.json({data:[],models:[]});
     if(mode==='catalog-full'){
       if(sub)return Response.json({models:[...visible.map(slug=>({slug,visibility:'list'})),
          ...['gpt-5.3','gpt-5.4','gpt-5.5','gpt-5.6'].map(slug=>({slug,visibility:'hide'}))]});
       return Response.json({data:[...[...general,...specialised,terra].map(id=>({id,owned_by:'system'})),
          {id:'gpt-5.3',visibility:'hide'},{id:'gpt-6.5',owned_by:'org-private'},
          {id:'sk-should-not-pass'},{id:'ft:gpt-4o:private'},{id:'gpt-sk-private'},
          {id:'gpt-5\nbad'},{id:'gpt-5.1',owned_by:'system',description:'do not display'}]});
     }
     const ids=['gpt-5.1','gpt-6','gpt-5.1','gpt-5-pro','gpt-5-codex','gpt-4o','gpt-5-mini','gpt-6.1-audio','gpt-5\nbad','evil'];
     return Response.json(sub?{models:[...ids.map(slug=>({slug,visibility:'list'})),{slug:'gpt-5.2',visibility:'hide'}]}:{data:[...ids.map(id=>({id})),{id:'gpt-5.3'}]});
   }
   if(!sub) return Response.json({choices:[{message:{content:'{}'}}]});
   if(mode==='quota')return Response.json({error:{code:'subscription_sharing_usage_limit_exceeded'}},{status:429});
   const fail='data: '+JSON.stringify({type:'response.failed',response:{error:{code:'server_error'}}})+'\n\n';
   if(mode==='error')return new Response(fail);
   if(mode==='partial')return new Response('data: {"type":"response.output_item.added"}\n\n'+fail);
   return Response.json({status:'completed',output_text:'{}'});
 };
 process.argv=[process.execPath,'plan.mjs','serve',data];
 await import('../web/plan.mjs');
 assert.ok(listener);
 assert.equal((await health()).route,'auto');
 assert.equal((await health()).selected,'subscription');
 assert.equal((await health()).activeModel,terra);
 assert.equal(seen.length,0);
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).body.model,terra);
 config('api');
 assert.equal((await health()).subscription,true);
 assert.equal((await health()).selected,'api');
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).sub,false);
 assert.equal(seen.at(-1).body.model,'gpt-5-mini');
 assert.equal((await health()).last.model,'gpt-5-mini');
 config('subscription');
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).body.model,'gpt-5.1');
 mode='quota';
 assert.notEqual(await call(),424);
 assert.equal((await health()).selected,'blocked');
 assert.equal((await health()).activeModel,'gpt-5.1');
 const before=seen.length;
 assert.equal(await call(),503);
 assert.equal(seen.length,before);
 config('auto');
 assert.equal((await health()).selected,'api');
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).sub,false);
 plan();
 assert.equal(await call(),424);
 assert.ok(Math.abs(read('subscription.json').blockedUntil-now()-60)<=1);
 assert.equal((await health()).selected,'api');
 plan(); config('auto',{retry:false,cooldown:300});mode='error';
 assert.equal(await call(),503);
 assert.ok(Math.abs(read('subscription.json').blockedUntil-now()-300)<=1);
 assert.equal((await health()).selected,'api');
 plan();config('auto');mode='partial';
 assert.equal(await call(),503);
 assert.equal((await health()).selected,'subscription');
 mode='error';
 assert.equal(await call(),424);
 plan();mode='ok';
 const count=seen.length;
 assert.equal((await rpc('/model-options',undefined,{authorization:'Bearer bad'}))[0],403);
 assert.equal((await rpc('/model-options',undefined,{origin:'https://untrusted.invalid'}))[0],403);
 assert.equal((await rpc('/model-options',{}))[0],400);
 assert.equal((await rpc('/model-options',undefined,{'transfer-encoding':'chunked'}))[0],400);
 assert.equal(seen.length,count);
 const [status,opts]=await rpc('/model-options');
 assert.equal(status,200);
 assert.equal(seen.length,count+2);
 assert.deepEqual(new Set(opts.subscription),new Set([terra,'gpt-6','gpt-5.1','gpt-5-mini','gpt-4o']));
 assert.equal(opts.subscription.length,5);
 assert.deepEqual(new Set(opts.api),new Set([...opts.subscription,'gpt-5.3']));
 assert.deepEqual(opts.confirmed,{subscription:4,api:5});
 assert.deepEqual(opts.catalogued,{subscription:7,api:8});
 assert.deepEqual(opts.baseListed,{subscription:false,api:false});
 assert.deepEqual(opts.apiOther,['gpt-5-pro','gpt-5-codex','gpt-6.1-audio']);
 config('subscription',{channelModel:'host.invalid/api'});
 assert.equal((await health()).selected,'blocked');
 assert.equal(await call(),503);
 assert.equal(seen.length,count+2);
 config('api');
 assert.equal(await call({...body,model:'gpt-5-mini'}),502);
 assert.equal(seen.length,count+2);
 fs.unlinkSync(path.join(data,'openai.secret'));
 assert.equal((await health()).selected,'blocked');
 assert.equal(await call(),503);
 assert.equal(seen.length,count+2);
 // Verify that a forced paid route never refreshes an expired subscription.
 write('openai.secret','local-api');
 plan({expires:now()-5,refresh_token:'placeholder'});
 config('api');
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).sub,false);
 const metadataStart=seen.length;
 const fallback=await rpc('/model-options');
 assert.equal(fallback[0],200);
 assert.deepEqual(fallback[1].subscription,[terra]);
 assert.equal(fallback[1].confirmed.subscription,-1);
 assert.equal(seen.length,metadataStart+1);
 assert.equal(seen.at(-1).sub,false);
 plan();
 mode='catalog-full';
 const full=(await rpc('/model-options'))[1];
 assert.deepEqual(new Set(full.subscription),new Set(visible));
 assert.deepEqual(new Set(full.api),new Set([...general,'gpt-5.1']));
 assert.deepEqual(full.catalogued,{subscription:9,api:general.length+1+specialised.length});
 assert.deepEqual(full.confirmed,{subscription:9,api:general.length+1});
 assert.deepEqual(full.baseListed,{subscription:true,api:true});
 assert.deepEqual(full.apiOther,specialised);
 assert(!/private|Bearer|should-not-pass|local-sub|local-api|do not display/.test(JSON.stringify(full)));
 for(const modeName of ['catalog-error','catalog-malformed','catalog-empty']){
   mode=modeName;
   const result=(await rpc('/model-options'))[1],expected=modeName==='catalog-empty'?0:-1;
   assert.deepEqual(result.confirmed,{subscription:expected,api:expected});
   assert.deepEqual(result.catalogued,result.confirmed);
   assert.deepEqual(result.subscription,[terra]);assert.deepEqual(result.api,[terra]);
   assert.deepEqual(result.apiOther,[]);assert(!JSON.stringify(result).includes('not for display'));
 }
 mode='ok';
 for(const channelModel of visible){
   config('subscription',{channelModel});
   assert.equal(await call(),200);assert.equal(seen.at(-1).sub,true);
   assert.equal(seen.at(-1).body.model,channelModel);
 }
 for(const apiModel of general){
   config('api',{apiModel});
   assert.equal(await call(),200);assert.equal(seen.at(-1).sub,false);
   assert.equal(seen.at(-1).body.model,apiModel);
 }
 const prior=seen.length;
 for(const apiModel of specialised){
   config('api',{apiModel});assert.equal(await call(),503);assert.equal((await health()).selected,'blocked');
 }
 for(const invalid of [{cooldown:30},{retry:'true'},{route:'other'},{apiModel:'gpt-5-audio'},{channelModel:'gpt-6-code'}]){
   config('auto',invalid);
   assert.equal(await call(),503);
   assert.equal((await health()).selected,'blocked')
 }
 config('subscription');
 fs.chmodSync(path.join(data,'controls.json'),0o644);
 assert.equal(await call(),503);
 fs.chmodSync(path.join(data,'controls.json'),0o600);
 assert.equal(seen.length,prior);
 config('auto');
 mode='quota';
 fs.unlinkSync(path.join(data,'openai.secret'));
 assert.notEqual(await call(),424);
 assert.equal((await health()).selected,'blocked');
 assert.equal(seen.length,prior+1);
 // Without a backup a brief error costs seconds. A used-up allowance still waits the full time.
 config('subscription',{cooldown:600});plan();mode='error';
 assert.equal(await call(),503);
 assert.ok(Math.abs(read('subscription.json').blockedUntil-now()-15)<=1);
 plan();mode='quota';
 assert.notEqual(await call(),424);
 assert.ok(Math.abs(read('subscription.json').blockedUntil-now()-600)<=1);
 // A refreshed login is kept at once, and only a spent one asks for a new sign-in.
 const old={sub:'a',client_id:'c',expires:now()+10,refresh_token:'first'};
 plan(old);mode='token-down';
 assert.equal(await call(),503);
 assert.equal(read('subscription.json').refresh_token,'first');
 assert.equal((await health()).status,'');
 mode='ok';
 assert.equal(await call(),200);
 assert.equal(read('subscription.json').refresh_token,'second');
 assert.deepEqual(refreshed,['first','first']);
 plan(old);mode='other-person';
 assert.equal(await call(),503);
 assert.equal((await health()).status,'unsupported');
 plan(old);mode='token-spent';
 assert.equal(await call(),503);
 assert.equal((await health()).status,'expired');
 const asked=refreshed.length;
 assert.equal(await call(),503);
 assert.equal(refreshed.length,asked);
 console.log('offline model controls, isolation, quota, retry, catalog and authorization checks passed');
}finally{
 http.createServer=original.server;globalThis.fetch=original.fetch;process.argv=original.argv;process.umask(original.umask);
 fs.rmSync(data,{recursive:true,force:true});
}
