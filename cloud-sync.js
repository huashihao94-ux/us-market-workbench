/* Private watchlist synchronization. Uses the existing investment_data table.
 * Public publishable key only; authorization is enforced by Supabase RLS.
 * No credentials or historical market data are written to GitHub.
 */
(function(root){
"use strict";
const own=(x,k)=>Object.prototype.hasOwnProperty.call(x||{},k);
const copy=x=>x===undefined?undefined:JSON.parse(JSON.stringify(x));
const plain=x=>x!==null&&typeof x==="object"&&!Array.isArray(x);
function stable(x){
 if(Array.isArray(x))return "["+x.map(stable).join(",")+"]";
 if(plain(x))return "{"+Object.keys(x).sort().map(k=>JSON.stringify(k)+":"+stable(x[k])).join(",")+"}";
 return JSON.stringify(x);
}
const same=(a,b)=>stable(a)===stable(b);
function entries(records,keyOf){
 const out=Object.create(null);
 for(const item of records){
  const id=keyOf(item);
  if(!plain(item)||typeof id!=="string"||!id||id.length>80)throw Error("存在无法识别的股票；保留本地记录，停止同步");
  const key="stock:"+id;
  if(own(out,key))throw Error("存在重复股票代码；请先导出并核对本地名单");
  out[key]=copy(item);
 }
 return out;
}
function active(records){return Object.fromEntries(Object.entries(records).filter(([,v])=>v!==null))}
function asList(records,local){
 const keys=[...Object.keys(local),...Object.keys(records).filter(k=>!own(local,k))];
 return keys.filter(k=>own(records,k)&&records[k]!==null).map(k=>copy(records[k]));
}
// Three-way merge: independent field edits survive. Conflicting edits keep the cloud value;
// the device's pre-sync snapshot remains downloadable. Deletion beats stale edits.
function fields(base,local,remote,conflicts,path,initial){
 if(same(local,remote))return copy(remote);
 if(!initial&&same(local,base))return copy(remote);
 if(!initial&&same(remote,base))return copy(local);
 if(initial){
  const blank=v=>v===undefined||v===null||v==="";
  if(blank(remote)&&!blank(local))return copy(local);
  if(blank(local))return copy(remote);
 }
 if(plain(local)&&plain(remote)&&(plain(base)||base===undefined)){
  const pairs=[];
  for(const k of new Set([...Object.keys(base||{}),...Object.keys(local),...Object.keys(remote)])){
   const v=fields(own(base,k)?base[k]:undefined,own(local,k)?local[k]:undefined,own(remote,k)?remote[k]:undefined,conflicts,path+"."+k,initial);
   if(v!==undefined)pairs.push([k,v]);
  }
  return Object.fromEntries(pairs);
 }
 conflicts.push(path);return copy(remote);
}
function merge(base,local,remote){
 const result=Object.create(null),conflicts=[];
 for(const k of new Set([...Object.keys(remote),...Object.keys(base),...Object.keys(local)])){
  const b=own(base,k)?base[k]:undefined,l=own(local,k)?local[k]:undefined,r=own(remote,k)?remote[k]:undefined;
  let v;
  if(b===undefined){
   if(l===undefined)v=r;
   else if(r===undefined)v=l;
   else if(r===null){v=null;conflicts.push(k+"（云端已删除）")}
   else v=fields(undefined,l,r,conflicts,k,true);
  }else if(b===null){
   // A device which has observed the tombstone may deliberately add the stock again.
   v=l===undefined?r:(r===null||r===undefined?l:fields(undefined,l,r,conflicts,k,true));
  }else if(l===undefined){
   v=null;if(r!==null&&!same(r,b))conflicts.push(k+"（删除与修改冲突）");
  }else if(r===null){
   v=null;if(!same(l,b))conflicts.push(k+"（云端已删除）");
  }else if(r===undefined){
   throw Error("云端记录缺失，停止同步以防止覆盖旧数据");
  }else v=fields(b,l,r,conflicts,k,false);
  if(v!==undefined)result[k]=copy(v);
 }
 return {records:result,conflicts};
}
function validateEnvelope(value,keyOf){
 if(!plain(value)||value.version!==1||typeof value.revision!=="string"||!value.revision||!plain(value.records))throw Error("云端数据格式不同，未覆盖；请联系维护人员");
 for(const [k,v] of Object.entries(value.records)){
  if(!k.startsWith("stock:")||(v!==null&&(!plain(v)||"stock:"+keyOf(v)!==k)))throw Error("云端股票记录校验失败，停止同步");
 }
 return value;
}
async function commitRow(client,user,dataKey,row,remote,records,makeRevision){
 if(row&&same(records,remote.records))return {committed:remote};
 const data_value={version:1,revision:makeRevision(),records};
 const updated_at=new Date().toISOString();
 let query=client.from("investment_data");
 if(row)query=query.update({data_value,updated_at}).eq("user_id",user).eq("data_key",dataKey).eq("data_value->>revision",remote.revision);
 else query=query.insert({user_id:user,data_key:dataKey,data_value,updated_at});
 const reply=await query.select("data_value").maybeSingle();
 if(reply.error){
  if(!row&&reply.error.code==="23505")return {retry:true};
  throw reply.error;
 }
 if(!reply.data)return {retry:true};
 if(reply.data.data_value?.revision!==data_value.revision)throw Error("云端写入回执不匹配");
 return {committed:reply.data.data_value};
}
const API="https://tegddgwqwonuvuhifblh.supabase.co";
const KEY="sb_publishable_djDExahmrFF_KcF1TZMI-w_Z5ZQJs7O";
const authStorage="workbench-private-auth-v1";
let clientPromise;
function getClient(){
 if(!clientPromise)clientPromise=(async()=>{
  if(!root.supabase?.createClient)await new Promise((resolve,reject)=>{
   const s=document.createElement("script");
   s.src="https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.57.0/dist/umd/supabase.js";
   s.crossOrigin="anonymous";
   s.integrity="sha384-lDkWTkrzxBtYvBtgQmPcLBhTbJdqB11igYtWVcCIVXO0Lv4+XuKKdd4razodiyzk";
   const timer=setTimeout(()=>{s.remove();reject(Error("登录组件加载超时"))},12000);
   s.onload=()=>{clearTimeout(timer);resolve()};
   s.onerror=()=>{clearTimeout(timer);s.remove();reject(Error("登录组件暂不可用"))};
   document.head.appendChild(s);
  });
  return root.supabase.createClient(API,KEY,{auth:{storageKey:authStorage,persistSession:true,autoRefreshToken:true,detectSessionInUrl:false}});
 })().catch(e=>{clientPromise=null;throw e});
 return clientPromise;
}
function mount(config){
 const storage=config.storage||root.localStorage,metaKey="workbench-sync-meta-v1:"+config.key,backupKey="workbench-sync-backup-v1:"+config.key,conflictKey="workbench-sync-conflict-v1:"+config.key;
 const lockName="workbench-sync:"+config.key;
 const dataKey="watchlist-sync-v1:"+config.key;
 const anchor=config.anchor||document.querySelector("main");
 if(!anchor)return {changed(){}};
 const box=document.createElement("section");
 box.setAttribute("aria-label","私人云端同步");
 box.style.cssText="border:1px solid #94a3b8;border-radius:8px;padding:12px;margin:12px 0;display:grid;gap:8px";
 box.innerHTML='<strong>私人云端同步</strong><div role="status" data-status>当前仅本地保存</div><form data-login style="display:flex;flex-wrap:wrap;gap:8px;align-items:center"><input aria-label="登录邮箱" type="email" name="email" autocomplete="username" placeholder="Supabase 登录邮箱" required><input aria-label="登录密码" type="password" name="password" autocomplete="current-password" placeholder="密码" required><button type="submit">登录并合并</button></form><div data-actions style="display:flex;flex-wrap:wrap;gap:8px"><button type="button" data-refresh hidden>立即同步</button><button type="button" data-logout hidden>退出登录</button><button type="button" data-backup hidden>下载同步前备份</button><button type="button" data-conflict hidden>下载冲突前备份</button></div><small>原有本地名单保留。登录后合并，跨设备使用同一账号；退出仅断开云端，本机名单仍保留，请勿在公用设备登录。</small>';
 anchor.prepend(box);
 const status=box.querySelector("[data-status]"),form=box.querySelector("[data-login]"),refresh=box.querySelector("[data-refresh]"),logout=box.querySelector("[data-logout]"),backup=box.querySelector("[data-backup]"),conflict=box.querySelector("[data-conflict]");
 const say=(s)=>{status.textContent=s};
 let client=null,session=null,generation=0,running=false,again=false,timer=null,channel=null,applying=false,signingOut=false,subscribedUser=null;
 const parse=(key)=>{const value=storage.getItem(key);return value===null?null:JSON.parse(value)};
 function snapshot(){return entries(config.get(),config.keyOf)}
 function readMeta(){
  const m=parse(metaKey);
  if(m!==null&&(!plain(m)||typeof m.user!=="string"||!plain(m.base)))throw Error("本地同步记录异常；未改动本机名单");
  return m;
 }
 function makeBackup(key,records,extra={}){
  storage.setItem(key,JSON.stringify({savedAt:new Date().toISOString(),items:asList(records,records),...extra}));
  backup.hidden=!storage.getItem(backupKey);conflict.hidden=!storage.getItem(conflictKey);
 }
 function download(key){
  const raw=storage.getItem(key);if(!raw)return;
  const url=URL.createObjectURL(new Blob([raw],{type:"application/json"}));
  const a=document.createElement("a");a.href=url;a.download=config.key+"-"+(key===backupKey?"before-sync":"before-conflict")+".json";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 }
 backup.onclick=()=>download(backupKey);conflict.onclick=()=>download(conflictKey);
 try{backup.hidden=!storage.getItem(backupKey);conflict.hidden=!storage.getItem(conflictKey)}catch(e){say("浏览器禁止本地备份："+e.message)}
 function metaFor(user){
  const m=readMeta();
  if(m&&m.user!==user)throw Error("此浏览器已绑定另一账号的本地名单；为保护私人数据，请使用独立浏览器配置登录");
  return m;
 }
 function schedule(delay=350){
  if(!session||signingOut||applying)return;
  if(running){again=true;return}
  clearTimeout(timer);timer=setTimeout(run,delay);
 }
 function stillCurrent(user,epoch){return session?.user?.id===user&&generation===epoch&&!signingOut}
 async function transact(user,epoch){
  for(let retry=0;retry<5;retry++){
   if(!stillCurrent(user,epoch))return;
   const meta=metaFor(user),local=snapshot();
   // A durable backup is required before any upload or application of cloud data.
   if(!storage.getItem(backupKey))makeBackup(backupKey,local);
   let {data:row,error}=await client.from("investment_data").select("data_value,updated_at").eq("user_id",user).eq("data_key",dataKey).maybeSingle();
   if(error)throw error;
   if(!stillCurrent(user,epoch))return;
   if(!row&&meta?.revision)throw Error("此前存在的云端记录已缺失；停止自动重建，保护原名单");
   const remote=row?validateEnvelope(row.data_value,config.keyOf):{records:{},revision:null};
   const merged=merge(meta?.base||{},local,remote.records);
   if(merged.conflicts.length)makeBackup(conflictKey,local,{conflicts:merged.conflicts});
   let committed=remote;
   const write=await commitRow(client,user,dataKey,row,remote,merged.records,()=>root.crypto.randomUUID());
   if(write.retry)continue;
   committed=validateEnvelope(write.committed,config.keyOf);
   if(!stillCurrent(user,epoch))return;
   // A local modification during the network call must survive the response.
   const latest=snapshot();
   let display=committed.records;
   if(!same(latest,local)){
    const baseForPending={...committed.records,...local};
    // Preserve tombstones for absent stocks without mistaking a cloud-only item for a local deletion.
    for(const k of Object.keys(committed.records))if(!own(local,k)&&committed.records[k]!==null)delete baseForPending[k];
    const pending=merge(baseForPending,latest,committed.records);
    display=pending.records;again=true;
    if(pending.conflicts.length)makeBackup(conflictKey,latest,{conflicts:pending.conflicts});
   }
   // Keep the previous local state available if storage fails during the apply.
   if(!same(active(display),latest)){
    applying=true;
    try{config.set(asList(display,latest))}
    finally{applying=false}
   }
   storage.setItem(metaKey,JSON.stringify({user,base:committed.records,revision:committed.revision}));
   say("已同步 · "+Object.keys(active(display)).length+" 只 · "+new Date().toLocaleTimeString("zh-CN")+
     (merged.conflicts.length?" · 同时修改项已保留云端版本，冲突前备份可下载":""));
   return;
  }
  throw Error("另一设备正在修改，已保留本地记录；请稍后同步重试");
 }
 async function run(){
  if(!session||signingOut)return;
  if(running){again=true;return}
  running=true;again=false;
  const epoch=generation,user=session.user.id;
  say("正在安全合并本地与云端名单…");
  try{
   // Web Locks serialize two tabs sharing this browser's local metadata.
   if(root.navigator?.locks?.request)await root.navigator.locks.request(lockName,()=>transact(user,epoch));
   else await transact(user,epoch);
  }catch(e){if(stillCurrent(user,epoch))say("同步未完成，保留本地记录："+(e.message||String(e)))}
  finally{running=false;if(again)schedule(400)}
 }
 function switchSession(next){
  if(next?.user?.id===session?.user?.id){session=next;return}
  generation++;session=next;signingOut=false;
  clearTimeout(timer);
  if(channel){client.removeChannel(channel);channel=null;subscribedUser=null}
  form.hidden=!!session;form.style.display=session?"none":"flex";refresh.hidden=logout.hidden=!session;
  if(!session){say("未登录 · 本机记录保留");return}
  try{metaFor(session.user.id)}catch(e){say(e.message);refresh.hidden=true;return}
  say("已登录，等待同步");
  const user=session.user.id;
  // Realtime is optional: focus/online and visible-page refresh also work when
  // the table was not added to the realtime publication.
  try{
   subscribedUser=user;
   channel=client.channel("watchlist-"+config.key+"-"+root.crypto.randomUUID()).on("postgres_changes",{event:"*",schema:"public",table:"investment_data",filter:"user_id=eq."+user},payload=>{
    if(subscribedUser===user&&(payload.new?.data_key===dataKey||payload.old?.data_key===dataKey))schedule(300);
   }).subscribe();
  }catch(e){console.warn("实时连接不可用，使用页面同步",e.message)}
  schedule(0);
 }
 async function connect(){
  if(client)return client;
  client=await getClient();
  client.auth.onAuthStateChange((_event,next)=>setTimeout(()=>switchSession(next),0));
  const {data,error}=await client.auth.getSession();if(error)throw error;
  switchSession(data.session);return client;
 }
 form.addEventListener("submit",async e=>{
  e.preventDefault();const button=form.querySelector("button");button.disabled=true;
  try{
   const c=await connect(),email=form.elements.email.value.trim(),password=form.elements.password.value;
   say("正在登录…");
   const {data,error}=await c.auth.signInWithPassword({email,password});
   if(error)throw error;
   switchSession(data.session);
  }catch(e){say("登录失败："+(e.message||String(e)))}
  finally{form.elements.password.value="";button.disabled=false}
 });
 refresh.onclick=()=>schedule(0);
 logout.onclick=async()=>{
  signingOut=true;generation++;clearTimeout(timer);
  try{const {error}=await client.auth.signOut({scope:"local"});if(error)throw error;switchSession(null)}
  catch(e){signingOut=false;say("退出失败："+e.message)}
 };
 root.addEventListener("focus",()=>schedule(50));
 root.addEventListener("online",()=>schedule(50));
 document.addEventListener("visibilitychange",()=>{if(!document.hidden)schedule(50)});
 root.addEventListener("storage",e=>{
  if(e.key===config.key&&!applying&&config.reload){
   try{config.reload();schedule(150)}catch(err){say("本地记录更新失败："+err.message)}
  }
 });
 // Only while the user has a visible page open, never a GitHub or cloud task.
 setInterval(()=>{if(!document.hidden&&session)schedule(0)},60000);
 connect().catch(e=>say("当前仅本地保存；云端组件未连接："+e.message));
 return {changed:()=>schedule()};
}
const api={mount,entries,active,asList,merge,stable,same,validateEnvelope,commitRow};
if(typeof module==="object"&&module.exports)module.exports=api;
else root.WorkbenchCloudSync=api;
})(typeof window!=="undefined"?window:globalThis);
