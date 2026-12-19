/* Personal-use, local-only data visualization. No licensed observations are included in this repository. */
(function(){
"use strict";
const DAY=86400000, SP="SP500", HY="BAMLH0A0HYM2", STORAGE="credit-comparison-local-v1";
const dateNum=s=>Date.parse(s+"T00:00:00Z");
const validDate=s=>/^\d{4}-\d{2}-\d{2}$/.test(s)&&Number.isFinite(dateNum(s))&&new Date(dateNum(s)).toISOString().slice(0,10)===s;
function readCSV(csv){
  if(typeof csv!=="string"||csv.length>2e6)throw new Error("CSV 文件过大或格式无效");
  const rows=csv.replace(/^\uFEFF/,"").trim().split(/\r?\n/);
  const split=s=>s.split(",").map(v=>v.trim().replace(/^"|"$/g,""));
  const head=split(rows.shift()||"").map(s=>s.toUpperCase());
  const di=head.findIndex(s=>s==="DATE"||s==="OBSERVATION_DATE"), si=head.indexOf(SP), hi=head.indexOf(HY);
  if(di<0||si<0||hi<0)throw new Error("请导入同时含 SP500 和 BAMLH0A0HYM2 的原始CSV");
  const result=new Map(); const number=(s,positive)=>{
    if(s===undefined||s===""||s===".")return null;
    const v=Number(s);return Number.isFinite(v)&&(positive?v>0:v>=0)?v:null;
  };
  for(const row of rows){
    if(!row.trim())continue;
    const a=split(row),d=a[di];if(!validDate(d))continue;
    const sp=number(a[si],true),raw=number(a[hi],false);
    if(sp===null&&raw===null)continue;
    const rec={d,sp,hy:raw===null?null:Number((raw*100).toFixed(4))};
    const prev=result.get(d);if(prev&&(prev.sp!==rec.sp||prev.hy!==rec.hy))throw new Error("CSV 存在日期重复且数值不一致");
    result.set(d,rec);
  }
  const points=Array.from(result.values()).sort((a,b)=>a.d.localeCompare(b.d));
  if(points.filter(p=>p.sp!==null).length<2||points.filter(p=>p.hy!==null).length<2)throw new Error("两个指标的有效数据均需至少2个观测日");
  return points;
}
function niceScale(values,target){
  if(!values.length)return null;
  const min=Math.min(...values),max=Math.max(...values);
  const pad=Math.max((max-min)*.06,Math.abs(max)*.007,0.01);
  const raw=(max-min+pad*2)/target, pow=10**Math.floor(Math.log10(raw)), norm=raw/pow;
  const step=([1,2,2.5,5,10].find(x=>x>=norm)||10)*pow;
  return {min:Math.floor((min-pad)/step)*step,max:Math.ceil((max+pad)/step)*step,step};
}
function nearest(points,d){
  let lo=0,hi=points.length;
  while(lo<hi){const m=(lo+hi)>>1;if(dateNum(points[m].d)<d)lo=m+1;else hi=m}
  if(lo===0)return points[0];if(lo===points.length)return points.at(-1);
  return Math.abs(dateNum(points[lo].d)-d)<Math.abs(dateNum(points[lo-1].d)-d)?points[lo]:points[lo-1];
}
function subtractMonths(timestamp,n){
  const d=new Date(timestamp),day=d.getUTCDate();d.setUTCDate(1);d.setUTCMonth(d.getUTCMonth()-n);
  const last=new Date(Date.UTC(d.getUTCFullYear(),d.getUTCMonth()+1,0)).getUTCDate();
  d.setUTCDate(Math.min(day,last));return d.getTime();
}
const PERIODS={"1m":1,"1y":12,"5y":60,"10y":120};
function makeRange(rows,period="all"){
  if(!rows.length)return {rows:[],start:Date.now()-365*DAY,end:Date.now(),limited:false};
  const sp=rows.find(p=>Number.isFinite(p.sp)),hy=rows.find(p=>Number.isFinite(p.hy));
  const commonStart=dateNum(sp&&hy?(sp.d>hy.d?sp.d:hy.d):rows[0].d);
  const first=period==="all"?commonStart:dateNum(rows[0].d);
  const last=dateNum(rows.at(-1).d);
  const requested=PERIODS[period]?subtractMonths(last,PERIODS[period]):first;
  const start=Math.max(first,requested),end=Math.max(last,start+DAY);
  return {rows:rows.filter(p=>dateNum(p.d)>=start&&dateNum(p.d)<=end),start,end,limited:period!=="all"&&first>requested+7*DAY};
}
function dateTicks(start,end,mobile){
  const span=(end-start)/DAY,daily=span<=65,step=daily?(mobile?7:5):span<=400?(mobile?3:2):span<=1100?(mobile?6:3):span<=2200?(mobile?12:6):12;
  const first=new Date(start);if(!daily){first.setUTCDate(1);if(first.getTime()<start)first.setUTCMonth(first.getUTCMonth()+1)}
  const ticks=[];for(let t=first.getTime();t<=end;){ticks.push(new Date(t).toISOString().slice(0,10));const d=new Date(t);if(daily)d.setUTCDate(d.getUTCDate()+step);else d.setUTCMonth(d.getUTCMonth()+step);t=d.getTime()}
  if(ticks.length<2&&end>start+DAY) return [new Date(start).toISOString().slice(0,10),new Date(end).toISOString().slice(0,10)];
  return ticks;
}
function buildVixRows(publicData){
  const sp=publicData?.indices?.sp500?.recent||[],vix=publicData?.riskMonitor?.vix?.history||[];
  const m=new Map(sp.filter(p=>validDate(p.d)&&Number.isFinite(p.v)&&p.v>0).map(p=>[p.d,p.v]));
  const v=new Map(vix.filter(p=>validDate(p.d)&&Number.isFinite(p.v)&&p.v>=0).map(p=>[p.d,p.v]));
  return [...v.keys()].filter(d=>m.has(d)).sort().map(d=>({d,sp:m.get(d),hy:v.get(d)}));
}
if(typeof module==="object"&&module.exports){module.exports={readCSV,niceScale,nearest,makeRange,dateTicks,subtractMonths,buildVixRows};return}
const canvas=document.getElementById("creditCompactPlot"),status=document.getElementById("creditStatus");
if(!canvas||!status)return;
const dateTag=document.getElementById("creditDate"),readout=document.getElementById("creditReadout");
const btn=document.getElementById("creditRefresh"),input=document.getElementById("creditImport");
const compactBox=document.getElementById("creditCompactBox"),originalBox=document.getElementById("creditOriginalFallback");
function showOriginal(){
  if(records.length||!originalBox||isVix())return;
  compactBox.style.display="none";originalBox.style.display="block";dateTag.textContent="原站对照图";
  
}
function showCompact(){if(compactBox)compactBox.style.display="block";if(originalBox)originalBox.style.display="none"}
let records=[],origin="",selected=null,loadedAt="",saved=false,busy=false,fallback=[],vixRecords=[],loadFailure="";
let mode="credit",modeChosen=false;const modeButtons=[...document.querySelectorAll("#creditModes [data-credit-mode]")],modeNote=document.getElementById("creditModeNote"),title=document.getElementById("creditTitle"),privateControls=document.getElementById("creditPrivateControls"),attribution=document.getElementById("creditAttribution");
const isVix=()=>mode==="vix";
const riskName=()=>isVix()?"VIX":"利差";
const riskUnit=()=>isVix()?"点":"bp";
let period="all";
const rangeLabel=document.getElementById("creditRangeLabel"),rangeButtons=[...document.querySelectorAll("#creditRanges [data-credit-range]")];
function commonRows(){return records.filter(r=>Number.isFinite(r.sp)&&Number.isFinite(r.hy))}
function visibleRows(){return makeRange(currentRows(),period).rows}
function choose(p){if(p)selected=dateNum(p.d);draw()}
function changePeriod(value){
  period=value;selected=null;
  for(const button of rangeButtons){const active=button.dataset.creditRange===period;button.setAttribute("aria-pressed",String(active));button.style.background=active?"#193b58":"#f4f7fa";button.style.color=active?"#fff":"#253746";}
  draw();
}
for(const button of rangeButtons)button.addEventListener("click",()=>changePeriod(button.dataset.creditRange));
const fmt=(v,k)=>v===null||!Number.isFinite(v)?"—":v.toLocaleString("en-US",{maximumFractionDigits:k==="sp"||isVix()?2:1});
function restore(){
  try{
    const obj=JSON.parse(localStorage.getItem(STORAGE)||"null");
    if(obj&&typeof obj.csv==="string"){records=readCSV(obj.csv);origin="本机已保存的 FRED CSV";loadedAt=obj.loadedAt||"";saved=true;selected=dateNum(commonRows().at(-1)?.d||records.at(-1).d);showCompact()}
  }catch(e){try{localStorage.removeItem(STORAGE)}catch{}}
}
function accept(csv,source){
  records=readCSV(csv);origin=source;loadedAt=new Date().toISOString();selected=dateNum(commonRows().at(-1)?.d||records.at(-1).d);saved=false;
  try{localStorage.setItem(STORAGE,JSON.stringify({csv,loadedAt}));saved=true}catch{}
  loadFailure="";modeChosen=true;showMode("credit");
}
// The activation payload is delivered to the individual user in the URL fragment.
 // Browsers do not send fragments to the web server. Values remain in this device.
async function activatePrivateFragment(){
  const match=/^#creditSpread~([A-Za-z0-9_-]{10,22000})$/.exec(location.hash);
  if(!match)return false;
  try{
    const encoded=match[1].replace(/-/g,"+").replace(/_/g,"/");
    const bytes=Uint8Array.from(atob(encoded.padEnd(Math.ceil(encoded.length/4)*4,"=")),c=>c.charCodeAt(0));
    if(typeof DecompressionStream!=="function")throw Error("当前浏览器不支持此快捷链接");
    const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate"));
    const plain=new Uint8Array(await new Response(stream).arrayBuffer());
    if(plain.length>50000)throw Error("链接数据过大");
    let cursor=0,day=0,sp=0,hy=0,lines=["observation_date,SP500,BAMLH0A0HYM2"];
    function decode(){let n=0,scale=1;for(let i=0;i<5&&cursor<plain.length;i++){const b=plain[cursor++];n+=(b&127)*scale;if(b<128)return n;scale*=128;}throw Error("链接数据不完整")}
    function unzig(n){return n%2===0?n/2:-(n+1)/2}
    while(cursor<plain.length){const code=decode(),flags=code%4,delta=Math.floor(code/4);day+=delta;if(delta<=0||day<10000||day>40000||!flags)throw Error("链接的日期无效");
      let a="",b="";if(flags&1){sp+=unzig(decode());if(sp<=0)throw Error("标普数值异常");a=(sp/100).toFixed(2)}
      if(flags&2){hy+=unzig(decode());if(hy<0)throw Error("利差数值异常");b=(hy/100).toFixed(2)}
      lines.push(new Date(day*DAY).toISOString().slice(0,10)+","+a+","+b);
    }
    const incoming=readCSV(lines.join("\n"));
    // Keep the longer history already present on this device when activating
    // a shorter snapshot; incoming observations replace only matching values.
    const merged=new Map(records.map(p=>[p.d,{...p}]));
    for(const p of incoming){const before=merged.get(p.d);merged.set(p.d,{d:p.d,sp:p.sp??before?.sp??null,hy:p.hy??before?.hy??null})}
    const csv=["observation_date,SP500,BAMLH0A0HYM2",...Array.from(merged.values()).sort((a,b)=>a.d.localeCompare(b.d)).map(p=>p.d+","+ (p.sp??"")+","+(p.hy===null?"":(p.hy/100).toFixed(2)))].join("\n");
    accept(csv,"私人快捷链接已载入 FRED 日频数据");
    history.replaceState(null,"",location.pathname+location.search+"#creditSpread");
    document.getElementById("creditSpread")?.scrollIntoView({block:"start"});
    return true;
  }catch(e){
    loadFailure="快捷链接无法读取："+e.message;
    updateText();showOriginal();return false;
  }
}
function currentRows(){return isVix()?vixRecords:records}
function lastOf(points,k){for(let i=points.length-1;i>=0;i--)if(Number.isFinite(points[i][k]))return points[i];return null}
function updateText(){
  const points=currentRows(),s=lastOf(points,"sp"),b=lastOf(points,"hy");
  if(isVix()){
    dateTag.textContent=s&&b?"截至 "+s.d:"读取现有行情";
    if(modeNote)modeNote.textContent="VIX 是股票市场预期波动率，不是高收益债信用利差。使用工作台已采集的同日数据。";
    status.textContent=s&&b?"标普500 / VIX 共同日线 "+s.d+" · "+points.length+"个有效交易日 · 随现有后台更新":"正在读取工作台的 VIX 日线…";
    return;
  }
  if(modeNote)modeNote.textContent=records.length?"原作者指标 · ICE BofA 美国高收益债 OAS":"原作者指标 · FRED 原站对照图（原始日频数据暂不能自动获取）";
  dateTag.textContent=!records.length&&originalBox?.style.display==="block"?"原站对照图":s&&b?(s.d===b.d?"截至 "+s.d:"两指标日期不同"):(s?"标普 "+s.d:"等待数据");
  if(records.length){
    const stale=fallback.at(-1)?.d&&s?.d<fallback.at(-1).d?" · 标普源日期晚于本机文件，请刷新或重新导入":"";
    status.textContent=origin+" · 标普 "+s.d+" / 利差 "+b.d+(saved?" · 已保存在本机":" · 本次会话有效")+stale+(loadFailure?" · "+loadFailure:"");
  }else{
    status.textContent=loadFailure||"FRED 原站对照图；信用利差日频数据自动获取受限。";
  }
}
function showMode(next){
  mode=next;selected=null;
  if(title)title.textContent=isVix()?"标普500与VIX恐慌指数":"标普500与高收益债信用利差";
  for(const button of modeButtons){const active=button.dataset.creditMode===mode;button.setAttribute("aria-pressed",String(active));button.classList.toggle("primary",active)}
  if(privateControls)privateControls.style.display=isVix()?"none":"contents";
  if(attribution)attribution.style.display=isVix()?"none":"block";
  if(isVix()||records.length)showCompact();else showOriginal();
  if(btn)btn.textContent=isVix()?"刷新现有行情":"查看原站数据";
  updateText();draw();
}
for(const button of modeButtons)button.addEventListener("click",()=>{modeChosen=true;showMode(button.dataset.creditMode)});
function setFallback(source){
  // data is the existing public workbench snapshot; no additional interface.
  let snapshot=null;try{snapshot=source?.indices?source:typeof data!=="undefined"?data:null}catch{}
  const recent=snapshot?.indices?.sp500?.recent||[];
  fallback=recent.filter(p=>validDate(p.d)&&Number.isFinite(p.v)&&p.v>0).map(p=>({d:p.d,sp:p.v,hy:null}));
  const prior=vixRecords.length;
  vixRecords=buildVixRows(snapshot);
  if(!records.length&&!modeChosen&&vixRecords.length&&!location.hash.startsWith("#creditSpread~"))showMode("vix");
  else if(isVix()&&vixRecords.length&&!prior)showMode("vix");
  else {updateText();draw()}
}
function draw(){
  const rect=canvas.getBoundingClientRect(),W=Math.floor(rect.width);
  if(W<100)return;
  const mobile=W<600,H=mobile?Math.max(290,Math.min(390,Math.round(W*.98))):Math.min(470,Math.max(340,Math.round(W*.37)));
  const scalePixel=Math.min(3,window.devicePixelRatio||1);
  canvas.style.height=H+"px";canvas.width=Math.round(W*scalePixel);canvas.height=Math.round(H*scalePixel);
  const ctx=canvas.getContext("2d");ctx.setTransform(scalePixel,0,0,scalePixel,0,0);ctx.fillStyle="#ffffff";ctx.fillRect(0,0,W,H);
  const view=makeRange(currentRows(),period),rows=view.rows,L=mobile?43:57,R=mobile?48:64,T=19,B=22,G=17;
  const X0=L,X1=W-R,Y0=T,Y1=Math.floor((H-B-T-G)/2)+T,Y2=Y1+G,Y3=H-B;
  const {start,end}=view,x=d=>X0+(dateNum(d)-start)/(end-start)*(X1-X0);
  const y=(v,a,b,domain)=>b-(v-domain.min)/(domain.max-domain.min)*(b-a);
  ctx.textBaseline="middle";ctx.font=(mobile?"10px":"11px")+" Arial, sans-serif";
  const grid="#e3e8ed",axis="#52606b",blue="#1c5b8f",red="#ae3e49";
  const ticks=dateTicks(start,end,mobile),shortWindow=(end-start)/DAY<=65;
  if(rangeLabel&&rows.length){
    const first=rows[0].d,last=rows.at(-1).d;
    const s=rows.find(p=>Number.isFinite(p.sp)),b=rows.find(p=>Number.isFinite(p.hy));
    const missing=[];
    if(view.limited)missing.push("不足所选年限");
    if(b&&dateNum(b.d)-start>7*DAY)missing.push(riskName()+"自 "+b.d+" 起");
    if(s&&dateNum(s.d)-start>7*DAY)missing.push("标普自 "+s.d+" 起");
    rangeLabel.textContent=(period==="all"?"全部可比历史 · ":"")+first+" 至 "+last+(missing.length?" · "+missing.join(" · "):"");
  }
  ctx.strokeStyle=grid;ctx.lineWidth=1;
  for(const d of ticks){const xx=x(d);ctx.beginPath();ctx.moveTo(xx,Y0);ctx.lineTo(xx,Y3);ctx.stroke()}
  const markers=[];
  const joint=rows;
  const pSelected=joint.length?nearest(joint,selected===null?dateNum(joint.at(-1).d):selected):null;
  function panel(k,top,bottom,label,color){
    const points=rows.filter(p=>Number.isFinite(p[k])),domain=niceScale(points.map(p=>p[k]),mobile?3:4);
    ctx.textAlign="left";ctx.font="600 "+(mobile?11:13)+"px Arial,sans-serif";ctx.fillStyle=color;ctx.fillText(label,X0-1,top-10);
    ctx.font=(mobile?"10px":"11px")+" Arial, sans-serif";
    if(!domain){
      ctx.strokeStyle=grid;for(let i=0;i<=3;i++){const yy=top+(bottom-top)*i/3;ctx.beginPath();ctx.moveTo(X0,yy);ctx.lineTo(X1,yy);ctx.stroke()}
      ctx.fillStyle=axis;ctx.textAlign="center";ctx.fillText("暂无有效数据", (X0+X1)/2,(top+bottom)/2);
      return;
    }
    ctx.strokeStyle=grid;ctx.fillStyle=axis;ctx.textAlign="right";ctx.lineWidth=1;
    for(let v=domain.min;v<=domain.max+domain.step*0.001;v+=domain.step){
      const yy=y(v,top,bottom,domain);ctx.beginPath();ctx.moveTo(X0,yy);ctx.lineTo(X1,yy);ctx.stroke();
      ctx.fillText(v.toLocaleString("en-US",{maximumFractionDigits:domain.step<1?1:0}),X0-5,yy);
    }
    ctx.strokeStyle=color;ctx.lineWidth=mobile?1.35:1.65;ctx.lineJoin="round";ctx.lineCap="round";ctx.beginPath();
    let prev=null;for(const p of points){const xx=x(p.d),yy=y(p[k],top,bottom,domain);
      // Do not draw across long missing ranges; normal weekends are connected.
      if(prev===null||dateNum(p.d)-dateNum(prev.d)>DAY*8)ctx.moveTo(xx,yy);else ctx.lineTo(xx,yy);
      prev=p;
    }ctx.stroke();
    if(pSelected&&Number.isFinite(pSelected[k]))markers.push({x:x(pSelected.d),y:y(pSelected[k],top,bottom,domain),color});
    const p=points.at(-1),xx=x(p.d),yy=y(p[k],top,bottom,domain);
    ctx.fillStyle=color;ctx.beginPath();ctx.arc(xx,yy,2.2,0,2*Math.PI);ctx.fill();
    ctx.textAlign="left";ctx.font="600 "+(mobile?10:12)+"px Arial,sans-serif";ctx.fillText(fmt(p[k],k),X1+4,Math.max(top+5,Math.min(bottom-5,yy)));
    ctx.font=(mobile?"10px":"11px")+" Arial, sans-serif";
  }
  panel("sp",Y0,Y1,"标普500（点）",blue);
  panel("hy",Y2,Y3,isVix()?"VIX 恐慌指数（点）":"高收益债信用利差（bp）",red);
  ctx.fillStyle=axis;ctx.font=(mobile?"9px":"11px")+" Arial,sans-serif";
  for(let i=0;i<ticks.length;i++){
    const d=ticks[i];ctx.textAlign=i===0?"left":i===ticks.length-1?"right":"center";
    ctx.fillText(shortWindow?d.slice(5).replace("-","."):d.slice(0,7).replace("-","."),x(d),Y3+13);
  }
  if(pSelected){
    const p=pSelected,xx=x(p.d);
    ctx.strokeStyle="#697a87";ctx.lineWidth=1;ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(xx,Y0);ctx.lineTo(xx,Y3);ctx.stroke();ctx.setLineDash([]);
    for(const m of markers){ctx.fillStyle=m.color;ctx.strokeStyle="#fff";ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(m.x,m.y,4.2,0,2*Math.PI);ctx.fill();ctx.stroke()}
    readout.innerHTML="<strong>"+p.d+"</strong><span style=\"color:#1c5b8f\">标普 "+fmt(p.sp,"sp")+"</span><span style=\"color:#ae3e49\">"+riskName()+" "+fmt(p.hy,"hy")+" "+riskUnit()+"</span>";
  }else{
    const p=lastOf(rows,"sp"),q=lastOf(rows,"hy");
    readout.textContent=(p?"标普 "+p.d+"　"+fmt(p.sp,"sp"):"标普暂无数据")+(q?"　｜　"+riskName()+" "+q.d+"　"+fmt(q.hy,"hy")+" "+riskUnit():"　｜　"+riskName()+"暂无");
  }
  canvas.setAttribute("aria-label","同一日期轴，上图标普500，下图"+riskName()+"（"+riskUnit()+"）。"+readout.textContent);
  canvas._range={left:X0,right:X1,start,end};
}
function pick(e){
  const range=canvas._range;if(!range)return;
  const b=canvas.getBoundingClientRect(),pct=Math.max(0,Math.min(1,(e.clientX-b.left-range.left)/(range.right-range.left)));
  const pts=visibleRows();if(!pts.length)return;choose(nearest(pts,range.start+pct*(range.end-range.start)));
}
canvas.addEventListener("pointermove",e=>{if(e.pointerType==="mouse")pick(e)});
canvas.addEventListener("pointerdown",pick);

input.addEventListener("change",async()=>{const f=input.files?.[0];if(!f)return;try{if(f.size>2e6)throw new Error("文件超过2MB");accept(await f.text(),"本机导入 FRED CSV")}catch(e){loadFailure="导入失败："+e.message;updateText()}finally{input.value=""}});
async function refresh(){
  if(busy)return;
  if(!isVix()){
    if(records.length){status.textContent="本机信用利差快照已保留；FRED 自动下载受限，原站可查看最新值。";return}
    const frame=originalBox?.querySelector("iframe");if(frame){const src=frame.getAttribute("src");frame.setAttribute("src",src)}
    return;
  }
  busy=true;btn.disabled=true;btn.textContent="读取中…";
  try{
    // Reuse the same loader and event the public workbench already uses.
    if(typeof reload==="function")await reload();else setFallback();
  }finally{busy=false;btn.disabled=false;btn.textContent="刷新现有行情"}
}
restore();showMode("credit");setFallback();window.addEventListener("credit:index-updated",setFallback);btn.addEventListener("click",refresh);
if(typeof ResizeObserver==="function")new ResizeObserver(draw).observe(canvas.parentElement);else window.addEventListener("resize",draw);
if(location.hash.startsWith("#creditSpread~")){status.textContent="正在载入历史曲线…";activatePrivateFragment()}
})();
