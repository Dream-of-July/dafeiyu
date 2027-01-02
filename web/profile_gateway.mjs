// Named compatible endpoints. The browser never passes an address or key with a chat request.
import {lookup} from 'node:dns';
import {isIP,BlockList} from 'node:net';
import {createHash} from 'node:crypto';
import {createRequire} from 'node:module';

function check(ok){if(!ok)throw Error('invalid profile')}
const id=s=>typeof s==='string'&&/^[a-f0-9]{32}$/.test(s);
export const customModel=s=>typeof s==='string'&&/^[a-zA-Z0-9_@~][a-zA-Z0-9_.@:+/-]{0,159}$/.test(s)&&
  !/\/\/|\.\.|(?:^|[/: .-])sk-[a-z0-9_-]{8,}/i.test(s);
const denied=new BlockList();
for(const [address,n] of [['0.0.0.0',8],['10.0.0.0',8],['100.64.0.0',10],['127.0.0.0',8],['169.254.0.0',16],
  ['172.16.0.0',12],['192.0.0.0',24],['192.0.2.0',24],['192.88.99.0',24],['192.168.0.0',16],
  ['198.18.0.0',15],['198.51.100.0',24],['203.0.113.0',24],['224.0.0.0',3]])denied.addSubnet(address,n);
const publicIP=ip=>isIP(ip)===4?!denied.check(ip):isIP(ip)===6&&/^[23]/i.test(ip)&&
  !/^(?:2001:(?:0*:|db8:|0{0,3}[0-9a-f]{1,2}:)|2002:|3fff:)/i.test(ip);
function resolvePublic(host,options,callback){
  // Pass the checked address directly to the TLS socket; preserve the original name for SNI.
  lookup(host,{all:true,verbatim:true},(err,answers)=>{
    if(err||!answers?.length||!answers.every(x=>publicIP(x.address)))return callback(Error('address'));
    answers.sort((a,b)=>a.family-b.family);
    return options.all?callback(null,answers):callback(null,answers[0].address,answers[0].family)
  })
}
function target(base){
  check(typeof base==='string'&&base.length<=512&&/^[\x21-\x7e]+$/.test(base));
  const u=new URL(base);
  check(!u.username&&!u.password&&!u.search&&!u.hash&&u.href===base&&/^(?:\/[a-zA-Z0-9_.:@+~-]+)+$/.test(u.pathname));
  if(['127.0.0.1','[::1]'].includes(u.hostname)){
    check(['http:','https:'].includes(u.protocol)&&Number(u.port)>0&&!['18765','18766','18767'].includes(u.port))
  }else{
    check(u.protocol==='https:'&&(isIP(u.hostname)?publicIP(u.hostname):
      /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*$/.test(u.hostname)&&
      !/\.(?:local|localhost|internal)$/.test(u.hostname)))
  }
  return u
}
export function profile(c,selection=c.apiProfile){
  if(selection===undefined||selection==='')return null;
  check(id(selection)&&Array.isArray(c.apiProfiles)&&c.apiProfiles.length<=64);
  const matches=c.apiProfiles.filter(x=>x?.id===selection);
  check(matches.length===1);
  const p=matches[0];
  check(id(p.slot)&&customModel(p.model)&&
    (p.format==='openai'&&['chat','responses'].includes(p.style)||p.format==='anthropic'&&p.style==='messages'));
  target(p.base);
  return p
}
export function keyFor(p,read){
  try{
    check(id(p.slot));
    const bound=JSON.parse(read('profile-'+p.slot+'.secret'));
    check(bound.id===p.id&&bound.format===p.format&&bound.base===p.base&&typeof bound.key==='string'&&/^[\x21-\x7e]{1,4096}$/.test(bound.key));
    check(![p.model,p.base,p.name].some(x=>x===bound.key||bound.key.length>=8&&String(x).includes(bound.key)));
    return bound.key
  }catch{return ''}
}
function send(p,path,key,body,signal){
  const u=target(p.base);
  check(key);
  const transport=createRequire(import.meta.url)(u.protocol==='https:'?'node:https':'node:http');
  const headers={'Content-Type':'application/json','Accept-Encoding':'identity',Accept:'application/json',
    ...(p.format==='anthropic'?{'x-api-key':key,'anthropic-version':'2023-06-01'}:{Authorization:'Bearer '+key})};
  const payload=body?Buffer.from(JSON.stringify(body)):null;
  if(payload)headers['Content-Length']=payload.length;
  return new Promise((resolve,reject)=>{
    const request=transport.request(p.base+path,{method:payload?'POST':'GET',headers,agent:false,lookup:resolvePublic,signal},async res=>{
      try{
        const status=res.statusCode;
        if(status!==200){
          // Keep a short error body only to recognise an unsupported response_format; never forwarded.
          let detail='';
          const timer=setTimeout(()=>res.destroy(),2000);
          try{
            for await(const piece of res){
              detail+=piece.toString('utf8');
              if(detail.length>=4096)break
            }
          }catch{}
          clearTimeout(timer);
          res.destroy();
          if(key.length>=8&&detail.includes(key))detail='';
          resolve({ok:false,status:status>=400&&status<=599&&status!==424?status:502,detail:detail.slice(0,4096)});
          return
        }
        let size=0;
        const parts=[];
        for await(const piece of res){
          size+=piece.length;
          check(size<=2097152);
          parts.push(piece)
        }
        check(res.complete);
        const bytes=Buffer.concat(parts);
        check(!bytes.includes(key)||key.length<8);
        resolve({ok:true,status,body:[bytes],json:()=>JSON.parse(bytes.toString('utf8'))})
      }catch{res.destroy();reject(Error('bad response'))}
    });
    request.on('error',()=>reject(Error('provider unavailable')));
    request.end(payload)
  })
}
// Models that think before they answer, at length unless told otherwise: a chat reply would run into its cap
// before the first word. Nothing is added for a service or model that is not listed. Keep in step with luo/api_profiles.py.
const LOW={reasoning_effort:'low'},OFF={thinking:{type:'disabled'}};
export const THINKING=[
  ['api.deepseek.com',/^deepseek-/,{}], // Only the connection test needs to know.
  ['generativelanguage.googleapis.com',/^gemini-(?:helium|[3-9])/,LOW],
  ['open.bigmodel.cn',/^glm-5\.[2-9]/,LOW],
  ['api.z.ai',/^glm-5\.[2-9]/,LOW],
  ['api.moonshot.cn',/^kimi-k3/,LOW],
  ['api.moonshot.ai',/^kimi-k3/,LOW],
  ['api.grok.com',/^grok-4\.7/,LOW],
  ['dashscope.aliyuncs.com',/^qwen3\.[78]-/,{enable_thinking:false}],
  ['dashscope-intl.aliyuncs.com',/^qwen3\.[78]-/,{enable_thinking:false}],
  ['ark.cn-beijing.volces.com',/^doubao-seed-2-[12]-/,OFF],
  ['tokenhub.tencentmaas.com',/^hy4/,OFF],
  ['api.xiaomimimo.com',/^mimo-v2\.6/,OFF],
  ['api.minimax.cn',/^MiniMax-M(?:3\.1|4)/,LOW],
  ['api.minimax.io',/^MiniMax-M(?:3\.1|4)/,LOW],
  ['api.stepfun.com',/^step-(?:3\.7|5)/,LOW],
  ['api.siliconflow.cn',/^deepseek-ai\//,{}],
  ['api.mistral.ai',/^mistral-small-latest/,{reasoning_effort:'none'}],
  ['openrouter.ai',/^~(?:google|openai)\//,LOW],
];
export function thinking(p){
  if(p.style!=='chat')return null;
  const host=new URL(p.base).hostname;
  return THINKING.find(([name,models])=>name===host&&models.test(p.model))?.[2]??null
}
/** The one service that documents only the newer name of the cap. */
export function shaped(p,body){
  if(new URL(p.base).hostname!=='api.xiaomimimo.com'||body.max_tokens===undefined||p.style!=='chat')return body;
  const {max_tokens,...rest}=body;
  return {...rest,max_completion_tokens:max_tokens}
}
// Profiles whose upstream rejected response_format; remembered for the process lifetime.
const noFormat=new Set();
const hasFormat=b=>Boolean(b?.response_format||b?.text?.format);
function stripFormat(b){
  const o={...b};
  delete o.response_format;
  if(o.text?.format){
    const t={...o.text};
    delete t.format;
    if(Object.keys(t).length)o.text=t;else delete o.text
  }
  return o
}
const formatComplaint=/response_format|json_object|json_schema|json[ _-]?mode|text\.format|json.{0,40}(?:support|available|enabled)|(?:support|available).{0,40}json/i;
export function contextError(issue){
  return ['context_length_exceeded','context_too_large','prompt_too_long','context_window_exceeded','input_too_long'].includes(issue?.code||issue?.type)||
    typeof issue?.message==='string'&&/prompt is too long|context (?:length|window) (?:has been )?exceeded|maximum context length is [0-9,]+ tokens|input (?:token count|length)(?: \([0-9,]+\))? exceeds (?:the )?(?:maximum|limit)|exceeds? (?:the |your )?(?:model.s )?(?:maximum )?context window/i.test(issue.message)
}
export function imagesUnsupported(issue){
  return ['images_unsupported','image_input_not_supported','unsupported_image_input'].includes(issue?.code)||
    typeof issue?.message==='string'&&/(?:does not support|doesn't support|cannot accept|does not accept|unsupported) (?:input )?(?:images?\b(?! (?:format|type|size|resolution|dimension|encoding|media))|image_url|input_image|vision)|(?:images?|image[_ ]url|input_image|vision)(?: inputs?| content| messages?)? (?:(?:is|are) )?(?:not supported|unsupported|only supported)|text.only model|model (?:only supports|accepts only) text/i.test(issue.message)
}
export function modelFacts(row){
  const facts={};
  for(const key of ['max_input_tokens','context_window','context_length','inputTokenLimit','max_context_window','context','auto_compact_token_limit','compact_at']){
    const n=row?.[key];
    if(Number.isSafeInteger(n)&&n>0&&n<=1e9)facts[key]=n
  }
  const modalities=row?.architecture?.input_modalities??row?.input_modalities;
  if(Array.isArray(modalities))facts.images=modalities.includes('image');
  if(typeof row?.capabilities?.image_input?.supported==='boolean')facts.images=row.capabilities.image_input.supported;
  for(const key of ['prompt','completion','input_cache_read','input_cache_write']){
    const value=row?.pricing?.[key];
    if((typeof value==='number'||typeof value==='string'&&value.trim())&&Number.isFinite(+value)&&+value>=0&&+value<=1000)
      (facts.pricing??={})[key]=+value
  }
  return facts
}
export async function generate(p,key,body,signal,development=false){
  const path={chat:'/chat/completions',responses:'/responses',messages:'/messages'}[p.style];
  check(path);
  body=shaped(p,body);
  if(!hasFormat(body))return send(p,path,key,body,signal);
  const slot=development?p.id+'/'+body.model:p.id;
  if(noFormat.has(slot))return send(p,path,key,stripFormat(body),signal);
  const first=await send(p,path,key,body,signal);
  if(development&&first.detail){
    try{
      const issue=JSON.parse(first.detail)?.error;
      if(contextError(issue)||imagesUnsupported(issue))return first
    }catch{}
  }
  if(!first.ok&&first.status===400&&formatComplaint.test(first.detail||'')){
    noFormat.add(slot);
    return send(p,path,key,stripFormat(body),signal)
  }
  return first
}
export const formatDropped=ident=>noFormat.has(ident);
export async function catalog(c,ident,receipt,read){
  const p=profile(c,ident);
  check(createHash('sha256').update(p.slot).digest('hex').slice(0,24)===receipt);
  const key=keyFor(p,read);
  const response=await send(p,'/models',key,null,AbortSignal.timeout(7900));
  check(response.ok);
  const raw=response.json();
  const list=Array.isArray(raw)?raw:raw?.data??raw?.models;
  check(Array.isArray(list));
  const names=new Set(),facts=Object.create(null);
  for(const row of list){
    const name=typeof row==='string'?row:row?.id??row?.name;
    if(customModel(name)&&!name.includes(key)&&!key.includes(name)){
      names.add(name);
      const entry=modelFacts(row);
      if(Object.keys(entry).length)facts[name]=entry
    }
    if(names.size>=250)break
  }
  const result={models:[...names]};
  if(Object.keys(facts).length){
    result.facts=Object.create(null);
    let left=65536-Buffer.byteLength(JSON.stringify(result));
    for(const [id,entry] of Object.entries(facts)){
      left-=Buffer.byteLength(JSON.stringify({[id]:entry}));
      if(left<0)break;
      result.facts[id]=entry
    }
  }
  return result
}
/** The chain of thought that came with one answer, if the model hands it out. Keep in step with luo/musing.py. */
const words=v=>typeof v==='string'?v:Array.isArray(v)?v.map(x=>x&&typeof x==='object'?words(x.text||x.thinking||''):'').filter(Boolean).join('\n'):'';
const LONGEST=12000;
const safeMusing=(text,key)=>key&&(text.includes(key)||text.replaceAll('\n','').includes(key))||!text.isWellFormed()?'':[...text].slice(0,LONGEST).join('');
export const stripThoughts=text=>object(text)?text:text.replace(/<think>[\s\S]*?<\/think>/gi,'');
export function musing(message,key=''){
  let found='';
  for(const key of ['reasoning_content','reasoning','reasoning_details'])found||=words(message?.[key]).trim();
  if(!found&&typeof message?.content==='string'&&!object(message.content))
    found=[...message.content.matchAll(/<think>([\s\S]*?)<\/think>/gi)].map(m=>m[1].trim()).join('\n').trim();
  return safeMusing(found,key)
}
export const claudeMusing=(blocks,key='')=>safeMusing(words(blocks.filter(b=>b?.type==='thinking')).trim(),key);
export const streamMusing=(output,key='')=>safeMusing(output.filter(x=>x?.type==='reasoning').map(x=>words(x.content)||words(x.summary)).filter(Boolean).join('\n').trim(),key);
export function chatReply(raw,key='',keepThoughts=true){
  const choice=raw?.choices?.[0],usage={};
  // Thinking can use up the whole cap before any text.
  if(choice?.finish_reason==='length'&&choice.message)choice.message.content??='';
  check(choice&&choice.message?.role!=='tool'&&typeof choice.message?.content==='string');
  for(const k of ['prompt_tokens','completion_tokens','total_tokens']){
    const n=raw.usage?.[k];
    if(Number.isSafeInteger(n)&&n>=0&&n<=1e10)usage[k]=n
  }
  const cached=raw.usage?.prompt_tokens_details?.cached_tokens;
  if(Number.isSafeInteger(cached)&&cached>=0&&cached<=1e10)usage.prompt_tokens_details={cached_tokens:cached};
  const plain=!choice.message.tool_calls?.length&&!choice.message.refusal,done=plain&&choice.finish_reason==='stop';
  const content=done?choice.message.content.trim().replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i,'$1'):
    plain&&choice.finish_reason==='length'?choice.message.content.trim():'';
  const thoughts=keepThoughts?musing(choice.message,key):'';
  return {choices:[{finish_reason:done?'stop':'length',message:{role:'assistant',content,...(thoughts&&{reasoning_content:thoughts})}}],usage}
}

function object(text){
  try{
    const v=JSON.parse(text);
    return v&&typeof v==='object'&&!Array.isArray(v)
  }catch{return false}
}
function balanced(text){
  // Work backwards: every JSON value and container tail ends at a position
  // already computed. Invalid outer text cannot hide a valid inner object,
  // including an object starting inside an otherwise broken string.
  const n=text.length;
  if(text.lastIndexOf('}')<text.indexOf('{')||!text.includes('{'))return '';
  const space=new Int32Array(n+1),digits=new Int32Array(n+1),strings=new Int32Array(n+1);
  const values=new Int32Array(n+1),members=new Int32Array(n+1),elements=new Int32Array(n+1);
  space[n]=digits[n]=n;
  let first=0;
  function number(i){
    let j=i+(text[i]==='-'?1:0);
    if(digits[j]===j||j===n)return 0;
    j=text[j]==='0'?j+1:digits[j];
    if(text[j]==='.'&&digits[j+1]>j+1)j=digits[j+1];
    if(text[j]==='e'||text[j]==='E'){
      const k=j+1+(['+','-'].includes(text[j+1])?1:0);
      if(digits[k]>k)j=digits[k]
    }
    return j
  }
  function tail(end,close,rest){
    if(!end)return 0;
    const at=space[end];
    if(text[at]===close)return at+1;
    return text[at]===','?rest[space[at+1]]:0
  }
  for(let i=n-1;i>=0;i--){
    const ch=text[i],code=text.charCodeAt(i);
    space[i]=' \t\r\n'.includes(ch)?space[i+1]:i;
    digits[i]=code>=48&&code<=57?digits[i+1]:i;
    // strings[i] is the end of a JSON string body starting here.
    if(ch==='"')strings[i]=i+1;
    else if(ch==='\\'){
      if('"\\/bfnrt'.includes(text[i+1]||'\0'))strings[i]=strings[i+2]||0;
      else if(text[i+1]==='u'&&/^[0-9a-f]{4}$/i.test(text.slice(i+2,i+6)))strings[i]=strings[i+6];
    }else if(code>=32)strings[i]=strings[i+1];

    if(ch==='{'){
      const j=space[i+1];
      values[i]=text[j]==='}'?j+1:members[j];
      if(values[i])first=i+1
    }else if(ch==='['){
      const j=space[i+1];
      values[i]=text[j]===']'?j+1:elements[j]
    }else if(ch==='"')values[i]=strings[i+1];
    else if(ch==='-'||digits[i]>i)values[i]=number(i);
    else if(text.startsWith('true',i)||text.startsWith('null',i))values[i]=i+4;
    else if(text.startsWith('false',i))values[i]=i+5;

    if(ch==='"'&&values[i]){
      const colon=space[values[i]];
      if(text[colon]===':')members[i]=tail(values[space[colon+1]],'}',members)
    }
    elements[i]=tail(values[i],']',elements)
  }
  return first?text.slice(first-1,values[first-1]):''
}
// Third-party models often wrap the JSON in prose or fences. Recover it; if the task wants a chat
// packet (luo/turns.py move schema) and nothing parses, treat the plain text as an answer.
export function tolerant(content,wantMove=false){
  if(typeof content!=='string')return content;
  let start=-1,after=0;
  const parts=[];
  for(const tag of content.matchAll(/<think>|<\/think>/gi)){
    if(tag[0][1]!=='/'&&start<0)start=tag.index;
    else if(tag[0][1]==='/'&&start>=0){
      parts.push(content.slice(after,start));
      after=tag.index+tag[0].length;
      start=-1
    }
  }
  parts.push(content.slice(after));
  const text=parts.join('').trim();
  if(object(text))return text;
  for(let open=text.indexOf('```');open>=0;){
    const close=text.indexOf('```',open+3);
    if(close<0)break;
    const inner=text.slice(open+3,close).replace(/^[a-z]*/i,'').trim();
    open=text.indexOf('```',close+3);
    if(object(inner))return inner;
    const found=balanced(inner);
    if(found)return found
  }
  const found=balanced(text);
  if(found)return found;
  if(wantMove&&text&&!/^[{[]/.test(text))return JSON.stringify({move:'answer',text});
  return text
}
export const wantsMove=messages=>Array.isArray(messages)&&messages.some(m=>m?.role==='system'&&
  typeof m.content==='string'&&/\bmove\b/.test(m.content));

const PROBE='Reply with exactly this JSON and nothing else: {"ok":"pong"}';
function probeBody(p){
  if(p.style==='responses')return {model:p.model,input:[{role:'user',content:[{type:'input_text',text:PROBE}]}],
    store:false,stream:false,max_output_tokens:16,text:{format:{type:'json_object'}}};
  if(p.style==='messages')return {model:p.model,messages:[{role:'user',content:[{type:'text',text:PROBE}]}],max_tokens:16,stream:false};
  return {model:p.model,messages:[{role:'user',content:PROBE}],max_tokens:thinking(p)?1024:16,stream:false,response_format:{type:'json_object'},...thinking(p)}
}
function probeText(p,raw){
  const parts=v=>Array.isArray(v)?v.map(x=>typeof x==='string'?x:x?.text).filter(x=>typeof x==='string').join(''):v;
  let t;
  if(p.style==='messages')t=parts(raw?.content);
  else if(p.style==='responses')t=typeof raw?.output_text==='string'?raw.output_text:
    parts((raw?.output||[]).flatMap(x=>Array.isArray(x?.content)?x.content:[]));
  else t=parts(raw?.choices?.[0]?.message?.content);
  return typeof t==='string'?t.replace(/<think>[\s\S]*?<\/think>/gi,'').trim():''
}
const categoryOf=status=>status===401||status===403?'auth':status===402?'billing':status===404?'notfound':
  status===408||status===504?'timeout':status===429?'ratelimit':status===400||status===422?'badrequest':
  status>=500?'server':'http';
// One tiny real request through generate() for a saved profile; never touches the active selection.
export async function probe(c,ident,receipt,read){
  const p=profile(c,ident);
  check(p&&createHash('sha256').update(p.slot).digest('hex').slice(0,24)===receipt);
  const key=keyFor(p,read);
  if(!key)return {ok:false,category:'key',latency:0};
  const signal=AbortSignal.timeout(20000),start=Date.now();
  let result;
  try{result=await generate(p,key,probeBody(p),signal)}
  catch{return {ok:false,category:signal.aborted?'timeout':'network',latency:Date.now()-start}}
  const latency=Date.now()-start;
  if(!result.ok)return {ok:false,status:result.status,category:categoryOf(result.status),latency};
  let reply='';
  try{reply=probeText(p,result.json())}catch{}
  if(!reply||reply.includes(key))return {ok:false,status:200,category:'format',latency};
  return {ok:true,status:200,latency,reply:reply.slice(0,80),format:formatDropped(p.id)?'plain':'json'}
}
