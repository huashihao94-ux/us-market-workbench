/* US macro risk dashboard; dates are observation dates, not page refresh time. */
(function(){
"use strict";
const $=id=>document.getElementById(id),root=$("usRiskPanel");if(!root)return;
const fmt=(v,d=2)=>typeof v==="number"&&Number.isFinite(v)?v.toFixed(d):"—";
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const source="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/data.json";
let data=null,charts={},lastRead=null,busy=false;
const label=(s)=>s?esc(s.asof)+(s.stale?" · 旧缓存":""):"暂无数据";
const num=(s,u="")=>fmt(s)+u;
function showChart(id,rows,name,unit,highlight=[]){
 if(charts[id]){charts[id].destroy();delete charts[id]}
 if(!window.Chart||!Array.isArray(rows)||!rows.length)return;
 const pts=rows.map(r=>({x:Date.parse(r.d),y:r.v})).filter(r=>Number.isFinite(r.x)&&Number.isFinite(r.y));
 if(!pts.length)return;
 const sets=[{label:name,data:pts,borderColor:"#62d8e7",borderWidth:1.7,pointRadius:0,pointHoverRadius:4,tension:0}];
 for(const mark of highlight){if(!mark||!Number.isFinite(mark.value)||!mark.date)continue;let x=Date.parse(mark.date);if(x<pts[0].x||x>pts.at(-1).x)continue;sets.push({label:mark.label,data:[{x,y:mark.value}],showLine:false,pointRadius:5,pointBackgroundColor:mark.color||"#ffbd69",borderColor:mark.color||"#ffbd69"})}
 charts[id]=new Chart($(id),{type:"line",data:{datasets:sets},options:{responsive:true,maintainAspectRatio:false,animation:false,normalized:true,interaction:{mode:"nearest",intersect:false},scales:{x:{type:"linear",ticks:{maxTicksLimit:7,color:"#9aacc1",callback:v=>new Date(v).toISOString().slice(0,10)},grid:{color:"#27364b"}},y:{ticks:{color:"#9aacc1",callback:v=>v+unit},grid:{color:"#27364b"}}},plugins:{legend:{position:"bottom",labels:{color:"#bdccdd",boxWidth:12}},tooltip:{callbacks:{title:items=>new Date(items[0].parsed.x).toISOString().slice(0,10),label:item=>item.dataset.label+" "+fmt(item.parsed.y)+unit}}}}});
}
function metric(label,v,sub=""){return '<div class="metric"><small>'+esc(label)+'</small><strong>'+esc(v)+'</strong><small>'+esc(sub)+'</small></div>'}
function rowsFor(a,years){if(!years||!a?.length)return a||[];let cut=new Date(a.at(-1).d);cut.setUTCFullYear(cut.getUTCFullYear()-years);return a.filter(r=>r.d>=cut.toISOString().slice(0,10))}
function events(s,unit){
 if(!s?.events?.length)return '<p class="muted small">当前数据源没有足够完整的股灾阶段历史，暂不显示。</p>';
 return '<table><thead><tr><th>阶段（预设观察窗口）</th><th>阶段最高</th><th>阶段最低</th><th>当前－阶段最高</th><th>当前－阶段最低</th><th>同期指数最大回撤</th></tr></thead><tbody>'+s.events.map(e=>'<tr><td>'+esc(e.name)+'</td><td>'+fmt(e.high.value)+unit+'<br><small>'+esc(e.high.date)+'</small></td><td>'+fmt(e.low.value)+unit+'<br><small>'+esc(e.low.date)+'</small></td><td>'+fmt(s.value-e.high.value)+(unit==="%"?"百分点":"")+'</td><td>'+fmt(s.value-e.low.value)+(unit==="%"?"百分点":"")+'</td><td>'+fmt(e.drawdown)+'%</td></tr>').join("")+'</tbody></table>';
}
function render(){
 const t=data?.treasury,v=data?.vix,s=data?.sharpe?.[$("sharpeIndex").value],year=Number($("riskYears").value);
 $("sharpeDate").textContent=label(s);$("treasuryDate").textContent=label(t);$("vixDate").textContent=label(v);
 $("sharpeValue").textContent=s?fmt(s.value):"—";
 $("sharpeMetrics").innerHTML=s?metric("样本历史最高",fmt(s.high.value),s.high.date)+metric("距历史最高",fmt(s.value-s.high.value),"比率差，非百分比")+metric("样本历史分位",num(s.percentile,"%"),"最低 "+fmt(s.low.value)+" / "+s.low.date):"";
 $("sharpeCoverage").textContent=s?"实际历史："+s.history[0].d+" 至 "+s.asof+"；价格指数不含股息。":"等待真实历史数据。";
 $("sharpeEvents").innerHTML=events(s,"");
 showChart("sharpeChart",rowsFor(s?.history,year),"252日滚动夏普","",s?[{...s.high,label:"历史最高"},{...s.low,label:"历史最低",color:"#ff7789"},...s.events.map(e=>({...e.low,label:e.name,color:"#ff7789"})),{date:s.asof,value:s.value,label:"最新",color:"#68d5b0"}]:[]);
 $("treasuryValue").textContent=t?num(t.value,"%"):"—";
 $("treasuryMetrics").innerHTML=t?metric("全样本最高",num(t.high.value,"%"),t.high.date)+metric("距历史最高",fmt(t.value-t.high.value)+"百分点","近10年最高 "+num(t.high10.value,"%"))+metric("近10年分位",num(t.percentile10,"%"),"全样本 "+num(t.percentile,"%")):"";
 $("treasuryCoverage").textContent=t?"实际历史："+t.history[0].d+" 至 "+t.asof+"；FRED H.15。":"等待真实历史数据。";
 $("treasuryEvents").innerHTML=events(t,"%");
 showChart("treasuryChart",rowsFor(t?.history,year),"10年美债收益率","%",t?[{...t.high,label:"历史最高"},{...t.high10,label:"近10年最高"},{date:t.asof,value:t.value,label:"最新",color:"#68d5b0"}]:[]);
 const val=v?.value,levels=[{max:15,label:"平静",color:"#68d5b0"},{max:20,label:"正常",color:"#91c8a4"},{max:30,label:"紧张",color:"#ffbd69"},{max:40,label:"恐慌",color:"#ff8b76"},{max:Infinity,label:"极端恐慌",color:"#ff7789"}];
 const l=Number.isFinite(val)?levels.find(x=>val<x.max):null;
 $("vixValue").textContent=fmt(val);$("vixMood").textContent=l?l.label:"等待数据";$("vixMood").style.color=l?.color||"";
 const angle=Number.isFinite(val)?Math.PI*(1-Math.max(0,Math.min(50,val))/50):null;
 const needle=$("vixNeedle");needle.style.visibility=angle===null?"hidden":"visible";if(angle!==null){needle.setAttribute("x2",160+105*Math.cos(angle));needle.setAttribute("y2",140-105*Math.sin(angle));needle.setAttribute("stroke",l.color)}
 $("vixMetrics").innerHTML=v?metric("较上一交易日",fmt(v.change)+"点")+metric("5日 / 20日均值",fmt(v.mean5)+" / "+fmt(v.mean20))+metric("近252日分位",num(v.percentile,"%"),"历史最高 "+fmt(v.high.value)+" / "+v.high.date)+metric("最近VIX≥30",v.last30||"—",v.source):"";
 showChart("vixChart",v?.history,"VIX收盘值","",v?[{date:v.asof,value:v.value,label:"最新",color:"#68d5b0"}]:[]);
}
async function refresh(payload){
 if(busy)return;busy=true;const old=data?.updatedAt;
 $("riskRefreshStatus").textContent="正在读取最新已生成的风险数据…";
 try{
  let j=payload;
  if(!j){let r=await fetch(source+"?t="+Date.now(),{cache:"no-store"});if(!r.ok)throw Error("HTTP "+r.status);j=await r.json()}
  if(!j.riskMonitor)throw Error("后台尚未生成新观察盘数据");
  data=j.riskMonitor;lastRead=new Date().toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false});
  render();$("riskRefreshStatus").textContent="后台计算："+new Date(data.updatedAt).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false})+" 北京时间 · 本次读取："+lastRead+(old===data.updatedAt?" · 与上次相同":"")+(data.errors?.length?" · 部分接口异常，请检查各项日期与旧缓存标记":"");
 }catch(e){$("riskRefreshStatus").textContent="尚未更新："+e.message+(data?"；保留原观察数据。":"；不显示模拟值。")}
 finally{busy=false}
}
$("sharpeIndex").onchange=render;$("riskYears").onchange=render;$("riskRefresh").onclick=()=>refresh();
document.addEventListener("market:refresh",e=>refresh(e.detail?.index));refresh();
})();