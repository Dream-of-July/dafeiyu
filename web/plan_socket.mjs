// Subscription replies over a connection that stays open. The provider keeps its
// prompt cache next to the connection, so a new request per reply mostly missed it.
// Anything that fails before the first event returns null and the caller uses HTTPS.
const encoder=new TextEncoder();
const finished=/^response\.(completed|incomplete|failed)$/;

export function sockets(url,{WebSocket=globalThis.WebSocket,open=4000,first=10000,drain=60000,
    life=55*60000,rest=5*60000,watch=15000,size=2,max=8388608}={}){
  let lines=[],resume=0,last=Date.now(),timer=null;
  function drop(line){
    lines=lines.filter(x=>x!==line);
    clearTimeout(line.draining);
    try{line.ws.close()}catch{}
    line.lost?.();
    if(!lines.length){clearInterval(timer);timer=null}
  }
  function tick(){
    // After the Mac sleeps the old connection looks open but answers nothing.
    const jumped=Date.now()-last>watch*4;
    last=Date.now();
    for(const line of [...lines])if(!line.busy&&(jumped||last-line.since>life))drop(line)
  }
  async function connect(token,lane){
    const line={token,lane,busy:true,since:Date.now()};
    try{line.ws=new WebSocket(url,{headers:{Authorization:'Bearer '+token}})}catch{return null}
    lines.push(line);
    if(!timer){last=Date.now();timer=setInterval(tick,watch);timer.unref?.()}
    const ready=await new Promise(done=>{
      const late=setTimeout(()=>done(false),open);
      line.ws.onopen=()=>{clearTimeout(late);done(true)};
      line.ws.onerror=line.ws.onclose=()=>{clearTimeout(late);done(false)};
    });
    if(!ready){resume=Date.now()+rest;drop(line);return null}
    line.ws.onerror=line.ws.onclose=()=>drop(line);
    line.ws.onmessage=e=>line.hear?.(e.data);
    return line
  }
  async function take(token,lane){
    // A renewed login never travels on a connection opened with the previous one.
    for(const line of [...lines])if(line.token!==token&&!line.busy)drop(line);
    const mine=lines.filter(x=>x.lane===lane&&x.token===token);
    const idle=mine.find(x=>!x.busy&&x.ws.readyState===1);
    if(idle){idle.busy=true;return idle}
    if(!WebSocket||Date.now()<resume||mine.length>=size)return null;
    return connect(token,lane)
  }
  async function send(token,body,signal,lane='chat'){
    signal?.throwIfAborted();
    const line=await take(token,lane);
    if(!line)return null;
    if(signal?.aborted){line.busy=false;signal.throwIfAborted()}
    const {stream:_,...fields}=body;
    return await new Promise((done,fail)=>{
      const events=[];
      let bytes=0,over=false,silent=null;
      const stop=()=>{over=true;clearTimeout(silent);signal?.removeEventListener('abort',cancel);line.lost=null};
      const free=()=>{clearTimeout(line.draining);line.hear=null;line.busy=false};
      function cancel(){
        if(over)return;
        stop();
        fail(signal.reason);
        // Let the abandoned answer finish: closing here would lose the cache for every group.
        line.draining=setTimeout(()=>drop(line),drain)
      }
      line.lost=()=>{if(over)return;stop();events.length?fail(Error('transport')):done(null)};
      line.hear=data=>{
        let event;
        try{event=JSON.parse(data)}catch{return drop(line)}
        const end=event?.type==='error'||finished.test(event?.type);
        if(over){if(end)free();return}
        clearTimeout(silent);
        bytes+=data.length;
        if(bytes>max)return drop(line);
        const status=event.status;
        // The connection itself is used up; nothing was generated.
        if(event.type==='error'&&!events.length&&String(event.error?.code||'').startsWith('websocket_'))return drop(line);
        if(event.type==='error'&&!events.length&&Number.isInteger(status)&&status>=400&&status<600){
          stop();free();
          return done({ok:false,status,body:[encoder.encode(JSON.stringify({error:event.error}))]})
        }
        events.push(encoder.encode('data: '+JSON.stringify(event)+'\n\n'));
        if(end){stop();free();done({ok:true,status:200,body:events})}
      };
      signal?.addEventListener('abort',cancel,{once:true});
      silent=setTimeout(()=>drop(line),first);
      try{line.ws.send(JSON.stringify({type:'response.create',...fields}))}catch{drop(line)}
    })
  }
  return {send,close(){for(const line of [...lines])drop(line)},get count(){return lines.length}}
}
