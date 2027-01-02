// Exercise the real handler with in-memory HTTP streams and fake provider replies.
import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import os from 'node:os';
import path from 'node:path';
import {Readable} from 'node:stream';
import {pathToFileURL} from 'node:url';

const data=fs.mkdtempSync(path.join(os.tmpdir(),'usage-gateway-'));
const write=(name,value)=>fs.writeFileSync(path.join(data,name),
  typeof value==='string'?value:JSON.stringify(value),{mode:0o600});
const old={fetch,createServer:http.createServer,request:https.request,argv:process.argv,mask:process.umask()};
let connection,requests=[],listener,raw,status=200,paid=0,refresh=0;
async function chat(expected=200,fields={}){
  const body=Buffer.from(JSON.stringify({model:'gpt-6.1-terra',max_tokens:1536,stream:false,
    messages:[{role:'system',content:'sys'},{role:'user',content:'request'}],response_format:{type:'json_object'},...fields}));
  const req=Object.assign(Readable.from([body]),{method:'POST',url:'/v1/chat/completions',
    headers:{host:'127.0.0.1:18766',authorization:'Bearer fixture-host',
      'content-type':'application/json','content-length':String(body.length)}});
  const res=new EventEmitter();
  res.writeHead=(n,headers)=>{res.status=n;res.receipt=headers['x-model-usage'];connection=headers['x-model-connection']};
  res.end=value=>{res.body=JSON.parse(value)};
  await listener(req,res);
  assert.equal(res.status,expected);
  assert.doesNotMatch(JSON.stringify(res.body),/fixture-|https?:|private/);
  if(expected!==200)assert.deepEqual(res.body,{});
  if(res.receipt){
    assert.doesNotMatch(res.receipt,/fixture-|https?:|private/);
    return JSON.parse(res.receipt)
  }
  return res.body
}
try{
  for(const name of ['plan.mjs','profile_gateway.mjs','plan_socket.mjs'])
    fs.copyFileSync(new URL('../web/'+name,import.meta.url),path.join(data,name));
  write('model.secret','fixture-host');
  write('openai.secret','fixture-open');
  write('anthropic.secret','fixture-claude');
  write('subscription.json',{access_token:'fixture-sub',eligible:true,expires:Date.now()/1000+900,
    scope:'resource.invoke chatgpt.tokens.use.direct'});
  write('controls.json',{route:'auto'});
  http.createServer=fn=>{listener=fn;return {listen(){}}};
  globalThis.fetch=async(url,opts)=>{
    requests.push(opts.body);
    if(url.endsWith('/oauth/token')){refresh++;return Response.json({error:'invalid_grant'},{status:400})}
    if(opts.headers.Authorization==='Bearer fixture-open')paid++;
    return Response.json(raw,{status})
  };
  https.request=(_url,_opts,receive)=>Object.assign(new EventEmitter(),{end(){
    receive(Object.assign(Readable.from([Buffer.from(JSON.stringify(raw))]),{complete:true,statusCode:status}))
  }});
  process.argv=[process.execPath,'plan.mjs','serve',data];
  await import(pathToFileURL(path.join(data,'plan.mjs')));
  raw={model:'gpt-6.1-terra',status:'completed',output_text:'{}',usage:{input_tokens:4,output_tokens:1}};
  let reply=await chat();
  assert.deepEqual([reply.route,reply.official,reply.model],['subscription',false,raw.model]);
  const subscription={access_token:'fixture-sub',eligible:true,expires:Date.now()/1000+900,
    scope:'resource.invoke chatgpt.tokens.use.direct'};
  const reserved={reserved_route:'subscription'};
  const modes=[reserved,{...reserved,max_tokens:8000},{...reserved,max_tokens:8000,
    development:{line:null,max_output_tokens:222}}];
  raw={model:'gpt-4o',choices:[{finish_reason:'stop',message:{content:'{}'}}],usage:{prompt_tokens:11,completion_tokens:1}};
  for(const mode of modes){
    write('subscription.json',{...subscription,expires:1,refresh_token:'fixture-refresh',client_id:'fixture-client'});
    await chat(424,mode); // the renewal spends no paid generation
    write('subscription.json',{...subscription,blockedUntil:Date.now()/1000+900});
    await chat(424,mode); // another request cooled down the login
    write('controls.json',{route:'api'});
    await chat(424,mode); // settings changed after the host's reservation
    write('controls.json',{route:'auto'});
  }
  assert.equal(refresh,3);
  assert.equal(paid,0);
  write('subscription.json',subscription);
  const tail='\n\n提醒',thread=text=>({messages:[{role:'system',content:'sys'},{role:'user',
    content:[{type:'text',text:'【这个群】甲\n\n【群聊】\n乙'},{type:'text',text}]}]});
  const separate={...thread('丙'),reminder:tail};
  write('controls.json',{route:'auto',channelModel:'gpt-6.2-sol'});
  status=429;
  raw={error:{code:'subscription_sharing_usage_limit_exceeded'}};
  await chat(424,separate);
  assert.equal(connection,'https');
  assert.equal(JSON.parse(requests.at(-1)).instructions,tail);
  status=200;
  raw={model:'gpt-4o',choices:[{finish_reason:'stop',message:{content:'{}'}}],
    usage:{prompt_tokens:11,completion_tokens:1}};
  reply=await chat(200,separate);
  // OpenAI stores the prompt up to the last user message, so the reminder comes after it.
  const fallback=JSON.parse(requests.at(-1)),plain=thread('丙');
  await chat(200,plain);
  const bare=JSON.parse(requests.at(-1));
  assert.deepEqual(fallback,{...bare,messages:[...bare.messages,{role:'developer',content:tail}]});
  assert.deepEqual([reply.route,reply.official,reply.model],['openai',true,'gpt-4o']);
  status=502;
  raw={model:'gpt-4o',error:{message:'private'},usage:{prompt_tokens:11,completion_tokens:0,unknown:'private'}};
  reply=await chat(502);
  assert.deepEqual(reply.usage,{prompt_tokens:11,completion_tokens:0});
  assert.equal(reply.route,'openai');
  status=200;
  write('controls.json',{route:'api',apiProvider:'anthropic'});
  const split={ephemeral_5m_input_tokens:2,ephemeral_1h_input_tokens:3};
  raw={type:'message',role:'assistant',model:'claude-sonnet-5-6',stop_reason:'end_turn',
    content:[{type:'text',text:'{}'}],usage:{input_tokens:4,output_tokens:1,cache_read_input_tokens:7,
      cache_creation_input_tokens:5,cache_creation:{...split,unknown:'private'}}};
  reply=await chat();
  assert.deepEqual([reply.route,reply.official,reply.model],['anthropic',true,raw.model]);
  assert.deepEqual(reply.usage,{prompt_tokens:16,completion_tokens:1,total_tokens:17,
    prompt_tokens_details:{cached_tokens:7},cache_creation_input_tokens:5,cache_creation:split});
  await chat(200,separate);
  const claude=JSON.parse(requests.at(-1)),blocks=claude.messages[0].content;
  assert.deepEqual(blocks.at(-1),{type:'text',text:tail});
  assert.equal(blocks.at(-2).text,'丙');assert.ok(blocks.at(-2).cache_control);
  assert.equal(JSON.stringify(claude).match(/cache_control/g).length,4);
  await chat(200,{...separate,messages:[separate.messages[0],{role:'user',content:[
    ...separate.messages[1].content,...Array.from({length:30},()=>({type:'text',text:'段'}))]}]});
  const full=JSON.parse(requests.at(-1));
  assert.ok(full.messages[0].content.length<=32);
  assert.equal(JSON.stringify(full).match(/cache_control/g).length,4);
  assert.deepEqual(full.messages[0].content.at(-1),{type:'text',text:tail});
  assert.deepEqual(full.messages[0].content.filter(b=>b.cache_control).slice(-2).map(b=>b.text),['段','段']);
  const saved=raw;
  raw={...raw,usage:{input_tokens:5,output_tokens:1}};
  assert.equal((await chat()).usage.prompt_tokens_details,undefined);
  raw={...saved,type:'invalid'};
  reply=await chat(502);
  assert.equal(reply.usage.prompt_tokens,16);
  assert.deepEqual(reply.usage.cache_creation,split);
  write('controls.json',{route:'api',apiStyle:'responses'});
  raw={model:'gpt-6.2-sol',status:'completed',output_text:'{}',usage:{input_tokens:4,output_tokens:1}};
  await chat(200,separate);
  const responses=JSON.parse(requests.at(-1));
  await chat(200,plain);
  const short=JSON.parse(requests.at(-1));
  assert.deepEqual(responses,{...short,input:[...short.input,{role:'developer',content:tail}]});
  raw={type:'response.failed',response:{error:{code:'server_error'},model:'gpt-4o',
    usage:{input_tokens:77,output_tokens:1,input_tokens_details:{cache_write_tokens:17}}}};
  reply=await chat(503);
  assert.equal(reply.usage.prompt_tokens,77);
  assert.equal(reply.usage.cache_creation_input_tokens,17);
  for(const host of ['api.deepseek.com','api.deepseek.com.invalid']){
    const p={id:'a'.repeat(32),slot:'b'.repeat(32),name:'test',base:'https://'+host+'/v1',
      format:'openai',style:'chat',model:'deepseek-flash'};
    write('controls.json',{route:'api',apiProfile:p.id,apiProfiles:[p]});
    write('profile-'+p.slot+'.secret',{...p,key:'fixture-profile'});
    raw={model:'deepseek-v4-pro',choices:[{finish_reason:'stop',message:{content:'{}'}}],
      usage:{prompt_tokens:5,completion_tokens:1,prompt_cache_hit_tokens:4,unknown:'private'}};
    reply=await chat();
    assert.deepEqual([reply.route,reply.official,reply.model,reply.profile],['profile',host==='api.deepseek.com',raw.model,p.id]);
    assert.deepEqual(reply.usage.prompt_tokens_details,{cached_tokens:4});
    assert.equal(reply.usage.cache_creation_input_tokens,undefined)
  }
  console.log('PASS subscription fallback / paid receipts / Claude cache split / profile hostname / failed usage')
}finally{
  globalThis.fetch=old.fetch;http.createServer=old.createServer;https.request=old.request;
  process.argv=old.argv;process.umask(old.mask);
  fs.rmSync(data,{recursive:true,force:true})
}
