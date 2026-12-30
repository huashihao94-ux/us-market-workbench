/* Private ETF view: uses the existing workbench session password, never a vendor API key. */
(()=>{
'use strict';
const KEY='workbench-view-session-v1', markets=[['A','af','a'],['US','uf','us']];
const el=id=>document.getElementById(id), bytes=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
let generation=0, loaded=new Map();
const marketDates=new Map(), refreshErrors=new Set();
let metadataGeneration=0;
const validDay=s=>typeof s==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(s);
function renderMarketDates(){
 for(const [m] of markets){
  const x=marketDates.get(m)||{}, current=loaded.get(m);
  const day=current||x.published;
  const notes=[];
  if(current)notes.push('当前真实数据');
  else if(x.published)notes.push('已验证发布 · 待解锁');
  else notes.push(x.pending?'网页待验证':'尚无已验证日期');
  if(refreshErrors.has(m))notes.push(current?'刷新失败，保留旧数据':'解锁/刷新失败');
  if(current&&x.published&&x.published!==current)notes.push(x.published>current?'线上已发布 '+x.published+'，请刷新':'发布状态记录 '+x.published+'，待同步');
  if(x.pending&&x.pending!==day)notes.push('待验证发布 '+x.pending);
  if(x.db&&x.db!==day&&x.db!==x.pending)notes.push('数据库 '+x.db+'，待同步');
  if(x.metadataError)notes.push('状态读取不完整');
  el('etfDate'+m).textContent=day||'—';
  el('etfDateNote'+m).textContent=notes.join(' · ');
  el('etfDateCell'+m).dataset.state=(!day||refreshErrors.has(m)||(x.published&&current&&x.published!==current)||(x.pending&&x.pending!==day)||(x.db&&x.db!==day)||x.metadataError)?'warning':'ok';
 }
}
async function refreshMarketDates(){
 const id=++metadataGeneration;
 const read=async p=>{try{const r=await fetch(new URL(p,location.href),{cache:'no-store',signal:AbortSignal.timeout(15000)});if(!r.ok)throw Error('status unavailable');return await r.json()}catch{return null}};
 const rows=await Promise.all(markets.map(async ([m,,suffix])=>{
  const [v,s]=await Promise.all([read('etf-private-dashboard-'+suffix+'-status.json'),read(m==='A'?'etf-history-status.json':'etf-us-history-status.json')]);
  const verified=v?.publicDashboardReady===true&&v?.liveBrowserVerified===true&&validDay(v.asof);
  return [m,{published:verified?v.asof:null,pending:!verified&&validDay(v?.asof)?v.asof:null,db:validDay(s?.authorWindows?.asof)?s.authorWindows.asof:null,metadataError:!v||!s}];
 }));
 if(id!==metadataGeneration)return;
 for(const [m,x] of rows)marketDates.set(m,x);
 renderMarketDates();
}

function report(message){renderMarketDates();el('etfUnlockStatus').textContent=message;el('etfDataMode').textContent=loaded.size===2?'双市场真实行情已解锁':loaded.size===1?'仅 '+[...loaded.keys()][0]+' 真实行情已解锁 · 另一市场仍为演示':'合成行情演示 · 尚未解锁真实数据';}
async function open(m,suffix,pw){
 const response=await fetch(new URL('private-etf-dashboard-'+suffix+'.enc.json',location.href),{cache:'no-store',signal:AbortSignal.timeout(90000)});
 if(!response.ok)throw Error('snapshot unavailable');
 const e=await response.json();
 if(e.version!==1||e.kind!=='etf-dashboard'||e.iterations!==600000||e.compression!=='gzip')throw Error('invalid envelope');
 const key=await crypto.subtle.importKey('raw',new TextEncoder().encode(pw),'PBKDF2',false,['deriveKey']);
 const aes=await crypto.subtle.deriveKey({name:'PBKDF2',hash:'SHA-256',salt:bytes(e.salt),iterations:600000},key,{name:'AES-GCM',length:256},false,['decrypt']);
 const raw=await crypto.subtle.decrypt({name:'AES-GCM',iv:bytes(e.iv)},aes,bytes(e.ciphertext));
 const payload=await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
 const d=JSON.parse(payload);
 if(d.kind!=='etf-dashboard'||d.market!==m||d.synthetic!==false||!/^\d{4}-\d{2}-\d{2}$/.test(d.asof)||!d.html?.startsWith('<!doctype html>'))throw Error('invalid payload');
 return d;
}
function reset(){loaded.clear();refreshErrors.clear();for(const [i,[,frame]] of markets.entries())el(frame).srcdoc=decode(pages[i]);}
async function unlock(pw){
 if(!pw){report('请输入工作台数据查看密码。');return;}
 const id=++generation, refreshed=new Set();refreshErrors.clear();refreshMarketDates();report(loaded.size?'正在刷新；上次验证成功的真实行情保持显示…':'正在读取并解密真实行情…');
 const result=await Promise.allSettled(markets.map(async ([m,frame,suffix])=>{
  const d=await open(m,suffix,pw);if(id!==generation)return;
  el(frame).srcdoc=d.html;loaded.set(m,d.asof);refreshed.add(m);report([...loaded].map(([k,v])=>k+' 截至 '+v).join('；')+'；其他市场正在读取');
 }));
 if(id!==generation)return;
 for(const [i,r] of result.entries())if(r.status==='rejected')refreshErrors.add(markets[i][0]);
 if(refreshed.size){try{sessionStorage.setItem(KEY,pw)}catch{}}
 refreshMarketDates();
 report([...loaded].map(([k,v])=>k+' 截至 '+v).concat(result.flatMap((r,i)=>r.status==='rejected'?[markets[i][0]+(loaded.has(markets[i][0])?' 刷新失败，请稍后重试；保留截至 '+loaded.get(markets[i][0])+' 的上次真实行情':' 未解锁（密码、文件或网络异常；仅演示）')]:[])).join('；'));
}
el('etfUnlock').addEventListener('submit',e=>{e.preventDefault();const pw=el('etfPassword').value||sessionStorage.getItem(KEY)||'';el('etfPassword').value='';unlock(pw)});
el('etfLock').addEventListener('click',()=>{generation++;reset();el('etfPassword').value='';try{sessionStorage.removeItem(KEY)}catch{}report('已锁定；下方仅为演示。')});
el('statusRefresh').addEventListener('click',refreshMarketDates);
refreshMarketDates();
try{const pw=sessionStorage.getItem(KEY);if(pw)unlock(pw)}catch{}
})();
