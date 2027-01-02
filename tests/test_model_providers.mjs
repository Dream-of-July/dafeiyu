import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import http from 'node:http';
import {Readable} from 'node:stream';
import {EventEmitter} from 'node:events';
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
let listener, mode='ok';
const original={server:http.createServer,fetch:globalThis.fetch,argv:process.argv,umask:process.umask()};
const seen=[];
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
 process.argv=[process.execPath,'plan.mjs','serve',data];
 await import('../web/plan.mjs');
 const claude='claude-sonnet-5-5';
 const slot='b'.repeat(32);
 const only={apiProvider:'anthropic',claudeModel:claude,anthropicSlot:slot};
 config('api',only);
 assert.equal((await health()).selected,'blocked');
 assert.equal(await call(),503);
 write('anthropic-'+slot+'.secret','local-anthropic');
 globalThis.fetch=async(url,opts)=>{
   assert.equal(opts.redirect,'error');
   const anthropic=url.startsWith('https://api.anthropic.com/v1/');
   const sub=opts.headers.Authorization==='Bearer local-sub';
   if(anthropic){
      assert.equal(opts.headers.Authorization,undefined);assert.equal(opts.headers['x-api-key'],'local-anthropic');assert.ok(opts.headers['anthropic-version']);
   }else{
      assert.ok(url.startsWith('https://api.openai.com/v1/'));
      assert.equal(opts.headers['x-api-key'],undefined);assert.ok(sub||opts.headers.Authorization==='Bearer local-api');
   }
   const request=opts.body&&JSON.parse(opts.body);
   seen.push({url,request,sub});
   if(url.includes('/models'))return Response.json({data:[{id:claude},{id:'sk-ant-private'},{id:'claude-sk-private'},{id:'gpt-5.1'}],models:[]});
   if(mode==='quota'&&sub)return Response.json({error:{code:'subscription_sharing_usage_limit_exceeded'}},{status:429});
   if(mode==='denied')return Response.json({error:{message:'must stay private'}},{status:401});
   if(anthropic)return Response.json({type:'message',role:'assistant',content:[{type:'thinking',thinking:'hidden'},{type:'text',text:mode==='truncated'?'{"tool":"write':'{"ok":true}'}],
      stop_reason:mode==='truncated'?'max_tokens':'end_turn',usage:{input_tokens:11,cache_creation_input_tokens:2,cache_read_input_tokens:4,output_tokens:3}});
   if(url.endsWith('/responses'))return Response.json({status:'completed',output_text:'{}',usage:{input_tokens:4,output_tokens:5,total_tokens:9}});
   return Response.json({choices:[{message:{content:'{}'}}]});
 };
 const api=(msg=body)=>rpc('/v1/chat/completions',msg);
 const image={type:'image_url',image_url:{url:'data:image/png;base64,QQ=='}};
 const segmented=(count=3,pictures=1)=>({...body,messages:[body.messages[0],{role:'user',content:[
   ...Array.from({length:count},(_,i)=>({type:'text',text:String(i)})),...Array(pictures).fill(image)]}]});
 const note='请按给定字段返回一个 JSON 对象，不使用代码块。下文是需要处理的数据。';
 const textPart=text=>({type:'input_text',text});
 const cacheKey=name=>'luo-'+createHash('sha256').update(name+'format').digest('hex').slice(0,32);
 const splitInput=[
   {role:'developer',content:[textPart('format')]},
   {role:'user',content:[textPart(note),textPart('0')]},
   {role:'user',content:[textPart('1')]},
   {role:'user',content:[textPart('2')]},
   {role:'user',content:[{type:'input_image',image_url:image.image_url.url}]}
 ];
 assert.equal(await call(segmented()),200);
 assert.deepEqual(seen.at(-1).request,{
   model:claude,system:[{type:'text',text:'format',cache_control:{type:'ephemeral',ttl:'1h'}}],
   messages:[{role:'user',content:[{type:'text',text:note},{type:'text',text:'0'},
     {type:'text',text:'1',cache_control:{type:'ephemeral',ttl:'1h'}},{type:'text',text:'2'},
     {type:'image',source:{type:'base64',media_type:'image/png',data:'QQ=='},cache_control:{type:'ephemeral',ttl:'1h'}}]}],
   max_tokens:1536,stream:false,output_config:{effort:'medium'}
 });
 assert.equal(await call(segmented(16,4)),200);
 assert.deepEqual(seen.at(-1).request.messages[0].content.filter(p=>p.cache_control).map(p=>p.text||p.type),['14','image']);
 for(const count of [1,2]){
   assert.equal(await call(segmented(count)),200);
   assert.deepEqual(seen.at(-1).request.messages[0].content.filter(p=>p.cache_control).map(p=>p.text||p.type),count===1?['image']:['0','image']);
 }
 assert.equal(await call(segmented(32,4)),200);
 assert.deepEqual(seen.at(-1).request.messages[0].content.filter(p=>p.cache_control).map(p=>p.text||p.type),['30','image']);
 const steps=(...texts)=>({...body,messages:[body.messages[0],{role:'user',content:[...texts.map(text=>({type:'text',text})),image]}]});
 const lookup=steps('{"found":[','1','],"left":2}');
 assert.equal(await call(lookup),200);
 assert.deepEqual(seen.at(-1).request.messages[0].content.filter(p=>p.cache_control),
   [{type:'text',text:'1',cache_control:{type:'ephemeral'}}]);
 const sent=seen.length;
 for(const invalid of [segmented(33,0),segmented(2,5)])assert.notEqual(await call(invalid),200);
 assert.equal(seen.length,sent);
 for(const route of ['api','subscription']){
   config(route,{apiStyle:'responses',apiModel:'o3'});
   assert.equal(await call(segmented()),200);
   assert.deepEqual(seen.at(-1).request,{model:route==='api'?'o3':'gpt-5.1',input:splitInput,store:false,
     prompt_cache_key:cacheKey(route==='api'?'o3':'gpt-5.1'),
     stream:route==='subscription',...(route==='api'?{max_output_tokens:1536,text:{format:{type:'json_object'}}}:{})});
 }
 config('api');
 assert.equal(await call(lookup),200);
 assert.deepEqual(seen.at(-1).request.messages.map(m=>m.content),['format','{"found":[1],"left":2}',[image]]);
 for(const route of ['api','subscription']){
   config(route,{apiStyle:'responses',apiModel:'o3'});
   const whole=steps('{"found":[1],"left":2}');
   assert.equal(await call(whole),200);
   const before=seen.at(-1).request;
   assert.equal(await call(lookup),200);
   assert.deepEqual(seen.at(-1).request,before);
 }
 config('api');
 assert.equal(await call(segmented()),200);
 assert.deepEqual(seen.at(-1).request,{model:'gpt-5-mini',messages:[body.messages[0],
   ...['0','1','2'].map(content=>({role:'user',content})),{role:'user',content:[image]}],
   prompt_cache_key:cacheKey('gpt-5-mini'),response_format:{type:'json_object'},
   max_completion_tokens:1536,stream:false,store:false});
 config('api',only);
 assert.equal((await health()).activeModel,claude);
 const [status,catalog]=await rpc('/model-options',{},{'content-length':'0'});
 assert.equal(status,200);assert.deepEqual(catalog.anthropic,[claude]);
 assert.deepEqual(catalog.api,[terra,'gpt-5.1']);
 const [ok,result]=await api({...body,messages:[body.messages[0],{role:'user',content:[{type:'text',text:'test'},{type:'image_url',image_url:{url:'data:image/png;base64,QQ=='}}]}]});
 assert.equal(ok,200);assert.equal(result.usage.total_tokens,20);
 assert.equal(JSON.parse(result.choices[0].message.content).ok,true);
 assert.equal(seen.at(-1).url,'https://api.anthropic.com/v1/messages');
 assert.deepEqual(seen.at(-1).request.system,[{type:'text',text:'format',cache_control:{type:'ephemeral',ttl:'1h'}}]);
 assert.equal(result.usage.prompt_tokens_details.cached_tokens,4);
 assert.deepEqual(seen.at(-1).request.output_config,{effort:'medium'});
 assert.deepEqual(seen.at(-1).request.messages[0].content.at(-1).source,{type:'base64',media_type:'image/png',data:'QQ=='});
 for(const model of ['claude-haiku-4-5','claude-sonnet-4-5-20250929','claude-opus-4-1-20250805']){
   config('api',{...only,claudeModel:model});
   assert.equal(await call(),200);assert.equal(seen.at(-1).request.model,model);assert.ok(!('output_config' in seen.at(-1).request));
 }
 config('api',only);
 // What Claude thought is for the workbench. It may be in this one place and nowhere else.
 assert.equal(result.choices[0].message.reasoning_content,'hidden');delete result.choices[0].message.reasoning_content;
 assert.ok(!JSON.stringify([result,catalog,await health()]).match(/hidden|local-api|local-anthropic|private/));
 mode='truncated';assert.notEqual((await api())[1].choices[0].finish_reason,'stop');
 assert.equal((await health()).last.parsed,false);
 // A coding step cut off at the cap keeps its text.
 const [cutStatus,cutReply]=await api({...body,max_tokens:8000});
 assert.equal(cutStatus,200);
 assert.deepEqual(cutReply.choices[0],{finish_reason:'length',message:{role:'assistant',content:'{"tool":"write'}});
 assert.equal((await health()).last.parsed,true);
 mode='denied';assert.deepEqual(await api(),[401,{}]);
 config('auto',only);mode='quota';plan();
 assert.equal(await call(),424);assert.ok(seen.at(-1).sub);
 assert.equal(await call(),200);assert.ok(seen.at(-1).url.endsWith('/messages'));
 mode='ok';config('api',{apiStyle:'responses',apiModel:'o3'});
 assert.equal((await api())[1].usage.total_tokens,9);assert.ok(seen.at(-1).url.endsWith('/responses'));
 assert.equal(seen.at(-1).request.model,'o3');assert.equal(seen.at(-1).request.store,false);
 config('api');assert.equal(await call(),200);assert.ok(seen.at(-1).url.endsWith('/chat/completions'));
 for(const change of [{apiProvider:'other'},{claudeModel:'../x'},{anthropicSlot:'../foo'},{apiStyle:'unknown'}]){
    const n=seen.length;config('api',{...only,...change});assert.equal(await call(),503);assert.equal(seen.length,n);
 }
 // Self-development calls: the 8000-token cap is passed to every route, other caps are refused,
 // and a long dev call holds its own slot so a chat call still goes through.
 const dev={...body,max_tokens:8000};
 mode='ok';config('api');
 assert.equal(await call(dev),200);assert.equal(seen.at(-1).request.max_completion_tokens,8000);
 assert.equal(await call(),200);assert.equal(seen.at(-1).request.max_completion_tokens,1536);
 config('api',{apiStyle:'responses',apiModel:'o3'});
 assert.equal(await call(dev),200);assert.equal(seen.at(-1).request.max_output_tokens,8000);
 config('api',only);
 assert.equal(await call(dev),200);assert.equal(seen.at(-1).request.max_tokens,8000);
 assert.deepEqual(seen.at(-1).request.system,[{type:'text',text:'format',cache_control:{type:'ephemeral'}}]);
 assert.ok(!JSON.stringify(seen.at(-1).request.messages).includes('cache_control'));
 config('subscription');plan();
 assert.equal(await call(dev),200);assert.ok(seen.at(-1).sub);assert.equal(seen.at(-1).request.max_output_tokens,undefined);
 {const n=seen.length;assert.notEqual(await call({...body,max_tokens:9000}),200);assert.notEqual(await call({...body,max_tokens:4000}),200);assert.equal(seen.length,n)}
 config('api');
 let release;const gate=new Promise(r=>{release=r});
 const plain=globalThis.fetch;
 globalThis.fetch=async(url,opts)=>{
   if(opts.body&&JSON.parse(opts.body).max_completion_tokens===8000)await gate;
   return plain(url,opts)
 };
 const slow=call(dev);
 await new Promise(r=>setTimeout(r,20));
 assert.equal((await health()).devBusy,true);assert.equal((await health()).busy,false);
 assert.equal(await call(),200);
 assert.equal(await call(dev),503);
 release();assert.equal(await slow,200);
 assert.equal((await health()).devBusy,false);
 globalThis.fetch=plain;
 console.log('PASS API Messages / Chat / Responses / fallback / provider isolation');
}finally{
 http.createServer=original.server;globalThis.fetch=original.fetch;process.argv=original.argv;process.umask(original.umask);
 fs.rmSync(data,{recursive:true,force:true});
}

