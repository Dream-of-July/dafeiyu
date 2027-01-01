// The served gateway sends subscription replies over one open connection. Offline.
import assert from 'node:assert/strict';
import fs from 'node:fs';import os from 'node:os';import path from 'node:path';
import http from 'node:http';import {Readable} from 'node:stream';import {EventEmitter} from 'node:events';
const temp=fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()),'plan-lines-')),data=path.join(temp,'data'),web=path.join(temp,'web');
fs.mkdirSync(data,{mode:0o700});fs.mkdirSync(web,{mode:0o700});
for(const name of ['plan.mjs','plan_socket.mjs','profile_gateway.mjs'])
  fs.copyFileSync(new URL('../web/'+name,import.meta.url),path.join(web,name));
const write=(name,value)=>fs.writeFileSync(path.join(data,name),typeof value==='string'?value:JSON.stringify(value),{mode:0o600});
const model='gpt-6.1-terra';
const body={model,messages:[{role:'system',content:'固定说明'},{role:'user',content:'今天的小狐狸'}],stream:false,max_tokens:1536,response_format:{type:'json_object'}};
let listener,began,fetched=0,opened=[],reply;
const original={server:http.createServer,fetch:globalThis.fetch,socket:globalThis.WebSocket,argv:process.argv};
const completed=text=>({type:'response.completed',response:{status:'completed',model,output:[{type:'message',role:'assistant',content:[{type:'output_text',text}]}],
  usage:{input_tokens:2000,output_tokens:5,total_tokens:2005,input_tokens_details:{cached_tokens:1960}}}});
globalThis.WebSocket=class{
  constructor(url,opts){assert.equal(url,'wss://api.openai.com/v1/responses');assert.equal(opts.headers.Authorization,'Bearer local-sub');
    this.readyState=0;this.sent=[];opened.push(this);setTimeout(()=>{this.readyState=1;this.onopen()},1)}
  send(text){this.sent.push(JSON.parse(text));setTimeout(()=>this.onmessage({data:JSON.stringify(reply)}),1)}
  close(){this.readyState=3}
};
async function call(){
  const text=JSON.stringify(body),req=Readable.from([Buffer.from(text)]),res=new EventEmitter();
  Object.assign(req,{url:'/v1/chat/completions',method:'POST',headers:{host:'127.0.0.1:18766',authorization:'Bearer local-host','content-type':'application/json','content-length':String(Buffer.byteLength(text))}});
  res.writeHead=status=>{res.status=status};res.end=out=>{res.data=JSON.parse(out)};
  await listener(req,res);return res
}
try{
  write('model.secret','local-host');
  write('subscription.json',{eligible:true,scope:'resource.invoke chatgpt.tokens.use.direct',expires:Math.floor(Date.now()/1000)+3000,access_token:'local-sub'});
  write('controls.json',{route:'subscription',retry:true,cooldown:60,channelModel:model,apiModel:'gpt-5-mini'});
  http.createServer=fn=>{listener=fn;return{listen(port,host,ready){began=ready}}};
  globalThis.fetch=async()=>{fetched++;return new Response('data: '+JSON.stringify(completed('{"say":["网页"]}'))+'\n\n')};
  process.argv=[process.execPath,'plan.mjs','serve',data];
  await import(path.join(web,'plan.mjs'));
  let r=await call();assert.equal(r.status,200);assert.equal(fetched,1);assert.equal(opened.length,0);
  assert.equal(r.data.connection,'https');
  began();reply=completed('{"say":["连着"]}');
  for(let i=0;i<3;i++){
    r=await call();assert.equal(r.status,200);
    assert.equal(r.data.choices[0].message.content,'{"say":["连着"]}');
    assert.equal(r.data.usage.prompt_tokens_details.cached_tokens,1960);
  }
  assert.equal(fetched,1);assert.equal(opened.length,1);
  const sent=opened[0].sent;assert.equal(sent.length,3);
  assert.equal(sent[0].type,'response.create');assert.equal(sent[0].store,false);assert.equal(sent[0].stream,undefined);
  assert.equal(sent[0].input[0].role,'developer');assert.deepEqual(sent[0],sent[2]);
  assert.equal(r.data.connection,'same');
  const first={type:'text',text:'【甲】'},last={type:'text',text:'乙🐟说明'},reminder='\n\n提醒';
  body.messages[1].content=[first,last];
  body.reminder=reminder;body.reminder_at=3;
  for(const version of ['6.1-terra','6.2-sol','6.3-astra','6.10','6.1-terra']){
    write('controls.json',{route:'subscription',channelModel:'gpt-'+version});
    assert.equal((await call()).status,200);
    const modern=!version.startsWith('6.1-'),wire=sent.at(-1);
    assert.equal(wire.input[0].role,'developer');
    assert.equal(wire.input[0].content[0].text,'固定说明');
    assert.equal(wire.instructions,modern?reminder:undefined);
    assert.equal(wire.input.at(-1).content[0].text,modern?last.text:'乙🐟'+reminder+'说明');
    assert.equal(wire.reminder,undefined);
    if(!modern){
      delete body.reminder;delete body.reminder_at;
      body.messages[1].content=[first,{type:'text',text:'乙🐟'+reminder+'说明'}];
      await call();assert.equal(JSON.stringify(sent.at(-1)),JSON.stringify(wire));
      body.messages[1].content=[first,last];body.reminder=reminder;body.reminder_at=3;
    }
    if(modern){
      body.messages[1].content.push({type:'text',text:'丙'});
      delete body.reminder;delete body.reminder_at;
      await call();assert.deepEqual(sent.at(-1).input.slice(0,-1),wire.input);
      body.messages[1].content.pop();body.reminder=reminder;body.reminder_at=3;
    }
  }
}finally{
  http.createServer=original.server;globalThis.fetch=original.fetch;globalThis.WebSocket=original.socket;process.argv=original.argv;
  fs.rmSync(temp,{recursive:true,force:true})
}
console.log('plan socket gateway ok');
process.exit(0)
