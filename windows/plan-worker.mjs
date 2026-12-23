// Runs in its own Windows AppContainer. All I/O other than this inherited channel
// is brokered by the supervisor. No files, TCP listeners, or credentials in argv.
import {EventEmitter, once} from 'node:events';
import {virtualGateway} from '../web/plan.mjs';

const MAX_FRAME=18*1024*1024, pending=new Map(), calls=new Map();
let counter=0, handler;
const send=message=>process.stdout.write(JSON.stringify(message)+'\n');
function ask(op, payload, signal){
  signal?.throwIfAborted();
  const id=++counter;
  return new Promise((resolve,reject)=>{
    const abort=()=>{
      pending.delete(id);
      send({kind:'cancel',id});
      reject(signal.reason)
    };
    pending.set(id,{resolve,reject,signal,abort});
    signal?.addEventListener('abort',abort,{once:true});
    send({kind:'request',id,op,payload})
  })
}

const values=new Map();
let writing=Promise.resolve();
// The provider has already spent the old token when a new one arrives. Keep it in memory
// whatever the disk says, and go on trying to write the latest value.
function store(key,delay=500){
  return writing=writing.then(async()=>{
    try{await ask('store',{key,value:JSON.parse(values.get(key))})}
    catch{setTimeout(store,delay,key,Math.min(delay*2,60000)).unref()}
  })
}

function start(files){
  for(const [key,value] of Object.entries(files))values.set(key,JSON.stringify(value));
  values.set('model.secret',files['model.secret']);
  handler=virtualGateway({
    exists:key=>values.has(key),
    read(key){
      if(!values.has(key))throw Object.assign(Error('missing'),{code:'ENOENT'});
      return values.get(key)
    },
    save(key,value){
      values.set(key,JSON.stringify(value));
      if(key==='subscription.json'||key==='subscription-host.json')return store(key)
    },
    async fetch(url,opts){
      const {status,body}=await ask('fetch',{
        url,method:opts.method||'GET',headers:opts.headers||{},long:opts.long===true,
        body:opts.body instanceof URLSearchParams?opts.body.toString():opts.body||''
      },opts.signal);
      const bytes=Buffer.from(body,'base64');
      // No Undici or WebAssembly is needed for the supervisor's pipe replies.
      return {status,ok:status>=200&&status<300,body:[bytes],json:async()=>JSON.parse(bytes.toString('utf8'))}
    }
  })
  send({kind:'ready'})
}

function call({id,method,path,headers,body}){
  const req={method,url:path,headers,async *[Symbol.asyncIterator](){
    if(body)yield Buffer.from(body,'base64')
  }};
  const res=new EventEmitter();
  calls.set(id,res);
  let status, fields;
  res.writeHead=(code,values)=>{status=code;fields=values};
  res.end=(body='')=>{
    if(calls.delete(id))send({kind:'reply',id,status,headers:fields,body})
  };
  res.destroy=()=>{
    res.destroyed=true;
    if(calls.delete(id))send({kind:'failed',id});
    res.emit('close')
  };
  handler(req,res).catch(()=>res.destroy())
}

function receive(message){
  const {kind,id}=message;
  if(kind==='start'&&!handler){start(message.files);return}
  if(!handler)throw Error('not initialized');
  if(kind==='call'){call(message);return}
  if(kind==='cancel'){calls.get(id)?.destroy();return}
  const request=pending.get(id);
  if(!request)return;
  pending.delete(id);
  request.signal?.removeEventListener('abort',request.abort);
  if(kind==='reply')request.resolve(message.value);
  else request.reject(Error('supervisor refused request'))
}

try{
  let parts=[], size=0;
  for await(const chunk of process.stdin){
    let start=0;
    for(let end;(end=chunk.indexOf(10,start))!==-1;start=end+1){
      size+=end-start;
      if(size>MAX_FRAME)throw Error('oversized frame');
      parts.push(chunk.subarray(start,end));
      receive(JSON.parse(Buffer.concat(parts,size).toString('utf8')));
      parts=[];size=0;
      if(process.stdout.writableNeedDrain)await once(process.stdout,'drain');
    }
    const tail=chunk.subarray(start);
    size+=tail.length;
    if(size>MAX_FRAME)throw Error('oversized frame');
    if(tail.length)parts.push(tail);
  }
}catch(error){
  console.error(`Subscription worker stopped (${error?.code || error?.name || 'Error'})`);
  process.exitCode=1
}
