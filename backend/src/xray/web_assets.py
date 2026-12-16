"""Shared, self-contained Kodi and server pages. No public asset requests."""
import secrets


def render(side):
    assert side in ("server", "kodi")
    nonce = secrets.token_urlsafe(21)
    page = HTML.replace("##NONCE##", nonce).replace("##SIDE##", side).replace("##KODI##", KODI if side == "kodi" else "")
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
               "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
               "Content-Security-Policy": ("default-src 'none'; script-src 'nonce-" + nonce +
                         "'; style-src 'nonce-" + nonce + "'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")}
    return page, headers


def document(side):
    from fastapi.responses import HTMLResponse
    data, headers = render(side)
    return HTMLResponse(data, headers=headers)


KODI = r"""// A random tab ID keeps independent setup flows apart. Kodi owns authentication.
let browserId=sessionStorage.getItem('xray.tab');
if(!browserId){
 browserId=Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
 sessionStorage.setItem('xray.tab',browserId)
}
function mutate(op,data={}){return post(op,{revision:snapshot.revision,serverRevision:snapshot.serverRevision,...data})}
function control(group,id,s){
 const m=s.controls[id];if(!m||!m.visible)return;
 const name=s.labels[m.label]||id;
 const active=s.servers.find(v=>v.current);
 const r=id==='manage_servers'?row(group,'External engines',active?.name||active?.url||''):row(group,name,m.advanced?'Advanced':'');
 if(m.role==='label'){el(r,'span',m.value||'—');return}
 if(id==='backend_url'){const active=s.servers.find(v=>v.current);el(r,'small',active?.url||'');return}
 if(id==='manage_servers'){button(r,'Manage servers',()=>linkPage(s),'quiet');return}
 if(id==='tmdb_token'){button(r,m.configured?'Change':'Set up',()=>tmdbPage(s),'quiet');return}
 if(id==='test_connection'){button(r,'Test',async()=>{await mutate('test');await refresh();connectedMessage()},'quiet');return}
 if(id==='engine_mode'){button(r,s.mode==='external'?'External engine':'Internal engine',()=>engines(s),'quiet');return}
 if(m.type==='action'||id==='engine_path'){
  button(r,m.role==='local'||id==='engine_path'?'Open in Kodi':'Open',async()=>{
   await mutate('command',{key:id});notice('Continue on your Kodi screen.')
  },'quiet');return
 }
 let field;
 if(Object.keys(m.options).length){field=el(r,'select');for(const [opt,label] of Object.entries(m.options)){
  const o=el(field,'option',s.labels[label]||opt);o.value=opt}field.value=m.value||''}
 else if(m.type==='boolean'){field=el(r,'input');field.type='checkbox';field.checked=m.value==='true'}
 else if(m.type==='integer'){field=el(r,'input');field.type='number';field.min=m.min;field.max=m.max;field.step=m.step;field.value=m.value||''}
 if(field){field.setAttribute('aria-label',name);field.onchange=()=>go(async()=>{
   try{await mutate('save',{key:id,value:field.type==='checkbox'?String(field.checked):field.value});await refresh();notice('Saved.')}
   catch(e){await refresh();throw e}
 })}
}
function engines(s){
 screenEl.replaceChildren();title('Choose an engine','X-Ray can check faces on this device or on a server in your home.');
 const list=el(screenEl,'section'),support=s.device.internal;
 const enabled=!['unsupported','missing_path','insufficient_space'].includes(support);
 const ext=()=>button(row(list,'External engine','Use Kodi X-Ray Server on Windows or with Docker.'),'Select',()=>linkPage(s));
 if(!enabled)ext();
 let text=enabled?'Use this Kodi device. You’ll need a TMDb API key or token.':'Unavailable on this device.';
 if(support==='insufficient_space')text='Free up '+Math.ceil(s.device.shortfall/1048576)+' MB to install.';
 if(support==='download'&&s.device.available<s.device.needed+110*1048576)text='Storage is limited. Updates may need more space.';
 const choose=button(row(list,'Internal engine',text),'Select',async()=>{await mutate('internal');await refresh();tmdbPage(snapshot)});
 choose.disabled=!enabled;if(enabled)ext()
}
function tmdbPage(s){
 screenEl.replaceChildren();title('Connect to TMDb','Use your API key or API Read Access Token for cast lists and photos.');
 const f=el(screenEl,'form'),i=field(f,'TMDb API key or token','tmdb','password');
 if(s.controls.tmdb_token.configured){i.required=false;i.placeholder='Leave blank to keep the saved key'}
 submit(f,'Continue',async()=>{await mutate('tmdb',{value:i.value});f.reset();await refresh();installPage(snapshot)})
}
function installPage(s){
 screenEl.replaceChildren();title('Internal engine',s.models?'The face models are ready.':'Complete the installation on Kodi, then check again.');
 if(!s.internal&&!s.models)button(screenEl,s.downloading?'Downloading…':'Download',async()=>{await mutate('command',{key:'download_engine'});notice('Continue in Kodi.')});
 button(el(screenEl,'div',null,'actions'),s.models?'Continue':'Check again',async()=>{await refresh();if(snapshot.models){await mutate('review');await refresh()}else installPage(snapshot)})
}
function connectedMessage(){
 notice(snapshot.external?'Connected · External engine '+snapshot.external:'Connected.')
}
async function connected(){
 await refresh();
 if(snapshot.status!=='complete')review(snapshot);
 connectedMessage()
}
function serverRow(list,item){
 const version=item.version?'Engine '+item.version:'Version not reported';
 const r=row(list,'',[item.url,version,item.current?'Active':''].filter(Boolean).join(' · '));
 r.classList.add('saved');
 const label=r.querySelector('strong');
 el(label,'span',item.name||new URL(item.url).host);
 const edit=button(label,'✎',()=>{
  r.replaceChildren();
  const f=el(r,'form'),input=field(f,'Server name','name');
  input.value=item.name||new URL(item.url).host;input.maxLength=60;
  submit(f,'Save',async()=>{
   if(!input.value.trim())throw Error('Enter a server name.');
   await mutate('rename',{key:item.id,value:input.value.trim()});await refresh();linkPage(snapshot)
  });
  const cancel=()=>linkPage(snapshot);
  button(f.querySelector('.actions'),'Cancel',cancel,'quiet');
  input.onkeydown=e=>{if(e.key==='Escape')cancel()};input.focus();input.select()
 },'pencil');
 edit.setAttribute('aria-label','Rename '+(item.name||item.url));
 const choices=el(r,'div',null,'actions');
 if(!item.current)button(choices,'Connect',async()=>{
  const result=await mutate('select',{key:item.id});
  if(result.reauth)return inspectServer(item.url);
  await connected()
 });
 button(choices,'Forget',async()=>{
  if(confirm('Forget this server on Kodi?')){await mutate('forget',{key:item.id});await refresh();linkPage(snapshot)}
 },'quiet')
}
function linkPage(s){
 screenEl.replaceChildren();title('External engines');
 const list=el(screenEl,'section');
 for(const item of s.servers)serverRow(list,item);
 const f=el(screenEl,'form'),i=field(f,'Server address','address');
 i.placeholder='192.168.1.20:8787';i.autocapitalize='off';
 submit(f,'Continue',()=>inspectServer(i.value.trim()));
 button(f.querySelector('.actions'),'Back',refresh,'quiet')
}
async function inspectServer(value){
 const info=await mutate('link',{value});
 if(info.connected)return connected();
 if(info.unavailable)throw Error('Finish setup in Kodi X-Ray Server on Windows, or restart the Docker container to reopen setup.');
 connectPage(info,'password')
}
function connectPage(info,step){
 screenEl.replaceChildren();
 title(step==='key'?'TMDb':info.first?'Set up your server':'Connect to server',info.url);
 const f=el(screenEl,'form');
 const cancel=async()=>{await mutate('cancel');linkPage(snapshot)};
 if(step==='retry'){
  el(f,'p','The server didn’t confirm the connection. Try again without entering your password.');
  button(el(f,'div',null,'actions'),'Check connection',()=>send({}))
 }else{
  const key=step==='key'?field(f,'TMDb API key or token','tmdb','password'):null;
  const pw=key?null:field(f,'Server password','password','password',info.first?'new-password':'current-password');
  const repeat=pw&&info.first?field(f,'Confirm password','repeat','password','new-password'):null;
  if(location.protocol==='http:')el(f,'small','Kodi uses HTTP. Only enter credentials on a trusted network.');
  submit(f,'Connect',async()=>{
   if(repeat&&pw.value!==repeat.value)throw Error('The passwords don’t match.');
   const payload=key?{tmdb:key.value.trim()}:{password:pw.value};
   f.reset();await send(payload)
  })
 }
 button(f.querySelector('.actions'),'Cancel',cancel,'quiet');
 async function send(data){
  const result=await mutate('connect',data);
  if(result.wrongPassword)throw Error('Check your server password and try again.');
  if(result.needsKey)return connectPage({...info,first:false},'key');
  if(result.retry)return connectPage({...info,first:false},'retry');
  if(result.connected)return connected();
  throw Error('Check your connection and try again.')
 }
}
function review(s){
 screenEl.replaceChildren();title('Finish Setup','X-Ray button · '+(s.key||'Not assigned'));
 el(screenEl,'h2','Picture source');el(screenEl,'p','Automatic tries Screen capture first, including with MediaCodec (Surface). If capture is unavailable, X-Ray tries Video file.');
 const list=el(screenEl,'section');for(const id of ['frame_source','shortcut_keys','face_outlines','info_first'])control(list,id,s);
 button(el(screenEl,'div',null,'actions'),'Finish Setup',async()=>{await mutate('finish');await refresh();notice('Setup complete.')})
}
function kodiPage(s){
 if(s.status!=='complete'){
  if(s.mode==='external'&&s.checked)return review(s);
  if(s.mode==='internal'&&['install','source','shortcuts','review'].includes(s.step)&&!s.tmdbChecked)return tmdbPage(s);
  if(s.mode==='internal'&&s.models&&s.tmdbChecked&&['source','shortcuts','review'].includes(s.step))return review(s);
  if(s.step==='install'&&s.mode==='internal')return installPage(s);
  if(s.step==='tmdb'&&s.mode==='internal')return tmdbPage(s);
  return engines(s)
 }
 title('Settings',s.name+' · X-Ray button '+(s.key||'not assigned'));
 const nav=el(screenEl,'nav');for(const [key,name] of Object.entries({general:'Setup',behavior:'Playback',display:'Panel',updates:'Updates'})){
  const b=button(nav,name,async()=>{tab=key;await refresh()});b.setAttribute('aria-current',String(tab===key))}
 if(tab==='updates'){
  el(screenEl,'h2','Internal engine');const panel=el(screenEl,'section');row(panel,s.internal||'Not installed');
  for(const id of ['download_engine','auto_update_engine','remove_engine'])control(panel,id,s);
  el(screenEl,'h2','External engines');const list=el(screenEl,'section');
  for(const item of s.servers)button(row(list,item.name||item.url,(item.version?'Engine '+item.version:'Version not reported')+(item.update?' · Engine '+item.update+' available':'')),'Manage',()=>linkPage(s),'quiet');
 }else{
  const list=el(screenEl,'section');for(const [id,m] of Object.entries(s.controls))if(m.section===tab)control(list,id,s);

 }

}
"""

HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Kodi X-Ray</title><style nonce="##NONCE##">
*{box-sizing:border-box}body{background:#0b1722;color:#eef6fc;font:16px/1.48 "Noto Sans",system-ui,sans-serif;margin:0}
main{max-width:850px;margin:auto;padding:0 22px 52px}header,nav,.row,.actions{display:flex;align-items:center;gap:12px}
header{height:78px;border-bottom:1px solid #304454}header b{font-size:22px;font-weight:600;letter-spacing:-.5px}
header svg{width:40px;fill:#54cdeb}header small{margin-left:auto;color:#8edacc}
h1{font-size:clamp(25px,4vw,32px);line-height:1.25;font-weight:570;letter-spacing:-.7px;margin:32px 0 8px}
h2{font-size:16px;font-weight:540;color:#8fd8ed;margin:26px 0 10px}p,small{color:#b6c9d8}p{margin:5px 0 17px}
nav{margin:14px 0 24px;border-bottom:1px solid #314756;gap:15px}button,input,select{font:inherit;color:inherit}
button,select{cursor:pointer}button{padding:10px 18px;background:#0b7293;border:1px solid #239ec3;border-radius:6px;font-weight:520}
button:hover{background:#1285a9}button:disabled{opacity:.6;cursor:default}button.quiet,select,input{background:#101f2c;border:1px solid #425d70;border-radius:6px}
button.quiet:hover{border-color:#47bedf}nav button{font-size:15px;background:none;color:#b1c5d6;padding:11px 3px;border:0;border-bottom:3px solid transparent;border-radius:0}
nav button[aria-current=true]{border-bottom-color:#42c1e5;color:#73daf4}button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #59d8ff;outline-offset:3px}
.row{background:#192c3b;padding:15px 18px;border-bottom:1px solid #304554;justify-content:space-between;overflow-wrap:anywhere}
.row:first-child{border-radius:9px 9px 0 0}.row:last-child{border-radius:0 0 9px 9px;border:0}.row:only-child{border-radius:9px}
.row strong,.row small{display:block}.row strong{font-weight:520}.row>div{min-width:0}.row>button{flex-shrink:0}
form{max-width:570px}label{display:block;margin-top:16px}label span{display:block;margin-bottom:7px}
input,select{padding:10px 12px;width:100%;min-width:0}.row select,.row input{width:auto;max-width:48%}
input[type=checkbox]{appearance:none;position:relative;border-radius:40px;width:46px;min-width:46px;height:26px;cursor:pointer;background:#344954}
input[type=checkbox]:after{content:"";position:absolute;left:3px;top:3px;height:18px;width:18px;border-radius:100%;background:#eef6fc}
input:checked{background:#1395bc}input:checked:after{left:23px}.actions{margin-top:22px;flex-wrap:wrap}
.row.saved{flex-wrap:wrap}.saved .actions{margin-top:0;gap:8px}.saved form{width:100%}.saved form .actions{margin-top:12px}
.saved label{margin-top:0}.saved input{width:100%;max-width:none}.saved strong{display:flex;gap:6px;align-items:center}
.saved strong span{min-width:0}.saved .pencil{background:none;color:#8fd8ed;font-size:22px;border:none;padding:2px 10px;min-height:40px}
#notice{border-radius:6px;background:#234552;padding:12px 16px;margin:18px 0 6px;overflow-wrap:anywhere}
#notice:empty{display:none}#notice.error{background:#522f38;color:#ffe1df}code{word-break:break-all}
@media(max-width:570px){main{padding:0 15px 32px}header{height:66px}header b{font-size:20px}nav{gap:6px;justify-content:space-between}
.row.saved{align-items:stretch;flex-direction:column}.saved .actions{justify-content:flex-end}
.saved .pencil{font-size:22px;padding:0 10px}
nav button{font-size:14px}.row{padding:14px 12px;gap:9px}.row button:not(.pencil){font-size:14px;padding:9px 12px}.row select{font-size:15px}h1{margin-top:24px}}
</style></head><body><main><header><svg viewBox="0 0 44 44" aria-hidden="true"><path d="M3 13V3h10v3H6v7zm28-10h10v10h-3V6h-7zM3 31h3v7h7v3H3zm35 0h3v10H31v-3h7zM11 12h6l5 7 5-7h6l-8 10 8 10h-6l-5-7-5 7h-6l8-10z"/></svg>
<b>Kodi X-Ray</b><small id="context"></small></header><div id="notice" role="status"></div>
<div id="screen"><p>Connecting…</p></div></main>
<script nonce="##NONCE##">
'use strict';
const server='##SIDE##'==='server', screenEl=document.getElementById('screen'), note=document.getElementById('notice');
const ticket=new URLSearchParams(location.hash.substring(1)).get('link')||'';
const linked=/^[a-zA-Z0-9_-]{32}$/.test(ticket);
let tab='general',snapshot,working=false;
function el(parent,tag,text,cls){const x=document.createElement(tag);if(cls)x.className=cls;if(text!=null)x.textContent=text;parent.append(x);return x}
function notice(text,bad=false){note.textContent=text;note.className=bad?'error':''}
function title(t,p){document.title=t+' · Kodi X-Ray';el(screenEl,'h1',t);if(p)el(screenEl,'p',p)}
function row(parent,label,help){let r=el(parent,'div',null,'row'),d=el(r,'div');el(d,'strong',label);if(help)el(d,'small',help);return r}
async function go(fn){if(working)return;working=true;notice('');try{await fn()}catch(e){notice(e.message,true)}finally{working=false}}
function button(p,t,fn,cls){let b=el(p,'button',t,cls);b.type='button';b.onclick=()=>go(()=>fn(b));return b}
function field(f,t,id,type='text',autocomplete='off'){let l=el(f,'label');el(l,'span',t);let a=el(l,'input');a.name=id;a.type=type;a.autocomplete=autocomplete;a.required=true;return a}
function submit(f,t,fn){let b=el(el(f,'div',null,'actions'),'button',t);b.type='submit';f.onsubmit=e=>{e.preventDefault();go(async()=>{b.disabled=true;try{await fn()}finally{b.disabled=false}})}}
async function post(action,data={}){
 // Kodi serves the same page with and without a trailing slash.
 const base=server?'/setup/':location.pathname.replace(/\/+$/,'')+'/api/';
 const r=await fetch(base+action,{method:'POST',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json','X-XRay':'1',...(!server?{'X-XRay-Session':browserId}:{})},body:JSON.stringify(data)});
 if(!server&&r.status===404)throw Error('The connection expired. Go back and enter the address again.');
 if(!server&&r.status===401)throw Error('Sign in to your Kodi web server and reload the page.');
 if(!server&&r.status===403)throw Error('Settings can’t be changed during playback. Stop the video and try again.');
 if(!r.ok)throw Error(({400:'Check the details and try again.',401:'Sign in again or check your password.',403:'This action requires approval.',404:'This request has expired. Start again in Kodi.',409:'The settings changed or this request is no longer active. Refresh and try again.',429:'Too many attempts. Wait a minute and try again.',503:'Open Kodi X-Ray and try again.'})[r.status]||'Unable to connect. Try again.');
 return await r.json()
}
async function refresh(){const s=await post('status',server?{request:ticket}:{});snapshot=s;screenEl.replaceChildren();
 document.getElementById('context').textContent=server?'External engine'+(s.engine?' '+s.engine.version:''):'Kodi'+(s.version?' · '+s.version:'');
 if(server)serverPage(s);else kodiPage(s)}
function serverPage(s){
 const expected=new URLSearchParams(location.hash.substring(1)).get('identity');
 if(linked&&(!/^[0-9a-f]{64}$/.test(expected)||expected!==s.identity)){
  title('Server identity changed','Return to Kodi and check the server address before trying again.');return
 }
 if(!s.signedIn){
  if(!s.initialized&&!s.claimable){title('Server Setup','Setup is closed. Restart the container to open a new 15-minute setup window.');return}
  const first=!s.initialized;title(first?'Set up your server':'Sign in',first?'Choose a server password to approve your Kodi devices.':'Use your X-Ray server password.');
  const f=el(screenEl,'form'),password=field(f,'Server password','password','password',first?'new-password':'current-password');
  const again=first?field(f,'Confirm password','confirm','password','new-password'):null;
  el(screenEl,'h2','Server identity');el(screenEl,'code',s.identity);
  submit(f,first?'Continue':'Sign in',async()=>{if(again&&again.value!==password.value)throw Error('The passwords do not match.');await post(first?'setup':'login',{password:password.value});f.reset();await refresh()});return
 }
 if(linked){
  if(!s.request){title('Request expired','Return to Kodi X-Ray to try again.');return}
  if(s.request.approved){title('Device approved','Return to Kodi to finish setup.');return}
  title('Connect this device?',s.request.name+' is asking to use this server. Only approve your own Kodi device.');
  const f=el(screenEl,'form'),key=s.tmdb?null:field(f,'TMDb API key or token','tmdb','password');
  submit(f,key?'Save and connect':'Allow',async()=>{await post('approve',{request:ticket,tmdb:key?key.value.trim():''});f.reset();
   screenEl.replaceChildren();title('Approved','Return to Kodi X-Ray to finish setup.');
   if(history.length>1)history.back()});return
 }
 title('Server Settings','Manage the Kodi devices that can use this engine.');
 el(screenEl,'h2','Connected devices');const list=el(screenEl,'section');
 if(!s.devices.length)row(list,'No devices connected','Start in Kodi X-Ray to add a device.');
 for(const item of s.devices)button(row(list,item.name,'Device '+item.id.slice(0,8)),'Remove',async()=>{if(confirm('Remove this device?')){await post('revoke',{id:item.id});await refresh()}},'quiet');
 el(screenEl,'h2','TMDb');const f=el(screenEl,'form'),key=field(f,s.tmdb?'Replace API key or token':'TMDb API key or token','tmdb','password');
 submit(f,'Save',async()=>{await post('tmdb',{tmdb:key.value.trim()});f.reset();await refresh();notice('Saved.')});
 el(screenEl,'h2','Security');const p=el(screenEl,'form'),old=field(p,'Current password','current','password','current-password'),pw=field(p,'New server password','new','password','new-password'),again=field(p,'Confirm password','confirm','password','new-password');
 submit(p,'Change password',async()=>{if(pw.value!==again.value)throw Error('The passwords do not match.');await post('password',{current:old.value,password:pw.value});p.reset();await refresh();notice('Password changed.')});
 button(el(screenEl,'div',null,'actions'),'Sign out',async()=>{await post('logout');await refresh()},'quiet');
 el(screenEl,'h2','Server identity');el(screenEl,'code',s.identity)
}
##KODI##
window.addEventListener('pageshow',()=>go(async()=>{
 await refresh();

}));
</script></body></html>"""
