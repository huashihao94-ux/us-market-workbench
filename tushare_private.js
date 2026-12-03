/* Shared private snapshot loader. No token, no plaintext persistence. */
(function(){
 "use strict";
 const KEY="workbench-view-session-v1", URL="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/private-workbench.enc.json", INDIVIDUAL_URL="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/private-individual-valuation.enc.json";
 let current=null,loadedEnvelope=null,requestId=0;
 const MARKET="private-pdf-market.enc.json";
 async function snapshot(url){
  const response=await fetch(url,{signal:AbortSignal.timeout(22000)});
  if(!response.ok)throw Error("HTTP "+response.status);
  return response.json();
 }
 async function marketSnapshot(){
  try{return await snapshot(new URL(MARKET,location.href));}
  catch{return snapshot(new URL(MARKET,URL));}
 }
 const bytes=s=>Uint8Array.from(atob(s),x=>x.charCodeAt(0));
 function password(){try{return sessionStorage.getItem(KEY)||""}catch{return ""}}
 async function decrypt(envelope,pw){
  if(envelope.version!==1||envelope.iterations!==600000)throw Error("不支持的加密文件");
  const k=await crypto.subtle.importKey("raw",new TextEncoder().encode(pw),"PBKDF2",false,["deriveKey"]);
  const aes=await crypto.subtle.deriveKey({name:"PBKDF2",hash:"SHA-256",salt:bytes(envelope.salt),iterations:600000},k,{name:"AES-GCM",length:256},false,["decrypt"]);
  const raw=await crypto.subtle.decrypt({name:"AES-GCM",iv:bytes(envelope.iv)},aes,bytes(envelope.ciphertext));
  const d=JSON.parse(new TextDecoder().decode(raw));
  if(d.synthetic!==false||!/^\d{4}-\d{2}-\d{2}$/.test(d.asOf)||!d.current_valuation||!String(d.source).includes("Tushare"))throw Error("不是有效的Tushare个人快照");
  return d
 }
 function accept(d){if(current&&d.asOf<current.asOf)throw Error("拒绝加载更旧的数据");current=d;window.dispatchEvent(new CustomEvent("tushare:data",{detail:d}));return d}
 async function load(pw= password(),file,{marketFirst=false}={}){
  if(!pw)throw Error("首次使用需输入独立数据查看密码");
  const id=++requestId;
  if(marketFirst&&!file){
   let envelope;
   try{envelope=await marketSnapshot();}
   catch{throw Error("市场快照下载失败或超时，请点刷新数据重试");}
   let market;
   try{market=await decrypt(envelope,pw);}
   catch{throw Error("市场快照解密失败，请核对独立查看密码");}
   if(!["verified_pdf_model","partial_pdf_model"].includes(market.audit?.state)||!Object.keys(market.sentiment||{}).length||!Object.keys(market.bias||{}).length)throw Error("市场快照尚未就绪");
   if(id!==requestId)return current;
   try{sessionStorage.setItem(KEY,pw)}catch{}
   accept(market);
   loadValuation(pw,market,id);
   return market;
  }
  let e;
  if(file){e=JSON.parse(await file.text())}
  else{
   let res=await fetch(URL+"?v="+Date.now(),{cache:"no-store"});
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
 async function loadValuation(pw,market,id){
  const files=await Promise.allSettled([URL,INDIVIDUAL_URL].map(async url=>decrypt(await snapshot(url),pw)));
  if(id!==requestId)return;
  const [base,individual]=files.map(result=>result.status==="fulfilled"&&(result.value.asOf===market.asOf||result.value.audit?.individualHistoryVerified===true)?result.value:null);
  const verified=individual?.audit?.individualHistoryVerified===true?individual:null;
  if(base||verified)accept({...market,
   current_valuation:{...base?.current_valuation,...verified?.current_valuation},
   valuation:{...base?.valuation,...verified?.valuation},
   audit:{...base?.audit,...market.audit}
  });
 }
 function clear(){requestId++;current=null;loadedEnvelope=null;try{sessionStorage.removeItem(KEY)}catch{}window.dispatchEvent(new CustomEvent("tushare:clear"))}
 window.TusharePrivate={load,clear,get:()=>current,hasPassword:()=>!!password()};
})();