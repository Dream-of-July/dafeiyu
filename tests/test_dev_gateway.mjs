// Offline gateway contract. Replace fetch before loading the real listener.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createHash} from 'node:crypto';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import {EventEmitter} from 'node:events';
import {Readable} from 'node:stream';

const data=fs.mkdtempSync(path.join(os.tmpdir(),'dev-lines-'));
const write=(name,value)=>fs.writeFileSync(path.join(data,name),typeof value==='string'?value:JSON.stringify(value),{mode:0o600});
const original={fetch:globalThis.fetch,server:http.createServer,argv:process.argv,mask:process.umask()};
const terra='gpt-6.1-terra',claude='claude-sonnet-5-6';
const turns=[{role:'user',content:'one'},{role:'assistant',content:'two'},{role:'user',content:'three'}];
const chat={model:terra,messages:[{role:'system',content:'sys'},turns[0]],max_tokens:1536,stream:false,response_format:{type:'json_object'}};
const dev=(line,messages=turns)=>({...chat,messages:[chat.messages[0],...messages],max_tokens:8000,development:{line,max_output_tokens:222}});
const seen=[];
let listener,error=null;
async function call(body,headers={}){
  const bytes=Buffer.from(body?JSON.stringify(body):'');
  const req=Object.assign(Readable.from([bytes]),{method:'POST',url:body?'/v1/chat/completions':'/model-options',
    headers:{host:'127.0.0.1:18766',authorization:'Bearer fixture-host','content-type':'application/json','content-length':String(bytes.length),...headers}});
  const res=new EventEmitter();
  res.writeHead=status=>{res.status=status};
  res.end=payload=>{res.body=JSON.parse(payload)};
  await listener(req,res);
  return [res.status,res.body]
}
try{
  write('model.secret','fixture-host');
  write('openai.secret','fixture-open');
  write('anthropic.secret','fixture-claude');
  write('subscription.json',{access_token:'fixture-sub',eligible:true,expires:Date.now()/1000+900,scope:'resource.invoke chatgpt.tokens.use.direct'});
  write('controls.json',{route:'auto'});
  http.createServer=fn=>{listener=fn;return {listen(){}}};
  globalThis.fetch=async(url,opts)=>{
    const key=opts.headers.Authorization||opts.headers['x-api-key'];
    seen.push({url,key,raw:opts.body,body:opts.body&&JSON.parse(opts.body)});
    if(url.includes('/models'))return Response.json({models:[{slug:terra,visibility:'list',context_window:777777}],
      data:[{id:claude,max_input_tokens:888888,private:'never-forward'}]});
    if(error)return error();
    if(url.endsWith('/messages'))return Response.json({model:claude,type:'message',role:'assistant',stop_reason:'end_turn',
      content:[{type:'text',text:'{}'}],usage:{input_tokens:4,cache_read_input_tokens:3,cache_creation_input_tokens:2,output_tokens:1}});
    if(url.endsWith('/responses'))return Response.json({status:'completed',output_text:'{}',usage:{input_tokens:9,output_tokens:1,input_tokens_details:{cached_tokens:3}}});
    return Response.json({choices:[{finish_reason:'stop',message:{content:'{}'}}],usage:{prompt_tokens:9,completion_tokens:1}})
  };
  process.argv=[process.execPath,'plan.mjs','serve',data];
  await import('../web/plan.mjs');
  assert.equal((await call(chat))[0],200);
  const frozen='{"model":"gpt-6.1-terra","input":[{"role":"developer","content":[{"type":"input_text","text":"sys"}]},{"role":"user","content":[{"type":"input_text","text":"请按给定字段返回一个 JSON 对象，不使用代码块。下文是需要处理的数据。"},{"type":"input_text","text":"one"}]}],"store":false,"stream":true,"prompt_cache_key":"luo-cf0a4fe13e71b017ec00522ac175af2d"}';
  assert.equal(seen.at(-1).raw,frozen);
  const sub={route:'subscription',model:terra},open={route:'openai',model:'gpt-5-mini'},anth={route:'anthropic',model:claude};
  for(const [line,field,key,suffix] of [[sub,'input','Bearer fixture-sub','responses'],[open,'messages','Bearer fixture-open','chat/completions'],[anth,'messages','fixture-claude','messages']]){
    const [status,reply]=await call(dev(line,turns.slice(0,1)));
    assert.equal(status,200);
    assert.equal(reply.route,line.route);
    assert.equal(reply.model,line.model);
    const first=seen.at(-1).body[field];
    assert.equal((await call(dev(line)))[0],200);
    const last=seen.at(-1),body=last.body;
    assert.equal(last.url,'https://api.'+(line===anth?'anthropic':'openai')+'.com/v1/'+suffix);
    assert.equal(last.key,key);
    assert.equal(body.model,line.model);
    if(line!==anth)assert.equal(body.prompt_cache_key,'luo-'+createHash('sha256').update(line.model+'sys').digest('hex').slice(0,32));
    assert.equal(body.max_tokens??body.max_output_tokens??body.max_completion_tokens,line===sub?undefined:222);
    assert.equal(JSON.stringify(body[field].slice(0,first.length)),JSON.stringify(first));
    assert.equal(body.development,undefined);
    if(line===anth){
      assert.equal(reply.usage.cache_creation_input_tokens,2);
      assert.equal(reply.usage.prompt_tokens,9);
      assert.equal(last.raw.match(/cache_control/g).length,3);
      await call(dev(line,[...turns,...turns,...turns]));
      const merged=seen.at(-1).body.messages;
      assert.equal(merged.length,7);
      assert.deepEqual(merged.flatMap(m=>m.content.map(b=>b.text)),[...turns,...turns,...turns].map(m=>m.content));
      assert.equal(seen.at(-1).raw.match(/cache_control/g).length,3);
    }else assert.deepEqual(body[field].slice(-3),turns);
    if(line===sub){ // OpenAI never caches top-level instructions, so they open the input.
      assert.equal(body.instructions,undefined);
      assert.deepEqual([body.input.length,body.input[0].role,body.input[0].content[0].type],[4,'developer','input_text'])
    }
  }
  await call(dev(anth,[turns[0],turns[2]]));
  assert.equal(seen.at(-1).body.messages.length,1);
  assert.equal(seen.at(-1).raw.match(/cache_control/g).length,3);
  const image='data:image/jpeg;base64,/9j/AA==';
  const picture={type:'image_url',image_url:{url:image}};
  const mixed={role:'user',content:[{type:'text',text:'photo'},picture]};
  for(const line of [sub,open,anth]){
    assert.equal((await call(dev(line,[...turns,mixed])))[0],200);
    const body=seen.at(-1).body;
    if(line===sub)assert.deepEqual(body.input.at(-1).content,[{type:'input_text',text:'photo'},{type:'input_image',image_url:image}]);
    if(line===open)assert.deepEqual(body.messages.at(-1),mixed);
    if(line===anth){
      assert.deepEqual(body.messages.at(-1).content.at(-1).source,{type:'base64',media_type:'image/jpeg',data:'/9j/AA=='});
      assert.equal(seen.at(-1).raw.match(/cache_control/g).length,3);
    }
  }
  error=()=>Response.json({error:{message:'This model does not support image input'}},{status:400});
  assert.deepEqual(await call(dev(sub,[mixed])),[400,{error:{code:'images_unsupported'}}]);
  error=()=>Response.json({error:{message:'Unsupported image format'}},{status:400});
  assert.deepEqual(await call(dev(open,[mixed])),[400,{}]);
  error=null;
  const count=seen.length;
  for(const message of [{...mixed,role:'assistant'},{...mixed,content:Array(9).fill(picture)},
    {...mixed,content:[{type:'image_url',image_url:{url:'https://example.org/x.jpg'}}]}])
    assert.equal((await call(dev(open,[message,turns[0]])))[0],400);
  for(const line of [{...sub,route:'unknown'},{...open,model:'../x'},{...open,base:'invalid'},{...anth,model:'gpt-6'},
    {route:'profile',profile:'a'.repeat(32),model:'test'}])assert.notEqual((await call(dev(line)))[0],200);
  assert.equal((await call(dev(open),{origin:'http://localhost'}))[0],403);
  assert.notEqual((await call(dev(open,turns.slice(0,2))))[0],200);
  assert.equal(seen.length,count);
  assert.equal((await call(chat))[0],200);
  assert.equal(seen.at(-1).raw,frozen);
  const big='x'.repeat(4*1024**2-3);
  assert.equal((await call(dev(open,[{role:'user',content:big}])))[0],200);
  assert.notEqual((await call(dev(open,[{role:'user',content:big+'x'}])))[0],200);
  const escaped=dev(open,[{role:'user',content:'\0'.repeat(2200000)}]);
  assert.equal((await call(escaped))[0],400);
  assert.equal((await call(escaped,{'x-development':'1'}))[0],200);
  assert.equal((await call({...chat,messages:escaped.messages},{'x-development':'1'}))[0],400);
  const options=(await call())[1];
  assert.equal(options.facts.subscription[terra].context_window,777777);
  assert.equal(options.facts.anthropic[claude].max_input_tokens,888888);
  assert.ok(!JSON.stringify(options).includes('never-forward'));
  error=()=>Response.json({error:{message:'prompt is too long: 100001 tokens > 100000 maximum'}},{status:400});
  assert.deepEqual(await call(dev(anth)),[400,{error:{code:'context_too_large'}}]);
  error=()=>Response.json({type:'message',role:'assistant',content:[],stop_reason:'model_context_window_exceeded'});
  assert.deepEqual(await call(dev(anth)),[400,{error:{code:'context_too_large'}}]);
  error=()=>Response.json({error:{message:'invalid json mode'}},{status:400});
  assert.deepEqual(await call(dev(open)),[400,{}]);
  error=()=>new Response('data: {"type":"response.failed","response":{"error":{"code":"context_length_exceeded"}}}\n\n');
  assert.deepEqual(await call(dev(sub)),[400,{error:{code:'context_too_large'}}]);
  error=()=>Response.json({error:{code:'subscription_sharing_usage_limit_exceeded'}},{status:429});
  assert.equal((await call(dev(sub)))[0],429);
  assert.equal((await call(dev(null)))[0],424);
}finally{
  http.createServer=original.server;globalThis.fetch=original.fetch;process.argv=original.argv;process.umask(original.mask);
  fs.rmSync(data,{recursive:true,force:true})
}
