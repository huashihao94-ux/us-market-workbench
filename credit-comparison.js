/* Personal-use, local-only data visualization. No licensed observations are included in this repository. */
(function(){
"use strict";
const START="2025-01-01", DAY=86400000, SP="SP500", HY="BAMLH0A0HYM2", STORAGE="credit-comparison-local-v1";
const URL="https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500%2CBAMLH0A0HYM2&cosd="+START;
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
    const a=split(row),d=a[di];if(!validDate(d)||d<START)continue;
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
if(typeof module==="object"&&module.exports){module.exports={readCSV,niceScale,nearest};return}
const canvas=document.getElementById("creditCompactPlot"),status=document.getElementById("creditStatus");
if(!canvas||!status)return;
const dateTag=document.getElementById("creditDate"),readout=document.getElementById("creditReadout");
const btn=document.getElementById("creditRefresh"),input=document.getElementById("creditImport");
const compactBox=document.getElementById("creditCompactBox"),originalBox=document.getElementById("creditOriginalFallback");
function showOriginal(){
  if(records.length||!originalBox)return;
  compactBox.style.display="none";originalBox.style.display="block";dateTag.textContent="导入日频数据";
  
}
function showCompact(){if(compactBox)compactBox.style.display="block";if(originalBox)originalBox.style.display="none"}
let records=[],origin="",selected=null,loadedAt="",saved=false,busy=false,fallback=[],loadFailure="";
const prevBtn=document.getElementById("creditPrev"),nextBtn=document.getElementById("creditNext"),latestBtn=document.getElementById("creditLatest"),dateInput=document.getElementById("creditPickDate");
function commonRows(){return records.filter(r=>r.sp!==null&&r.hy!==null)}
function choose(p){if(p)selected=dateNum(p.d);draw()}
function step(delta){const pts=commonRows();if(!pts.length)return;const p=selected===null?pts.at(-1):nearest(pts,selected);choose(pts[Math.max(0,Math.min(pts.length-1,pts.indexOf(p)+delta))])}
prevBtn?.addEventListener("click",()=>step(-1));nextBtn?.addEventListener("click",()=>step(1));latestBtn?.addEventListener("click",()=>choose(commonRows().at(-1)));
dateInput?.addEventListener("change",()=>{if(validDate(dateInput.value)&&commonRows().length)choose(nearest(commonRows(),dateNum(dateInput.value)))})
canvas.addEventListener("keydown",e=>{if(e.key==="ArrowLeft"||e.key==="ArrowRight"){e.preventDefault();step(e.key==="ArrowLeft"?-1:1)}});
const fmt=(v,k)=>v===null||!Number.isFinite(v)?"—":v.toLocaleString("en-US",{maximumFractionDigits:k==="sp"?2:1});
function restore(){
  try{
    const obj=JSON.parse(localStorage.getItem(STORAGE)||"null");
    if(obj&&typeof obj.csv==="string"){records=readCSV(obj.csv);origin="本机已保存的 FRED CSV";loadedAt=obj.loadedAt||"";saved=true;selected=dateNum(commonRows().at(-1)?.d||records.at(-1).d);showCompact()}
  }catch(e){try{localStorage.removeItem(STORAGE)}catch{}}
}
function accept(csv,source){
  records=readCSV(csv);origin=source;loadedAt=new Date().toISOString();selected=dateNum(commonRows().at(-1)?.d||records.at(-1).d);saved=false;
  try{localStorage.setItem(STORAGE,JSON.stringify({csv,loadedAt}));saved=true}catch{}
  loadFailure="";showCompact();updateText();draw();
}
function currentRows(){return records.length?records:fallback}
function lastOf(points,k){for(let i=points.length-1;i>=0;i--)if(Number.isFinite(points[i][k]))return points[i];return null}
function updateText(){
  const points=currentRows(),s=lastOf(points,"sp"),b=lastOf(points,"hy");
  dateTag.textContent=!records.length&&originalBox?.style.display==="block"?"导入日频数据":s&&b?(s.d===b.d?"截至 "+s.d:"两指标日期不同"):(s?"标普 "+s.d:"等待数据");
  if(records.length){
    const stale=fallback.at(-1)?.d&&s?.d<fallback.at(-1).d?" · 标普源日期晚于本机文件，请刷新或重新导入":"";
    status.textContent=origin+" · 标普 "+s.d+" / 利差 "+b.d+(saved?" · 已保存在本机":" · 本次会话有效")+stale+(loadFailure?" · "+loadFailure:"");
  }else{
    status.textContent=loadFailure||"正在尝试从 FRED 直接读取双序列；若原站不允许跨域，请下载原始CSV后导入。";
  }
}
function setFallback(){
  // Use the already published S&P 500 closes as a clearly labeled fallback for
  // the upper panel only. Missing licensed spread values are never synthesized.
  let recent=[];
  try{recent=typeof data!=="undefined"?data?.indices?.sp500?.recent||[]:[]}catch{}
  fallback=recent.filter(p=>validDate(p.d)&&p.d>=START&&Number.isFinite(p.v)&&p.v>0).map(p=>({d:p.d,sp:p.v,hy:null}));
  updateText();draw();
}
function draw(){
  const rect=canvas.getBoundingClientRect(),W=Math.floor(rect.width);
  if(W<100)return;
  const mobile=W<600,H=mobile?Math.max(290,Math.min(390,Math.round(W*.98))):Math.min(470,Math.max(340,Math.round(W*.37)));
  const scalePixel=Math.min(3,window.devicePixelRatio||1);
  canvas.style.height=H+"px";canvas.width=Math.round(W*scalePixel);canvas.height=Math.round(H*scalePixel);
  const ctx=canvas.getContext("2d");ctx.setTransform(scalePixel,0,0,scalePixel,0,0);ctx.fillStyle="#ffffff";ctx.fillRect(0,0,W,H);
  const rows=currentRows(),L=mobile?43:57,R=mobile?48:64,T=19,B=22,G=17;
  const X0=L,X1=W-R,Y0=T,Y1=Math.floor((H-B-T-G)/2)+T,Y2=Y1+G,Y3=H-B;
  const start=dateNum(START),last=rows.length?Math.max(start+DAY,dateNum(rows.at(-1).d)):Date.now();
  const end=Math.max(start+DAY,last),x=d=>X0+(dateNum(d)-start)/(end-start)*(X1-X0);
  const y=(v,a,b,domain)=>b-(v-domain.min)/(domain.max-domain.min)*(b-a);
  ctx.textBaseline="middle";ctx.font=(mobile?"10px":"11px")+" Arial, sans-serif";
  const grid="#e3e8ed",axis="#52606b",blue="#1c5b8f",red="#ae3e49";
  const ticks=[];const months=mobile?4:3;
  const first=new Date(start);first.setUTCDate(1);
  for(let t=first.getTime();t<=end;){
    ticks.push(new Date(t).toISOString().slice(0,10));const date=new Date(t);date.setUTCMonth(date.getUTCMonth()+months);t=date.getTime();
  }
  if(ticks.length===1&&end>start+DAY)ticks.push(new Date(end).toISOString().slice(0,10));
  ctx.strokeStyle=grid;ctx.lineWidth=1;
  for(const d of ticks){const xx=x(d);ctx.beginPath();ctx.moveTo(xx,Y0);ctx.lineTo(xx,Y3);ctx.stroke()}
  const markers=[];
  const joint=commonRows();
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
    if(pSelected)markers.push({x:x(pSelected.d),y:y(pSelected[k],top,bottom,domain),color});
    const p=points.at(-1),xx=x(p.d),yy=y(p[k],top,bottom,domain);
    ctx.fillStyle=color;ctx.beginPath();ctx.arc(xx,yy,2.2,0,2*Math.PI);ctx.fill();
    ctx.textAlign="left";ctx.font="600 "+(mobile?10:12)+"px Arial,sans-serif";ctx.fillText(fmt(p[k],k),X1+4,Math.max(top+5,Math.min(bottom-5,yy)));
    ctx.font=(mobile?"10px":"11px")+" Arial, sans-serif";
  }
  panel("sp",Y0,Y1,records.length?"标普500（点）":"标普500（点） · 工作台可用区间",blue);
  panel("hy",Y2,Y3,"高收益债信用利差（bp）",red);
  ctx.fillStyle=axis;ctx.font=(mobile?"9px":"11px")+" Arial,sans-serif";
  for(let i=0;i<ticks.length;i++){
    const d=ticks[i];ctx.textAlign=i===0?"left":i===ticks.length-1?"right":"center";
    ctx.fillText(d.slice(0,7).replace("-","."),x(d),Y3+13);
  }
  if(pSelected){
    const p=pSelected,xx=x(p.d);
    ctx.strokeStyle="#697a87";ctx.lineWidth=1;ctx.setLineDash([3,3]);ctx.beginPath();ctx.moveTo(xx,Y0);ctx.lineTo(xx,Y3);ctx.stroke();ctx.setLineDash([]);
    for(const m of markers){ctx.fillStyle=m.color;ctx.strokeStyle="#fff";ctx.lineWidth=1.5;ctx.beginPath();ctx.arc(m.x,m.y,4.2,0,2*Math.PI);ctx.fill();ctx.stroke()}
    readout.innerHTML="<strong>"+p.d+"</strong><span style=\"color:#1c5b8f\">标普 "+fmt(p.sp,"sp")+"</span><span style=\"color:#ae3e49\">利差 "+fmt(p.hy,"hy")+" bp</span>";
    if(dateInput){dateInput.min=joint[0].d;dateInput.max=joint.at(-1).d;dateInput.value=p.d;dateInput.disabled=false;}
    if(prevBtn)prevBtn.disabled=p===joint[0];if(nextBtn)nextBtn.disabled=p===joint.at(-1);if(latestBtn)latestBtn.disabled=p===joint.at(-1);
  }else{
    const p=lastOf(rows,"sp"),q=lastOf(rows,"hy");
    readout.textContent=(p?"标普 "+p.d+"　"+fmt(p.sp,"sp"):"标普暂无数据")+(q?"　｜　利差 "+q.d+"　"+fmt(q.hy,"hy")+" bp":"　｜　利差暂无");
  }
  canvas.setAttribute("aria-label","同一日期轴，上图标普500，下图信用利差（基点）。"+readout.textContent);
  canvas._range={left:X0,right:X1,start,end};
}
function pick(e){
  const range=canvas._range;if(!range)return;
  const b=canvas.getBoundingClientRect(),pct=Math.max(0,Math.min(1,(e.clientX-b.left-range.left)/(range.right-range.left)));
  const pts=commonRows();if(!pts.length)return;choose(nearest(pts,range.start+pct*(range.end-range.start)));
}
canvas.addEventListener("pointermove",e=>{if(e.pointerType==="mouse")pick(e)});
canvas.addEventListener("pointerdown",pick);

input.addEventListener("change",async()=>{const f=input.files?.[0];if(!f)return;try{if(f.size>2e6)throw new Error("文件超过2MB");accept(await f.text(),"本机导入 FRED CSV")}catch(e){loadFailure="导入失败："+e.message;updateText()}finally{input.value=""}});
async function refresh(){
  if(busy)return;busy=true;btn.disabled=true;btn.textContent="读取中…";status.textContent="从 FRED 原站读取数据（仅本机）…";
  const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),9000);
  try{
    const r=await fetch(URL,{mode:"cors",credentials:"omit",cache:"no-store",signal:controller.signal});
    if(!r.ok)throw new Error("HTTP "+r.status);accept(await r.text(),"FRED 原站本机读取");
  }catch(e){
    loadFailure=records.length?"原站直连失败，保留已导入的本机数据。":"原站数据直连受限；请导入已下载的两指标日频CSV，图表将在本机保留。";updateText();showOriginal();
  }finally{clearTimeout(timeout);busy=false;btn.disabled=false;btn.textContent="刷新数据"}
}
restore();setFallback();window.addEventListener("credit:index-updated",setFallback);btn.addEventListener("click",refresh);
if(typeof ResizeObserver==="function")new ResizeObserver(draw).observe(canvas.parentElement);else window.addEventListener("resize",draw);
if(!records.length){showOriginal();status.textContent="首次使用，请导入两指标日频CSV；此设备下次打开自动保留。"}else{showCompact();updateText();draw()}
})();
