// Offline gateway integration. Only the two servers created below receive real HTTP.
// Run in a fresh process with Node 22+ and no environment HTTP proxy dispatcher.
import assert from 'node:assert/strict';
import {randomBytes,createHash} from 'node:crypto';
import {EventEmitter,once} from 'node:events';
import fs from 'node:fs';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {Readable} from 'node:stream';

const original={createServer:http.createServer,fetch:globalThis.fetch,argv:process.argv,mask:process.umask()};
const hex=()=>randomBytes(16).toString('hex');
const owner='local-'+hex(),sub='subscription-'+hex(),paid='official-'+hex(),claude='anthropic-'+hex();
const hidden='synthetic-private-'+hex();
const thought='synthetic-thought-'+hex();
const blocked=[owner,sub,paid,claude,hidden,thought];
const baseModel='gpt-6.1-terra';
const fixture={model:baseModel,max_tokens:1536,stream:false,response_format:{type:'json_object'},
  messages:[{role:'system',content:'Return JSON.'},{role:'user',content:[{type:'text',text:'synthetic input'},
    {type:'image_url',image_url:{url:'data:image/png;base64,QQ=='}}]}]};
const servers=[],remote=[],local=[],errors=[],allowed=new Set();
const directory=fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()),'test-profile-'));
const write=(name,value)=>fs.writeFileSync(path.join(directory,name),typeof value==='string'?value:JSON.stringify(value),{mode:0o600});
const plan=()=>write('subscription.json',{access_token:sub,eligible:true,expires:Math.floor(Date.now()/1000)+1800,
                                         scope:'resource.invoke chatgpt.tokens.use.direct'});
const secretFile=p=>'profile-'+p.slot+'.secret';
const keys=new Map();
const create=(name,base,format,style,model)=>{
  const p={name,base,format,style,model,id:hex(),slot:hex()};
  const key='vendor-'+hex();
  keys.set(p.id,key);
  blocked.push(key);
  write(secretFile(p),{id:p.id,base,format,key});
  return p;
};
function clean(value){
  const raw=typeof value==='string'?value:JSON.stringify(value);
  assert.ok(blocked.every(v=>!raw.includes(v)),'synthetic credential or upstream diagnostic escaped');
}
function cleanResult(value){
  clean(value);
  assert.ok(!/synthetic input|Return JSON\.|data:image\/png;base64,QQ==/.test(JSON.stringify(value)),
            'conversation content escaped through diagnostics');
}
function diagnostics(){
  for(const name of ['route-status.json','plan-issue.json']){
    const file=path.join(directory,name);
    if(fs.existsSync(file))cleanResult(fs.readFileSync(file,'utf8'));
  }
}
const count=()=>[local.length,remote.length];
const assertDelta=([l,r],addLocal,addRemote)=>assert.deepEqual(count(),[l+addLocal,r+addRemote],'unexpected extra provider request');
const response=kind=>JSON.stringify({answer:kind});
const chatReply=kind=>({choices:[{message:{role:'assistant',content:response(kind)},finish_reason:'stop'}],
                        usage:{prompt_tokens:5,completion_tokens:4,total_tokens:9}});
const responsesReply=kind=>({status:'completed',output_text:response(kind),usage:{input_tokens:5,output_tokens:4,total_tokens:9}});
function withThought(style,kind,value){
  if(style==='messages')return {type:'message',role:'assistant',content:[{type:'thinking',thinking:value},{type:'text',text:response(kind)}],
    stop_reason:'end_turn',usage:{input_tokens:3,cache_read_input_tokens:2,output_tokens:4}};
  if(style==='responses')return {...responsesReply(kind),output:[{type:'reasoning',summary:[{text:value}]}]};
  const result=chatReply(kind);
  result.choices[0].message.reasoning_content=value;
  return result;
}
const thoughtValue=key=>['muse-key','muse-raw-key'].includes(mode)?'x'.repeat(11998)+key:mode==='muse-safe'?thought:mode==='muse-absent'?undefined:'';
let listener,mode='ok',subscription='ok',redirectTarget;
async function endpoint(){
  // Use the native server, never the gateway capture hook.
  const server=original.createServer(async(req,res)=>{
    try{
      const parts=[];
      for await(const chunk of req)parts.push(chunk);
      const body=parts.length?JSON.parse(Buffer.concat(parts).toString()):null;
      local.push({bytes:Buffer.concat(parts),base:'http://'+req.headers.host+'/sub/v1',method:req.method,url:req.url,headers:req.headers,body});
      res.setHeader('content-type','application/json');
      res.setHeader('connection','close');
      if(req.url==='/sub/v1/models'){
        const k=req.headers['x-api-key']||req.headers.authorization.slice(7);
        if(mode==='directory')return res.end(JSON.stringify({data:[{id:'vendor/test:free',
          context_length:64000,pricing:{prompt:'0.000001',completion:'0.000005',secret:hidden},
          architecture:{input_modalities:['image','text']},description:hidden}]}));
        const catalog={data:[{id:'@cf/sample/model'},{id:'vendor/test:free'},{id:'bad name'},{id:'vendor/test:free'},{id:k}]};
        return res.end(JSON.stringify(catalog).replace(k,k.split('').map(c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0')).join('')));
      }
      if(mode==='echo'){
        const k=req.headers.authorization.slice(7);
        return res.end(JSON.stringify(chatReply(k)).replace(k,k.split('').map(c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0')).join('')));
      }
      if(mode==='usage')return res.end(JSON.stringify({...responsesReply('responses'),usage:{input_tokens:-5,output_tokens:2.5,total_tokens:hidden}}));
      if(mode==='redirect'){
        res.writeHead(307,{Location:redirectTarget});
        return res.end(JSON.stringify({error:hidden}));
      }
      if(mode==='disconnect')return req.socket.destroy();
      if(mode==='invalid')return res.end('invalid '+hidden);
      if(typeof mode==='number'){
        res.statusCode=mode;
        return res.end(JSON.stringify({error:{message:hidden,code:'server_error'}}));
      }
      if(mode==='prose'||mode==='plain'){
        const content=mode==='prose'?'好的，结果如下：\n```json\n{"answer":"chat","note":"a}b"}\n```\n以上。':'你好呀';
        return res.end(JSON.stringify({choices:[{message:{role:'assistant',content},finish_reason:'stop'}],usage:{prompt_tokens:5,completion_tokens:4,total_tokens:9}}));
      }
      if(mode==='noformat'&&body?.response_format&&req.url==='/sub/v1/chat/completions'){
        res.statusCode=400;
        return res.end(JSON.stringify({error:{message:"Invalid parameter: 'response_format' of type 'json_object' is not supported with this model."}}));
      }
      if(mode.startsWith?.('muse-')){
        const style=req.url.endsWith('/messages')?'messages':req.url.endsWith('/responses')?'responses':'chat';
        const key=req.headers['x-api-key']||req.headers.authorization.slice(7);
        const raw=JSON.stringify(withThought(style,style,thoughtValue(key)));
        // The raw byte guard already rejects literal key echoes. Also exercise
        // the decoded-thought guard with the same key escaped on the wire.
        return res.end(mode==='muse-key'?raw.replace(key,key.split('').map(c=>'\\u'+c.charCodeAt(0).toString(16).padStart(4,'0')).join('')):raw);
      }
      if(['cut','cached','tool','thought'].includes(mode)){
        const text=mode==='cached'?'{}':mode==='thought'?null:' {"tool":"write","args":{"note":{"a":1}',reason=mode==='cached'?'stop':'length';
        return res.end(JSON.stringify(req.url==='/sub/v1/messages'?{type:'message',role:'assistant',content:[{type:'text',text}],
            stop_reason:mode==='cached'?'end_turn':'max_tokens',usage:{input_tokens:3,cache_read_input_tokens:2,output_tokens:4}}:
          req.url==='/sub/v1/responses'?{status:mode==='cached'?'completed':'incomplete',output_text:text,
            ...(mode==='cached'?{}:{incomplete_details:{reason:'max_output_tokens'}}),
            usage:{input_tokens:5,output_tokens:4,total_tokens:9,input_tokens_details:{cached_tokens:2}}}:
          {choices:[{message:{role:'assistant',content:text,...(mode==='tool'?{tool_calls:[{}]}:{})},finish_reason:reason}],
            usage:{prompt_tokens:5,completion_tokens:4,total_tokens:9,prompt_tokens_details:{cached_tokens:2}}}));
      }
      const result=req.url==='/sub/v1/messages'?{
        type:'message',role:'assistant',content:[{type:'thinking',thinking:thought},{type:'text',text:response('messages')}],
        stop_reason:'end_turn',usage:{input_tokens:3,cache_read_input_tokens:2,output_tokens:4}
      }:req.url==='/sub/v1/responses'?responsesReply('responses'):chatReply('chat');
      res.end(JSON.stringify(result));
    }catch{
      errors.push('invalid request on loopback server');
      res.destroy();
    }
  });
  servers.push(server);
  server.listen({host:'127.0.0.1',port:0,exclusive:true});
  await once(server,'listening');
  const {address,port}=server.address();
  assert.equal(address,'127.0.0.1');
  assert.ok(port>0&&![18765,18766,18767].includes(port));
  const origin='http://127.0.0.1:'+port;
  allowed.add(origin);
  return origin+'/sub/v1';
}

async function guardedFetch(input,opts={}){
  const url=new URL(input);
  if(opts.redirect!=='error'){
    errors.push('gateway did not suppress redirects');
    throw Error('redirects refused');
  }
  if(allowed.has(url.origin)&&!url.username&&!url.password&&!url.search&&!url.hash){
    // Enforce redirect refusal independently of the tested gateway.
    return original.fetch(url,{...opts,redirect:'error'});
  }
  const headers=new Headers(opts.headers);
  const auth=headers.get('authorization'),x=headers.get('x-api-key');
  const route=auth==='Bearer '+sub?'subscription':auth==='Bearer '+paid?'official':x===claude?'official-claude':'unknown';
  const family=route==='official-claude'?'https://api.anthropic.com':'https://api.openai.com';
  if(route==='unknown'||url.origin!==family||url.username||url.password||
       (route==='official-claude'?auth!==null:x!==null)||!['/v1/models','/v1/responses','/v1/chat/completions','/v1/messages'].includes(url.pathname)){
    errors.push('attempted unintended destination or credential');
    throw Error('offline test destination denied');
  }
  if(opts.body)clean(opts.body);
  remote.push({route,path:url.pathname,model:opts.body&&JSON.parse(opts.body).model});
  if(url.pathname==='/v1/models'){
    if(route==='official-claude')return Response.json({data:[{id:'claude-sonnet-5-5'}]});
    return Response.json({models:[{slug:'gpt-5.1',visibility:'list'}],data:[{id:'gpt-5-mini'}]});
  }
  if(mode==='muse-error')return Response.json({error:{message:hidden}});
  if(mode==='muse-content-key')return Response.json(chatReply(x||auth.slice(7)));
  if(mode.startsWith?.('muse-')){
    const style=url.pathname.endsWith('/messages')?'messages':url.pathname.endsWith('/responses')?'responses':'chat';
    return Response.json(withThought(style,route,thoughtValue(x||auth.slice(7))));
  }
  if(route==='subscription'){
    if(subscription==='quota')return Response.json({error:{code:'subscription_sharing_usage_limit_exceeded',message:hidden}},{status:429});
    if(subscription==='partial')return new Response(
      'data: '+JSON.stringify({type:'response.output_text.delta',delta:hidden})+'\n\n'+
      'data: '+JSON.stringify({type:'response.failed',response:{error:{code:'server_error',message:hidden}}})+'\n\n');
    return Response.json(responsesReply(route));
  }
  return Response.json(chatReply(route));
}
async function rpc(url='/health',body){
  const bytes=body===undefined?Buffer.alloc(0):Buffer.from(JSON.stringify(body));
  const req=Readable.from(bytes.length?[bytes]:[]);
  Object.assign(req,{url,method:url==='/health'?'GET':'POST',headers:{host:'127.0.0.1:18766',
    authorization:'Bearer '+owner,'content-type':'application/json','content-length':String(bytes.length)}});
  const res=new EventEmitter();
  res.writeHead=n=>{res.status=n};
  res.end=payload=>{res.value=JSON.parse(payload)};
  await listener(req,res);
  assert.deepEqual(errors,[]);
  const checked=structuredClone(res.value);
  const message=checked.choices?.[0]?.message;
  if(res.status===200&&body?.max_tokens!==8000&&!body?.development&&message?.reasoning_content===thought)
    delete message.reasoning_content;
  cleanResult(checked);
  diagnostics();
  return [res.status,res.value];
}
const call=()=>rpc('/v1/chat/completions',fixture);
async function health(selected,model){
  const before=count();
  const [status,h]=await rpc();
  assert.equal(status,200);
  assert.equal(h.selected,selected);
  if(model!==undefined)assert.equal(h.activeModel,model);
  assertDelta(before,0,0);
}
function checkLocal(p){
  const r=local.at(-1);
  const suffix=p.style==='chat'?'chat/completions':p.style;
  assert.equal(r.base,p.base);
  assert.equal(r.method,'POST');
  assert.equal(r.url,'/sub/v1/'+suffix);
  assert.equal(r.body.model,p.model);
  assert.equal(r.body.stream,false);
  clean(r.body);
  const h=r.headers;
  assert.ok(!h.cookie&&!h.referer&&!h['proxy-authorization']);
  if(p.format==='anthropic'){
    assert.ok(h['x-api-key']===keys.get(p.id)&&h['anthropic-version']&&!h.authorization,'wrong Messages credentials');
    assert.equal(r.body.system,'Return JSON.');
    assert.deepEqual(r.body.messages[0].content.at(-1).source,{type:'base64',media_type:'image/png',data:'QQ=='});
    assert.equal(r.body.max_tokens,1536);
  }else{
    assert.ok(h.authorization==='Bearer '+keys.get(p.id)&&!h['x-api-key']&&!h['anthropic-version'],'wrong OpenAI-compatible credentials');
    if(p.style==='responses'){
      assert.equal(r.body.max_output_tokens,1536);
      assert.equal(r.body.store,false);
      assert.equal(r.body.input[0].content.at(-1).image_url,fixture.messages[1].content.at(-1).image_url.url);
    }else{
      assert.equal(r.body.max_tokens,1536);
      assert.ok(!Object.hasOwn(r.body,'max_completion_tokens'));
      assert.deepEqual(r.body.messages,fixture.messages);
    }
  }
}
async function success(p){
  const before=count();
  await health('api',p.model);
  const [status,result]=await call();
  assert.equal(status,200);
  assertDelta(before,1,0);
  assert.equal(JSON.parse(result.choices[0].message.content).answer,p.style);
  assert.equal(result.usage.total_tokens,9);
  if(p.style==='messages'&&mode==='ok')assert.equal(result.choices[0].message.reasoning_content,thought);
  checkLocal(p);
}

try{
  assert.ok(process.env.NODE_USE_ENV_PROXY!=='1'&&!process.execArgv.includes('--use-env-proxy')
    &&!/(?:^|\s)--use-env-proxy(?:\s|$)/.test(process.env.NODE_OPTIONS||''),'run without an environment proxy dispatcher');
  const a=await endpoint(),b=await endpoint();
  redirectTarget=b+'/messages';
  const chat=create('本机对话',a,'openai','chat','vendor/model-2:free');
  const responses=create('本机响应',a,'openai','responses','vendor/response-1');
  const messages=create('本机消息',b,'anthropic','messages','vendor/claude-2');
  const profiles=[chat,responses,messages];
  const config=(p,options={})=>write('controls.json',{route:'api',retry:true,cooldown:60,
    apiProvider:'openai',apiStyle:'chat',apiModel:'gpt-5-mini',channelModel:'gpt-5.1',
    apiProfile:p?.id||'',apiProfiles:profiles,...options});
  const blockedCall=async()=>{
    const before=count();
    await health('blocked');
    assert.deepEqual(await call(),[503,{}]);
    assertDelta(before,0,0);
  };
  write('model.secret',owner);
  write('openai.secret',paid);
  write('anthropic.secret',claude);
  plan();
  config(chat);
  globalThis.fetch=guardedFetch;
  http.createServer=fn=>{
    assert.equal(listener,undefined);
    listener=fn;
    return {listen(port,host){assert.equal(port,18766);assert.equal(host,'127.0.0.1')}};
  };
  process.argv=[process.execPath,'plan.mjs','serve',directory];
  await import('../web/plan.mjs');
  http.createServer=original.createServer;
  assert.equal(typeof listener,'function');

  // The same response shape with an empty or credential-bearing thought must
  // have no added field. Only normal chat may return a safe thought.
  for(const settings of profiles.map(p=>[p,{}]).concat([
    [null,{}],[null,{apiStyle:'responses'}],[null,{apiProvider:'anthropic'}],[null,{route:'subscription'}]])){
    config(...settings);
    mode='muse-absent';
    const [oldStatus,old]=await call();
    assert.equal(oldStatus,200);
    mode='muse-empty';
    const [emptyStatus,empty]=await call();
    assert.equal(emptyStatus,200);
    assert.ok(!Object.hasOwn(empty.choices[0].message,'reasoning_content'));
    assert.equal(JSON.stringify(empty),JSON.stringify(old));
    if(settings[0]){
      mode='muse-raw-key';
      assert.deepEqual(await call(),[502,{}]);
    }
    mode='muse-key';
    assert.deepEqual(await call(),[200,empty]);
    mode='muse-safe';
    const [status,result]=await call();
    assert.equal(status,200);
    assert.equal(result.choices[0].message.reasoning_content,thought);
    delete result.choices[0].message.reasoning_content;
    assert.deepEqual(result,empty);
  }
  config(null);
  mode='muse-error';
  assert.deepEqual(await call(),[502,{}]);
  mode='muse-content-key';
  assert.deepEqual(await call(),[502,{}]);
  mode='ok';

  // An internal text split must be invisible to all compatible providers.
  for(const p of profiles){
    config(p);
    for(const images of [[],fixture.messages[1].content.slice(1)]){
      const submit=content=>rpc('/v1/chat/completions',{...fixture,messages:[fixture.messages[0],{role:'user',content}]});
      assert.equal((await submit(images.length?fixture.messages[1].content:'synthetic input'))[0],200);
      const plain=local.at(-1).bytes;
      assert.equal((await submit([{type:'text',text:'synthetic '},{type:'text',text:'input'},...images]))[0],200);
      assert.deepEqual(local.at(-1).bytes,plain);
      const content=[{type:'text',text:'synthetic '},{type:'text',text:'in'},...images];
      assert.equal((await rpc('/v1/chat/completions',{...fixture,reminder:'put',
        messages:[fixture.messages[0],{role:'user',content}]}))[0],200);
      assert.deepEqual(local.at(-1).bytes,plain)
    }
  }
  config(chat);
  // Development selects a saved target per call, even while another profile handles chat.
  const turns=[{role:'user',content:'one'},{role:'assistant',content:'two'},{role:'user',content:'three'}];
  const step=p=>({...fixture,max_tokens:8000,messages:[fixture.messages[0],...turns],
    development:{max_output_tokens:123,line:{route:'profile',profile:p.id,model:'vendor/override'}}});
  for(const p of profiles){
    const before=count();
    const [status,answer]=await rpc('/v1/chat/completions',step(p));
    assert.equal(status,200);
    assertDelta(before,1,0);
    assert.deepEqual([answer.route,answer.profile,answer.model],['profile',p.id,'vendor/override']);
    const {base,headers,body}=local.at(-1);
    assert.equal(base,p.base);
    assert.equal((headers['x-api-key']||headers.authorization.slice(7))===keys.get(p.id),true);
    assert.equal(body.model,'vendor/override');
    assert.equal(body.max_tokens??body.max_output_tokens,123);
    if(p.style==='messages')assert.equal(JSON.stringify(body).match(/cache_control/g).length,3);
    else assert.deepEqual((body.input||body.messages).slice(-3),turns);
    const image={type:'image_url',image_url:{url:'data:image/jpeg;base64,/9j/AA=='}};
    const mixed=structuredClone(step(p));
    mixed.messages.at(-1).content=[{type:'text',text:'three'},image];
    assert.equal((await rpc('/v1/chat/completions',mixed))[0],200);
    const req=local.at(-1).body;
    const last=(req.input||req.messages).at(-1).content.at(-1);
    if(p.style==='messages'){
      assert.deepEqual(last.source,{type:'base64',media_type:'image/jpeg',data:'/9j/AA=='});
      assert.equal(JSON.stringify(req).match(/cache_control/g).length,3);
    }else if(p.style==='responses')assert.deepEqual(last,{type:'input_image',image_url:image.image_url.url});
    else assert.deepEqual(last,image);
  }
  await health('api',chat.model);
  const beforeInvalid=count();
  assert.equal((await rpc('/v1/chat/completions',step({id:hex()})))[0],503);
  assertDelta(beforeInvalid,0,0);

  // One gateway instance. Each switch must take effect without a process restart.
  for(const p of [chat,responses,messages,chat]){
    config(p);
    await success(p);
  }
  const beforeCatalog=count();
  const [listed,models]=await rpc('/model-options');
  assert.equal(listed,200);
  assertDelta(beforeCatalog,0,3);
  assert.ok(remote.slice(-3).every(r=>r.path==='/v1/models'));
  assert.deepEqual(remote.slice(-3).map(r=>r.route).sort(),['official','official-claude','subscription']);
  assert.ok(models.api.includes('gpt-5-mini')&&models.anthropic.includes('claude-sonnet-5-5'));
  assert.ok(!JSON.stringify(models).includes('vendor/'));

  config(null);
  await health('api','gpt-5-mini');
  const beforeOfficial=count();
  assert.equal((await call())[0],200);
  assertDelta(beforeOfficial,0,1);
  assert.equal(remote.at(-1).route,'official');

  // An invalid selection or stale credential cannot silently borrow the official key or another profile.
  config(chat,{apiProfile:hex()});
  await blockedCall();
  for(const change of [{base:b},{base:a+'/changed'},{id:hex()},{format:'anthropic',style:'messages'},
                       {slot:responses.slot},{slot:hex()}]){
    const altered={...chat,...change};
    config(altered,{apiProfiles:[altered,messages]});
    await blockedCall();
  }
  config(chat);
  const secret={id:chat.id,base:a,format:chat.format,key:keys.get(chat.id)};
  for(const mismatch of [{id:hex()},{format:'anthropic'},{base:b},{key:''}]){
    write(secretFile(chat),{...secret,...mismatch});
    await blockedCall();
  }
  write(secretFile(chat),secret);
  await success(chat);

  mode='echo';
  for(const key of ['aBX47',secret.key]){
    write(secretFile(chat),{...secret,key});
    assert.deepEqual(await call(),[502,{}]);
  }
  mode='usage';
  config(responses);
  assert.deepEqual((await call())[1].usage,{});
  config(chat);
  mode='ok';
  for(const p of [chat,messages]){
    const start=count();
    const prefix='/profile-models/'+p.id+'/';
    assert.equal((await rpc(prefix+hex().slice(0,24)))[0],503);
    assertDelta(start,0,0);
    const digest=createHash('sha256').update(p.slot).digest('hex').slice(0,24);
    assert.deepEqual(await rpc(prefix+digest),[200,{models:['@cf/sample/model','vendor/test:free']}]);
    assertDelta(start,1,0);
    const last=local.at(-1);
    assert.equal(last.base,p.base);
    assert.equal(last.method,'GET');
    assert.equal(last.body,null);
    assert.ok((last.headers['x-api-key']??last.headers.authorization.slice(7))===keys.get(p.id));
  }
  mode='directory';
  const digest=createHash('sha256').update(chat.slot).digest('hex').slice(0,24);
  assert.deepEqual(await rpc('/profile-models/'+chat.id+'/'+digest),[200,{models:['vendor/test:free'],
    facts:{'vendor/test:free':{context_length:64000,images:true,pricing:{prompt:0.000001,completion:0.000005}}}}]);
  for(mode of [401,429,503,424,'invalid','disconnect','redirect']){
    const before=count();
    const [status,value]=await call();
    assert.ok(status>=400&&status!==424,'provider error must not authorize another metered call');
    assert.deepEqual(value,{});
    assertDelta(before,1,0);
    checkLocal(chat);
  }
  mode='ok';

  // Tolerant parsing for custom profiles: response_format is sent first; prose/fences are unwrapped.
  config(chat);
  const moveFixture={...fixture,messages:[{role:'system',content:'输出 {"move":"answer","text":""}'},fixture.messages[1]]};
  mode='ok';
  assert.equal((await call())[0],200);
  assert.deepEqual(local.at(-1).body.response_format,{type:'json_object'});
  mode='prose';
  let [proseStatus,prose]=await call();
  assert.equal(proseStatus,200);
  assert.deepEqual(JSON.parse(prose.choices[0].message.content),{answer:'chat',note:'a}b'});
  mode='plain';
  [proseStatus,prose]=await call();
  assert.equal(proseStatus,200);
  assert.equal(prose.choices[0].message.content,'你好呀');  // the fixture does not ask for a move packet
  [proseStatus,prose]=await rpc('/v1/chat/completions',moveFixture);
  assert.equal(proseStatus,200);
  assert.deepEqual(JSON.parse(prose.choices[0].message.content),{move:'answer',text:'你好呀'});
  // An HTTP 400 about response_format retries once without it and is remembered for this profile.
  mode='noformat';
  const beforeRetry=count();
  assert.equal((await call())[0],200);
  assertDelta(beforeRetry,2,0);
  assert.ok(!Object.hasOwn(local.at(-1).body,'response_format'));
  const afterRetry=count();
  assert.equal((await call())[0],200);
  assertDelta(afterRetry,1,0);
  assert.ok(!Object.hasOwn(local.at(-1).body,'response_format'));
  mode='ok';
  await success(chat);

  // Every style reports what the provider read from its cache, and keeps the start of a coding step cut off at the cap.
  for(const p of [chat,responses,messages]){
    config(p);
    mode='cached';
    assert.equal((await call())[1].usage.prompt_tokens_details.cached_tokens,2,p.style);
    mode='cut';
    const [cutStatus,cut]=await rpc('/v1/chat/completions',{...fixture,max_tokens:8000});
    assert.equal(cutStatus,200);
    assert.equal(cut.choices[0].finish_reason,'length');
    assert.equal(cut.choices[0].message.content.trim(),'{"tool":"write","args":{"note":{"a":1}',p.style);
    assert.equal(cut.usage.total_tokens,9);
    assert.ok(typeof (local.at(-1).body.system??'')==='string'&&!('output_config' in local.at(-1).body));
  }
  config(chat);
  // Thinking used up the whole cap: an empty step, not a broken line.
  mode='thought';
  const [thoughtStatus,thoughtResult]=await rpc('/v1/chat/completions',{...fixture,max_tokens:8000});
  assert.deepEqual([thoughtStatus,thoughtResult.choices[0].finish_reason,thoughtResult.choices[0].message.content,thoughtResult.usage.total_tokens],[200,'length','',9]);
  mode='tool';
  assert.equal((await rpc('/v1/chat/completions',{...fixture,max_tokens:8000}))[1].choices[0].message.content,'');
  mode='ok';

  // /health names the lane after the active custom profile (public name + model only).
  config(chat);
  const [,labelled]=await rpc();
  assert.equal(labelled.lane,'custom');
  assert.deepEqual(labelled.profile,{name:chat.name,model:chat.model});
  config(null);
  assert.ok(!('lane' in (await rpc())[1]));
  config(chat);

  // A listed model is told to think briefly in chat, and gets room to do it in the connection test.
  const {THINKING}=await import('../web/profile_gateway.mjs');
  await success(chat);
  assert.ok(!Object.hasOwn(local.at(-1).body,'reasoning_effort'));
  THINKING.unshift(['127.0.0.1',/./,{reasoning_effort:'low'}]);
  await success(chat);
  assert.equal(local.at(-1).body.reasoning_effort,'low');
  assert.equal((await rpc('/v1/chat/completions',{...fixture,max_tokens:8000}))[0],200);
  assert.ok(!Object.hasOwn(local.at(-1).body,'reasoning_effort'));
  await rpc('/profile-test/'+chat.id+'/'+createHash('sha256').update(chat.slot).digest('hex').slice(0,24));
  assert.deepEqual([local.at(-1).body.reasoning_effort,local.at(-1).body.max_tokens],['low',1024]);
  THINKING.shift();

  // 测试连接: one tiny request to a saved profile; the active profile and route do not change.
  config(chat);
  const digestOf=p=>createHash('sha256').update(p.slot).digest('hex').slice(0,24);
  for(const p of [messages,responses,chat]){
    const start=count();
    assert.equal((await rpc('/profile-test/'+p.id+'/'+hex().slice(0,24)))[0],503);
    assertDelta(start,0,0);
    const [status,out]=await rpc('/profile-test/'+p.id+'/'+digestOf(p));
    assert.equal(status,200);
    assert.equal(out.ok,true);
    assert.equal(out.reply,'{"answer":"'+(p.style)+'"}');
    assert.ok(Number.isInteger(out.latency)&&out.latency>=0);
    assertDelta(start,1,0);
    const sent=local.at(-1);
    assert.equal(sent.base,p.base);
    assert.equal(sent.method,'POST');
    assert.equal(sent.body.model,p.model);
    assert.ok((sent.body.max_tokens??sent.body.max_output_tokens)<=16);
    assert.ok(!JSON.stringify(sent.body).includes('synthetic input'));
    await health('api',chat.model);
  }
  for(const [failure,category,code] of [[401,'auth',401],[429,'ratelimit',429],[503,'server',503],['invalid','format',200],['disconnect','network',undefined]]){
    mode=failure;
    const [status,out]=await rpc('/profile-test/'+messages.id+'/'+digestOf(messages));
    assert.equal(status,200);
    assert.equal(out.ok,false);
    assert.equal(out.category,category);
    assert.equal(out.status,code);
  }
  mode='noformat';
  assert.equal((await rpc('/profile-test/'+hex()+'/'+digestOf(chat)))[0],503);
  mode='ok';
  write(secretFile(chat),{...secret,key:''});
  assert.deepEqual((await rpc('/profile-test/'+chat.id+'/'+digestOf(chat)))[1],{ok:false,category:'key',latency:0});
  write(secretFile(chat),secret);
  config(messages,{route:'auto'});
  plan();
  await health('subscription','gpt-5.1');
  const initial=count();
  assert.equal((await call())[0],200);
  assertDelta(initial,0,1);
  assert.deepEqual(remote.at(-1),{route:'subscription',path:'/v1/responses',model:'gpt-5.1'});

  // Once output starts there is no switch, including on a failure event later in the stream.
  subscription='partial';
  const partial=count();
  assert.equal((await call())[0],503);
  assertDelta(partial,0,1);
  await health('subscription','gpt-5.1');
  subscription='quota';
  config(messages,{route:'auto',retry:false});
  const noRetry=count();
  assert.equal((await call())[0],429);
  assertDelta(noRetry,0,1);
  plan();
  config(messages,{route:'auto'});
  const quota=count();
  assert.deepEqual(await call(),[424,{}]);
  assertDelta(quota,0,1);
  assert.equal(remote.at(-1).route,'subscription');
  // A second caller reservation is required. The gateway never retries on its own.
  await success(messages);
  assert.deepEqual(errors,[]);
  console.log('PASS loopback profiles / manual switch / key binding / redirects / official catalogs / metered fallback');
}finally{
  http.createServer=original.createServer;
  globalThis.fetch=original.fetch;
  process.argv=original.argv;
  process.umask(original.mask);
  await Promise.all(servers.filter(s=>s.listening).map(s=>new Promise(resolve=>{
    s.close(resolve);
    s.closeAllConnections();
  })));
  fs.rmSync(directory,{recursive:true,force:true});
}
