/* Private ETF view: uses the existing workbench session password, never a vendor API key. */
(()=>{
'use strict';
const KEY='workbench-view-session-v1', markets=[['A','af','a'],['US','uf','us']];
const el=id=>document.getElementById(id), bytes=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
let generation=0, loaded=new Map();
function report(message){el('etfUnlockStatus').textContent=message;el('etfDataMode').textContent=loaded.size===2?'双市场真实行情已解锁':loaded.size===1?'仅 '+[...loaded.keys()][0]+' 真实行情已解锁 · 另一市场仍为演示':'合成行情演示 · 尚未解锁真实数据';}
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
function reset(){loaded.clear();for(const [i,[,frame]] of markets.entries())el(frame).srcdoc=decode(pages[i]);}
async function unlock(pw){
 if(!pw){report('请输入工作台数据查看密码。');return;}
 const id=++generation, refreshed=new Set();report(loaded.size?'正在刷新；上次验证成功的真实行情保持显示…':'正在读取并解密真实行情…');
 const result=await Promise.allSettled(markets.map(async ([m,frame,suffix])=>{
  const d=await open(m,suffix,pw);if(id!==generation)return;
  el(frame).srcdoc=d.html;loaded.set(m,d.asof);refreshed.add(m);report([...loaded].map(([k,v])=>k+' 截至 '+v).join('；')+'；其他市场正在读取');
 }));
 if(id!==generation)return;
 if(refreshed.size){try{sessionStorage.setItem(KEY,pw)}catch{}}
 report([...loaded].map(([k,v])=>k+' 截至 '+v).concat(result.flatMap((r,i)=>r.status==='rejected'?[markets[i][0]+(loaded.has(markets[i][0])?' 刷新失败，请稍后重试；保留截至 '+loaded.get(markets[i][0])+' 的上次真实行情':' 未解锁（密码、文件或网络异常；仅演示）')]:[])).join('；'));
}
el('etfUnlock').addEventListener('submit',e=>{e.preventDefault();const pw=el('etfPassword').value||sessionStorage.getItem(KEY)||'';el('etfPassword').value='';unlock(pw)});
el('etfLock').addEventListener('click',()=>{generation++;reset();el('etfPassword').value='';try{sessionStorage.removeItem(KEY)}catch{}report('已锁定；下方仅为演示。')});
try{const pw=sessionStorage.getItem(KEY);if(pw)unlock(pw)}catch{}
})();
