import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import {Readable} from 'node:stream';
import {EventEmitter} from 'node:events';
import {generateKeyPairSync,sign} from 'node:crypto';
import os from 'node:os';
import path from 'node:path';

const data=fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()),'test_plan_tmp-'));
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
let listener, mode='ok', paidMode=null, fields;
const pair=generateKeyPairSync('rsa',{modulusLength:2048});
const part=value=>Buffer.from(JSON.stringify(value)).toString('base64url');
let nonce;
const identity=()=>{
 const text=part({alg:'RS256',kid:'k'})+'.'+part({iss:'https://auth.openai.com',sub:'a',aud:'c',exp:now()+600,nonce});
 return text+'.'+sign('RSA-SHA256',Buffer.from(text),pair.privateKey).toString('base64url');
};
const original={server:http.createServer,fetch:globalThis.fetch,argv:process.argv,umask:process.umask()};
const timers=[],every=globalThis.setInterval;
globalThis.setInterval=(fn,ms,...rest)=>{timers.push({fn,ms});return every(fn,ms,...rest)};
const seen=[],refreshed=[],writeFile=fs.writeFileSync;
async function rpc(url='/health',value,headers={}){
 const payload=value===undefined?'':JSON.stringify(value);
 const req=Readable.from(payload?[Buffer.from(payload)]:[]);
 Object.assign(req,{url,method:url==='/health'||url.startsWith('/auth/')?'GET':'POST',headers:{host:'127.0.0.1:18766',authorization:'Bearer local-host','content-type':'application/json','content-length':String(Buffer.byteLength(payload)),...headers}});
 const res=new EventEmitter();
 res.writeHead=(status,sent)=>{res.status=status;fields=res.sent=sent};
 res.end=out=>{res.data=out&&JSON.parse(out)};
 await listener(req,res);
 return [res.status,res.data,res.sent];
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
   if(url.endsWith('/jwks.json'))return Response.json({keys:[{...pair.publicKey.export({format:'jwk'}),kid:'k'}]});
   if(url.endsWith('/oauth/token')&&opts.body.get('code'))return Response.json({access_token:'local-sub',refresh_token:'first',
     expires_in:3600,scope:'resource.invoke chatgpt.tokens.use.direct',id_token:identity()});
   if(url.endsWith('/oauth/token')){
     refreshed.push(opts.body.get('refresh_token'));
     if(mode==='token-down')throw new TypeError('fetch failed');
     if(mode==='token-spent'||mode==='auth-rejected')return Response.json({error:'invalid_grant'},{status:400});
     return Response.json({access_token:['full-disk','auth-renew'].includes(mode)?'renewed':'local-sub',refresh_token:'second',expires_in:3600,scope:'resource.invoke chatgpt.tokens.use.direct',
       id_token:'x.'+Buffer.from(JSON.stringify({sub:mode==='other-person'?'b':'a'})).toString('base64url')+'.x'});
   }
   assert.ok(/^https:\/\/api\.openai\.com\/v1\/(models|chat\/completions|responses)$/.test(url));
   const key=opts.headers.Authorization,sub=['Bearer local-sub','Bearer renewed'].includes(key);
   assert.ok(sub||key==='Bearer local-api');
   seen.push({url,sub,key,body:opts.body?JSON.parse(opts.body):null});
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
   if(!sub&&paidMode==='away')throw Object.assign(new TypeError('fetch failed'),{cause:{code:'ECONNREFUSED'}});
   if(!sub&&paidMode==='cut')throw Object.assign(new TypeError('fetch failed'),{cause:{code:'ECONNRESET'}});
   if(!sub&&paidMode)return Response.json({error:{code:paidMode==='broke'?'insufficient_quota':'other'}},{status:paidMode==='broke'?429:paidMode});
   if(!sub) return Response.json({choices:[{message:{content:'{}'}}]});
   if(mode==='auth-rejected'||(mode==='auth-renew'&&key==='Bearer local-sub'))return Response.json({error:{code:'invalid_api_key'}},{status:401});
   if(mode==='quota')return Response.json({error:{code:'subscription_sharing_usage_limit_exceeded'}},{status:429});
   const fail='data: '+JSON.stringify({type:'response.failed',response:{error:{code:'server_error'}}})+'\n\n';
   if(mode==='error')return new Response(fail);
   if(mode==='down')return Response.json({},{status:503});
   if(mode==='long'){
     const delta=Buffer.from('data: '+JSON.stringify({type:'response.output_text.delta',delta:'x',padding:'p'.repeat(220)})+'\n\n');
     const end=Buffer.from('data: '+JSON.stringify({type:'response.completed',response:{status:'completed',
       usage:{input_tokens:50,output_tokens:8300,total_tokens:8350,input_tokens_details:{cached_tokens:40}}}})+'\n\n');
     return {ok:true,status:200,body:[...Array(8300).fill(delta),end.subarray(0,30),end.subarray(30)]};
   }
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
 // The paid line may lead, with the subscription standing by.
 const order=on=>write('paid-first.json',{on}),lane=async()=>(await health()).selected,sub=()=>seen.at(-1).sub;
 order(true);
 for(const route of ['api','subscription']){config(route);assert.equal(await lane(),route);}
 config('auto');
 assert.equal(await lane(),'api');
 assert.equal((await health()).activeModel,'gpt-5-mini');
 assert.equal(await call(),200);assert.equal(sub(),false);
 for(const [fail,http] of [[401,401],[402,402],[404,404],[429,429],[500,500],['broke',402],['away',0]]){
   paidMode=fail;
   // A different model each time, so that the last rest does not carry over.
   config('auto',{apiModel:{401:'gpt-5-mini',402:'gpt-5.1',404:'gpt-5',429:'gpt-5.2',500:'gpt-6',broke:'gpt-5-nano',away:'gpt-4o'}[fail]});
   assert.equal(await call({...body,reserved_route:'openai'}),424,String(fail));
   assert.equal(sub(),false);
   assert.equal(await lane(),'subscription');
   assert.equal((await health()).paidIssue.http,http);
   const asked=seen.length;
   assert.equal(await call({...body,reserved_route:'subscription'}),200);
   assert.deepEqual([seen.length-asked,sub()],[1,true]);
 }
 // A bad request is hers, and a cut connection may have been billed. Neither is answered twice.
 paidMode=400;config('auto');
 assert.equal(await call(),400);assert.equal(await lane(),'api');
 paidMode='cut';
 assert.equal(await call(),502);assert.equal(await lane(),'subscription');
 // Another model is another line, and switching at once can be turned off.
 paidMode=500;config('auto',{apiModel:'gpt-5.1-2026-01-01',retry:false});
 assert.equal(await lane(),'api');
 assert.equal(await call(),500);assert.equal(await lane(),'subscription');
 // Both out: say so, then ask the paid line again and never bounce between the two.
 config('auto',{apiModel:'gpt-5.1-2026-01-02'});
 assert.equal(await call(),424);
 mode='quota';
 assert.equal(await call(),429);
 assert.equal(await lane(),'api');
 assert.equal(await call(),500);
 paidMode=null;
 assert.equal(await call(),200);assert.equal(sub(),false);
 // Without a key the subscription answers.
 plan();mode='ok';
 fs.unlinkSync(path.join(data,'openai.secret'));
 assert.equal(await lane(),'subscription');
 assert.equal(await call(),200);assert.equal(sub(),true);
 write('openai.secret','local-api');
 write('paid-first.json','{"on":1}');
 assert.equal(await lane(),'blocked');
 fs.unlinkSync(path.join(data,'paid-first.json'));
 config('auto');
 assert.equal(await lane(),'subscription');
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
 assert.deepEqual(refreshed,[]);
 const metadataStart=seen.length;
 const fallback=await rpc('/model-options');
 assert.equal(fallback[0],200);
 assert.deepEqual(fallback[1].subscription,[terra]);
 assert.equal(fallback[1].confirmed.subscription,-1);
 assert.equal(seen.length,metadataStart+1);
 assert.equal(seen.at(-1).sub,false);
 // Asking what there is to choose from does renew it, or a login unused for an hour would offer nothing.
 plan({sub:'a',expires:now()-5,refresh_token:'placeholder'});
 mode='catalog-full';refreshed.length=0;
 assert.equal((await rpc('/model-options'))[1].confirmed.subscription,9);
 assert.deepEqual([refreshed,read('subscription.json').refresh_token],[['placeholder'],'second']);
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).sub,false);
 refreshed.length=0;
 plan();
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
 // A rejected access token is renewed once, even if its local expiry is in the future.
 config('subscription');plan({sub:'a',client_id:'c',refresh_token:'first'});
 mode='auth-renew';refreshed.length=0;
 const rejectedAt=seen.length;
 assert.equal(await call(),200);
 assert.deepEqual(refreshed,['first']);
 assert.equal(read('subscription.json').access_token,'renewed');
 assert.deepEqual(seen.slice(rejectedAt).map(x=>x.key),['Bearer local-sub','Bearer renewed']);
 // No renewal possible: only auto may hand the refused attempt back as 424.
 write('openai.secret','local-api');
 config('auto');plan({sub:'a',client_id:'c',refresh_token:'first'});mode='auth-rejected';refreshed.length=0;
 assert.equal(await call(),424);
 assert.deepEqual(refreshed,['first']);
 assert.equal((await health()).subscription,false);
 assert.equal(await call(),200);
 assert.equal(seen.at(-1).sub,false);
 config('subscription');plan({sub:'a',client_id:'c',refresh_token:'first'});refreshed.length=0;
 const onlyAt=seen.length;
 assert.equal(await call(),401);
 assert.equal(await call(),503);
 assert.deepEqual(refreshed,['first']);
 assert.equal(seen.length,onlyAt+1);
 fs.unlinkSync(path.join(data,'openai.secret'));
 config('subscription');mode='ok';refreshed.length=0;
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
 // A sign-in nobody uses is renewed by itself, also while its allowance is used up. A recent one is left alone.
 const ticks=timers.filter(t=>t.ms===1800000);assert.equal(ticks.length,1);
 config('api');mode='ok';refreshed.length=0;
 plan({...old,expires:now()-3600});await ticks[0].fn();assert.deepEqual(refreshed,[]);
 plan({...old,expires:now()-13*3600,blockedUntil:now()+500});await ticks[0].fn();
 assert.deepEqual([refreshed,read('subscription.json').refresh_token],[['first'],'second']);
 assert.ok(read('subscription.json').blockedUntil>now());
 plan({...old,expires:now()-13*3600});mode='token-down';await ticks[0].fn();
 assert.equal(read('subscription.json').refresh_token,'first');
 config('subscription');
 // On a full disk the renewed login is used from memory and saved once there is room.
 const files=()=>fs.readdirSync(data).filter(x=>x!=='route-status.json'&&x!=='plan-issue.json').sort();
 plan({...old,access_token:'spent'});mode='full-disk';refreshed.length=0;
 const kept=files();
 fs.writeFileSync=(name,...rest)=>{writeFile(name,'{',...rest.slice(1));throw Object.assign(Error('full'),{code:'ENOSPC'})};
 for(let i=0;i<2;i++){assert.equal(await call(),200);assert.equal(seen.at(-1).key,'Bearer renewed')}
 assert.equal((await health()).subscription,true);
 fs.writeFileSync=writeFile;
 assert.deepEqual([read('subscription.json').refresh_token,files()],['first',kept]);
 assert.equal(await call(),200);
 assert.equal(read('subscription.json').refresh_token,'second');
 assert.deepEqual(refreshed,['first']);
 // A login that was removed or replaced meanwhile does not come back from memory.
 plan({...old,access_token:'spent'});fs.writeFileSync=()=>{throw Error('full')};
 assert.equal(await call(),200);
 fs.writeFileSync=writeFile;
 fs.rmSync(path.join(data,'subscription.json'));
 assert.equal(await call(),503);
 plan();
 assert.equal(await call(),200);assert.equal(seen.at(-1).key,'Bearer local-sub');
 plan(old);mode='token-spent';
 assert.equal(await call(),503);
 // Only a refusal made here says that no provider was asked.
 assert.equal(fields['x-not-sent'],'1');
 fs.rmSync(path.join(data,'subscription.json'));
 assert.equal(await call(),503);assert.equal(fields['x-not-sent'],'1');
 config('api');assert.equal(await call(),503);assert.equal(fields['x-not-sent'],'1');
 config('auto',{retry:'true'});assert.equal(await call(),503);assert.equal(fields['x-not-sent'],'1');
 config('subscription');
 for(mode of ['down','error','quota']){
   plan();const asked=seen.length;
   assert.ok([429,503].includes(await call()));assert.equal(seen.length,asked+1);assert.equal(fields['x-not-sent'],undefined);
 }
 plan();mode='ok';
 const three=await Promise.all([1,2,3].map(()=>rpc('/v1/chat/completions',body)));
 assert.deepEqual(three.map(x=>[x[0],x[2]['x-not-sent']]).sort(),[[200,undefined],[200,undefined],[503,'1']]);
 assert.equal((await health()).busy,false);
 assert.equal(await call(),200);
 // Two calls at once: what one learns about the account survives what the other does.
 const provider=globalThis.fetch,open=[];
 let refresh=null;
 globalThis.fetch=async(url,opts)=>{
   if(url.endsWith('/oauth/token')&&refresh){refresh.asked.resolve();await refresh.done.promise}
   if(url.endsWith('/responses')){const door=Promise.withResolvers();open.push(door);mode=await door.promise}
   return provider(url,opts)
 };
 const arrive=async n=>{for(let i=0;open.length<n;i++){assert.ok(i<1000);await new Promise(r=>setTimeout(r,2))}};
 const blocked=()=>read('subscription.json').blockedUntil-now();
 config('subscription',{cooldown:600});plan({sub:'a'});
 let first=call(),second=call();
 await arrive(2);assert.equal((await health()).busy,true);
 open[0].resolve('quota');assert.equal(await first,429);
 open[1].resolve('error');assert.equal(await second,503);
 assert.ok(Math.abs(blocked()-600)<=1); // not the 15 seconds of the brief error
 // One call ends the allowance while the other renews the login.
 open.length=0;plan({sub:'a'});first=call();await arrive(1);
 write('subscription.json',{...read('subscription.json'),...old});
 refresh={asked:Promise.withResolvers(),done:Promise.withResolvers()};mode='ok';second=call();await refresh.asked.promise;
 open[0].resolve('quota');assert.equal(await first,429);
 mode='ok';refresh.done.resolve();await arrive(2);open[1].resolve('ok');assert.equal(await second,200);
 assert.equal(read('subscription.json').refresh_token,'second');
 assert.ok(Math.abs(blocked()-600)<=1);
 // The other call has renewed the login before this one learns of the used-up allowance.
 open.length=0;plan({sub:'a',access_token:'local-sub'});first=call();await arrive(1);
 write('subscription.json',{...read('subscription.json'),...old});
 refresh=null;mode='full-disk';second=call();await arrive(2);
 assert.equal(read('subscription.json').access_token,'renewed');
 open[1].resolve('ok');assert.equal(await second,200);
 open[0].resolve('quota');assert.equal(await first,429);
 assert.ok(Math.abs(blocked()-600)<=1);
 assert.equal(read('subscription.json').access_token,'renewed');
 // Concurrent 401 responses use one renewal and neither rejects the freshly saved login.
 open.length=0;plan({sub:'a',client_id:'c',refresh_token:'first'});refreshed.length=0;
 refresh={asked:Promise.withResolvers(),done:Promise.withResolvers()};
 first=call();second=call();await arrive(2);
 open[0].resolve('auth-renew');await refresh.asked.promise;
 open[1].resolve('auth-renew');await new Promise(r=>setImmediate(r));
 refresh.done.resolve();await arrive(4);
 open[2].resolve('ok');open[3].resolve('ok');
 assert.deepEqual(await Promise.all([first,second]),[200,200]);
 assert.deepEqual(refreshed,['first']);
 assert.equal(read('subscription.json').access_token,'renewed');
 // A late 401 for the old login must not invalidate a login renewed by another call.
 open.length=0;plan({sub:'a',client_id:'c',refresh_token:'first'});refreshed.length=0;refresh=null;
 first=call();await arrive(1);
 plan({sub:'a',client_id:'c',access_token:'renewed',refresh_token:'second'});
 open[0].resolve('auth-renew');await arrive(2);open[1].resolve('ok');
 assert.equal(await first,200);
 assert.deepEqual(refreshed,[]);
 assert.equal(read('subscription.json').access_token,'renewed');
 globalThis.fetch=provider;config('subscription');mode='ok';
 // A long self-development answer passes 2 MB, and reading it costs time in proportion to its length.
 plan();mode='long';
 const began=performance.now();
 const [long,written]=await rpc('/v1/chat/completions',{...body,max_tokens:8000});
 assert.equal(long,200);
 assert.equal(written.choices[0].message.content.length,8300);
 assert.equal(written.usage.prompt_tokens_details.cached_tokens,40);
 assert.ok(performance.now()-began<8000);
 // After a sign-in, a used-up allowance is not reported as a sign-in problem.
 fs.rmSync(path.join(data,'subscription.json'));
 mode='catalog-full';
 const login=new URL((await rpc('/authorize'))[1].url).searchParams;
 nonce=login.get('nonce');
 assert.equal((await health()).status,'pending');
 assert.equal((await rpc('/auth/callback?client_id=c&code=x&state='+login.get('state')))[0],303);
 assert.equal(read('subscription.json').eligible,true);
 mode='quota';assert.equal(await call(),429);
 const waiting=await health();
 assert.deepEqual([waiting.subscription,waiting.authorized,waiting.status],[false,true,'']);
 // The Docker supervisor and the worker may both send SIGTERM while renewal is pending.
 plan(old);mode='full-disk';
 const askedRefresh=Promise.withResolvers(), finishRefresh=Promise.withResolvers();
 globalThis.fetch=async(url,opts)=>{
   if(url.endsWith('/oauth/token')){askedRefresh.resolve();await finishRefresh.promise}
   return provider(url,opts)
 };
 const stopping=call();await askedRefresh.promise;
 const exit=process.exit,exits=[];
 process.exit=code=>exits.push([code,read('subscription.json').refresh_token]);
 try{
   assert.equal(process.emit('SIGTERM'),true);
   assert.equal(process.emit('SIGTERM'),true);
   assert.deepEqual(exits,[]);
 }finally{
   finishRefresh.resolve();
   await stopping;
   process.exit=exit;
 }
 assert.deepEqual(exits,[[0,'second']]);
 console.log('offline model controls, isolation, quota, retry, catalog and authorization checks passed');
}finally{
 http.createServer=original.server;globalThis.fetch=original.fetch;process.argv=original.argv;process.umask(original.umask);
 fs.rmSync(data,{recursive:true,force:true});
}
