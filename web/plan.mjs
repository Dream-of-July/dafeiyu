import fs from 'node:fs';
import {createHash,createPublicKey,randomBytes,randomUUID,timingSafeEqual,verify} from 'node:crypto';
import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import * as profiles from './profile_gateway.mjs';
import {sockets} from './plan_socket.mjs';

const windows=process.platform==='win32';
if(!windows)process.umask(0o077);
const folder=path.dirname(fileURLToPath(import.meta.url)), data=path.resolve(process.argv[3]||path.resolve(folder,'../../..','data-live'));
const api='https://api.openai.com/v1', auth='https://auth.openai.com', model='gpt-6.1-terra';
const nonce=()=>randomBytes(32).toString('base64url');
const now=()=>Math.floor(Date.now()/1000);
function requireOK(value){if(!value) throw Error('unavailable')}
function same(a,b){return typeof a==='string'&&typeof b==='string'&&Buffer.byteLength(a)===Buffer.byteLength(b)&&timingSafeEqual(Buffer.from(a),Buffer.from(b))}
let transport=null;
let openLines=null; // Subscription replies share connections that stay open. Set once this process is serving.
const exists=file=>transport?transport.exists(file):fs.existsSync(path.join(data,file));
const fetchProvider=(url,opts)=>transport?transport.fetch(url,opts):fetch(url,opts);
function read(file) {
  if(transport)return transport.read(file);
  const fd=fs.openSync(path.join(data,file),fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);
  try{
    const s=fs.fstatSync(fd);
    requireOK(s.isFile()&&s.nlink===1&&s.uid===process.getuid()&&(s.mode&0o777)===0o600&&s.size<=131072);
    return fs.readFileSync(fd,'utf8').trim();
  }finally{fs.closeSync(fd)}
}
function save(file,obj){
  if(transport)return transport.save(file,obj);
  const p=path.join(data,file),temp=p+'.'+nonce();
  try{
    fs.writeFileSync(temp,JSON.stringify(obj),{mode:0o600,flag:'wx',flush:true});
    fs.renameSync(temp,p)
  }catch(err){fs.rmSync(temp,{force:true});throw err}
}
const record='subscription.json', hostID='subscription-host.json';
const filed=()=>exists(record)?JSON.parse(read(record)):null;
// A renewed login that could not be saved, for as long as the file still holds the spent one.
let unsaved=null;
function stored(){
  const p=filed();
  return unsaved&&p?.access_token===unsaved.spent?unsaved.login:p
}
async function keep(login){
  unsaved={spent:filed()?.access_token,login};
  try{await save(record,login);unsaved=null}catch{} // A full disk. The next call tries again.
}
async function request(url,opts={},timeout=8000){
  return await fetchProvider(url,{...opts,signal:AbortSignal.timeout(timeout),redirect:'error'});
}
// The provider spends a refresh token or a login code on receipt, so a late answer still has to be kept.
// A chat turn on the Mac does not wait that long: see patient().
const tokenTimeout=()=>31000;
async function json(url,opts,timeout){
  const r=await request(url,opts,timeout);
  requireOK(r.ok);return r.json()
}
async function exchange(args){
  return json(auth+'/api/accounts/oauth/token',{method:'POST',body:new URLSearchParams({...args,resource:api})},tokenTimeout());
}
async function claims(token,id,n){
  const parts=token.split('.');
  requireOK(parts.length===3);
  const decode=part=>JSON.parse(Buffer.from(part,'base64url').toString());
  const h=decode(parts[0]);requireOK(h.alg==='RS256'&&typeof h.kid==='string');
  const keys=(await json(auth+'/.well-known/jwks.json')).keys;
  const key=keys.find(k=>k.kid===h.kid&&k.kty==='RSA'&&(!k.use||k.use==='sig')&&(!k.alg||k.alg==='RS256'));
  requireOK(key&&verify('RSA-SHA256',Buffer.from(parts[0]+'.'+parts[1]),createPublicKey({key,format:'jwk'}),Buffer.from(parts[2],'base64url')));
  const c=decode(parts[1]);
  requireOK(c.iss===auth&&c.sub&&typeof c.exp==='number'&&c.exp>now()&&(!c.nbf||c.nbf<=now()+30)&&(!c.iat||c.iat<=now()+60));
  requireOK(c.aud===id||(Array.isArray(c.aud)&&c.aud.includes(id)&&(c.aud.length===1||c.azp===id)));
  requireOK(!c.azp||c.azp===id);
  if(n)requireOK(same(c.nonce,n));
  return c.sub
}
function scopeOK(t){return typeof t.scope==='string'&&['resource.invoke','chatgpt.tokens.use.direct'].every(s=>t.scope.split(' ').includes(s))}
async function available(key){
  const catalog=await json(api+'/models',{headers:{Authorization:'Bearer '+key}});
  return catalog.models?.some(x=>x.slug===model&&x.visibility==='list')===true
}
const anthropic='https://api.anthropic.com/v1';
const claudeHeaders=key=>({'x-api-key':key,'anthropic-version':'2026-10-21'});
const claudeID=id=>typeof id==='string'&&/^claude-[a-z0-9][a-z0-9.-]{1,69}$/.test(id)&&!/-(sk|token|key|secret)-/.test(id);
const openID=id=>modelID(id)||(typeof id==='string'&&/^(?:o[1-9][0-9]?(?:-mini)?|gpt-[4-9](?:o|\.[0-9]{1,2})?(?:-(?:mini|nano|astra|luna|sol|terra|chat|latest)){0,2})(?:-\d{4}-\d{2}-\d{2})?$/.test(id));
const defaults=Object.freeze({apiProvider:'openai',apiStyle:'chat',claudeModel:'claude-sonnet-5-5',openaiSlot:'',anthropicSlot:'',route:'auto',retry:true,cooldown:600,channelModel:model,apiModel:model});
function modelID(id){
  // Keep in sync with luo.controls.CHAT. An unknown suffix never becomes selectable.
  return typeof id==='string'&&id.length<=48&&
    /^gpt-(?:4o(?:-mini)?|4\.1(?:-mini|-nano)?|[56](?:\.[0-9]{1,2})?(?:-(?:mini|nano|astra|luna|sol|terra))?)(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?$/.test(id)
}
function publicID(id){
  // Only public family names. Never relay fine-tune identifiers, provider labels or arbitrary metadata.
  return typeof id==='string'&&id.length<=80&&!/(?:^|-)(?:sk|token|secret|key)-/i.test(id)&&
    /^(?:gpt-|chatgpt-|o[1-9][0-9]*(?:-|$)|tts-|whisper-|dall-e-|sora-|omni-|text-|codex-|computer-use-|babbage-|davinci-|imagegen-)[a-z0-9._-]*$/.test(id)
}
function paidFirst(){
  // Kept apart from controls.json, which older builds refuse with an unknown key.
  let raw;
  try{raw=read('paid-first.json')}catch(err){
    if(err.code==='ENOENT')return false;
    throw err
  }
  const {on}=JSON.parse(raw);
  requireOK(typeof on==='boolean');
  return on
}
function controls(){
  if(transport)return {...defaults,route:'subscription'};
  let raw;
  try{raw=JSON.parse(read('controls.json'))}catch(err){
    if(err.code==='ENOENT')return defaults;
    throw err
  }
  requireOK(raw&&typeof raw==='object'&&!Array.isArray(raw));
  const c={...defaults,...raw,paidFirst:paidFirst()};
  requireOK(['auto','subscription','api'].includes(c.route)&&typeof c.retry==='boolean'&&
    [60,300,600,1800,3600].includes(c.cooldown)&&modelID(c.channelModel)&&openID(c.apiModel)&&
    ['openai','anthropic'].includes(c.apiProvider)&&['chat','responses'].includes(c.apiStyle)&&claudeID(c.claudeModel)&&
    [c.openaiSlot,c.anthropicSlot].every(s=>typeof s==='string'&&/^(?:[a-f0-9]{32})?$/.test(s)));
  profiles.profile(c);
  return c
}
function apiKey(c,provider){
  if(!provider){
    const selected=profiles.profile(c);
    if(selected)return profiles.keyFor(selected,read);
    provider=c.apiProvider
  }
  if(!['openai','anthropic'].includes(provider))return '';
  const slot=c[provider+'Slot'];
  try{
    const token=read(provider+(slot?'-'+slot:'')+'.secret');
    if(token.length>4096||token.startsWith('sk-')&&token.startsWith('sk-ant-')!==(provider==='anthropic'))return '';
    return token
  }catch{return ''}
}
function paidModel(c){return profiles.profile(c)?.model??(c.apiProvider==='anthropic'?c.claudeModel:c.apiModel)}
async function claudeCatalog(key,facts){
  if(!key)return [];
  try{
    const out=new Set(),until=Date.now()+7800;
    let cursor='';
    for(let i=0;i<3;i++){
      if(Date.now()>=until)break;
      const response=await request(anthropic+'/models?limit=100'+(cursor?'&after_id='+encodeURIComponent(cursor):''),{headers:claudeHeaders(key)},Math.max(1,until-Date.now())).catch(()=>null);
      if(!response?.ok)break;
      const result=await response.json();
      for(const row of result.data)if(claudeID(row?.id)){
        out.add(row.id);facts[row.id]=profiles.modelFacts(row)
      }
      if(!result.has_more||!claudeID(result.last_id)||result.last_id===cursor)break;
      cursor=result.last_id;
    }
    return [...out].slice(0,200)
  }catch{return []}
}
// Self-development calls ask for this larger output cap; they get their own slot and time limit in serve().
const chatOutput=1536,devOutput=8000;
// These answer 400 to an effort setting. Keep in sync with _NO_EFFORT in luo/anthropic.py.
const noEffort=/^claude-(?:3|(?:sonnet|haiku)-4-5|(?:sonnet|opus)-4(?:-[01])?(?:-20\d{6})?(?:$|@))/;
const lookup=text=>text.startsWith('{');
function claudeRequest(plan,model,cap=chatOutput,official=true,thread=false,reminder=''){
  const content=plan.input.flatMap(m=>m.content).map(p=>{
    if(p.type==='input_text')return {type:'text',text:p.text};
    const [,media_type,data]=/^data:(image\/(?:jpeg|png|gif|webp));base64,([a-zA-Z0-9+/]+=*)$/.exec(p.image_url)||[];
    requireOK(data);
    return {type:'image',source:{type:'base64',media_type,data}}
  });
  const body={model,system:plan.instructions,messages:[{role:'user',content}],max_tokens:cap,stream:false};
  if(!official)return body; // Other services may refuse the fields below.
  if(thread&&cap!==devOutput){
    const cache_control={type:'ephemeral',ttl:'1h'};
    const ends=content.slice(1).filter((_,i,a)=>!a[i+1]||a[i+1].type==='text').slice(-2);
    // The next step of a lookup follows in seconds and repeats all but the last text. See luo/anthropic.py.
    if(lookup(content[1].text)){if(ends[1])ends[0].cache_control={type:'ephemeral'}}
    else for(const b of ends)b.cache_control=cache_control;
    const t=content[1].text,i=t.search(/\n\n【(?:前面的聊天|群聊)】\n/);
    if(t.startsWith('【这个群】')&&i>0){
      content[1].text=t.slice(i);
      content.splice(1,0,{type:'text',text:t.slice(0,i),cache_control})
    }
    // As in anthropic.mark_thread, pack near the end without crossing an image or cache mark.
    const limit=reminder?31:32;
    while(content.filter(b=>b.type==='text').length>limit){
      const at=content.findLastIndex((b,i)=>i>0&&b.type==='text'&&!b.cache_control&&
        content[i+1]?.type==='text'&&!content[i+1].cache_control);
      requireOK(at>0);
      content[at+1].text=content[at].text+content[at+1].text;
      content.splice(at,1)
    }
    if(reminder)content.push({type:'text',text:reminder});
  }
  if(!noEffort.test(model))body.output_config={effort:'medium'};
  if(body.system)body.system=[{type:'text',text:body.system,cache_control:{type:'ephemeral',...(cap===devOutput?{}:{ttl:'1h'})}}];
  return body
}
function develop(body){
  const d=body.development;
  requireOK(body.model===model&&body.max_tokens===devOutput&&body.stream===false&&body.response_format?.type==='json_object'&&
    d&&Number.isInteger(d.max_output_tokens)&&d.max_output_tokens>=1&&d.max_output_tokens<=devOutput);
  requireOK(Array.isArray(body.messages)&&body.messages.length>=2&&body.messages.at(-1).role==='user');
  let size=0,images=0,bytes=0;
  const turns=body.messages.map((m,i)=>{
    requireOK(m&&Object.keys(m).length===2&&(i===0?m.role==='system':['assistant','user'].includes(m.role)));
    if(typeof m.content==='string'){
      size+=Buffer.byteLength(m.content);
      return m
    }
    requireOK(m.role==='user'&&Array.isArray(m.content)&&m.content.length);
    const content=m.content.map(part=>{
      requireOK(part&&Object.keys(part).length===2);
      if(part.type==='text'&&typeof part.text==='string'){
        size+=Buffer.byteLength(part.text);
        return {type:'input_text',text:part.text}
      }
      const uri=part.image_url?.url;
      requireOK(part.type==='image_url'&&Object.keys(part.image_url).length===1&&typeof uri==='string'&&++images<=8);
      const [,kind,data]=/^data:image\/(jpeg|png|gif|webp);base64,([A-Za-z0-9+/]+={0,2})$/.exec(uri)||[];
      requireOK(data&&data.length%4===0);
      const raw=Buffer.from(data,'base64');
      bytes+=raw.length;
      requireOK(bytes<=12*1024**2&&raw.subarray(0,12).toString('hex').startsWith(
        {jpeg:'ffd8ff',png:'89504e470d0a1a0a',gif:'474946',webp:'52494646'}[kind])&&
        (kind!=='webp'||raw.toString('ascii',8,12)==='WEBP'));
      return {type:'input_image',image_url:uri}
    });
    return {role:m.role,content}
  });
  requireOK(size<=4*1024**2);
  return {model,instructions:turns[0].content,input:turns.slice(1),store:false,stream:true}
}
function pinned(c,line){
  if(line===null)return c;
  const {route,model:name,profile}=line;
  requireOK(Object.keys(line).length===(route==='profile'?3:2)&&(!transport||route==='subscription'));
  if(route==='subscription'&&modelID(name))return {...c,route,channelModel:name};
  const paid={...c,route:'api',apiProfile:''};
  if(route==='openai'&&openID(name))return {...paid,apiProvider:route,apiModel:name};
  if(route==='anthropic'&&claudeID(name))return {...paid,apiProvider:route,claudeModel:name};
  requireOK(route==='profile'&&typeof profile==='string'&&/^[a-f0-9]{32}$/.test(profile)&&profiles.customModel(name));
  const saved=profiles.profile(c,profile);
  return {...paid,apiProfile:profile,apiProfiles:[{...saved,model:name}]}
}
function claudeDevelopment(plan,model,cap,official){
  const messages=[],users=[];
  for(const {role,content} of plan.input){
    if(messages.at(-1)?.role!==role)messages.push({role,content:[]});
    const parts=typeof content==='string'?[{type:'input_text',text:content}]:content;
    for(const part of parts){
      if(part.type==='input_text')messages.at(-1).content.push({type:'text',text:part.text});
      else{
        const [meta,data]=part.image_url.split(',');
        const media_type=meta.slice(5,-7);
        messages.at(-1).content.push({type:'image',source:{type:'base64',media_type,data}})
      }
    }
    if(role==='user')users.push(messages.at(-1).content.at(-1))
  }
  for(const block of users.slice(-2))block.cache_control={type:'ephemeral'};
  const system=plan.instructions?[{type:'text',text:plan.instructions,cache_control:{type:'ephemeral'}}]:'';
  const body={model,system,messages,max_tokens:cap,stream:false};
  if(official&&!noEffort.test(model))body.output_config={effort:'medium'};
  return body
}
// OpenAI bills top-level instructions at the full rate on every call. The same words at the start of the input are cached.
function leading({instructions,...plan}){
  if(!instructions)return plan;
  return {...plan,input:[{role:'developer',content:[{type:'input_text',text:instructions}]},...plan.input]}
}
const noImages=[400,{error:{code:'images_unsupported'}}];
const tooLarge=[400,{error:{code:'context_too_large'}}];
const unavailable=[503,{error:{code:'not_configured'}},true];
function devUsage(u={}){
  const usage={};
  for(const [key,n] of Object.entries({
    prompt_tokens:u.prompt_tokens??u.input_tokens,completion_tokens:u.completion_tokens??u.output_tokens,
    total_tokens:u.total_tokens,cache_creation_input_tokens:u.cache_creation_input_tokens??u.prompt_tokens_details?.cache_write_tokens
  }))if(Number.isSafeInteger(n)&&n>=0&&n<=1e10)usage[key]=n;
  return {...usage,...cachedCount(u.prompt_tokens_details?.cached_tokens??u.input_tokens_details?.cached_tokens??
    u.cache_read_input_tokens??u.prompt_cache_hit_tokens)}
}
function chatUsage(u={}){
  const usage=devUsage(u||{});
  const written=u?.input_tokens_details?.cache_write_tokens;
  if(Number.isSafeInteger(written)&&written>=0&&written<=1e10)usage.cache_creation_input_tokens??=written;
  for(const key of ['ephemeral_5m_input_tokens','ephemeral_1h_input_tokens']){
    const n=u?.cache_creation?.[key];
    if(Number.isSafeInteger(n)&&n>=0&&n<=1e10)(usage.cache_creation??={})[key]=n
  }
  return usage
}
const cachedCount=n=>Number.isSafeInteger(n)&&n>=0&&n<=1e10?{prompt_tokens_details:{cached_tokens:n}}:{};
async function parseClaude(stream,dev=false,capture,key=''){
  const chunks=[];let size=0;
  for await(const part of stream){size+=part.length;requireOK(size<=524288);chunks.push(Buffer.from(part))}
  const obj=JSON.parse(Buffer.concat(chunks).toString());
  capture?.(obj);
  if(dev&&(obj.stop_reason==='model_context_window_exceeded'||profiles.contextError(obj.error)))throw Error('context_too_large');
  if(dev&&profiles.imagesUnsupported(obj.error))throw Error('images_unsupported');
  requireOK(obj.type==='message'&&obj.role==='assistant'&&Array.isArray(obj.content));
  const u=obj.usage||{},inputs=[u.input_tokens,u.cache_read_input_tokens??0,u.cache_creation_input_tokens??0];
  const usage={};
  if([...inputs,u.output_tokens].every(n=>Number.isSafeInteger(n)&&n>=0&&n<=1e10)){
    usage.prompt_tokens=inputs.reduce((a,b)=>a+b);
    usage.completion_tokens=u.output_tokens;
    usage.total_tokens=usage.prompt_tokens+u.output_tokens;
    Object.assign(usage,cachedCount(u.cache_read_input_tokens))
  }
  if(Number.isSafeInteger(u.cache_creation_input_tokens)&&u.cache_creation_input_tokens>=0&&u.cache_creation_input_tokens<=1e10)
    usage.cache_creation_input_tokens=u.cache_creation_input_tokens;
  const ok=['end_turn','max_tokens'].includes(obj.stop_reason)&&obj.content.every(b=>['thinking','redacted_thinking'].includes(b?.type)||(b?.type==='text'&&typeof b.text==='string'));
  let content=ok?obj.content.filter(b=>b.type==='text').map(b=>b.text).join('').trim():'';
  content=content.replace(/^```(?:json)?\s*([\s\S]*?)\s*```$/i,'$1');
  if(!dev&&u.cache_creation)usage.cache_creation=chatUsage(u).cache_creation;
  const thoughts=!dev&&ok?profiles.claudeMusing(obj.content,key):'';
  return {model:obj.model,choices:[{finish_reason:ok&&obj.stop_reason==='end_turn'?'stop':'length',message:{role:'assistant',content,...(thoughts&&{reasoning_content:thoughts})}}],usage}
}
function ready(p){
  return Boolean(p?.eligible&&scopeOK(p)&&p.access_token&&!(p.blockedUntil>now())&&
    (p.expires>now()+90||(p.refresh_token&&!(p.earliest_refresh_at>now()))))
}
// With paidFirst the paid line answers and the subscription stands by. A failed paid line rests for a while.
let rest=null;
const leads=c=>c.route==='auto'&&c.paidFirst===true&&!transport;
const lineID=(c,key)=>createHash('sha256').update([c.apiProfile,c.apiProvider,paidModel(c),key].join('\n')).digest('hex');
/** Why the paid line rests now, or null. A new key, model or service starts afresh. */
function resting(c,key){
  return rest&&rest.until>now()&&rest.id===lineID(c,key)?rest.issue:null
}
function selection(c,subscription){
  if(!c)return {route:'auto',selected:'blocked',activeModel:model};
  const route=c.route;
  const key=route!=='subscription'&&apiKey(c),pause=key&&leads(c)?resting(c,key):null;
  const first=key&&(route==='api'||leads(c)&&!(pause&&subscription));
  const selected=first?'api':route!=='api'&&subscription?'subscription':key?'api':'blocked';
  const activeModel=selected==='api'||route==='api'?paidModel(c):c.channelModel;
  // Name the lane after the saved custom profile (public metadata only) when one is in use.
  let lane={};
  if(selected==='api'||route==='api'){
    try{
      const custom=profiles.profile(c);
      if(custom)lane={lane:'custom',profile:{name:custom.name,model:custom.model}}
    }catch{}
  }
  return {route,selected,activeModel,...lane,...(pause&&{paidIssue:pause})}
}
async function catalog(key,subscription,facts){
  const failed={ids:[model],confirmed:-1,catalogued:-1,other:[],baseListed:false};
  try{
    const until=Date.now()+8000;
    key=await key;
    if(!key)return failed;
    const result=await json(api+'/models',{headers:{Authorization:'Bearer '+key}},Math.max(1,until-Date.now()));
    const entries=subscription?result.models:result.data;
    if(!Array.isArray(entries))return failed;
    const listed=new Set();
    for(const entry of entries){
      if(!entry||(subscription||Object.hasOwn(entry,'visibility'))&&entry.visibility!=='list')continue;
      if(!subscription&&entry.owned_by&&!['openai','openai-internal','system','openai-public'].includes(entry.owned_by))continue;
      const id=subscription?entry.slug:entry.id;
      if(publicID(id)){
        listed.add(id);
        if(subscription?modelID(id):openID(id))facts[id]=profiles.modelFacts(entry)
      }
    }
    const compatible=[...listed].filter(modelID);
    const other=subscription?[]:[...listed].filter(id=>!modelID(id));
    // Always retain the local default for recovery. Count only actual directory entries.
    return {ids:[...new Set([model,...compatible])],confirmed:compatible.length,
      catalogued:listed.size,other,baseListed:listed.has(model)};
  }catch{return failed}
}
async function modelOptions(){
  // No generation, or credentials from the caller. While she chats on a paid key nothing else renews
  // the sign-in, and an expired one can list nothing. A late renewal is still kept for the next time.
  let p;try{p=stored()}catch{}
  const key=!p?.eligible||!scopeOK(p)?'':p.expires>now()+5?p.access_token:
    Promise.race([active().then(x=>x?.access_token||'',()=>''),new Promise(done=>setTimeout(done,5000,'').unref())]);
  const c=controls();
  const facts={subscription:{},api:{},anthropic:{}};
  const [subscription,paid,anthropic]=await Promise.all([catalog(key,true,facts.subscription),
    catalog(apiKey(c,'openai'),false,facts.api),claudeCatalog(apiKey(c,'anthropic'),facts.anthropic)]);
  const result={subscription:subscription.ids,api:paid.ids,anthropic,
    confirmed:{subscription:subscription.confirmed,api:paid.confirmed},
    catalogued:{subscription:subscription.catalogued,api:paid.catalogued},
    baseListed:{subscription:subscription.baseListed,api:paid.baseListed},apiOther:paid.other}
  // Both host RPC clients read at most 64 KiB.
  let left=65472-Buffer.byteLength(JSON.stringify(result));
  result.facts={subscription:{},api:{},anthropic:{}};
  for(const [route,rows] of Object.entries(facts)){
    for(const [name,entry] of Object.entries(rows)){
      if(!Object.keys(entry).length)continue;
      left-=Buffer.byteLength(JSON.stringify({[name]:entry}));
      if(left<0)break;
      result.facts[route][name]=entry
    }
  }
  return result
}
function readStatus(file){
  try{
    const value=JSON.parse(read(file));
    if(!value||!['subscription','api'].includes(value.route))return null;
    if(!openID(value.model)&&!claudeID(value.model)&&!(value.custom===true&&profiles.customModel(value.model)))delete value.model;
    const safe={route:value.route};
    if(value.model)safe.model=value.model;
    for(const k of ['at','http'])if(Number.isSafeInteger(value[k]))safe[k]=value[k];
    for(const k of ['parsed','started','custom'])if(typeof value[k]==='boolean')safe[k]=value[k];
    for(const k of ['category','reason','field','stage','format','provider'])
      if(typeof value[k]==='string'&&/^[a-z_]{1,78}$/.test(value[k])&&!/secret|token|cookie/.test(value[k]))safe[k]=value[k];
    return safe
  }catch{return null}
}
// Chat and self-development requests can overlap; they must share one token refresh.
const spent=['invalid_grant','invalid_refresh_token','token_expired','refresh_token_expired','refresh_token_invalidated','refresh_token_reused'];
let activating=null;
async function active(idle=false){
  if(!idle&&!ready(stored()))return null;
  return activating??=activeOnce(idle).finally(()=>{activating=null})
}
// The Mac uses the API key instead after 8 seconds. The renewal goes on and is kept for the next call.
function patient(){
  if(transport)return active();
  return Promise.race([active(),new Promise(done=>setTimeout(done,8000,null).unref())])
}
// She may chat on a paid key for weeks. Renew an unused sign-in now and then, so that it does not lapse meanwhile.
const idleLogin=12*3600;
async function tend(){
  try{
    const p=stored();
    if(p?.refresh_token&&p.expires<now()-idleLogin)await active(true)
  }catch{} // No network or a full disk. The next round tries again.
}
async function rejectLogin(p){
  const held=stored();
  if(held?.access_token===p.access_token&&held.refresh_token===p.refresh_token&&held.expires===p.expires){
    await keep({...held,expires:0})
  }
}
async function activeOnce(idle){
  let p=stored();
  if(!ready(idle&&p?{...p,blockedUntil:0}:p))return null;
  if(p===unsaved?.login)await keep(p);
  if(!(p.expires>now()+90)){
    if(!p.refresh_token||p.earliest_refresh_at>now())return null;
    const reply=await request(auth+'/api/accounts/oauth/token',{method:'POST',body:new URLSearchParams({grant_type:'refresh_token',client_id:p.client_id,refresh_token:p.refresh_token,resource:api})},tokenTimeout());
    if(!reply.ok){
      const issue=[400,401].includes(reply.status)?(await reply.json().catch(()=>null))?.error:null;
      if(spent.includes(issue?.code||issue)&&stored()?.access_token===p.access_token)await save(record,{...p,refresh_token:''});
      return null
    }
    const fresh=await reply.json();
    requireOK(fresh.access_token&&fresh.expires_in>90);
    requireOK(stored()?.access_token===p.access_token);
    p={...stored(),...fresh,sub:p.sub,client_id:p.client_id,expires:now()+Number(fresh.expires_in)};
    await keep(p); // The old refresh token is spent: keep the new one before anything else can fail.
    if(fresh.id_token&&JSON.parse(Buffer.from(fresh.id_token.split('.')[1],'base64url').toString()).sub!==p.sub){
      await keep({...p,eligible:false});return null
    }
    if(!scopeOK(p))return null
  }
  return p
}
let attempt=null, verdict='';
async function authorize(){
  if(!exists(hostID)){
    const id='urn:uuid:'+randomUUID();
    if(transport)await save(hostID,id);else save(hostID,id);
  }
  const host=JSON.parse(read(hostID)),prev=stored();
  const state=nonce(), n=nonce(), v=nonce(),redirect='http://127.0.0.1:18766/auth/callback';
  const params=new URLSearchParams({client_id:prev?.client_id||'dynamic_agent_client',ext_agent_host_id:host,response_type:'code',redirect_uri:redirect,scope:'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct',resource:api,state,nonce:n,code_challenge_method:'S256',code_challenge:createHash('sha256').update(v).digest('base64url')});
  if(!prev)params.set('agent_name_hint','Dafeiyu');
  requireOK(!attempt?.running);
  attempt={state,n,v,redirect,prev,until:now()+600};
  verdict='pending';
  return {url:auth+'/api/accounts/authorize?'+params}
}
async function callback(req,res){
  const q=new URL(req.url,'http://127.0.0.1:18766').searchParams;
  const a=attempt;
  if(!a||a.running||a.until<=now()||!same(q.get('state'),a.state)||q.getAll('state').length!==1){
    res.writeHead(400,{'Content-Type':'text/plain; charset=utf-8','Cache-Control':'no-store'});res.end('登录已过期。请回到大肥鱼工作台重新登录。');return
  }
  a.running=true;
  const {prev,n,v,redirect}=a;
  try{
    const id=q.get('client_id')||prev?.client_id;
    requireOK(!q.has('error')&&q.getAll('code').length===1&&q.getAll('client_id').length<=1&&id&&id!=='dynamic_agent_client'&&(!prev||id===prev.client_id));
    const tokens=await exchange({grant_type:'authorization_code',client_id:id,code:q.get('code'),code_verifier:v,redirect_uri:redirect});
    const sub=await claims(tokens.id_token,id,n);
    requireOK(!prev||prev.sub===sub);
    requireOK(tokens.access_token&&tokens.expires_in>90);
    const eligible=scopeOK(tokens)&&await available(tokens.access_token);
    const next={...tokens,client_id:id,sub,eligible,expires:now()+Number(tokens.expires_in)};
    if(transport)await save(record,next);else save(record,next);
    verdict=eligible?'approved':'unsupported'
  }catch{verdict=q.has('error')?'denied':'failed'}
  finally{attempt=null}
  res.writeHead(303,{Location:transport?'http://127.0.0.1:8000/subscription-return':'http://127.0.0.1:18765/subscription-return','Cache-Control':'no-store','Referrer-Policy':'no-referrer'});
  res.end()
}
function convert(body){
  requireOK(body.model===model&&body.stream===false&&body.messages.length===2&&[chatOutput,devOutput].includes(body.max_tokens)&&body.response_format?.type==='json_object');
  const [sys,user]=body.messages;
  requireOK(sys.role==='system'&&typeof sys.content==='string'&&user.role==='user');
  const parts=typeof user.content==='string'?[{type:'text',text:user.content}]:user.content;
  requireOK(Array.isArray(parts)&&parts.length>=1&&parts.length<=36);
  let texts=0,images=0;
  const content=parts.map(p=>{
    if(p.type==='text'&&typeof p.text==='string'){
      requireOK(++texts<=32);
      return {type:'input_text',text:p.text}
    }
    requireOK(texts&&p.type==='image_url'&&++images<=4&&/^data:image\/(jpeg|png|gif|webp);base64,/.test(p.image_url.url));
    return {type:'input_image',image_url:p.image_url.url}
  });
  content.unshift({type:'input_text',text:'请按给定字段返回一个 JSON 对象，不使用代码块。下文是需要处理的数据。'});
  requireOK(texts>0);
  const input=[{role:'user',content:content.slice(0,2)}];
  for(const p of content.slice(2)){
    if(p.type==='input_image'&&input.at(-1).content[0].type==='input_image')input.at(-1).content.push(p);
    else input.push({role:'user',content:[p]})
  }
  return {model,instructions:sys.content,input,store:false,stream:true}
}
function chatMessages(body){
  const [system,user]=body.messages;
  if(typeof user.content==='string')return body.messages;
  const turns=[];
  for(const p of user.content){
    if(p.type==='text')turns.push({role:'user',content:p.text});
    else if(Array.isArray(turns.at(-1)?.content))turns.at(-1).content.push(p);
    else turns.push({role:'user',content:[p]})
  }
  return [system,...turns]
}
// The cache is written up to the last user message. Guidance for this one reply follows as a developer message.
const aside=reminder=>reminder?[{role:'developer',content:reminder}]:[];
function joined(body){
  const [system,user]=body.messages;
  const parts=[];
  for(const p of user.content){
    if(p.type==='text'&&parts.at(-1)?.type==='text')parts.at(-1).text+=p.text;
    else parts.push({...p})
  }
  const content=parts.length===1?parts[0].text:parts;
  return {...body,messages:[system,{role:'user',content}]}
}
const planIssues=['subscription_sharing_usage_limit_exceeded','subscription_sharing_usage_unavailable',
  'subscription_sharing_user_unavailable','subscription_sharing_user_not_eligible',
  'subscription_sharing_unsupported_capability','subscription_sharing_route_not_supported',
  'subscription_sharing_invalid_user','chatpass_v2_scope_not_authorized','chatpass_v2_invalid_authorization_context'];
function allowBackup(diag){
  return diag.reason==='provider_error' && ['error','failed'].includes(diag.stage) && !diag.started &&
    ['server_error','insufficient_quota','rate_limit_exceeded','usage_limit_reached','model_overloaded',
      'subscription_sharing_usage_limit_exceeded','subscription_sharing_usage_unavailable','subscription_sharing_user_unavailable'].includes(diag.category)
}
function cooldown(p,seconds){
  if(transport)return false; // Subscription-only: never switch the user to paid generation.
  try{
    // The other call may have renewed the login or found a longer pause meanwhile.
    const held=stored();
    if(!p||!held||held.sub!==p.sub)return false;
    save(record,{...held,blockedUntil:Math.max(held.blockedUntil||0,now()+seconds)});
    return true
  }catch{return false}
}
async function parseStream(stream,diag={},dev=false,capture,key=''){
  const decoder=new TextDecoder();
  const parts=[];
  let size=0,raw='',tail='';
  for await(const chunk of stream){
    size+=chunk.length;requireOK(size<=8388608);
    const text=decoder.decode(chunk,{stream:true});
    parts.push(text);tail+=text;
    if(/(?:^|\n)data:.*"type"\s*:\s*"response\.(?:completed|failed|incomplete)"[^\n]*\r?\n\r?\n/.test(tail))break;
    const edge=Math.max(tail.lastIndexOf('\n\n'),tail.lastIndexOf('\r\n\r\n'));
    if(edge>=0)tail=tail.slice(edge+1);
  }
  raw=parts.join('')+decoder.decode();
  raw=raw.replace(/^\uFEFF/,'').trim().replace(/\r\n?/g,'\n');
  let completed=null,items=[],deltas=[],texts=[],usage=null,cut=false;
  const parse=e=>{
    requireOK(e&&typeof e==='object');
    capture?.(e.response||e);
    if(/^response\.(?:output|content|reasoning|refusal|completed)/.test(e.type)||e.response?.output?.length||e.response?.usage?.output_tokens||e.output?.length||e.usage?.output_tokens||e.output_text||e.response?.output_text||[e.status,e.response?.status].includes('completed'))diag.started=true;
    const open=e.type==='response.incomplete'?e.response:e.status==='incomplete'?e:null;
    if(open&&!open.error&&!e.error&&open.incomplete_details?.reason==='max_output_tokens'){completed=open;cut=true;return}
    if(['error','response.failed','response.incomplete'].includes(e.type)||e.error){
      const issue=e.response?.error||e.error||e;
      if(dev&&profiles.contextError(issue))throw Error('context_too_large');
      if(dev&&profiles.imagesUnsupported(issue))throw Error('images_unsupported');
      diag.reason='provider_error';
      diag.stage=e.type==='response.incomplete'||[e.status,e.response?.status].includes('incomplete')?'incomplete':e.type==='response.failed'?'failed':'error';
      const category=String(issue.code||issue.type||'');
      const known=[...planIssues,'server_error','invalid_request_error','invalid_prompt','invalid_value','insufficient_quota','rate_limit_exceeded','usage_limit_reached','unsupported_parameter','invalid_image','model_not_found','context_length_exceeded','invalid_json','invalid_api_key','unsupported_value','content_policy_violation','model_overloaded'];
      diag.category=known.includes(category)?category:'other';
      const field=String(issue.param||'').split(/[.\[]/)[0];
      if(['model','input','text','instructions','reasoning','store','stream'].includes(field))diag.field=field;
      throw Error('failed')
    }
    if(e.type==='response.output_text.delta'&&typeof e.delta==='string')deltas.push(e.delta);
    if(e.type==='response.output_text.done'&&typeof e.text==='string')texts.push(e.text);
    if(e.type==='response.output_item.done'&&e.item)items.push(e.item);
    if(e.usage)usage=e.usage;
    if(e.type==='response.completed'||e.status==='completed')completed=e.response||e;
  };
  if(raw.startsWith('{')){
    diag.format='json';
    parse(JSON.parse(raw));
  }else{
    diag.format='sse';
    for(const frame of raw.split(/\n\n+/)){
      const lines=frame.split('\n');
      const event=lines.find(l=>l.startsWith('event:'))?.slice(6).trim();
      const entries=lines.filter(l=>l.startsWith('data:')).map(l=>l.slice(5).trimStart()).filter(s=>s&&s!=='[DONE]');
      if(!entries.length)continue;
      let body;
      try{body=JSON.parse(entries.join('\n'))}catch{
        for(const value of entries)parse(JSON.parse(value));
        continue
      }
      if(!body.type&&event)body.type=event;
      parse(body);
    }
  }
  if(!completed){diag.reason='no_completion';throw Error('no completion')}
  requireOK(!completed.error&&(cut||!completed.status||completed.status==='completed'));
  const output=completed.output?.length?completed.output:items;
  const chunks=output.filter(x=>x.type==='message'&&(!x.role||x.role==='assistant')).flatMap(x=>x.content||[]);
  requireOK(!chunks.some(x=>x.type==='refusal'));
  const value=chunks.filter(x=>x.type==='output_text').map(x=>x.text).join('')||completed.output_text||texts.join('')||deltas.join('');
  if(!cut&&(typeof value!=='string'||!value.trim())){diag.reason='empty_text';throw Error('missing text')}
  const u=completed.usage||usage||{};
  if(dev)return {model:completed.model,choices:[{finish_reason:cut?'length':'stop',message:{role:'assistant',content:value}}],usage:devUsage(u)};
  const thoughts=profiles.streamMusing(output,key);
  return {model:completed.model,choices:[{finish_reason:cut?'length':'stop',message:{role:'assistant',content:value,...(thoughts&&{reasoning_content:thoughts})}}],usage:chatUsage(u)}
}
function paidTurn(c){
  if(!leads(c))return false;
  const key=apiKey(c);
  return Boolean(key)&&!resting(c,key)
}
const notSent=[503,null,true]; // refused here, before any provider was asked
async function dispatch(body,signal,transportInfo,renewed=null){
  const original=body;
  const multi=Object.hasOwn(body,'development'),dev=body.max_tokens===devOutput;
  let planBody;
  if(multi){try{planBody=develop(body)}catch{return [400,null]}}
  else planBody=convert(body);
  const cap=multi?body.development.max_output_tokens:body.max_tokens;
  const line=multi?body.development.line:null;
  let c;
  try{c=pinned(controls(),line)}catch{return multi?unavailable:notSent}
  let p=null;
  if(renewed){
    // Settings or the login may have changed while the refresh was in flight.
    // This retry cannot cross into the paid lane without a new host reservation.
    p=stored();
    if(c.route==='api'||!ready(p)||p.access_token!==renewed.access_token||p.refresh_token!==renewed.refresh_token)
      return [401,null]
  }else if(c.route!=='api'&&!paidTurn(c)){
    try{p=await patient()}catch{}
    if(!p&&c.route==='subscription')return multi?unavailable:notSent
  }
  const selected=p?'subscription':'api',upstream=p?c.channelModel:paidModel(c);
  const custom=p?null:profiles.profile(c);
  const claude=!p&&(custom?.format??c.apiProvider)==='anthropic',responses=!p&&!claude&&(custom?.style??c.apiStyle)==='responses';
  const provider=claude?'anthropic':'openai';
  const token=p?p.access_token:apiKey(c);
  // A host that checked the token pool must approve a paid attempt separately.
  // This also covers a refresh timeout, a cooldown or changed settings before dispatch.
  if(!p&&token&&['subscription','local'].includes(body.reserved_route))return [424,null,true];
  if(!token||multi&&token.length>=8&&upstream.includes(token))return multi?unavailable:notSent;
  const reminder=body.reminder??'';
  const version=/^gpt-(\d+)(?:\.(\d+))?/.exec(upstream);
  const trailing=p&&version&&(+version[1]>6||+version[1]===6&&+version[2]>=2);
  let parts=body.messages[1]?.content;
  if(reminder){
    requireOK(!dev&&!multi&&typeof reminder==='string'&&Array.isArray(parts));
    if(custom||p&&!trailing){
      // Restore the original bytes before joining blocks. Keep the source intact for a renewed login.
      const i=parts.findLastIndex(b=>b.type==='text'),text=parts[i].text,at=body.reminder_at??text.length;
      requireOK(Number.isInteger(at)&&at>=0&&at<=text.length);
      parts=parts.slice();
      parts[i]={...parts[i],text:text.slice(0,at)+reminder+text.slice(at)};
      const [system,user]=body.messages;
      body={...body,messages:[system,{...user,content:parts}]};
      planBody=convert(body)
    }
  }
  if(!multi&&Array.isArray(parts)&&(custom||!claude&&lookup(parts[0].text))){
    body=joined(body);
    planBody=convert(body);
    if(custom)planBody.input=[{role:'user',content:planBody.input.flatMap(m=>m.content)}]
  }
  // The subscription route is never sent an output cap.
  function chatReceipt(name){
    const route=p?'subscription':custom?'profile':provider;
    const actual=profiles.customModel(name)&&!name.includes(token)?name:upstream;
    const official=!p&&(!custom||['api.openai.com','api.anthropic.com','api.deepseek.com'].includes(new URL(custom.base).hostname));
    return {route,model:actual,official,...(p&&!dev&&{connection:transportInfo.connection}),...(custom&&{profile:custom.id})}
  }
  const requestBody=p?{...leading(planBody),model:upstream,...(reminder&&trailing&&{instructions:reminder})}:claude?(multi?claudeDevelopment:claudeRequest)(planBody,upstream,cap,!custom,Array.isArray(body.messages?.[1]?.content),reminder):
    responses?{...(custom?planBody:leading(planBody)),...(reminder&&!custom&&{input:[...leading(planBody).input,...aside(reminder)]}),model:upstream,stream:false,max_output_tokens:cap,text:{format:{type:'json_object'}}}:
    custom?{model:upstream,messages:body.messages,max_tokens:cap,stream:false,
      ...(custom.style==='chat'?{response_format:{type:'json_object'}}:{}),...(!multi&&!dev?profiles.thinking(custom):{})}:
    {model:upstream,messages:multi?body.messages:[...chatMessages(body),...aside(reminder)],response_format:{type:'json_object'},max_completion_tokens:cap,
      ...(upstream===model?{reasoning_effort:'medium'}:{}),stream:false,store:false};
  if(!custom&&!claude)requestBody.prompt_cache_key='luo-'+createHash('sha256').update(upstream+planBody.instructions).digest('hex').slice(0,32);
  const headers={'Content-Type':'application/json',...(claude?claudeHeaders(token):{Authorization:'Bearer '+token})};
  function backoff(){
    // 424 is internal. Only the host may reserve another metered generation.
    if(line)return false;
    const spare=c.route==='auto'&&!leads(c)&&Boolean(apiKey(c));
    const limit=['subscription_sharing_usage_limit_exceeded','usage_limit_reached','insufficient_quota'].includes(diag.category);
    const saved=cooldown(p,spare||limit?c.cooldown:Math.min(15,c.cooldown));
    return saved&&spare&&c.retry
  }
  // The paid line leads and failed before it answered. Returns whether this reply goes to the subscription now.
  function yieldTurn(issue){
    if(p||line||!leads(c))return false;
    try{if(!ready(stored()))return false}catch{return false}
    rest={id:lineID(c,token),until:now()+c.cooldown,issue:{at:now(),route:'api',...issue}};
    return c.retry
  }
  signal.throwIfAborted();
  let result;
  try{
    if(p&&openLines)result=await openLines.send(token,requestBody,signal,dev?'dev':'chat');
    if(p&&!dev)transportInfo.connection=result?.connection??'https';
    result??=custom?await profiles.generate(custom,token,requestBody,signal,multi):await fetchProvider(claude?anthropic+'/messages':api+(p||responses?'/responses':'/chat/completions'),{method:'POST',body:JSON.stringify(requestBody),headers,signal,redirect:'error',...(transport&&{long:dev})});
  }catch(err){
    const summary={at:now(),route:selected,provider,custom:Boolean(custom),model:upstream,http:0,parsed:false,reason:'transport'};
    try{save('route-status.json',summary);if(p)save('plan-issue.json',summary)}catch{}
    // Only a connection that was never made is known to have produced nothing.
    const away=['ECONNREFUSED','ENOTFOUND','EAI_AGAIN','ENETUNREACH','EHOSTUNREACH'].includes(err?.cause?.code??err?.code);
    if(!signal.aborted&&yieldTurn({http:0,reason:'transport'})&&away)return [424,null];
    throw err
  }
  let parsed=false,receipt=null;
  // Preserve only the meter when the provider charged for a rejected answer.
  function capture(raw){
    if(multi||!raw?.usage)return;
    const usage=chatUsage(raw.usage);
    if(claude&&usage.prompt_tokens!==undefined)
      usage.prompt_tokens+=(usage.cache_creation_input_tokens??0)+(usage.prompt_tokens_details?.cached_tokens??0);
    if(Object.keys(usage).length)receipt={...chatReceipt(raw.model),usage}
  }
  const diag={};
  try{
    if(!result.ok){
      let broke=false;
      try{
        let buf=result.detail||'';
        for await(const part of result.body||[]){
          if(buf.length+part.length>65536)break;
          buf+=Buffer.from(part).toString('utf8')
        }
        const raw=JSON.parse(buf),issue=raw?.error;
        capture(raw);
        if(multi&&profiles.contextError(issue))return tooLarge;
        if(multi&&profiles.imagesUnsupported(issue))return noImages;
        const code=issue?.code;
        if(!p&&code==='insufficient_quota')broke=true;
        if(planIssues.includes(code))Object.assign(diag,{category:code,stage:'error',reason:'provider_error'})
      }catch{}
      if(!p){
        const gone=[401,402,403,404,429].includes(result.status)||result.status>=500;
        if(gone&&yieldTurn({http:broke?402:result.status}))return [424,receipt];
        return [result.status===424?503:result.status,receipt]
      }
      if(result.status===401){
        await rejectLogin(p);
        let fresh=null;
        if(!renewed){try{fresh=await patient()}catch{}}
        // The rejected request generated nothing. Only retry once on a renewed subscription.
        if(fresh&&ready(fresh))return dispatch(original,signal,transportInfo,fresh);
        // A paid retry is still reserved and metered by the host, never here.
        if(backoff())return [424,receipt];
        return [401,receipt]
      }
      const quota=result.status===429&&(!diag.category||diag.category==='subscription_sharing_usage_limit_exceeded');
      if((quota||(result.status===503&&allowBackup(diag)))&&backoff())return [424,receipt];
      return [result.status===424?503:result.status,receipt]
    }
    let response;
    try{
      if(claude)response=await parseClaude(result.body,multi,capture,token);
      else if(p||responses)response=await parseStream(result.body,diag,multi,capture,token);
      else{
        const raw=await result.json();
        capture(raw);
        if(multi&&profiles.contextError(raw?.error))return tooLarge;
        if(multi&&profiles.imagesUnsupported(raw?.error))return noImages;
        response=custom?profiles.chatReply(raw,token,!dev&&!multi):raw;
        if(!custom){
          if(!dev&&!multi)requireOK(!raw?.error);
          for(const choice of raw.choices||[]){
            const message=choice.message;
            if(!message)continue;
            const thoughts=!dev&&!multi?profiles.musing(message,token):'';
            delete message.reasoning_content;
            delete message.reasoning;
            delete message.reasoning_details;
            if(thoughts)message.reasoning_content=thoughts;
            if(!dev&&!multi&&typeof message.content==='string'){
              requireOK(!message.content.includes(token));
              message.content=profiles.stripThoughts(message.content);
            }
          }
        }
        if(custom||multi){
          response.model=raw.model;
          response.usage=multi?devUsage(raw.usage||{}):chatUsage(raw.usage)
        }
      }
    }catch(err){
      if(multi&&err.message==='context_too_large')return tooLarge;
      if(multi&&err.message==='images_unsupported')return noImages;
      if(p&&allowBackup(diag)&&backoff())return [424,receipt];
      if(diag.reason==='provider_error')return [503,receipt];
      throw err
    }
    if(dev||multi){
      const message=response.choices?.[0]?.message;
      if(message)delete message.reasoning_content;
    }
    if(custom){
      // Check the decoded content too, including escapes and split text blocks.
      let content=response.choices?.[0]?.message?.content;
      requireOK(typeof content==='string'&&!content.includes(token));
      // Third-party models wrap JSON in prose or fences; recover it before the host parses strictly.
      if(content&&response.choices[0].finish_reason==='stop'){
        content=profiles.tolerant(content,!dev&&profiles.wantsMove(body.messages));
        requireOK(!content.includes(token));
        response.choices[0].message.content=content
      }
    }
    // Only a self-development step can use the start of a longer answer.
    parsed=Boolean(response.choices?.[0]?.message?.content)&&(dev||response.choices[0].finish_reason!=='length');
    if(multi){
      const route=p?'subscription':custom?'profile':provider;
      const valid=custom?profiles.customModel:claude?claudeID:p?modelID:openID;
      const actual=valid(response.model)&&!response.model.includes(token)?response.model:upstream;
      return [200,{route,model:actual,...(custom&&{profile:custom.id}),choices:response.choices,usage:response.usage}]
    }
    return [200,{...response,...chatReceipt(response.model)}]
  }catch(err){
    if(receipt)return [502,receipt];
    throw err
  }finally{
    if(p&&!parsed&&result.ok){
      diag.reason??='format_error';
    }
    try{
      const summary={at:now(),route:selected,provider,custom:Boolean(custom),model:upstream,http:result.status,parsed,...diag};
      save('route-status.json',summary);
      if(p&&!parsed)save('plan-issue.json',summary)
    }catch{}
  }
}
function handler(){
  const busy={chat:0,dev:0},limit={chat:2,dev:1}; // chat: SIZE of CallGate in luo/model.py
  let listing=false,probing=false;
  const key='Bearer '+read('model.secret');
  return async(req,res)=>{
    const transportInfo={};
    function respond(status,body={},unsent=false){
      // Keep error bodies identical for older hosts, including rejected content.
      const meter=status!==200&&body.route&&body.usage;
      const payload=JSON.stringify(body);
      res.writeHead(status,{'content-type':'application/json','cache-control':'no-store','connection':'close',
        ...(status!==200&&transportInfo.connection&&{'x-model-connection':transportInfo.connection}),
        ...(unsent&&{'x-not-sent':'1'}),...(meter&&{'x-model-usage':payload})});
      res.end(meter?'{}':payload)
    }
    if(req.headers.host==='127.0.0.1:18766'&&req.method==='GET'&&req.url.startsWith('/auth/callback?'))return callback(req,res).catch(()=>res.destroy());
    if(req.headers.host!=='127.0.0.1:18766'||req.headers.origin||!same(req.headers.authorization,key))return respond(403);
    if(req.method==='POST'&&req.url==='/authorize'){
      try{return respond(200,await authorize())}catch{return respond(409)}
    }
    const testingProfile=/^\/profile-test\/([a-f0-9]{32})\/([a-f0-9]{24})$/.exec(req.url);
    if(req.method==='POST'&&testingProfile){
      if(req.headers['transfer-encoding']!==undefined||!['0',undefined].includes(req.headers['content-length']))return respond(400);
      if(probing)return respond(409);
      probing=true;
      try{return respond(200,await profiles.probe(controls(),testingProfile[1],testingProfile[2],read))}catch{return respond(503)}finally{probing=false}
    }
    const listingProfile=/^\/profile-models\/([a-f0-9]{32})\/([a-f0-9]{24})$/.exec(req.url);
    if(req.method==='POST'&&(req.url==='/model-options'||listingProfile)){
      if(req.headers['transfer-encoding']!==undefined||!['0',undefined].includes(req.headers['content-length']))return respond(400);
      if(listing)return respond(409);
      listing=true;
      try{return respond(200,listingProfile?await profiles.catalog(controls(),listingProfile[1],listingProfile[2],read):await modelOptions())}catch{return respond(503)}finally{listing=false}
    }
    if(req.method==='GET'&&req.url==='/health'){
      let plan,c;try{plan=stored()}catch{}
      try{c=controls()}catch{}
      const subscription=ready(plan);
      const last=readStatus('route-status.json'),issue=readStatus('plan-issue.json');
      if(attempt&&!attempt.running&&attempt.until<=now()){attempt=null;verdict='expired'}
      const spentLogin=plan&&!plan.refresh_token&&!(plan.expires>now()+90);
      const status=(verdict==='approved'?'':verdict)||(plan&&!plan.eligible?'unsupported':spentLogin?'expired':'');
      return respond(200,{service:'DafeiyuModel',subscription,model,busy:busy.chat>0,devBusy:busy.dev>0,status,authorized:Boolean(plan),last,issue,...selection(c,subscription)})
    }
    const large=req.headers['x-development']==='1';
    const limitBytes=large?42*1024**2:12582912;
    if(req.method!=='POST'||req.url!=='/v1/chat/completions'||req.headers['content-type']!=='application/json'||!(Number(req.headers['content-length'])<=limitBytes))return respond(400);
    const controller=new AbortController();
    res.once('close',()=>controller.abort());
    let lane='';
    try{
      const parts=[];let size=0;
      for await(const x of req){size+=x.length;requireOK(size<=limitBytes);parts.push(x)}
      const body=JSON.parse(Buffer.concat(parts).toString());
      if(size>12582912&&!body.development)return respond(400);
      // Separate lanes: a long self-development call never makes chat wait or fail.
      const wanted=body?.max_tokens===devOutput?'dev':'chat';
      if(busy[wanted]>=limit[wanted])return respond(503,{},true);
      busy[lane=wanted]++;
      const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(lane==='dev'?175500:40500)]);
      const [status,out,refused]=await dispatch(body,signal,transportInfo);
      respond(status,out||{},refused)
    }catch{if(!res.destroyed)respond(502)}finally{if(lane)busy[lane]--}
  };
}
export function virtualGateway(adapter){
  requireOK(transport===null);
  transport=adapter;
  setTimeout(tend,60000).unref();
  setInterval(tend,1800000).unref();
  return handler()
}
function serve(){
  setTimeout(tend,60000).unref();
  setInterval(tend,1800000).unref();
  // Stopping in the middle of a renewal would lose the new login after the old one is spent.
  let stopping=false;
  process.on('SIGTERM',()=>{
    if(stopping)return;
    stopping=true;
    Promise.resolve(activating).catch(()=>{}).finally(()=>process.exit(0))
  });
  const http=createRequire(import.meta.url)('node:http');
  const server=http.createServer(handler());
  server.requestTimeout=12000;
  server.headersTimeout=8000;
  server.listen(18766,'127.0.0.1',()=>{openLines=sockets(api.replace('https:','wss:')+'/responses')})
}
async function main(){
  if(windows){
    // The offline parser check opens no private files or listening sockets.
    // The Windows service needs a supervisor before it can use either.
    requireOK(process.argv[2]==='check'&&path.isAbsolute(process.env.SystemRoot||''));
  }else{
    for(const dir of [folder,data]){
      const sd=fs.lstatSync(dir);requireOK(sd.isDirectory()&&sd.uid===process.getuid()&&!(sd.mode&0o077))
    }
  }
  if(process.argv[2]==='serve')serve();
  else if(process.argv[2]==='metadata'){
    const info=await json(api+'/models/'+model,{headers:{Authorization:'Bearer '+read('openai.secret')}});
    requireOK(info.id===model);
    const doc=await json(auth+'/.well-known/openid-configuration');
    requireOK(doc.issuer===auth&&doc.jwks_uri===auth+'/.well-known/jwks.json');
    console.log('Terra metadata and OAuth issuer verified')
  }else if(process.argv[2]==='check'){
    const one={model,messages:[{role:'system',content:''},{role:'user',content:''}],stream:false,max_tokens:1536,response_format:{type:'json_object'}};
    requireOK(convert(one).store===false&&convert(one).stream&&!convert(one).text&&convert(one).input[0].content[0].text.includes('JSON'));
    for(const mod of [{model:'other'},{max_tokens:9000},{stream:true},{messages:[]}]){
      let rejected=false;try{convert({...one,...mod})}catch{rejected=true}requireOK(rejected)
    }
    requireOK(!scopeOK({scope:'openid profile email'}));
    const event={type:'response.completed',response:{status:'completed',output:[{type:'message',role:'assistant',content:[{type:'output_text',text:'{}'}]}],usage:{input_tokens:1,output_tokens:2,total_tokens:3}}};
    const wire=Buffer.from('data: '+JSON.stringify(event)+'\n\n');
    const parsed=await parseStream([wire.slice(0,16),wire.slice(16)]);
    requireOK(parsed.usage.total_tokens===3&&parsed.choices[0].message.content==='{}');
    const cases=[
      JSON.stringify(event.response),
      'data: '+JSON.stringify({type:'response.output_text.delta',delta:'{}'})+'\n\ndata: '+JSON.stringify({type:'response.completed',response:{status:'completed',usage:{input_tokens:1,output_tokens:2}}})+'\n\n',
      'data: '+JSON.stringify({type:'response.completed',response:{output:[{type:'message',role:'assistant',content:[{type:'output_text',text:'{}'}]}]}}),
      'event: response.completed\r\ndata: '+JSON.stringify(event.response)+'\r\n\r\n',
      'data: '+JSON.stringify({type:'response.output_text.done',text:'{}'})+'\n\ndata: '+JSON.stringify({type:'response.completed',response:{status:'completed'}})+'\n\n'
    ];
    let count=0;
    for(const entry of cases){
      const bytes=Buffer.from(entry);
      try{const x=await parseStream([bytes.slice(0,3),bytes.slice(3)]);if(x.choices[0].message.content==='{}')count++}catch{}
    }
    console.log('complete envelope variants',count,'/',cases.length);
    requireOK(count===cases.length);
    for(const invalid of ['data: {"type":"response.failed"}\n\n','data: {"type":"response.output_text.delta","delta":"{}"}\n\n','data: {"type":"response.completed","response":{"status":"incomplete","output_text":"{}"}}\n\n','data: [DONE]\n\n']){
      let rejected=false;
      try{await parseStream([Buffer.from(invalid)])}catch{rejected=true}
      requireOK(rejected)
    }
    for(const [code,stage,partial,allowed] of [['server_error','failed',false,true],['subscription_sharing_usage_limit_exceeded','failed',false,true],['subscription_sharing_usage_unavailable','failed',false,true],['subscription_sharing_usage_limit_exceeded','failed',true,false],['subscription_sharing_unsupported_capability','failed',false,false],['chatpass_v2_scope_not_authorized','failed',false,false],['subscription_sharing_invalid_user','failed',false,false],['rate_limit_exceeded','failed',false,true],['content_policy_violation','failed',false,false],['invalid_prompt','failed',false,false],['unknown','failed',false,false],['server_error','incomplete',false,false],['server_error','failed',true,false]]){
      const diag={},head=partial?'data: {"type":"response.output_item.added"}\n\n':'';
      const event={type:'response.'+stage,response:{error:{code}}};
      try{await parseStream([Buffer.from(head+'data: '+JSON.stringify(event)+'\n\n')],diag)}catch{}
      requireOK(diag.reason==='provider_error'&&allowBackup(diag)===allowed)
    }
    for(const example of [{status:'incomplete'},{status:'completed'},{output_text:'text'},{response:{output_text:'text'}},{response:{status:'incomplete'}}]){
      const diag={};
      try{await parseStream([Buffer.from(JSON.stringify({...example,error:{code:'server_error'}}))],diag)}catch{}
      requireOK(diag.reason==='provider_error'&&!allowBackup(diag))
    }
    console.log('offline parsing, backup classification and limits OK')
  }else process.exit(1)
}
if(path.basename(process.argv[1]||'')!=='plan-worker.mjs')main().catch(()=>{console.error('本地模型服务检查未完成。未记录请求内容。');process.exitCode=1})
