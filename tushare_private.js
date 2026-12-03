/* Shared private snapshot loader. No token, no plaintext persistence. */
(function(){
 "use strict";
 const KEY="workbench-view-session-v1", BASE_SNAPSHOT_URL="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/private-workbench.enc.json", INDIVIDUAL_URL="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/private-individual-valuation.enc.json";
 let current=null,loadedEnvelope=null,requestId=0;
 const MARKET="private-pdf-market.enc.json";
 async function snapshot(url){
  const response=await fetch(url,{signal:AbortSignal.timeout(22000)});
  if(!response.ok)throw Error("HTTP "+response.status);
  return response.json();
 }
 const MARKET_CACHE="workbench-encrypted-market-v1";
 const marketCacheUrl=()=>new URL(MARKET,location.href);
 function marketCycle(){
  const shifted=new Date(Date.now()+(8-18)*3600000);
  return shifted.toISOString().slice(0,10);
 }
 async function marketSnapshot(){
  try{return await snapshot(new URL(MARKET,location.href));}
  catch{return snapshot(new URL(MARKET,BASE_SNAPSHOT_URL));}
 }
 const bytes=s=>Uint8Array.from(atob(s),x=>x.charCodeAt(0));
 function password(){try{return sessionStorage.getItem(KEY)||""}catch{return ""}}
 async function decrypt(envelope,pw){
  if(envelope.version!==1||envelope.iterations!==600000)throw Error("不支持的加密文件");
  const k=await crypto.subtle.importKey("raw",new TextEncoder().encode(pw),"PBKDF2",false,["deriveKey"]);
  const aes=await crypto.subtle.deriveKey({name:"PBKDF2",hash:"SHA-256",salt:bytes(envelope.salt),iterations:600000},k,{name:"AES-GCM",length:256},false,["decrypt"]);
  const raw=await crypto.subtle.decrypt({name:"AES-GCM",iv:bytes(envelope.iv)},aes,bytes(envelope.ciphertext));
  const payload=envelope.compression==="gzip"
   ?await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer()
   :raw;
  const d=JSON.parse(new TextDecoder().decode(payload));
  if(d.synthetic!==false||!/^\d{4}-\d{2}-\d{2}$/.test(d.asOf)||!d.current_valuation||!String(d.source).includes("Tushare"))throw Error("不是有效的Tushare个人快照");
  return d
 }
 function accept(d){if(current&&d.asOf<current.asOf&&Object.keys(current.sentiment||{}).length)throw Error("拒绝加载更旧的数据");current=d;window.dispatchEvent(new CustomEvent("tushare:data",{detail:d}));return d}
 async function load(pw= password(),file,{marketFirst=false,channel="both"}={}){
  if(!pw)throw Error("首次使用需输入独立数据查看密码");
  const id=++requestId;
  if(marketFirst&&!file){
   const individualName="private-individual-valuation.enc.json";
   let market,individual;
   function show(){
    if(id!==requestId)return;
    try{sessionStorage.setItem(KEY,pw)}catch{}
    if(market){
     const valuation=individual||current;
     accept({...market,valuation:valuation?.valuation||{},current_valuation:valuation?.current_valuation||{}});
    }else if(current&&Object.keys(current.sentiment||{}).length){
     accept({...current,valuation:individual.valuation,current_valuation:individual.current_valuation});
    }else{
     accept(individual);
    }
   }
   const individualLoad=channel==="market"?null:(async()=>{
    let envelope;
    try{envelope=await snapshot(new URL(individualName,location.href));}
    catch{envelope=await snapshot(INDIVIDUAL_URL);}
    const result=await decrypt(envelope,pw);
    if(result.audit?.individualHistoryVerified!==true)throw Error("个股快照未通过校验");
    individual=result;
    show();
   })();
   const marketLoad=channel==="individual"?null:(async()=>{
    const cycle=marketCycle();
    let cache,cached;
    try{
     cache=await caches.open(MARKET_CACHE);
     cached=await cache.match(marketCacheUrl());
    }catch{}
    const local=async()=>decrypt(await cached.clone().json(),pw);
    let result,download;
    if(cached?.headers.get("X-Workbench-Cycle")===cycle){
     try{result=await local();}catch{}
    }
    if(!result){
     try{
      download=await marketSnapshot();
      result=await decrypt(download,pw);
     }catch(error){
      if(!cached)throw error;
      download=null;
      result=await local();
     }
    }
    if(!["verified_pdf_model","partial_pdf_model"].includes(result.audit?.state)||!Object.keys(result.sentiment||{}).length||!Object.keys(result.bias||{}).length)throw Error("市场快照尚未就绪");
    market=result;
    show();
    if(cache&&download){
     try{await cache.put(marketCacheUrl(),new Response(JSON.stringify(download),{headers:{"X-Workbench-Cycle":cycle}}));}catch{}
    }
   })();
   await Promise.allSettled([individualLoad,marketLoad]);
   if(id!==requestId)return current;
   if(!market&&!individual)throw Error("两个快照都未能读取或解密，请检查网络和独立查看密码");
   if(!market&&channel!=="individual")throw Error("个股估值已加载，市场快照暂不可用");
   if(!individual&&channel!=="market")throw Error("市场数据已加载，个股估值快照暂不可用");
   return current;
  }
  let e;
  if(file){e=JSON.parse(await file.text())}
  else{
   let res=await fetch(BASE_SNAPSHOT_URL+"?v="+Date.now(),{cache:"no-store"});
   if(res.status===404){res=await fetch(INDIVIDUAL_URL+"?v="+Date.now(),{cache:"no-store"});}
   if(!res.ok)throw Error("云端全市场和独立个股快照尚未发布（HTTP "+res.status+"）");
   e=await res.json()
  }
  let d;try{d=await decrypt(e,pw)}catch{throw Error("解密失败：请核对独立查看密码")}
  if(!file){
   try{
    const response=await fetch(INDIVIDUAL_URL+"?v="+Date.now(),{cache:"no-store"});
    if(response.ok){
     const individual=await decrypt(await response.json(),pw);
     if(individual.asOf===d.asOf&&individual.audit?.individualHistoryVerified===true){
      d={...d,current_valuation:{...d.current_valuation,...individual.current_valuation},
         valuation:{...d.valuation,...individual.valuation},
         audit:{...d.audit,individualDividend:individual.audit.individual},
         warnings:[...new Set([...(d.warnings||[]),"独立核验个股的股息率使用近12个月已实施现金派息重算；其他个股仍为Tushare原始口径。"])]};
     }
    }
   }catch(_){ /* Preserve authenticated full-market snapshot. */ }
   try{
    const marketUrl="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/private-pdf-market.enc.json";
    const response=await fetch(marketUrl+"?v="+Date.now(),{cache:"no-store"});
    if(response.ok){
     const pdf=await decrypt(await response.json(),pw);
     if(pdf.asOf===d.asOf&&["verified_pdf_model","partial_pdf_model"].includes(pdf.audit?.state)&&Object.keys(pdf.sentiment||{}).length&&Object.keys(pdf.bias||{}).length){
      d={...d,sentiment:pdf.sentiment,bias:pdf.bias,mode:pdf.mode,
         audit:{...d.audit,pdfMarket:pdf.audit},warnings:[...new Set([...(pdf.warnings||[]),...(d.warnings||[]).filter(w=>!w.includes("前三个全市场口径")&&!w.includes("行业时点分类未通过"))])]};
     }
    }
   }catch(_){ /* Keep authenticated individual or market snapshot if independent PDF data is not available. */ }
  }
  loadedEnvelope=e;try{sessionStorage.setItem(KEY,pw)}catch{}
  return accept(d)
 }
 function clear(){requestId++;try{caches.delete(MARKET_CACHE).catch(()=>{})}catch{}current=null;loadedEnvelope=null;try{sessionStorage.removeItem(KEY)}catch{}window.dispatchEvent(new CustomEvent("tushare:clear"))}
 window.TusharePrivate={load,clear,get:()=>current,hasPassword:()=>!!password()};
})();