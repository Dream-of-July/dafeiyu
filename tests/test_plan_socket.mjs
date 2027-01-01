import assert from 'node:assert/strict';
import {sockets} from '../web/plan_socket.mjs';
const wait=ms=>new Promise(r=>setTimeout(r,ms));
let made=[],answer=()=>{},opens=true;
class Fake{
  constructor(url,opts){this.url=url;this.auth=opts.headers.Authorization;this.readyState=0;this.sent=[];made.push(this);
    setTimeout(()=>{if(opens){this.readyState=1;this.onopen?.()}else{this.readyState=3;this.onclose?.()}},1)}
  send(text){const body=JSON.parse(text);this.sent.push(body);answer(this,body)}
  say(event){this.onmessage?.({data:JSON.stringify(event)})}
  close(){if(this.readyState===3)return;this.readyState=3;setTimeout(()=>this.onclose?.(),0)}
}
const good=(ws,body)=>setTimeout(()=>{ws.say({type:'response.created'});ws.say({type:'response.completed',response:{id:body.input}})},1);
const pool=opts=>{made=[];opens=true;answer=good;return sockets('wss://example.test/v1/responses',{WebSocket:Fake,open:400,first:400,drain:80,...opts})};
const text=r=>r.body.map(x=>new TextDecoder().decode(x)).join('');

{ // One connection serves request after request.
  const p=pool();
  const a=await p.send('t',{input:'one',stream:true,store:false}),b=await p.send('t',{input:'two'});
  assert.equal(made.length,1);
  assert.equal(made[0].auth,'Bearer t');
  assert.deepEqual(made[0].sent[0],{type:'response.create',input:'one',store:false});
  assert.ok(a.ok&&/"id":"one"/.test(text(a))&&/^data: /.test(text(a)));
  assert.match(text(b),/"id":"two"/);
  p.close();assert.equal(p.count,0);
}
{ // Overlapping calls use a second one, a third goes back to HTTPS, development has its own.
  const p=pool(),hold=[];answer=(ws,b)=>hold.push(()=>good(ws,b));
  const a=p.send('t',{input:'a'}),b=p.send('t',{input:'b'});
  await wait(10);
  assert.equal(await p.send('t',{input:'c'}),null);
  const d=p.send('t',{input:'d'},undefined,'dev');await wait(10);
  assert.equal(made.length,3);
  hold.forEach(f=>f());
  for(const [r,id] of [[a,'a'],[b,'b'],[d,'d']])assert.match(text(await r),new RegExp('"id":"'+id+'"'));
  p.close();
}
{ // A renewed login opens a new connection.
  const p=pool();await p.send('old',{input:'x'});await p.send('new',{input:'y'});
  assert.deepEqual(made.map(x=>x.auth),['Bearer old','Bearer new']);assert.equal(made[0].readyState,3);p.close();
}
{ // No connection: HTTPS, and no new attempt for a while.
  const p=pool();opens=false;
  assert.equal(await p.send('t',{input:'x'}),null);assert.equal(await p.send('t',{input:'x'}),null);
  assert.equal(made.length,1);assert.equal(p.count,0);
  assert.equal(await sockets('wss://example.test',{WebSocket:undefined}).send('t',{}),null);
}
{ // Silence or a close before the first event: HTTPS. After it: an error, never a second request.
  let p=pool();answer=()=>{};assert.equal(await p.send('t',{input:'x'}),null);assert.equal(p.count,0);
  p=pool();answer=ws=>setTimeout(()=>ws.close(),1);assert.equal(await p.send('t',{input:'x'}),null);
  p=pool();answer=ws=>setTimeout(()=>{ws.say({type:'response.created'});ws.close()},1);
  await assert.rejects(p.send('t',{input:'x'}),/transport/);
}
{ // Provider errors keep their status; one without a status is left to the stream parser.
  const p=pool();
  answer=ws=>setTimeout(()=>ws.say({type:'error',status:429,error:{code:'usage_limit_reached'}}),1);
  const r=await p.send('t',{input:'x'});
  assert.equal(r.ok,false);assert.equal(r.status,429);assert.equal(JSON.parse(text(r)).error.code,'usage_limit_reached');
  answer=ws=>setTimeout(()=>ws.say({type:'error',error:{code:'server_error'}}),1);
  const s=await p.send('t',{input:'x'});assert.ok(s.ok);assert.match(text(s),/server_error/);
  answer=good;assert.ok((await p.send('t',{input:'y'})).ok);assert.equal(made.length,1);
  answer=ws=>setTimeout(()=>ws.say({type:'error',status:400,error:{code:'websocket_connection_limit_reached'}}),1);
  assert.equal(await p.send('t',{input:'z'}),null);assert.equal(p.count,0);
}
{ // A cancelled reply leaves the connection usable, and its late answer never reaches the next call.
  const p=pool(),stop=new AbortController();let late;answer=(ws,b)=>{late=()=>good(ws,b)};
  const a=p.send('t',{input:'gone'},stop.signal);await wait(10);stop.abort(Error('newer'));
  await assert.rejects(a,/newer/);
  answer=good;assert.match(text(await p.send('t',{input:'next'})),/"id":"next"/);assert.equal(made.length,2);
  late();await wait(10);
  assert.match(text(await p.send('t',{input:'again'})),/"id":"again"/);assert.equal(made[0].sent.at(-1).input,'again');
  p.close();
}
{ // An abandoned answer that never ends closes its connection.
  const p=pool(),stop=new AbortController();answer=()=>{};
  const a=p.send('t',{input:'x'},stop.signal);await wait(10);stop.abort();await assert.rejects(a);
  await wait(120);assert.equal(p.count,0);
}
{ // Old connections are replaced before the provider ends them.
  const p=pool({life:20,watch:10});await p.send('t',{input:'x'});await wait(60);assert.equal(p.count,0);
}
{ // Affinity follows the stable beginning, even when the first line is free again.
  const p=pool(),thread=(name,n=1)=>({input:[{role:'developer',content:'sys'},{role:'user',content:name},
    {role:'user',content:String(n)}],instructions:'temporary '+n});
  let finish;
  answer=(ws,b)=>{finish=()=>good(ws,b)};
  const first=p.send('t',thread('a'));await wait(10);
  answer=good;
  assert.equal((await p.send('t',thread('b'))).connection,'new');
  finish();assert.equal((await first).connection,'new');
  assert.equal((await p.send('t',thread('b',2))).connection,'same');
  assert.equal(made[1].sent.length,2);
  await p.send('t',thread('c'));
  for(const name of ['a','b','c'])assert.equal((await p.send('t',thread(name,3))).connection,'same');
  assert.equal(made.length,2);
  const stop=new AbortController();
  answer=(ws,b)=>{finish=()=>good(ws,b)};
  const busy=p.send('t',thread('b',4),stop.signal);await wait(10);
  stop.abort();await assert.rejects(busy);
  answer=good;
  assert.equal((await p.send('t',thread('b',5))).connection,'other');
  assert.equal(made[0].sent.at(-1).input[1].content,'b');
  finish();await wait(10);
  assert.equal((await p.send('t',thread('b',6))).connection,'same');
  assert.equal(made[0].sent.at(-1).input[2].content,'6');
  made[0].close();await wait(10);
  assert.equal((await p.send('t',thread('b',7))).connection,'new');
  assert.equal((await p.send('renewed',thread('b',8))).connection,'new');
  assert.equal(p.count,1);p.close();
}
console.log('plan socket ok');
