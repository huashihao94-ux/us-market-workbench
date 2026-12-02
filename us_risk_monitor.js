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
function peakChart(s){
 const id="sharpeChart";if(charts[id]){charts[id].destroy();delete charts[id]}
 if(!window.Chart||!s?.history?.length)return;
 const rows=s.history.filter(r=>Number.isFinite(r.v)),n=rows.length,pre=126,post=252;
 const make=(idx)=>rows.slice(Math.max(0,idx-pre),Math.min(n,idx+post+1)).map(r=>({x:rows.indexOf(r)-idx,y:r.v,d:r.d}));
 let start=Math.max(0,n-252),cur=start;
 for(let i=start+1;i<n;i++)if(rows[i].v>=rows[cur].v)cur=i;
 const seen=new Set(),sets=[],colors=["#8296ad","#c0a1b1","#b8a880","#8f9ac0","#94b4a2","#ae91bd"];
 const historical=(p,name,color)=>{const idx=rows.findIndex(r=>r.d===p?.date);if(idx<0||seen.has(idx)||idx===cur)return;seen.add(idx);sets.push({label:name,data:make(idx),borderColor:color,borderWidth:1.5,pointRadius:0,pointHoverRadius:4,tension:0,spanGaps:false})};
 historical(s.high,"全样本最高峰","#ffbd69");
 for(const [i,e] of (s.events||[]).entries())historical(e.high,e.name,colors[i%colors.length]);
 const now=make(cur);
 sets.push({label:"当前周期（截至 "+s.asof+"）",data:now,borderColor:"#62d8e7",borderWidth:3.5,pointRadius:0,pointHoverRadius:5,tension:0,spanGaps:false,order:-2});
 sets.push({label:"最新值 "+fmt(s.value),data:[now.at(-1)],showLine:false,pointRadius:6,pointBackgroundColor:"#68d5b0",borderColor:"#68d5b0",order:-3});
 sets.push({label:"历史最高水平 "+fmt(s.high.value),data:[{x:-pre,y:s.high.value},{x:post,y:s.high.value}],borderColor:"#ffbd69",borderDash:[6,5],borderWidth:1,pointRadius:0,order:5});
 sets.push({label:"历史最低水平 "+fmt(s.low.value),data:[{x:-pre,y:s.low.value},{x:post,y:s.low.value}],borderColor:"#ff7789",borderDash:[6,5],borderWidth:1,pointRadius:0,order:5});
 const guide={id:"peakGuide",beforeDatasetsDraw(c){const {ctx,scales,chartArea}=c;const x=scales.x.getPixelForValue(0);ctx.save();ctx.strokeStyle="#a8b6c9";ctx.setLineDash([4,4]);ctx.beginPath();ctx.moveTo(x,chartArea.top);ctx.lineTo(x,chartArea.bottom);ctx.stroke();ctx.restore()}};
 charts[id]=new Chart($(id),{type:"line",data:{datasets:sets},plugins:[guide],options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:"nearest",intersect:false},scales:{x:{type:"linear",min:-pre,max:post,title:{display:true,text:"相对峰值的交易日（峰前 ← 0 → 峰后）",color:"#90a1b6"},ticks:{stepSize:63,color:"#9aacc1",callback:v=>v===0?"峰值":v>0?"+"+v:v},grid:{color:"#27364b"}},y:{title:{display:true,text:"252日滚动夏普比率",color:"#90a1b6"},ticks:{color:"#9aacc1"},grid:{color:"#27364b"}}},plugins:{legend:{position:"bottom",labels:{color:"#bdccdd",boxWidth:14}},tooltip:{callbacks:{title:items=>{const r=items[0].raw;return (r.d||"参考水平")+" · "+(r.x===0?"峰值日":"相对峰值 "+r.x+" 日")},label:item=>item.dataset.label+"："+fmt(item.parsed.y)}}}}});
 $("sharpeCycle").textContent="当前周期峰值 "+fmt(rows[cur].v)+"（"+rows[cur].d+"） · 最新 "+fmt(s.value)+" · 距本轮峰值 "+fmt(s.value-rows[cur].v)+" · 峰后 "+(n-1-cur)+" 个交易日。";
}
function renderCape(c){
 const id="capeChart",status=$("capeStatus");if(!status)return;
 if(charts[id]){charts[id].destroy();delete charts[id]}
 if(!c?.history?.length){status.textContent="尚未取得席勒原始月度数据，暂不显示估值。";return}
 const current=c.estimate||{d:c.asof,v:c.value},isEst=!!c.estimate;
 $("capeValue").textContent=fmt(current.v)+" 倍";
 $("capeDate").textContent=(isEst?"日收盘估算 "+current.d:"正式月度值 "+c.asof.slice(0,7))+(c.stale?" · 旧缓存":"");
 const rank=100*(c.history.filter(r=>r.v<current.v).length+.5*c.history.filter(r=>r.v===current.v).length)/c.history.length;
 $("capeMetrics").innerHTML=metric("历史最高",fmt(c.high.v)+" 倍",c.high.d.slice(0,7))+metric("距历史最高",fmt(current.v-c.high.v)+" 倍","相差 "+fmt(100*(current.v/c.high.v-1))+"%")+metric("历史分位",fmt(rank)+"%","正式月度样本");
 status.textContent="原始月度数据："+c.history[0].d.slice(0,7)+" 至 "+c.asof.slice(0,7)+"；末月 CAPE "+fmt(c.value)+" 倍。"+(isEst?" 最新点为固定末月盈利及物价口径、以标普500日收盘价推算的估算值，并非正式日频CAPE。":"");
 const years=Number($("capeYears").value),rows=rowsFor(c.history,years);
 const pts=rows.map(r=>({x:Date.parse(r.d),y:r.v,d:r.d}));
 const series=[{label:"席勒PE月度历史",data:pts,borderColor:"#79b6ed",borderWidth:1.7,pointRadius:0,pointHoverRadius:4,tension:0}];
 for(const p of c.peaks||[]){if(p.d<rows[0].d)continue;series.push({label:p.name+" "+fmt(p.v),data:[{x:Date.parse(p.d),y:p.v,d:p.d}],showLine:false,pointRadius:5,borderColor:"#ffbd69",pointBackgroundColor:"#ffbd69"})}
 if(isEst){series.push({label:"最新收盘估算 "+fmt(current.v),data:[pts.at(-1),{x:Date.parse(current.d),y:current.v,d:current.d}],borderColor:"#ff7789",borderDash:[4,3],borderWidth:2,pointRadius:4})}
 else series.push({label:"最新月度 "+fmt(current.v),data:[{x:Date.parse(current.d),y:current.v,d:current.d}],showLine:false,pointRadius:5,borderColor:"#ff7789",pointBackgroundColor:"#ff7789"});
 series.push({label:"当前估值水平",data:[{x:pts[0].x,y:current.v},{x:Date.parse(current.d),y:current.v}],borderDash:[6,5],borderColor:"#ff7789",borderWidth:1,pointRadius:0});
 if(window.Chart)charts[id]=new Chart($(id),{type:"line",data:{datasets:series},options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:"nearest",intersect:false},scales:{x:{type:"linear",ticks:{maxTicksLimit:9,color:"#9aacc1",callback:v=>new Date(v).getUTCFullYear()},grid:{color:"#27364b"}},y:{min:0,title:{display:true,text:"席勒市盈率（倍）",color:"#90a1b6"},ticks:{color:"#9aacc1"},grid:{color:"#27364b"}}},plugins:{legend:{position:"bottom",labels:{color:"#bdccdd",boxWidth:14}},tooltip:{callbacks:{title:a=>a[0].raw.d||new Date(a[0].parsed.x).toISOString().slice(0,10),label:a=>a.dataset.label+"："+fmt(a.parsed.y)+" 倍"}}}}});
 $("capePeaks").innerHTML='<table><thead><tr><th>历史阶段</th><th>峰值月份</th><th>席勒PE</th><th>当前－峰值</th></tr></thead><tbody>'+(c.peaks||[]).map(p=>'<tr><td>'+esc(p.name)+'</td><td>'+esc(p.d.slice(0,7))+'</td><td>'+fmt(p.v)+'</td><td>'+fmt(current.v-p.v)+'</td></tr>').join("")+'</tbody></table>';
}
function renderTrailingPE(c){
 const id="peTTMChart",status=$("peTTMStatus");if(!status)return;
 if(charts[id]){charts[id].destroy();delete charts[id]}
 if(!c?.history?.length){status.textContent="尚未取得标普500历史盈利数据，暂不显示估值。";return}
 const current=c.estimate||{d:c.asof,v:c.value},isEst=!!c.estimate;
 $("peTTMValue").textContent=fmt(current.v)+" 倍";
 $("peTTMDate").textContent=(isEst?"日收盘估算 "+current.d:"正式月度值 "+c.asof.slice(0,7))+(c.stale?" · 旧缓存":"");
 const rank=100*(c.history.filter(r=>r.v<current.v).length+.5*c.history.filter(r=>r.v===current.v).length)/c.history.length;
 $("peTTMMetrics").innerHTML=metric("历史最高",fmt(c.high.v)+" 倍",c.high.d.slice(0,7))+metric("距历史最高",fmt(current.v-c.high.v)+" 倍","相差 "+fmt(100*(current.v/c.high.v-1))+"%")+metric("历史分位",fmt(rank)+"%","正式月度样本");
 status.textContent="原始月度数据："+c.history[0].d.slice(0,7)+" 至 "+c.asof.slice(0,7)+"；末月 PE(TTM) "+fmt(c.value)+" 倍。"+(isEst?" 最新点为固定末月过去12个月盈利口径、以标普500日收盘价推算的估算值，并非正式日频PE。":"");
 const years=Number($("peTTMYears").value),rows=rowsFor(c.history,years);
 const pts=rows.map(r=>({x:Date.parse(r.d),y:r.v,d:r.d}));
 const series=[{label:"标普500 PE(TTM)月度历史",data:pts,borderColor:"#79b6ed",borderWidth:1.7,pointRadius:0,pointHoverRadius:4,tension:0}];
 for(const p of c.peaks||[]){if(p.d<rows[0].d)continue;series.push({label:p.name+" "+fmt(p.v),data:[{x:Date.parse(p.d),y:p.v,d:p.d}],showLine:false,pointRadius:5,borderColor:"#ffbd69",pointBackgroundColor:"#ffbd69"})}
 if(isEst){series.push({label:"最新收盘估算 "+fmt(current.v),data:[pts.at(-1),{x:Date.parse(current.d),y:current.v,d:current.d}],borderColor:"#ff7789",borderDash:[4,3],borderWidth:2,pointRadius:4})}
 else series.push({label:"最新月度 "+fmt(current.v),data:[{x:Date.parse(current.d),y:current.v,d:current.d}],showLine:false,pointRadius:5,borderColor:"#ff7789",pointBackgroundColor:"#ff7789"});
 series.push({label:"当前估值水平",data:[{x:pts[0].x,y:current.v},{x:Date.parse(current.d),y:current.v}],borderDash:[6,5],borderColor:"#ff7789",borderWidth:1,pointRadius:0});
 if(window.Chart)charts[id]=new Chart($(id),{type:"line",data:{datasets:series},options:{responsive:true,maintainAspectRatio:false,animation:false,interaction:{mode:"nearest",intersect:false},scales:{x:{type:"linear",ticks:{maxTicksLimit:9,color:"#9aacc1",callback:v=>new Date(v).getUTCFullYear()},grid:{color:"#27364b"}},y:{min:0,title:{display:true,text:"标普500市盈率(TTM)（倍）",color:"#90a1b6"},ticks:{color:"#9aacc1"},grid:{color:"#27364b"}}},plugins:{legend:{position:"bottom",labels:{color:"#bdccdd",boxWidth:14}},tooltip:{callbacks:{title:a=>a[0].raw.d||new Date(a[0].parsed.x).toISOString().slice(0,10),label:a=>a.dataset.label+"："+fmt(a.parsed.y)+" 倍"}}}}});
 $("peTTMPeaks").innerHTML='<table><thead><tr><th>历史阶段</th><th>峰值月份</th><th>标普500 PE(TTM)</th><th>当前－峰值</th></tr></thead><tbody>'+(c.peaks||[]).map(p=>'<tr><td>'+esc(p.name)+'</td><td>'+esc(p.d.slice(0,7))+'</td><td>'+fmt(p.v)+'</td><td>'+fmt(current.v-p.v)+'</td></tr>').join("")+'</tbody></table>';
}
function render(){
 renderCape(data?.cape);
 renderTrailingPE(data?.cape?.trailingPE);
 const t=data?.treasury,v=data?.vix,s=data?.sharpe?.[$("sharpeIndex").value],year=Number($("riskYears").value);
 $("sharpeDate").textContent=label(s);$("treasuryDate").textContent=label(t);$("vixDate").textContent=label(v);
 $("sharpeValue").textContent=s?fmt(s.value):"—";
 $("sharpeMetrics").innerHTML=s?metric("样本历史最高",fmt(s.high.value),s.high.date)+metric("距历史最高",fmt(s.value-s.high.value),"比率差，非百分比")+metric("距历史最低",fmt(s.value-s.low.value),"最低 "+fmt(s.low.value)+" / "+s.low.date):"";
 $("sharpeCoverage").textContent=s?"实际历史："+s.history[0].d+" 至 "+s.asof+"；价格指数不含股息。":"等待真实历史数据。";
 $("sharpeEvents").innerHTML=events(s,"");
 peakChart(s);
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
$("capeYears").onchange=render;$("peTTMYears").onchange=render;$("sharpeIndex").onchange=render;$("riskYears").onchange=render;$("riskRefresh").onclick=()=>refresh();
document.addEventListener("market:refresh",e=>refresh(e.detail?.index));refresh();
})();