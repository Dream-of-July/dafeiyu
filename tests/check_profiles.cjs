'use strict';
// Entirely disposable API-profile fixture. No provider, QQ, live browser or workbench service.
const fs=require('node:fs');
const path=require('node:path');
const os=require('node:os');
const assert=require('node:assert/strict');
const {execFileSync}=require('node:child_process');
const project=path.join(__dirname,'..');
const official={openai:'sk-proj-'+'O'.repeat(40),anthropic:'sk-ant-'+'C'.repeat(40)};
const first={name:'海盐云',base:'https://east.example.test/openai/v1',format:'openai',style:'chat',model:'aurora/small-2',key:'test-only-salt-'+'Q'.repeat(28)};
const second={name:'暮光云',base:'https://west.example.test/v1',format:'anthropic',style:'messages',model:'claude-demo-3',key:'test-only-sunset-'+'W'.repeat(28)};
const keys=[...Object.values(official),first.key,second.key];
const moved='https://different.example.test/v1';
const python=String.raw`
import hashlib,json,sys,threading
from pathlib import Path
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path.cwd()))
def offline(kind,params):
    if kind.startswith('socket.') or kind in ('subprocess.Popen','os.system'):
        raise RuntimeError("offline only")
sys.addaudithook(offline)
from luo import controls as c
home=Path(sys.argv[1])
a=NS(plan=True,home=home,mutex=threading.RLock(),catalog={},catalogUntil=0)
a.controls=c.load(home)
route,p=json.load(sys.stdin)
if not all(hasattr(c,name) for name in ('visible','edit_profile','public_profiles')):
    raise RuntimeError('PROFILE_API_NOT_READY')
if route=='seed':
    assert not any(home.iterdir())
    data=dict(c.visible(a.controls),channelModel='gpt-6.2-sol',apiModel='gpt-5-mini',claudeModel='claude-test-2',
              apiStyle='responses',cooldown=1800,apiProvider='openai',route='auto')
    c.save(a,data,c.version(a.controls),p,manual=True)
result=None
try:
    if route=='api-profile':
        result=c.edit_profile(a,p)
    elif route=='controls':
        c.save(a,p['controls'],p['version'],p.get('credentials'),p.get('manual',False))
        result=dict(saved=True,version=c.version(a.controls))
    else:
        assert route in {'seed','read'}
except (ValueError,LookupError) as exc:
    result={'blocked':type(exc).__name__}
data=c.load(home)
assert data==a.controls
pub=c.public_profiles(home,data)
assert all('slot' not in item and 'key' not in item for item in pub)
assert len(list(home.glob('profile-*.secret')))==len(pub)
state=dict(controls=c.visible(data),providers=c.configured(home,data),apiProfiles=pub,controlVersion=c.version(data),
           controlDefaults=c.visible(c.DEFAULTS),settings=dict(privateDailyLimit=True))
# Verify the original credentials as well as the model configuration, without returning slots.
stable={k:v for k,v in data.items() if k not in ('apiProfiles','apiProfile')}
for provider in ('openai','anthropic'):
    file=c.credential_path(home,provider,data[provider+'Slot'])
    stable[provider+'Digest']=hashlib.sha256(file.read_bytes()).hexdigest()
fingerprint=hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()
print(json.dumps(dict(state=state,fingerprint=fingerprint,result=result)))
`;
const secretFree=value=>{
 const encoded=JSON.stringify(value);
 assert(!keys.some(key=>encoded.includes(key)),'合成密钥不应出现在响应、普通配置或界面里');
};
function storage(dir){
 let baseline;
 return function execute(route='read',p={}){
   const out=JSON.parse(execFileSync(process.env.PYTHON_BIN||'python3.12',['-I','-B','-c',python,dir],{
      cwd:project,encoding:'utf8',input:JSON.stringify([route,p]),timeout:9000,
      env:{PATH:process.env.PATH,HOME:dir,TMPDIR:dir,LANG:'en_US.UTF-8'},stdio:['pipe','pipe','pipe']
   }));
   secretFree(out);
   secretFree(fs.readFileSync(path.join(dir,'controls.json'),'utf8'));
   if(route==='seed')baseline=out.fingerprint;
   assert.equal(out.fingerprint,baseline,'原有订阅、官方接口或密钥发生变化');
   assert.deepEqual(out.state.providers,{openai:true,anthropic:true});
   assert(out.state.apiProfiles.every(x=>x.configured),'有配置与密钥未正确绑定');
   return out;
 };
}
function localChecks(run){
 const current=()=>run().state;
 function edit(profile,expect=true){
   const before=current();
   const {result,state}=run('api-profile',{op:'save',version:before.controlVersion,profile});
   if(expect){assert(result.saved);assert(result.id);assert.equal(state.controls.apiProfile,before.controls.apiProfile)}
   else {assert(result.blocked);assert.equal(state.controlVersion,before.controlVersion)}
   return result.id;
 }
 function select(id){
   const s=current();
   const {state,result}=run('controls',{controls:{...s.controls,apiProfile:id},version:s.controlVersion,credentials:{},manual:true});
   assert(result.saved);assert.equal(state.controls.apiProfile,id);
 }
 const a=edit({...first,id:''}),b=edit({...second,id:''});
 select(a);edit({...first,id:a,base:moved,key:''},false);
 select(b);
 const {result,state}=run('api-profile',{op:'remove',version:current().controlVersion,id:a});
 assert(result.saved);assert.deepEqual(state.apiProfiles.map(x=>x.id),[b]);
 select('');
 console.log('PASS disposable Python settings, profile isolation, origin binding and deletion.');
}
async function main(){
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'dfy-synthetic-profiles-'));
 try{
   const run=storage(dir);run('seed',official);
   localChecks(run);
 }finally{
   fs.rmSync(dir,{recursive:true,force:true});
 }
}
if(require.main===module)main().catch(err=>{
 // Never print generated keys, settings, full command lines or secret field values.
 const raw=String(err?.message||'').split('\n')[0];
 const detail=String(err.stderr||'');
 const locations=[...detail.matchAll(/File "(?:[^"]*\/)?(controls\.py|api_profiles\.py|<string>)", line (\d+)/g)];
 const stage=locations.length?locations.at(-1).slice(1).join(':'):'';
 const message=detail.includes('RuntimeError: PROFILE_API_NOT_READY')?'尚未接入 api-profile 后端':
   raw.startsWith('Command failed:')?'临时配置检查失败 '+stage:raw;
 console.error(err.name,keys.reduce((s,key)=>s.replaceAll(key,'[已隐藏]'),message).slice(0,150),
   String(err.stack||'').match(/check_profiles\.cjs:\d+:\d+/)?.[0]||'');
 process.exitCode=1;
});
