/* Public-safe A-share historical backfill progress. Does NOT fetch paid stock data.
   The live A-share snapshot remains encrypted and unlocked separately. */
(function(){
"use strict";
const SOURCE="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/tushare-backfill-status.json";
function statusText(d){
 if(!d || typeof d!=="object" || !Number.isInteger(d.totalTradeDays) || !Number.isInteger(d.cachedAfter))
   return "历史数据库：尚未发布正式分批进度；已单独验收4个2017年交易日的加密断点续传。";
 const all=d.totalTradeDays,done=d.cachedAfter;
 if(all<=0 || done<0 || done>all)return "历史数据库：进度记录无效，未显示未经核实的数字。";
 const pct=(100*done/all).toFixed(1);
 const when=d.generatedAt||"时间未知";
 const result=d.batchOutcome==="failure"||d.state==="error"?" · 最近一次采集失败（已保存的有效数据不丢失）":"";
 const completed=d.state==="complete"?" · 历史交易日覆盖已完成":" · 历史回补中";
 const next=d.nextMissingDate?" · 下个待补交易日 "+d.nextMissingDate:"";
 return "Tushare历史库真实进度："+done+" / "+all+" 个交易日（"+pct+"%）"+completed+
        next+" · 统计时间 "+when+result+"。股息率及历史分位仍须等完整数据核验后才能发布。";
}
async function refresh(){
 const node=document.getElementById("tushareBackfillProgress");
 if(!node)return;
 try{
   const response=await fetch(SOURCE+"?t="+Date.now(),{cache:"no-store"});
   if(!response.ok)throw Error("status not published");
   const result=await response.json();
   node.textContent=statusText(result);
   const mainStatus=document.getElementById("status");
   if(mainStatus && !(window.TusharePrivate?.get?.()) &&
      (mainStatus.textContent.includes("等待私人数据快照") ||
       mainStatus.textContent.includes("尚未连接已验证行情数据"))) {
     mainStatus.textContent=result.state==="complete"
       ? "历史采集已完成，正在等待加密快照完成计算和发布。请勿把采集完成等同于页面可用。"
       : "历史数据正在真实分批回补：已入库 "+result.cachedAfter+" / "+result.totalTradeDays+
         " 个交易日，剩余 "+result.remainingTradeDays+
         " 个。完整历史PE/PB/股息率分位尚未发布；无需上传文件或重复输入Tushare Token。";
   }
 }catch(_){
   node.textContent="历史进度暂时无法读取，请查看 GitHub 数据中心运行记录。";
 }
}
function start(){
 const main=document.querySelector("main");
 if(!main)return;
 const element=document.createElement("p");
 element.id="tushareBackfillProgress";
 element.setAttribute("role","status");
 element.style.cssText="margin:9px 0;padding:12px 14px;border:1px solid #425876;border-radius:9px;font-size:13px;line-height:1.65;color:#b8d8ef;background:#122237";
 element.textContent="正在核对历史数据库的实际回补进度…";
 main.prepend(element);
 refresh();
 document.addEventListener("market:refresh",refresh);
}
if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",start);
else start();
})();
