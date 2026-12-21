/* Stock pool V3: one consistent state/data/render pipeline. */
(function () {
"use strict";
const KEY="us-stock-watch-categories-v1", LIMIT=5000;
const GROWTH_MIN_CAP=20, GROWTH_MAX_CAP=999, GROWTH_RATE=30;
// These issuers require backend filing/FX/split normalization; never bypass it with raw browser SEC fields.
const BACKEND_ONLY=new Set(["CRWD","AVGO","NVDA","CNQ","BRK-B","BRK-A","MU","TSM"]);
const GROWTH_PE_MIN=70, GROWTH_PE_MAX=90;
const CONSUMER_ROE_MIN=20;
const TYPE={giant:{name:"巨无霸",note:"市值超过5000亿美元，TTM PE分档"},
 growth:{name:"优秀成长股",note:"市值20—999亿 · TTM PE≥70且<90 · 历史EPS逐年≥30%（个人标准）"},
 cigar:{name:"烟蒂股",note:"Burry：现金流与资产折价＋低位技术图"},
 consumer:{name:"消费股",note:"PE隐含g vs EPS一年同比／三年CAGR · ROE＞20%"},
 small:{name:"小市值公司",note:"PS与未来3—5年PE估值"}};
const BASE="https://raw.githubusercontent.com/huashihao94-ux/us-market-workbench/main/";
const FALLBACK=[
 ["Taiwan Semiconductor Manufacturing Co., Ltd.","TSM","台积电 臺積電 台積電 TSMC",1046179],
 ["Apple Inc.","AAPL","苹果",320193],["Microsoft Corporation","MSFT","微软",789019],
 ["NVIDIA Corporation","NVDA","英伟达",1045810],["Uber Technologies Inc.","UBER","优步",1543151],
 ["NerdWallet, Inc.","NRDS","NerdWallet",1625278],["Palantir Technologies","PLTR","帕兰提尔",1321655],
 ["Amazon.com Inc.","AMZN","亚马逊",1018724],["Alphabet Inc.","GOOGL","谷歌",1652044],
 ["Tesla Inc.","TSLA","特斯拉",1318605],["Meta Platforms","META","Meta",1326801],
 ["Berkshire Hathaway","BRK-B","伯克希尔",1067983],["Netflix","NFLX","奈飞",1065280],
 ["Coca-Cola","KO","可口可乐",21344],
 ["Costco Wholesale Corporation","COST","开市客 好市多 Costco",909832],
 ["The TJX Companies, Inc.","TJX","TJX",109198],
 ["Dexcom, Inc.","DXCM","德康",1093557],
 ["Zepp Health Corporation","ZEPP","华米科技 Amazfit",1720446]
];
const $=id=>document.getElementById(id);
const esc=x=>String(x??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const value=x=>x===undefined||x===null||String(x).trim()===""?null:(Number.isFinite(Number(x))?Number(x):null);
const chinaTime=iso=>iso?new Date(iso).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai"}):"未知";
const amount=(x,d=2)=>Number.isFinite(x)?x.toLocaleString("zh-CN",{minimumFractionDigits:d,maximumFractionDigits:d}):"—";
const badge=(text,color="plain")=>'<span class="badge '+color+'">'+esc(text)+'</span>';
const stocks=new Map(), universe=new Map(), queryPromises=new Map();
let companySnapshot;
let cacheDate="",picked=null,currentType="giant",selected=null,items=[],searchSerial=0,cacheCount=0,hasLoaded=false,cloudWatchSync=null;
function read(){
 try{const j=JSON.parse(localStorage.getItem(KEY)||"[]");if(!Array.isArray(j))return [];
  return j.filter(s=>s&&s.ticker&&s.name).map(s=>{
    const ticker=String(s.ticker).toUpperCase(),oldType=s.type;
    const type=oldType==="white"?"giant":oldType==="growth"&&s.inputs?.lossMaking?"small":TYPE[oldType]?oldType:"growth";
    return {id:ticker,ticker,name:String(s.name),type,inputs:{...(s.inputs||{})},autoFields:s.autoFields||[],createdAt:s.createdAt||""};
  });
 }catch{return [];}
}
function persist(){try{localStorage.setItem(KEY,JSON.stringify(items));cloudWatchSync?.changed()}catch{$("saveInfo").textContent="浏览器限制本地保存，请导出备份";}}
function record(stock){return stocks.get(stock.ticker)||null}
function oneField(s,k){const r=record(s);const v=value(r?.[k]);if(v!==null)return {value:v,origin:"自动数据"};const manual=value(s.inputs?.[k]);if(manual!==null)return {value:manual,origin:"人工录入"};return {value:null,origin:"未取得"}}
function verifiedShares(r){
 const m=r?.financialMeta?.fields?.shares, c=r?.shareClasses;
 const ticker=String(r?.ticker||"").toUpperCase().replace(".","-");
 const isBRK=ticker==="BRK-A"||ticker==="BRK-B";
 const date=isBRK?c?.date:m?.end;
 const age=(Date.parse(r?.priceDate)-Date.parse(date))/86400000;
 if(!Number.isFinite(age)||age<0||age>150)return null;
 if(isBRK){
  if(!(c?.A>0&&c?.B>0&&c?.conversionAtoB===1500))return null;
  const eq=c.A*1500+c.B;
  return eq/1e8/(ticker==="BRK-A"?1500:1);
 }
 if(ticker==="TSM")return m?.tag==="TSM_ADS_EQUIVALENT"&&r?.adsRatio===5&&value(r?.shares)>0?value(r.shares):null;
 if(!["EntityCommonStockSharesOutstanding","CommonStockSharesOutstanding"].includes(m?.tag))return null;
 return value(r?.shares)>0?value(r.shares):null;
}
function verifiedCap(r){
 const p=value(r?.price), n=verifiedShares(r);
 return p>0&&n>0?p*n:null;
}
function verifiedFCF(r){
 const m=r?.financialMeta?.fields||{};
 const c=m.cfo, p=m.capex, v=value(r?.cfo), k=value(r?.capex);
 if(v===null||k===null||!c?.start||c.start!==p?.start||c.end!==p?.end||p.status)return null;
 return v-Math.abs(k);
}
function financial(s){
 const r=record(s),p=oneField(s,"price").value,shares=verifiedShares(r)??(!r?value(s.inputs?.shares):null),
 eps=oneField(s,"ttmEPS").value,annualEPS=oneField(s,"eps").value,
 roe=oneField(s,"roe").value,revenue=oneField(s,"revenue").value,
 income=oneField(s,"netIncome").value,eq=oneField(s,"equity").value,
 div=oneField(s,"dividend").value;
 const cap=r?verifiedCap(r):(p>0&&shares>0?p*shares:null);
 const peTTM=p>0&&eps>0?p/eps:null, peAnnual=p>0&&annualEPS>0?p/annualEPS:null;
 const ps=cap>0&&revenue>0?cap/revenue:null, pb=cap>0&&eq>0?cap/eq:null;
 const yieldPct=p>0&&div!==null?div/p*100:null;
 return {r,p,shares,eps,annualEPS,roe,revenue,income,eq,div,cap,peTTM,peAnnual,ps,pb,yieldPct};
}
function annualRows(s,field){
 const rows=record(s)?.annualHistory?.[field]||[];
 return (Array.isArray(rows)?rows:[]).map(x=>({end:String(x.end||""),amount:value(x.value)}))
  .filter(x=>/^\d{4}-\d{2}-\d{2}$/.test(x.end)&&x.amount!==null)
  .sort((a,b)=>b.end.localeCompare(a.end)).slice(0,6);
}
// A partial SEC refresh must never discard already retrieved fiscal history.
// Join by fiscal period: newly disclosed/restated rows win for matching dates,
// while older years remain available to compute year-over-year changes.
function mergeAnnualHistory(oldHistory,newHistory){
 const merged={...(oldHistory||{})};
 for(const [field,rows] of Object.entries(newHistory||{})){
  if(!Array.isArray(rows)||!rows.length)continue;
  const byEnd=new Map();
  for(const row of merged[field]||[]){
   if(/^\d{4}-\d{2}-\d{2}$/.test(String(row?.end||""))&&value(row.value)!==null)
    byEnd.set(row.end,row);
  }
  for(const row of rows){
   if(/^\d{4}-\d{2}-\d{2}$/.test(String(row?.end||""))&&value(row.value)!==null)
    byEnd.set(row.end,row);
  }
  merged[field]=[...byEnd.values()].sort((a,b)=>b.end.localeCompare(a.end)).slice(0,10);
 }
 return merged;
}
// Growth based on actual annual reports only. Negative earnings are disclosed
// but never disguised as a positive percentage growth rate.
function fiscalChange(rows,year){
 const curr=rows.find(x=>Number(x.end.slice(0,4))===year);
 const prev=rows.find(x=>Number(x.end.slice(0,4))===year-1);
 if(!curr)return {amount:null,rate:null,reason:"该财年暂无年度数据"};
 if(!prev)return {amount:curr.amount,rate:null,reason:"缺少上一财年基数"};
 const days=(Date.parse(curr.end)-Date.parse(prev.end))/86400000;
 if(days<320||days>410)return {amount:curr.amount,rate:null,reason:"财年不连续"};
 if(prev.amount<=0){
  let reason="上年基数不为正，不计算普通同比";
  if(prev.amount<0&&curr.amount>0)reason="扭亏为盈（同比百分比不可比）";
  else if(prev.amount<0&&curr.amount<0)
   reason=(curr.amount>prev.amount?"亏损收窄 ":"亏损扩大 ")+
    amount(Math.abs(curr.amount/prev.amount-1)*100,1)+"%（不是盈利增长率）";
  return {amount:curr.amount,rate:null,reason};
 }
 if(curr.amount<=0)return {amount:curr.amount,rate:null,reason:"由盈转亏／利润归零"};
 return {amount:curr.amount,rate:(curr.amount/prev.amount-1)*100,reason:""};
}
// Four disclosed fiscal years contain three compounding intervals. Do not
// compute a misleading EPS CAGR across losses or an incomplete annual series.
function threeYearCagr(series,key){
 if(series.length!==4||series.some(x=>!(x[key]>0)))return null;
 return (Math.pow(series[3][key]/series[0][key],1/3)-1)*100;
}
function growthModel(s,f){
 const histories={eps:annualRows(s,"eps"),revenue:annualRows(s,"revenue"),netIncome:annualRows(s,"netIncome")};
 const dates=[...Object.values(histories).flat(),...annualRows(s,"reportedEPS")].map(x=>x.end).sort();
 const year=dates.length?Number(dates[dates.length-1].slice(0,4)):null;
 const years=year===null?["前4年","前3年","前2年","最近年"]:
  [year-3,year-2,year-1,year].map(String);
 const series=years.map(y=>{
  const eps=fiscalChange(histories.eps,Number(y));
  const revenue=fiscalChange(histories.revenue,Number(y));
  const profit=fiscalChange(histories.netIncome,Number(y));
  return {year:y,kind:"实际",eps:eps.amount,epsRate:eps.rate,epsReason:eps.reason,
   revenue:revenue.amount,revenueRate:revenue.rate,revenueReason:revenue.reason,
   profit:profit.amount,profitRate:profit.rate,profitReason:profit.reason,
   rate:eps.rate,reason:eps.reason};
 });
 const capOk=f.cap===null?null:f.cap>=GROWTH_MIN_CAP&&f.cap<=GROWTH_MAX_CAP;
 const lossEPS=series.some(x=>x.eps!==null&&x.eps<=0);
 const pastOk=lossEPS||series.some(x=>x.rate!==null&&x.rate<GROWTH_RATE)?false:
  series.every(x=>x.rate!==null)?true:null;
 // Only actual trailing-twelve-month P/E counts. Annual P/E cannot silently
 // substitute for a missing TTM denominator.
 const peOk=f.peTTM===null?null:f.peTTM>=GROWTH_PE_MIN&&f.peTTM<GROWTH_PE_MAX;
 const overall=[capOk,peOk,pastOk].includes(false)?false:
  [capOk,peOk,pastOk].every(x=>x===true)?true:null;
 return {annual:histories.netIncome,series,year,capOk,peOk,pastOk,overall,
  epsCagr:threeYearCagr(series,"eps"),revenueCagr:threeYearCagr(series,"revenue")};
}
function consumerModel(s,f){
 // Invert the user's heuristic PE = 10 + 2g. This is a valuation-implied
 // growth figure, NOT a prediction of future earnings or revenue.
 const impliedGrowth=f.peTTM===null?null:(f.peTTM-10)/2;
 const epsHistory=annualRows(s,"eps");
 const recent=epsHistory[0]||null;
 const actual=recent?fiscalChange(epsHistory,Number(recent.end.slice(0,4))):
  {rate:null,reason:"缺少已披露的年度EPS"};
 const actualGrowth=actual.rate;
 const gap=impliedGrowth===null||actualGrowth===null?null:impliedGrowth-actualGrowth;
 // Three-year EPS CAGR spans four consecutive complete fiscal years.
 // Reject loss years and gaps rather than turning a turnaround into a % CAGR.
 const four=epsHistory.slice(0,4);
 const consecutive=four.length===4&&four.every((row,i)=>{
  if(i===0)return true;
  const newer=four[i-1];
  const days=(Date.parse(newer.end)-Date.parse(row.end))/86400000;
  return Number(newer.end.slice(0,4))===Number(row.end.slice(0,4))+1&&days>=320&&days<=410;
 });
 const epsCagr=consecutive&&four.every(row=>row.amount>0)?
  (Math.pow(four[0].amount/four[3].amount,1/3)-1)*100:null;
 const cagrRange=consecutive?four[3].end.slice(0,4)+"—"+four[0].end.slice(0,4):"";
 const cagrReason=!consecutive?"缺少四个连续完整财年的EPS":
  "历史EPS有亏损或零值，不能计算三年复合增长率";
 const cagrGap=impliedGrowth===null||epsCagr===null?null:impliedGrowth-epsCagr;
 const roeOk=f.roe===null?null:f.roe>CONSUMER_ROE_MIN;
 // Only ROE is the consumer hard screen; all growth comparisons are context.
 return {peTTM:f.peTTM,impliedGrowth,actualGrowth,actualYear:recent?.end.slice(0,4)||"",
  actualReason:actual.reason,gap,epsCagr,cagrRange,cagrReason,cagrGap,roeOk,overall:roeOk};
}
function growthPlot(s,f){
 const g=growthModel(s,f);
 const intro='<h3>最近四个已披露财年：EPS、营收与净利润</h3>';
 if(g.year===null)return '<h3>历史年度财务</h3><p class="small muted">暂无可显示的 SEC 年报数据。</p>';
 const showChart=s.type==="growth"&&annualRows(s,"eps").length>0;
 const table=annualTable(s,g.series,showChart);
 if(!showChart)return intro+table;
 const rates=g.series.map(x=>x.rate).filter(x=>x!==null&&Number.isFinite(x));
 const lo=Math.floor((Math.min(0,30,...rates)-15)/25)*25;
 const hi=Math.ceil((Math.max(60,30,...rates)+15)/25)*25;
 const xs=[85,245,405,565],y=v=>194-(v-lo)/(hi-lo)*144;
 const ticks=Array.from({length:5},(_,i)=>lo+(hi-lo)*i/4);
 const grid=ticks.map(v=>'<line x1="65" x2="610" y1="'+y(v)+'" y2="'+y(v)+'" stroke="#30445c" stroke-width="1"/>'+
  '<text x="55" y="'+(y(v)+4)+'" text-anchor="end" fill="#a6b5c5" font-size="12">'+amount(v,0)+'%</text>').join("");
 let lines="";
 for(let i=1;i<g.series.length;i++){
  const prev=g.series[i-1],cur=g.series[i];
  if(prev.rate===null||cur.rate===null)continue;
  lines+='<path d="M'+xs[i-1]+' '+y(prev.rate)+' L'+xs[i]+' '+y(cur.rate)+
   '" fill="none" stroke="#79d9e7" stroke-width="3" stroke-linecap="round"/>';
 }
 const dots=g.series.map((a,i)=>{
  return (a.rate===null?
   '<text x="'+xs[i]+'" y="118" text-anchor="middle" fill="#8fa3b7" font-size="'+
   (a.reason.includes("扭亏为盈")?"14":"22")+'">'+
   (a.reason.includes("扭亏为盈")?"扭亏":a.eps!==null&&a.eps<=0?"亏损":"?")+'</text>':
   '<circle cx="'+xs[i]+'" cy="'+y(a.rate)+'" r="5" fill="#79d9e7" stroke="#10192a" stroke-width="2"/>'+
   '<text x="'+xs[i]+'" y="'+(y(a.rate)-12)+'" text-anchor="middle" fill="#79d9e7" font-size="13" font-weight="700">'+
   amount(a.rate,1)+'%</text>')+
   '<text x="'+xs[i]+'" y="224" text-anchor="middle" fill="#eaf3fb" font-size="13">'+esc(a.year)+'</text>'+
   '<text x="'+xs[i]+'" y="244" text-anchor="middle" fill="#a6b5c5" font-size="11">财报</text>';
 }).join("");
 const svg='<svg class="growth-svg" viewBox="0 0 670 255" role="img" aria-label="'+
  esc("从左到右为最近四个已披露财年实际EPS同比增长率，红色虚线为自定30%参考线，不包含预测")+'">'+
  grid+'<line x1="65" x2="610" y1="'+y(30)+'" y2="'+y(30)+
  '" stroke="#ff9da6" stroke-width="1.5" stroke-dasharray="5 5"/>'+
  '<text x="611" y="'+(y(30)-6)+'" text-anchor="end" fill="#ffb9c0" font-size="11">EPS参考 30%</text>'+
  lines+dots+'</svg>';
 return intro+'<p class="small muted">上图显示四个财年的 EPS 同比增速，虚线是 30% 参考线。</p>'+
  '<div class="growth-chart">'+svg+'</div>'+table;
}

function annualTable(s,series,showGrowthBadges){
 const reported=annualRows(s,"reportedEPS");
 const hasReported=reported.length>0;
 const isZepp=s.ticker==="ZEPP";
 const epsHeading=hasReported?(isZepp?"普通股 EPS 及同比":"财报 EPS 及同比"):"年度EPS及同比";
 const valueAndGrowth=(v,rate,reason,unit)=>
  '<strong>'+(v===null?"—":amount(v,2)+unit)+'</strong><div class="small muted">'+
  (rate===null?esc(reason):"同比 "+amount(rate,1)+"%")+'</div>';
 const rows=series.map(a=>{
  const eps=hasReported?fiscalChange(reported,Number(a.year)):
   {amount:a.eps,rate:a.epsRate,reason:a.epsReason};
  return '<tr><td>'+esc(a.year)+'</td><td>'+
   valueAndGrowth(eps.amount,eps.rate,eps.reason,"美元")+
   (showGrowthBadges&&a.epsRate!==null?badge(a.epsRate>=GROWTH_RATE?"≥30%":"<30%",a.epsRate>=GROWTH_RATE?"pass":"fail"):"")+
   '</td><td>'+valueAndGrowth(a.revenue,a.revenueRate,a.revenueReason,"亿")+
   '</td><td>'+valueAndGrowth(a.profit,a.profitRate,a.profitReason,"亿")+'</td></tr>';
 }).join("");
 return '<div class="growth-table-wrap"><table class="growth-table"><thead>'+
  '<tr><th>财年</th><th>'+epsHeading+'</th><th>营业收入及同比</th><th>净利润及同比</th></tr></thead><tbody>'+rows+'</tbody></table></div>'+
  '<p class="small muted">来源：SEC 年报。营收和净利润单位为亿美元。'+
  (hasReported?(isZepp?"ZEPP 的普通股 EPS 仅用于历史展示，不能直接用于 ADS 股价的估值。":
   "每股收益按年报披露口径展示。"):"")+'</p>';
}

function burryModel(s,f){
 const r=f.r||{},cash=value(r.cash),debt=value(r.debt),ebitda=value(r.ebitda),
  fcf=verifiedFCF(r),currentAssets=value(r.currentAssets),liabilities=value(r.liabilities),
  low52=value(r.low52);
 const ev=f.cap!==null&&cash!==null&&debt!==null?f.cap+debt-cash:null;
 const evToEbitda=ev!==null&&ebitda>0?ev/ebitda:null;
 const fcfYield=f.cap>0&&fcf!==null?fcf/f.cap*100:null;
 // Graham-style net-net: current assets less *all* liabilities; not merely
 // current liabilities, and never count missing liabilities as zero.
 const ncav=currentAssets!==null&&liabilities!==null?currentAssets-liabilities:null;
 const ncavRatio=ncav>0&&f.cap>0?f.cap/ncav:null;
 const fromLow=f.p>0&&low52>0?(f.p/low52-1)*100:null;
 const raw=Array.isArray(r.priceHistory)?r.priceHistory:[];
 const byDate=new Map();
 for(const row of raw){
  if(!Array.isArray(row)||!/\d{4}-\d{2}-\d{2}/.test(String(row[0]))||!(value(row[1])>0))continue;
  byDate.set(String(row[0]),value(row[1]));
 }
 const prices=[...byDate].sort((a,b)=>a[0].localeCompare(b[0]))
  .slice(-260).map(([date,close])=>({date,close}));
 const average=n=>prices.length>=n?
  prices.slice(-n).reduce((sum,x)=>sum+x.close,0)/n:null;
 const ma50=average(50),ma200=average(200);
 // A rough support *candidate*: two separated low-area tests and no recent
 // closing breach. This is not a verified chart pattern or buy instruction.
 let tests=0,lastTest=-1000;
 if(low52>0){
  prices.forEach((x,i)=>{
   if(x.close<=low52*1.05&&i-lastTest>=10){tests++;lastTest=i;}
  });
 }
 const hold=low52>0&&prices.length>=20&&prices.slice(-20).every(x=>x.close>=low52*0.99);
 const near52=fromLow!==null&&fromLow>=0&&fromLow<=15;
 const support=prices.length>=60&&near52&&tests>=2&&hold;
 return {cash,debt,ebitda,fcf,ev,evToEbitda,fcfYield,ncav,ncavRatio,
  low52,fromLow,prices,ma50,ma200,near52,support,tests};
}
function burryPlot(s,f){
 if(s.type!=="cigar")return "";
 const m=burryModel(s,f),prices=m.prices;
 const intro='<h3>Michael Burry 参考：日线位置与低位支撑</h3>'+
  '<p class="small muted">他的早期公开方法强调先研究内在价值，再观察52周低点附近约10%—15%的价格区间及支撑。下图是实际日线收盘价（青）、50日均线（橙）、200日均线（紫），绿色虚线标记52周低点；均线和支撑只是辅助，不是他的固定公式。</p>';
 if(prices.length<20)
  return intro+'<div class="growth-chart empty">这只股票暂无足够的可核实日线数据，暂不绘制价格曲线。52周低价和估值指标仍独立显示；等待后台更新后自动补充。</div>';
 const close=prices.map(x=>x.close),all=close.concat(m.low52>0?[m.low52]:[]);
 const min=Math.min(...all),max=Math.max(...all),pad=Math.max((max-min)*0.10,max*0.02,0.01);
 const lower=Math.max(0,min-pad),upper=max+pad;
 const x=i=>66+i/Math.max(1,prices.length-1)*560;
 const y=v=>205-(v-lower)/(upper-lower)*162;
 const poly=series=>{
  let d="",started=false;
  series.forEach((v,i)=>{
   if(v===null){started=false;return;}
   d+=(started?" L":" M")+x(i).toFixed(1)+" "+y(v).toFixed(1);
   started=true;
  });
  return d.trim();
 };
 const mas=n=>prices.map((_,i)=>i+1<n?null:
  prices.slice(i+1-n,i+1).reduce((sum,row)=>sum+row.close,0)/n);
 const line=(path,color,dash="")=>'<path d="'+path+'" fill="none" stroke="'+color+
  '" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"'+
  (dash?' stroke-dasharray="'+dash+'"':"")+'/>';
 const grid=Array.from({length:5},(_,i)=>lower+(upper-lower)*i/4).map(v=>
  '<line x1="62" x2="630" y1="'+y(v)+'" y2="'+y(v)+'" stroke="#30445c" stroke-width="1"/>'+
  '<text x="57" y="'+(y(v)+4)+'" text-anchor="end" fill="#9cafc3" font-size="12">$'+amount(v,1)+'</text>').join("");
 const dates=[0,Math.floor((prices.length-1)/3),Math.floor((prices.length-1)*2/3),prices.length-1]
  .map(i=>'<text x="'+x(i)+'" y="235" text-anchor="middle" fill="#c3d6e7" font-size="12">'+
   esc(prices[i].date.slice(0,7))+'</text>').join("");
 const supportLine=m.low52>0?
  '<line x1="62" x2="630" y1="'+y(m.low52)+'" y2="'+y(m.low52)+
  '" stroke="#82ddbb" stroke-dasharray="6 5" stroke-width="1.5"/>'+
  '<text x="630" y="'+(y(m.low52)-7)+'" text-anchor="end" fill="#82ddbb" font-size="12">52周低点 $'+amount(m.low52)+'</text>':"";
 const svg='<svg class="growth-svg" viewBox="0 0 680 255" role="img" aria-label="'+
  esc("过去约一年的真实日线收盘价，50日均线，200日均线和52周最低价")+'">'+
  grid+supportLine+line(poly(close),"#79d9e7")+
  (prices.length>=50?line(poly(mas(50)),"#ffcb89"):"")+
  (prices.length>=200?line(poly(mas(200)),"#bba8ff"):"")+
  dates+'</svg>';
 return intro+'<div class="growth-chart">'+svg+'</div>'+
  '<div class="chart-legend"><span class="legend-close">日收盘价</span><span class="legend-ma50">50日均线'+(m.ma50===null?"（数据不足）":" $"+amount(m.ma50))+'</span>'+
  '<span class="legend-ma200">200日均线'+(m.ma200===null?"（数据不足）":" $"+amount(m.ma200))+'</span></div>'+
  '<p class="small muted">曲线截至 '+esc(prices.at(-1).date)+'；行情源：'+esc(f.r?.priceSource||"未注明")+
  '。近低位、均线或反弹并不证明资产便宜，也不能代替审查债务、流动性及真实自由现金流。</p>';
}

function effectiveType(s){return s.type==="white"?"giant":s.type}
function enforce(){
 let changed=false;
 for(const s of items){
   const cap=financial(s).cap;
   if(cap!==null&&cap>LIMIT&&s.type!=="giant"){s.type="giant";changed=true;}
   if(cap!==null&&cap<=LIMIT&&s.type==="giant"){s.type="growth";changed=true;}
 }
 if(changed)persist();
 if(selected){
   const s=items.find(x=>x.ticker===selected);
   if(s)currentType=s.type;
 }
}
function renderCategories(){
 const cards=Object.keys(TYPE).map(key=>{
  const arr=items.filter(s=>s.type===key);
  return '<button class="cat '+(currentType===key?"active":"")+'" data-type="'+key+'"><strong>'+
  esc(TYPE[key].name)+'</strong><small>'+esc(TYPE[key].note)+'</small><div><b>'+arr.length+'</b> 只观察</div></button>';
 });
 $("categories").innerHTML=cards.join("");
 $("categories").querySelectorAll("button").forEach(btn=>btn.addEventListener("click",()=>{
   currentType=btn.dataset.type;selected=items.find(s=>s.type===currentType)?.ticker||null;render();
 }));
}
function renderList(){
 const arr=items.filter(s=>s.type===currentType);
 $("listLabel").textContent=TYPE[currentType].name+"观察区（"+arr.length+"只）";
 $("list").innerHTML=arr.length?arr.map(s=>{
  const f=financial(s);
  return '<button class="stock '+(s.ticker===selected?"active":"")+'" data-ticker="'+esc(s.ticker)+'"><span><strong>'+esc(s.name)+'</strong> '+esc(s.ticker)+'</span><small>'+
  (f.p===null?"股价待获取":"$"+amount(f.p))+" · "+(f.r?.priceDate||"报价日期未知")+
  " · "+(f.cap===null?"市值待获取":"市值"+amount(f.cap,0)+"亿美元")+'</small></button>';
 }).join(""):'<div class="empty">还没有这个类别的股票。上方搜索后即可加入。</div>';
 $("list").querySelectorAll("button").forEach(btn=>btn.addEventListener("click",()=>{
   selected=btn.dataset.ticker;render();const s=items.find(x=>x.ticker===selected);
   if(s&&(!record(s)?.price||!record(s)?.financialMeta))loadOnDemand(s.ticker);
 }));
}
function cell(label,n,unit,source=""){
 return '<div class="metric"><span>'+esc(label)+'</span><strong>'+(n===null?"—":amount(n,2)+esc(unit))+
 '</strong><small>'+esc(source||"")+'</small></div>';
}
function keyLine(label,left,right,tag){
 return '<div class="comparison"><div><strong>'+esc(label)+'</strong><div class="small muted">'+esc(right)+'</div></div>'+
 '<div class="compare-value">'+esc(left)+'</div>'+badge(tag,tag.includes("未达标")||tag.includes("不达标")||tag.includes("偏高")||tag.includes("低于")?"fail":tag.includes("达标")||tag.includes("优选")?"pass":"neutral")+'</div>';
}
function period(r,key){
 const m=r?.financialMeta?.fields?.[key];return m?.end||"日期未知";
}
function growthSection(title,description,rows){
 return '<section class="growth-eval-group"><div class="growth-eval-head"><h4>'+esc(title)+'</h4>'+ 
  '<p class="small muted">'+esc(description)+'</p></div><div class="growth-eval-items">'+rows.join("")+'</div></section>';
}
function statuses(s,f){
 const v=s.inputs||{},out=[];
 if(s.type==="giant"){
  if(f.cap===null)out.push(keyLine("自动分类市值门槛","市值待取得","标准：市值 > 5000亿美元","待核实"));
  else out.push(keyLine("自动分类市值门槛",amount(f.cap,0)+(f.cap>LIMIT?" > ":" ≤ ")+"5,000","市值单位：亿美元",f.cap>LIMIT?"已达标":"未达标"));
  if(f.peTTM===null){
   out.push(keyLine("TTM PE（当前价÷最近12个月EPS）","无法计算","最佳：≤20倍；可接受：20—25倍；超过25倍偏高","待核实"));
  }else{
   const p=f.peTTM;
   const text=p<20?amount(p)+" < 20":p===20?amount(p)+" = 20":p<=25?"20 < "+amount(p)+" ≤ 25":amount(p)+" > 25";
   out.push(keyLine("TTM PE所在位置",text,"你的标准：20倍以内优选，20—25倍可接受，25倍以上超标",
      p<=20?"优选达标":p<=25?"区间达标":"偏高未达标"));
  }
 }else if(s.type==="growth"){
   const g=growthModel(s,f);
   const growthRows=[],qualityRows=[],valuationRows=[];
   const have=g.series.filter(x=>x.rate!==null).length;
   growthRows.push(keyLine("最近4个财年的EPS同比：逐年≥30%",
     g.pastOk===true?"4/4 年 ≥30%":g.pastOk===false?"有年份低于30%，或EPS非正":have+"/4 年可计算",
     "你的原定硬标准：四个已披露财年的EPS同比每年都至少30%，缺少上一年基数不算自动达标；无当年/明年预测",
     g.pastOk===null?"待数据":g.pastOk?"已达标":"未达标"));
   growthRows.push(keyLine("过去3年EPS复合年增长率（CAGR）",
     g.epsCagr===null?(g.series.some(x=>x.eps!==null&&x.eps<=0)?
       "历史EPS含亏损，CAGR不适用":"年度EPS数据不足"):amount(g.epsCagr,1)+"%/年",
     "四个真实财年首尾计算，跨3个年度间隔；历年EPS都须为正。辅助看整体趋势，不能代替逐年≥30%的硬标准",
     g.epsCagr===null?"不强算":"辅助参考"));
   growthRows.push(keyLine("过去3年营收复合年增长率（CAGR）",
     g.revenueCagr===null?"数据不足":amount(g.revenueCagr,1)+"%/年",
     "只取最近四个已披露财年的实际营业收入。检验盈利增长是否也有业务增长支撑；不另外设置30%硬门槛",
     g.revenueCagr===null?"待财报":"辅助参考"));

   const fcf=verifiedFCF(f.r),fcfMargin=fcf!==null&&f.revenue>0?fcf/f.revenue*100:null;
   qualityRows.push(keyLine("ROE：净资产收益率",
     f.roe===null?"待财报":amount(f.roe,1)+"%",
     "最近完整财年净利润÷平均股东权益。观察资本使用效率；成长股暂不设ROE硬门槛，与消费股的ROE>20%分开",
     f.roe===null?"待数据":"质量参考"));
   qualityRows.push(keyLine("自由现金流（FCF）",
     fcf===null?"待财报":amount(fcf,2)+" 亿美元",
     "经营活动现金流减资本开支；盈利增长能否转化为现金是重要核验，单年负值须结合投资周期解释",
     fcf===null?"待数据":fcf>0?"现金流为正":"现金流为负"));
   qualityRows.push(keyLine("自由现金流率（FCF÷营收）",
     fcfMargin===null?"无法计算":amount(fcfMargin,1)+"%",
     "最近完整年度的自由现金流÷营业收入；观察现金创造能力，不设跨行业统一及格线",
     fcfMargin===null?"待数据":"质量参考"));
   qualityRows.push(keyLine("年度净利润",
     f.income===null?"待财报":amount(f.income,2)+" 亿美元",
     "和上方历年EPS、营收一起核对；扭亏为盈不是普通的正百分比同比增长",
     f.income===null?"待数据":f.income>0?"已有盈利":"仍在亏损"));

   const capPosition=f.cap===null?"待查询":f.cap<GROWTH_MIN_CAP?
     amount(f.cap,1)+" < 20 亿美元":f.cap>GROWTH_MAX_CAP?
     amount(f.cap,1)+" > 999 亿美元":"20 ≤ "+amount(f.cap,1)+" ≤ 999 亿美元";
   valuationRows.push(keyLine("市值：你的20—999亿美元区间",capPosition,
     "你的原定硬标准；市值大小本身并不等于企业成长质量",
     g.capOk===null?"待数据":g.capOk?"已达标":"未达标"));
   const pePosition=f.peTTM===null?(f.eps!==null&&f.eps<=0?"TTM EPS非正，PE不适用":"TTM PE待财报"):
     f.peTTM<GROWTH_PE_MIN?amount(f.peTTM)+" < 70":
     f.peTTM<GROWTH_PE_MAX?"70 ≤ "+amount(f.peTTM)+" < 90":
     amount(f.peTTM)+" ≥ 90";
   valuationRows.push(keyLine("TTM PE：你的70—90倍区间",pePosition+(f.peTTM===null?"":" 倍"),
     "你的原定硬标准：70 ≤ 当前TTM PE < 90；高PE不自动代表优质，必须配合成长性和现金流",
     g.peOk===null?(f.eps!==null&&f.eps<=0?"亏损不适用":"待数据"):g.peOk?"已达标":"未达标"));
   if(f.ps!==null)valuationRows.push(keyLine("当前市销率（PS）",
     amount(f.ps,2)+" 倍","当前市值÷最近完整年度营业收入；辅助比较，不设统一硬阈值","估值参考"));
   if(f.peTTM===null&&f.peAnnual!==null)
     valuationRows.push(keyLine("仅供参考：年度PE",amount(f.peAnnual,2)+" 倍",
       "非TTM PE，不能拿年度值代替你的70—90倍硬标准","不同口径"));
   valuationRows.push(keyLine("按你原标准：三项综合硬判断",
     g.overall===true?"三项均达标":g.overall===false?"至少一项未达标":"缺少完整数据",
     "仅合并原来的市值20—999亿美元、TTM PE 70至90倍、4个实际财年EPS同比逐年≥30%；CAGR、ROE、FCF均为辅助观察",
     g.overall===null?"待数据":g.overall?"已达标":"未达标"));
   return growthSection("① 成长性：增长是否持续","原标准是历年EPS逐年≥30%；两个CAGR仅帮你看趋势",growthRows)+
    growthSection("② 增长质量：赚的钱是否扎实","ROE、自由现金流及净利润辅助核对，不擅自新增硬门槛",qualityRows)+
    growthSection("③ 估值位置：现在贵不贵","按你个人的市值、PE区间判断；PS辅助对照",valuationRows);
 }else if(s.type==="cigar"){
   const b=burryModel(s,f);
   out.push(keyLine("Burry：企业价值 EV / EBITDA",
     b.evToEbitda===null?"—":amount(b.evToEbitda,2)+"倍",
     "EV=市值＋有息债务－现金；EBITDA≈营业利润＋折旧摊销，需结合行业和周期比较，没有统一的通过倍数",
     b.evToEbitda===null?"待数据":"估值参考"));
   out.push(keyLine("Burry：自由现金流收益率",
     b.fcfYield===null?"—":amount(b.fcfYield,2)+"%",
     "最近完整年度自由现金流÷当前市值；负数表示现金流消耗，不自动代表被低估",
     b.fcfYield===null?"待数据":b.fcfYield>0?"现金流为正":"现金流为负"));
   out.push(keyLine("Burry/Graham：净净股资产折价",
     b.ncavRatio===null?(b.ncav!==null&&b.ncav<=0?"净流动资产不为正":"待数据"):
       amount(b.ncavRatio,2)+"倍 "+(b.ncavRatio<2/3?"< 0.67": "≥ 0.67"),
     "净流动资产价值NCAV＝流动资产－全部负债；市值<NCAV的2/3才符合这一特殊资产型筛选，不代表可以买入",
     b.ncavRatio===null?"待核实":b.ncavRatio<2/3?"资产折价候选":"未达标"));
   out.push(keyLine("Burry：现价相对52周低点",
     b.fromLow===null?"—":amount(b.fromLow,1)+"%"+(b.near52?" ≤ 15%":" > 15%或跌破旧低"),
     "本人早期公开偏好：在已有支撑的52周低点附近10%—15%以内观察；不是单靠跌幅决定买点",
     b.fromLow===null?"待行情":b.near52?"低位区间":"不在区间"));
   out.push(keyLine("日线低位支撑辅助核验",
     b.prices.length<60?"日线不足":b.support?"有两次分离的低位测试":"尚未确认",
     "辅助规则：至少60个收盘日、相隔≥10交易日的两次低位测试，且近20日未明显跌破低位；不属于Burry公布的固定公式",
     b.prices.length<60?"待数据":b.support?"初步支撑":"谨慎观察"));
   if(b.ma50!==null)
     out.push(keyLine("当前价与50日均线",
       amount(f.p)+(f.p>=b.ma50?" ≥ ":" < ")+amount(b.ma50)+"美元",
       "趋势参考而非买卖信号",f.p>=b.ma50?"高于均线":"低于均线"));
   out.push(keyLine("Burry研究提示",
     "估值优先，图形辅助",
     "查看高负债、一次性现金流、表外风险与行业逆风；不要把低PE或触及52周低点自动解释为安全边际",
     "研究清单"));
   // Preserve the older classic cigar-stock heuristics, but explicitly
   // label them as distinct from Burry's documented method.
   const tests=[
    ["传统烟蒂参考：PE",f.peTTM,15,"倍",false],
    ["传统烟蒂参考：PB",f.pb,1,"倍",false],
    ["传统烟蒂参考：股息率",f.yieldPct,3,"%",true]
   ];
   for(const [name,val,limit,unit,higher] of tests){
     out.push(keyLine(name,val===null?"—":amount(val)+(higher?(val>=limit?" ≥ ":" < "):(val<limit?" < ":" ≥ "))+limit,
       "初筛参考："+(higher?"≥ ":"< ")+limit+unit,val===null?"待财报":higher?val>=limit?"符合":"未达标":val<limit?"符合":"未达标"));
   }
   const fair=value(v.manualFair),mos=fair>0&&f.p>0?(1-f.p/fair)*100:null;
   out.push(keyLine("安全边际",mos===null?"待估算":amount(mos)+"%","需要自己填写合理价格；不自动假设市场价值",mos===null?"待估算":mos>=30?"符合":"未达标"));
 }else if(s.type==="consumer"){
   const c=consumerModel(s,f);
   out.push(keyLine("当前TTM PE（倒算依据）",
     c.peTTM===null?"TTM PE不可计算":amount(c.peTTM,2)+" 倍",
     "按最新收盘价÷最近12个月已披露稀释EPS计算；净利润为负或数据不足时不强算PE",
     c.peTTM===null?"待财报":"已取得"));
   out.push(keyLine("按PE倒推的隐含增长率 g",
     c.impliedGrowth===null?"无法倒算":amount(c.impliedGrowth,2)+"%",
     "个人经验公式 PE＝10＋2g，反推 g＝(TTM PE－10)÷2；这是当前估值隐含的增长要求，不是公司真实增长率或分析师预测",
     c.impliedGrowth===null?"待PE":"估值换算"));
   out.push(keyLine("最近完整财年实际EPS同比增速",
     c.actualGrowth===null?(c.actualReason||"不可计算"):amount(c.actualGrowth,2)+"%",
     (c.actualYear?c.actualYear+"财年；":"")+"来自SEC年度财报EPS，与上一完整财年比较；上年亏损、扭亏或年度数据缺失时不计算普通百分比",
     c.actualGrowth===null?"不可比较":"真实历史"));
   const sign=c.gap===null?"无法比较":Math.abs(c.gap)<0.005?"=":c.gap>0?">":"<";
   const difference=c.gap===null?"不可比较":
     amount(c.impliedGrowth,2)+"% "+sign+" "+amount(c.actualGrowth,2)+"%";
   out.push(keyLine("隐含g vs 实际EPS增速",
     difference,
     c.gap===null?"需要有效TTM PE以及连续两年为正的年度EPS":
      "隐含增长率"+(Math.abs(c.gap)<0.005?"与实际增长率相当":c.gap>0?"高于":"低于")+
      "最近财年实际增长率，差值"+amount(Math.abs(c.gap),2)+"个百分点；不同时间口径，仅作直观对比",
     c.gap===null?"不可比较":Math.abs(c.gap)<0.005?"基本相等":c.gap>0?"隐含较高":"隐含较低"));
   out.push(keyLine("过去三年实际EPS复合增长率（CAGR）",
     c.epsCagr===null?c.cagrReason:amount(c.epsCagr,2)+"%/年",
     (c.cagrRange?c.cagrRange+"财年；":"")+"用最近四个连续完整财年的首尾EPS计算，跨三个年度间隔；含亏损或缺失年份时不强算",
     c.epsCagr===null?"不可计算":"真实历史"));
   const cagrSign=c.cagrGap===null?"":Math.abs(c.cagrGap)<0.005?"=":c.cagrGap>0?">":"<";
   out.push(keyLine("隐含g vs 过去三年实际EPS年均增速",
     c.cagrGap===null?"不可比较":amount(c.impliedGrowth,2)+"% "+cagrSign+" "+amount(c.epsCagr,2)+"%",
     c.cagrGap===null?"需要有效TTM PE和四个连续正盈利财年的年度EPS":
      "隐含增长率"+(Math.abs(c.cagrGap)<0.005?"与过去三年年均实际增速相当":c.cagrGap>0?"高于":"低于")+
      "过去三年实际EPS复合增速，差值"+amount(Math.abs(c.cagrGap),2)+"个百分点；历史不代表未来",
     c.cagrGap===null?"不可比较":Math.abs(c.cagrGap)<0.005?"基本相等":c.cagrGap>0?"隐含较高":"隐含较低"));
   out.push(keyLine("消费股：ROE硬标准",
     f.roe===null?"年报数据缺失":amount(f.roe,2)+(f.roe>20?" > ":f.roe===20?" = ":" < ")+"20%",
     "你笔记里的标准：ROE必须严格大于20%；按最近完整财年净利润÷平均股东权益",
     c.roeOk===null?"待数据":c.roeOk?"已达标":"未达标"));
   const fcf=verifiedFCF(f.r),fcfYield=fcf!==null&&f.cap>0?fcf/f.cap*100:null;
   out.push(keyLine("消费股：自由现金流",fcf===null?"—":amount(fcf,2)+"亿美元",
     "经营现金流减资本开支；需结合品牌、渠道、库存和行业周期查看",
     fcf===null?"待数据":fcf>0?"现金流为正":"现金流为负"));
   if(fcfYield!==null)
    out.push(keyLine("消费股：自由现金流收益率",amount(fcfYield,2)+"%",
     "年度自由现金流÷市值；只用于估值比较","估值参考"));
 }else {
   const gr=value(v.revGrowth),margin=value(v.margin),years=value(v.years),target=value(v.forwardLimit),psLimit=value(v.psLimit);
   const future=gr!==null&&margin!==null&&years>0&&f.revenue>0?f.revenue*Math.pow(1+gr/100,years)*margin/100:null;
   const futurePe=f.cap>0&&future>0?f.cap/future:null;
   out.push(keyLine("当前市销率 PS",f.ps===null?"—":amount(f.ps)+"倍","市值÷最近完整年度收入",f.ps===null?"待数据":psLimit===null?"目标未填写":f.ps<=psLimit?"已达标":"未达标"));
   out.push(keyLine("预计未来PE",futurePe===null?"无法计算":amount(futurePe)+"倍",
     "需要自己填写未来年营收增长率、利润率及年限",
     futurePe===null?"待预测":target===null?"目标未填写":futurePe<=target?"已达标":"未达标"));
 }
 return out.join("");
}
function companyProfile(ticker){
 const profile=companySnapshot.profiles[ticker]||universe.get(ticker);
 if(!profile)return "";
 const cik=Number(profile.cik);
 const edgar=Number.isSafeInteger(cik)&&cik>0?
  '<a href="https://www.sec.gov/edgar/browse/?CIK='+cik+'" target="_blank" rel="noopener">SEC 公司档案</a>':"";
 const annual=profile.annualReport?'<a href="'+esc(profile.annualReport)+'" target="_blank" rel="noopener">SEC 年报</a>':"";
 return '<section class="company-profile"><h3>公司资料</h3><strong>'+esc(profile.name)+'</strong>'+
  '<p class="small muted">'+esc([ticker,profile.exchange,cik?"SEC CIK "+cik:""].filter(Boolean).join(" · "))+'</p>'+
  (profile.business?'<p>'+esc(profile.business)+'</p>':"")+
  ([edgar,annual].some(Boolean)?'<p>'+[edgar,annual].filter(Boolean).join(" · ")+'</p>':"")+'</section>';
}
function buffettDCF(c,g1,g2,r,t,n1=5,n2=5){
 if(![c,g1,g2,r,t,n1,n2].every(Number.isFinite)||c<=0||g1<=-1||g2<=-1||t<=-1||r<=0||r<=t||!Number.isInteger(n1)||!Number.isInteger(n2)||n1<1||n2<0||n1+n2>40)return null;
 let cf=c,pv=0;for(let i=1;i<=n1+n2;i++){cf*=1+(i<=n1?g1:g2);pv+=cf/(1+r)**i;}
 const terminal=cf*(1+t)/(r-t)/(1+r)**(n1+n2);return {value:pv+terminal,terminalShare:terminal/(pv+terminal)};
}
let treasuryBenchmark=null;
async function loadBuffettTreasury(){
 const valid=(v,date)=>Number.isFinite(v)&&v>0&&v<25&&/^\d{4}-\d{2}-\d{2}$/.test(date||"")&&(Date.now()-Date.parse(date))/86400000>=-1&&(Date.now()-Date.parse(date))/86400000<=10;
 try{
  const res=await fetch("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS30&cosd="+new Date(Date.now()-21*86400000).toISOString().slice(0,10),{cache:"no-store",signal:AbortSignal.timeout?.(6000)});
  if(res.ok){const rows=(await res.text()).trim().split(/\r?\n/).slice(1).map(x=>x.split(",")).filter(x=>valid(Number(x[1]),x[0])).sort((a,b)=>b[0].localeCompare(a[0]));if(rows.length){treasuryBenchmark={rate:Number(rows[0][1]),date:rows[0][0],source:"FRED DGS30 · 30年美国国债"};renderDetails();return;}}
 }catch{}
 try{const data=await getData("data.json");for(const [key,label] of [["treasury30","30年美国国债"],["treasury","10年美国国债（替代参考，非30年）"]]){const x=data.riskMonitor?.[key];if(x&&!x.stale&&valid(value(x.value),x.asof)){treasuryBenchmark={rate:value(x.value),date:x.asof,source:"原指数缓存 · "+label};renderDetails();return;}}}catch{}
 treasuryBenchmark=null;renderDetails();
}
const KO_CORE_FALLBACK={"name":"COCA COLA CO","ticker":"KO","financialMeta":{"cik":21344,"updatedAt":"2026-12-08T06:20:51.263545+00:00","source":"SEC EDGAR XBRL companyfacts","fields":{"revenue":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"Revenues","accn":"0001628280-26-010047"},"eps":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"EarningsPerShareDiluted","accn":"0001628280-26-010047","splitAdjustmentFactor":1},"netIncome":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"NetIncomeLoss","accn":"0001628280-26-010047"},"equity":{"start":null,"end":"2026-10-02","filed":"2026-10-28","tag":"StockholdersEquity","accn":"0001628280-26-067844"},"cash":{"start":null,"end":"2026-10-02","filed":"2026-10-28","tag":"CashAndCashEquivalentsAtCarryingValue","accn":"0001628280-26-067844"},"currentAssets":{"start":null,"end":"2026-10-02","filed":"2026-10-28","tag":"AssetsCurrent","accn":"0001628280-26-067844"},"cfo":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"NetCashProvidedByUsedInOperatingActivities","accn":"0001628280-26-010047"},"capex":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"PaymentsToAcquirePropertyPlantAndEquipment","accn":"0001628280-26-010047"},"opIncome":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"OperatingIncomeLoss","accn":"0001628280-26-010047"},"depreciation":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"DepreciationDepletionAndAmortization","accn":"0001628280-26-010047"},"dividend":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","tag":"CommonStockDividendsPerShareCashPaid","accn":"0001628280-26-010047","splitAdjustmentFactor":1},"longDebt":{"start":null,"end":"2024-03-29","filed":"2024-05-02","tag":"LongTermDebtNoncurrent","accn":"0000021344-24-000017"},"currentDebt":{"start":null,"end":"2026-10-02","filed":"2026-10-28","tag":"LongTermDebtAndCapitalLeaseObligationsCurrent","accn":"0001628280-26-067844"},"shortDebt":{"start":null,"end":"2022-12-31","filed":"2023-02-21","tag":"ShortTermBorrowings","accn":"0000021344-23-000011"},"shares":{"start":null,"end":"2026-10-26","filed":"2026-10-28","tag":"EntityCommonStockSharesOutstanding","accn":"0001628280-26-067844"},"ttmEPS":{"end":"2026-10-02","filed":"2026-10-28","method":"FY+当前YTD−上年同段YTD（稀释EPS近似；回购/拆股可能影响）","periods":["2025-12-31","2026-10-02","2025-09-26"],"tag":"EarningsPerShareDiluted"},"fcf":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","cfoTag":"NetCashProvidedByUsedInOperatingActivities","capexTag":"PaymentsToAcquirePropertyPlantAndEquipment","method":"同一完整财政年度经营现金流减资本支出，不等同于所有公司的非GAAP自由现金流"},"ebitda":{"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-20","note":"同一完整财政年度经营利润加折旧摊销的粗略代理"},"debt":{"end":"2026-10-02","note":"根据已报告有息债务项目合计，可能遗漏租赁负债及部分其他借款"},"roe":{"end":"2025-12-31","note":"最近完整财政年度净利润÷期初期末平均净资产"}},"basis":"财务指标多为最近完整财政年度或最近季度末，非TTM；预测增长率需自行填写"},"price":97.05,"priceDate":"2026-12-08","priceSource":"Yahoo Finance chart via third-party cors.dev proxy (unofficial, daily close)","low52":67.27,"revenue":479.41,"netIncome":131.07,"equity":373.72,"cash":134.54,"currentAssets":333.26,"cfo":74.08,"capex":21.12,"opIncome":137.62,"depreciation":10.5,"longDebt":351.04,"currentDebt":49.23,"shortDebt":23.73,"eps":3.04,"dividend":2.04,"ttmEPS":3.39,"shares":43.019023,"fcf":52.96,"ebitda":148.12,"debt":424,"annualHistory":{"netIncome":[{"end":"2025-12-31","value":131.07},{"end":"2024-12-31","value":106.31},{"end":"2023-12-31","value":107.14},{"end":"2022-12-31","value":95.42},{"end":"2021-12-31","value":97.71},{"end":"2020-12-31","value":77.47}],"revenue":[{"end":"2025-12-31","value":479.41},{"end":"2024-12-31","value":470.61},{"end":"2023-12-31","value":457.54},{"end":"2022-12-31","value":430.04},{"end":"2021-12-31","value":386.55},{"end":"2020-12-31","value":330.14}],"eps":[{"end":"2025-12-31","value":3.04},{"end":"2024-12-31","value":2.46},{"end":"2023-12-31","value":2.47},{"end":"2022-12-31","value":2.19},{"end":"2021-12-31","value":2.25},{"end":"2020-12-31","value":1.79}]},"historicalRevenueGrowth":1.87,"roe":43.22,"reportCurrency":"USD","marketCap":4174.9962,"marketCapNote":"最近有效SEC实际股数乘股价估算；股数披露日 2026-10-26","marketCapDate":"2026-12-08","marketCapShareDate":"2026-10-26","embeddedAsOf":"2026-12-09T05:05:26.083515+00:00"};
const KO_BUFFETT_AUDIT={"asof":"2026-12-09","price":97.04,"priceDate":"2026-12-08","shares":43.01902335,"sharesDate":"2026-10-26","rate":5.37,"rateDate":"2026-12-07","rows":[[2016,8792,2262,6527,1787,1.49,41863,10.86],[2017,7041,1750,1248,1260,0.29,36212,2.43],[2018,7627,1548,6434,1086,1.5,34300,11.88],[2019,10471,2054,8920,1365,2.07,37266,13.48],[2020,9844,1177,7747,1536,1.79,33014,12.1],[2021,12625,1367,9771,1452,2.25,38655,13.18],[2022,11018,1484,9542,1260,2.19,43004,14.78],[2023,11599,1852,10714,1128,2.47,45754,15.89],[2024,6805,2064,10631,1075,2.46,47061,16.03],[2025,7408,2112,13107,1050,3.04,47941,16.16]],"adjustments":{"2024":6000,"2025":6069},"ytd":{"end":"2026-10-02","filed":"2026-10-28","cfo":12471,"capex":1063,"priorCfo":3652,"priorCapex":1230,"guidanceFCF":13000}};
function koBuffettAudit(s,f){
 if(s.ticker!=="KO")return "";
 const k=KO_BUFFETT_AUDIT, fmt=(v,d=2)=>amount(v,d);
 const fcfs=k.rows.map(a=>(a[1]-a[2])/100);
 const adjusted=k.rows.map(a=>(a[1]-a[2]+(k.adjustments[a[0]]||0))/100);
 const median=a=>{const b=[...a].sort((a,b)=>a-b);return b.length%2?b[(b.length-1)/2]:(b[b.length/2-1]+b[b.length/2])/2};
 const raw=median(fcfs.slice(-5)), adj=median(adjusted.slice(-5)), ten=median(fcfs);
 const ttm=(7408+12471-3652-2112-1063+1230)/100;
 const latestROE=13107/((32169+24856)/2)*100;
 const invested25=34275+1551+1822+42119-10270,invested24=26372+1499+648+42375-10828;
 const roic=13762*(1-2861/15998)/((invested25+invested24)/2)*100;
 const price=value(f.r?.price)>0&&f.r?.priceDate>=k.priceDate?value(f.r.price):k.price;
 const priceDay=price===k.price&&!(f.r?.priceDate>k.priceDate)?k.priceDate:f.r.priceDate;
 const shares=f.shares>0&&f.r?.financialMeta?.fields?.shares?.end>k.sharesDate&&f.shares/k.shares>.8&&f.shares/k.shares<1.2?f.shares:k.shares;
 const rate=treasuryBenchmark?.source?.includes("30年")&&treasuryBenchmark.date>=k.rateDate?treasuryBenchmark.rate:k.rate;
 const rateDate=rate===k.rate&&!(treasuryBenchmark?.date>k.rateDate)?k.rateDate:treasuryBenchmark?.date;
 const lower=buffettDCF(raw/shares,.03,.02,rate/100,.02,5,5);
 const upper=buffettDCF(adj/shares,.06,.04,rate/100,.02,5,5);
 const required=buffettDCF(raw/shares,.03,.02,.1,.02,5,5);
 const oeLow=(13107+1050-2112)/100,oeHigh=(13107+1050-1050)/100;
 return '<section class="company-profile"><h3>巴菲特内在价值｜KO 自动估值（无需手填）</h3><p class="small muted">2026-12-09研究快照；财年历史来源为公司10-K与历史财务汇总。ROIC历史是ROIC.ai第三方计算口径，不与自算ROIC混用。新行情可更新，历史财务为已整理的日期快照，尚未验证持续自动采集。KO只显示这一套估值，忽略旧手动估值参数。</p>'+
 '<div class="metrics">'+cell("样本价格",price,"美元",priceDay)+cell("已披露总股本",shares,"亿股",k.sharesDate+"起的已核实披露")+cell("近10年原始FCF中位数",ten,"亿美元","2016—2025")+cell("近5年原始FCF中位数",raw,"亿美元","2021—2025；保守现金流基数")+cell("保守基础现金流/股",raw/shares,"美元","自动计算：5年FCF中位数/已核实股数")+cell("近5财年原始FCF复合增速",(Math.pow(fcfs.at(-1)/fcfs.at(-5),.25)-1)*100,"%","2021—2025；4个增长间隔")+cell("近5财年调整FCF复合增速",(Math.pow(adjusted.at(-1)/adjusted.at(-5),.25)-1)*100,"%","仅剔除两项已披露支出；非预测")+cell("近5年单项调整FCF中位数",adj,"亿美元","仅剔除IRS保证金与fairlife里程碑款")+cell("最新TTM FCF",ttm,"亿美元","2026-10-02；FY＋本年YTD−上年YTD")+cell("2026年前9个月FCF",(12471-1063)/100,"亿美元","2026-10-02")+cell("2026公司FCF指引下限",130,"亿美元","2026-10-27指引；非实际")+cell("2025 ROE（自算）",latestROE,"%","归母净利润/期初期末平均归母权益")+cell("2025 ROIC（自算近似）",roic,"%","EBIT×(1−实际税率)/平均投入资本；权益含少数股东，债务含短长借款，扣现金，不含单列经营租赁")+'</div>'+
 '<details open><summary>10年财务历史 · 单位亿美元（EPS为美元）</summary><div style="overflow-x:auto"><table><thead><tr><th>财年</th><th>营收</th><th>净利润</th><th>EPS</th><th>折旧摊销</th><th>CFO</th><th>Capex</th><th>FCF</th><th>调整FCF</th><th>ROIC参考%</th></tr></thead><tbody>'+k.rows.map((a,i)=>'<tr><td>'+a[0]+'</td>'+[a[6]/100,a[3]/100,a[5],a[4]/100,a[1]/100,a[2]/100,fcfs[i],adjusted[i],a[7]].map(v=>'<td>'+fmt(v)+'</td>').join("")+'</tr>').join("")+'</tbody></table></div></details>'+
 '<p class="small muted">2024年IRS诉讼保证金60亿美元，2025年fairlife 60.69亿美元计入经营现金流。调整仅作分析，原始现金流不覆盖；税务争议仍有经济风险，2026年应收账款保理与营运资金时点也影响现金流。</p>'+
 '<div class="metrics">'+cell("股东盈余演示：全资本支出",oeLow,"亿美元","2025净利润＋折旧−全部Capex；营运资金及其他调整暂假设0")+cell("股东盈余演示：折旧代理维持支出",oeHigh,"亿美元","2025维持性Capex假设等于折旧；非公司披露")+'</div>'+
 '<p class="small muted">维持性资本支出与未来必要营运资金没有单独可靠披露，不得将上述演示当作真实股东盈余。</p>'+
 '<h3>KO专项DCF可复算情景（非巴菲特本人估值）</h3><p class="small muted">保守：原始5年FCF中位数，前5年增3%、后5年增2%；上限：调整5年FCF中位数，前5年增6%、后5年增4%；两者长期增长2%，安全边际25%。预置研究情景，无需输入；增长率不是公司预测，也不是巴菲特固定参数。统一比较采用30年美债利率。</p><div class="metrics">'+cell("30年美债比较基准",rate,"%",rateDate+" · 如未获取新观测则显示日期快照")+cell("保守前5年增速假设",3,"%","研究情景")+cell("保守后5年增速假设",2,"%","研究情景")+cell("较高前5年增速假设",6,"%","研究情景")+cell("较高后5年增速假设",4,"%","研究情景")+cell("长期增长假设",2,"%","第11年以后")+cell("保守情景价值",lower?.value,"美元/股","含永续终值")+cell("较高情景价值",upper?.value,"美元/股","含永续终值")+cell("10%要求回报率保守情景",required?.value,"美元/股","独立数学比较")+cell("下限折价25%参考",lower?.value*.75,"美元/股","示例参数；非投资建议")+cell("保守估值终值占比",lower?.terminalShare*100,"%","高占比意味着对假设敏感")+'</div>'+
 '<p class="small muted">来源：<a href="https://investors.coca-colacompany.com/filings-reports/all-sec-filings/content/0001628280-26-010047/ko-20251231.htm" target="_blank" rel="noopener">2025年报</a> · <a href="https://investors.coca-colacompany.com/filings-reports/all-sec-filings/content/0001628280-26-067844/ko-20261002.htm" target="_blank" rel="noopener">2026 Q3 10-Q</a> · <a href="https://investors.coca-colacompany.com/filings-reports/all-sec-filings/content/0001628280-26-067403/a2026q3earningsreleaseex-9.htm" target="_blank" rel="noopener">2026指引</a> · <a href="https://www.marketbeat.com/stocks/NYSE/KO/Financials/" target="_blank" rel="noopener">历年财务汇总</a> · <a href="https://www.roic.ai/quote/KO%3AUS/ratios" target="_blank" rel="noopener">第三方ROIC历史</a> · <a href="https://fred.stlouisfed.org/series/DGS30" target="_blank" rel="noopener">DGS30</a> · <a href="https://chartexchange.com/symbol/nyse-ko/historical/" target="_blank" rel="noopener">收盘行情</a></p></section>';
}
function intrinsicPanel(s,f){
 const r=f.r||{},m=r.financialMeta?.fields||{},date=x=>typeof x==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(x);
 const annual=(a,b)=>date(a?.start)&&date(a?.end)&&a.start===b?.start&&a.end===b?.end&&(Date.parse(a.end)-Date.parse(a.start))/86400000>=320&&(Date.parse(a.end)-Date.parse(a.start))/86400000<=410;
 const num=(key,def,min,max)=>{const v=value(s.inputs?.[key]);return v===null?def:(v>=min&&v<=max?v:null)};
 const field=(label,key,v,min,max)=>'<label class="field"><span>'+esc(label)+'</span><input type="number" step="any" min="'+min+'" max="'+max+'" data-field="'+key+'" value="'+esc(v??"")+'" placeholder="未设定"></label>';
 const raw=annual(m.cfo,m.capex)?verifiedFCF(r):null;
 const histories=r.annualHistory||{},capRows=Array.isArray(histories.capex)?histories.capex:[],cfoRows=Array.isArray(histories.cfo)?histories.cfo:[];
 const h=cfoRows.flatMap(x=>{const y=capRows.find(z=>annual(x,z));const a=value(x.value),b=value(y?.value);return y&&a!==null&&b!==null?[{end:x.end,amount:a-Math.abs(b)}]:[]});
 if(raw!==null&&!h.some(x=>x.end===m.cfo.end))h.push({end:m.cfo.end,amount:raw});
 const sorted=[...new Map(h.map(x=>[x.end,x])).values()].sort((a,b)=>b.end.localeCompare(a.end));
 const contiguous=arr=>arr.every((x,i)=>!i||((Date.parse(arr[i-1].end)-Date.parse(x.end))/86400000>=320&&(Date.parse(arr[i-1].end)-Date.parse(x.end))/86400000<=410));
 const five=sorted.slice(0,5),canNormalize=five.length===5&&contiguous(five)&&raw!==null&&five[0].end===m.cfo.end;
 const median=arr=>{const x=arr.slice().sort((a,b)=>a-b);return x[Math.floor(x.length/2)]};
 const normal=canNormalize?median(five.map(x=>x.amount)):raw;
 const cagr=canNormalize&&five.every(x=>x.amount>0)?(Math.pow(five[0].amount/five[4].amount,.25)-1)*100:null;
 const e=annualRows(s,"eps"),eg=e.length>=4&&contiguous(e)&&e.every(x=>x.amount>0)?(Math.pow(e[0].amount/e.at(-1).amount,1/(e.length-1))-1)*100:null;
 const net=value(r.netIncome),da=value(r.depreciation),maintenance=num("bfMaintenance",null,0,1e8),wc=num("bfWorkingCapital",null,0,1e8),other=num("bfOtherNoncash",0,-1e8,1e8);
 const oe=annual(m.netIncome,m.depreciation)&&net!==null&&da!==null&&maintenance!==null&&wc!==null&&other!==null?net+da+other-maintenance-wc:null;
 const manualBase=num("bfDistributable",null,0,1e8),base=manualBase??normal;
 const cf=base>0&&f.shares>0?base/f.shares:null;
 const n1=num("bfStage1Years",5,5,20),n2=num("bfStage2Years",5,0,20);
 // Automatic illustrative assumptions use verified cash-flow history, never substitute EPS growth.
 const reliableHistory=canNormalize&&five.every(x=>x.amount>0)&&cagr!==null;
 const autoLow=reliableHistory?Math.max(-15,Math.min(3,cagr)):null;
 const autoUpper=reliableHistory?Math.max(autoLow,Math.min(8,Math.max(0,cagr))):null;
 const g1=num("bfLower1",autoLow,-50,50),g2=num("bfLower2",autoLow===null?null:Math.min(autoLow,2),-50,50),u1=num("bfUpper1",autoUpper,-50,50),u2=num("bfUpper2",autoUpper===null?null:Math.max(Math.min(autoLow,2),Math.min(autoUpper,4)),-50,50),t=num("bfTerminal",reliableHistory?0:null,-5,5);
 const rate=num("bfBenchmark",treasuryBenchmark?.rate??null,.1,30),hurdle=num("bfRequiredReturn",10,1,40),margin=num("bfMargin",25,0,80);
 const predict=String(s.inputs?.bfPredictable||"unknown");
 const eligible=predict!=="no"&&!["BRK-A","BRK-B","JPM","BAC","C","WFC","GS","MS","IBKR","COIN","HOOD","CRCL","UNH"].includes(s.ticker);
 const calc=(a,b,d)=>eligible&&[cf,a,b,d,t,n1,n2].every(Number.isFinite)?buffettDCF(cf,a/100,b/100,d/100,t/100,n1,n2):null;
 const lower=calc(g1,g2,rate),upper=u1!==null&&u2!==null&&g1!==null&&g2!==null&&u1>=g1&&u2>=g2?calc(u1,u2,rate):null,required=calc(g1,g2,hurdle);
 const safety=predict==="yes"&&lower&&margin!==null?lower.value*(1-margin/100):null;
 const roic=value(r.roic),verifiedROIC=roic!==null&&date(m.roic?.end)&&/平均投入资本|average invested capital/i.test(m.roic?.note||"")?roic:null;
 const sourceLink=(url,label)=>'<a href="'+url+'" target="_blank" rel="noopener noreferrer">'+label+'</a>';
 const line=(x)=>'<p class="small muted">'+esc(x)+'</p>';
 const status=!eligible?"不适用或盈利不可预测，停止估值。":g1===null||g2===null||t===null?"缺少连续正现金流历史，无法自动设定研究情景。":cf===null?"缺少正的、可核实的基础现金流或股数。":rate===null?"长期国债参考利率未取得；可输入经核实的利率。":!lower?"检查期限、增长率和折现率（须高于永续增速）。":predict!=="yes"?"尚未确认未来盈利可预测性：仅显示数学情景，不给安全边际参考价。":"已确认可预测性（用户判断），参考价仍取决于现金流和增长假设。";
 return '<section class="company-profile"><h3>巴菲特｜股东盈余与内在价值（原始原则＋研究模型）</h3>'+
 line("① 1986股东信：股东盈余为净利润加适当非现金费用，减维持竞争力所需资本支出和必要新增营运资金；② 1992股东信：增长可能损害价值；③ 1996/1998/1999股东大会：长期政府债券利率作统一比较基准，不等于愿意支付的价格；④ 2003股东大会：估值区间下限再留安全边际。")+
 '<h3>1. 历史现金流与股东盈余</h3><div class="metrics">'+cell("最新同财年经营现金流",raw===null?null:value(r.cfo),"亿美元",m.cfo?.end||"未核实")+cell("最新同财年全部资本开支",raw===null?null:Math.abs(value(r.capex)),"亿美元",m.capex?.end||"未核实")+cell("最新FCF近似",raw,"亿美元","CFO减全部资本开支")+cell("正常化现金流参考",normal,"亿美元",canNormalize?"最近5个连续财年FCF中位数（自设方法）":"仅最新核实财年；5年历史不足")+cell("历史5财年FCF复合增速",cagr,"%","4个增长间隔；仅历史")+cell("历史EPS复合增速",eg,"%",e.length+"财年；不代替现金流预测")+cell("已核实ROIC",verifiedROIC,"%",m.roic?.end||"缺少平均投入资本口径")+cell("ROE",value(r.roe),"%",m.roe?.end||"未知")+'</div>'+
 '<details><summary>1986股东盈余原公式（估计输入，非自动假定）</summary><div class="metrics">'+cell("同财年净利润",annual(m.netIncome,m.depreciation)?net:null,"亿美元",m.netIncome?.end||"未知")+cell("同财年折旧摊销",annual(m.netIncome,m.depreciation)?da:null,"亿美元",m.depreciation?.end||"未知")+cell("股东盈余估计",oe,"亿美元","仅在输入必要支出且财年匹配后计算")+'</div><div class="editor">'+field("维持性资本支出（亿美元）","bfMaintenance",maintenance,0,1e8)+field("必要新增营运资金（亿美元）","bfWorkingCapital",wc,0,1e8)+field("其他适当非现金调整（亿美元；默认0假设）","bfOtherNoncash",other,-1e8,1e8)+'</div>'+line("股东盈余不直接作为增长DCF现金流；实现增长的新增投资也必须扣除。FCF近似不是精确FCFE。")+'</details>'+
 '<details><summary>历史现金流明细（'+sorted.length+'个匹配财年）</summary><table><thead><tr><th>财年截止</th><th>CFO－Capex（亿美元）</th></tr></thead><tbody>'+sorted.map(x=>'<tr><td>'+esc(x.end)+'</td><td>'+amount(x.amount)+'</td></tr>').join("")+'</tbody></table></details>'+
 '<h3>2. 可预测性与分阶段现金流</h3>'+line("以下期限、增长、终值、回报率及安全边际均为研究模型假设，不是巴菲特固定参数。连续五个正FCF财年才自动填入演示增长情景：保守按历史FCF CAGR限制在−15%至3%，较高情景限制在0%至8%，后阶段收敛，长期增长默认0%。这些不是预测；历史不足则显示缺失，不强算。")+
 '<label class="field"><span>能否合理预测至少未来5年盈利？（需研究护城河、竞争、再投资与行业周期）</span><select data-field="bfPredictable"><option value="unknown"'+(predict==="unknown"?" selected":"")+'>尚未确认</option><option value="yes"'+(predict==="yes"?" selected":"")+'>经研究，可合理估计</option><option value="no"'+(predict==="no"?" selected":"")+'>不可合理估计 / 模型不适用</option></select></label>'+
 '<div class="editor">'+field("手动正常化可分配现金流（亿美元，可留空）","bfDistributable",manualBase,0,1e8)+field("第一阶段年数","bfStage1Years",n1,5,20)+field("第二阶段年数（0可关闭）","bfStage2Years",n2,0,20)+field("保守增长 第一阶段 %","bfLower1",g1,-50,50)+field("保守增长 第二阶段 %","bfLower2",g2,-50,50)+field("区间上限增长 第一阶段 %","bfUpper1",u1,-50,50)+field("区间上限增长 第二阶段 %","bfUpper2",u2,-50,50)+field("长期增长 %","bfTerminal",t,-5,5)+'</div>'+
 '<h3>3. 折现与安全边际</h3><div class="metrics">'+cell("公开国债利率参考",treasuryBenchmark?.rate,"%",treasuryBenchmark?treasuryBenchmark.source+" · "+treasuryBenchmark.date:"暂未取得有效观测；不冒充实时利率")+cell("基础现金流/股",cf,"美元",manualBase!==null?"人工假设":"财报FCF参考")+'</div><div class="editor">'+field("统一比较折现率 %（可覆盖国债参考）","bfBenchmark",rate,.1,30)+field("个人要求回报率 %（独立情景）","bfRequiredReturn",hurdle,1,40)+field("估值下限安全边际 %","bfMargin",margin,0,80)+'</div>'+
 '<div class="metrics">'+cell("保守情景价值（区间下限参考）",lower?.value,"美元/股","统一比较折现率")+cell("区间上限情景价值",upper?.value,"美元/股","独立上限假设；不得低于保守增长")+cell("要求回报率对应保守价值",required?.value,"美元/股","独立比较，不是巴菲特固定回报率")+cell("下限再折价参考价",safety,"美元/股","须确认盈利可预测性")+cell("现价相对保守价值折价",lower&&f.p>0?(1-f.p/lower.value)*100:null,"%",r.priceDate||"行情未知")+cell("基础现金流收益率",cf>0&&f.p>0?cf/f.p*100:null,"%","现金流近似或人工假设/现价")+cell("保守情景终值占比",lower?lower.terminalShare*100:null,"%","对长期假设敏感")+'</div>'+
 line(status)+line("金融、保险、特殊股权结构及强周期企业需要独立分析；默认禁止伯克希尔套用普通经营FCF模型。估算未单列非经营资产、未来净借款、股权稀释；并非精确股权价值。")+
 '<details><summary>巴菲特公开原始资料（点击查阅）</summary><p>'+sourceLink("https://www.berkshirehathaway.com/letters/1986.html","1986 股东盈余")+' · '+sourceLink("https://www.berkshirehathaway.com/letters/1992.html","1992 增长与安全边际")+' · '+sourceLink("https://buffett.cnbc.com/video/1994/04/25/morning-session---1994-berkshire-hathaway-annual-meeting.html","1994 折现率背景")+' · '+sourceLink("https://buffett.cnbc.com/video/1998/05/04/afternoon-session---1998-berkshire-hathaway-annual-meeting.html","1998 净现金与国债利率")+' · '+sourceLink("https://buffett.cnbc.com/video/1999/05/03/morning-session---1999-berkshire-hathaway-annual-meeting.html","1999 分阶段DCF问答")+' · '+sourceLink("https://www.berkshirehathaway.com/2000ar/2000letter.html","2000 估值区间")+' · '+sourceLink("https://buffett.cnbc.com/video/2003/05/03/morning-session---2003-berkshire-hathaway-annual-meeting.html","2003 下限折价")+' · '+sourceLink("https://www.berkshirehathaway.com/letters/2013ltr.pdf","2013 五年以上盈利区间")+' · '+sourceLink("https://fred.stlouisfed.org/series/DGS30","FRED 30年国债")+'</p></details></section>';
}
function renderDetails(){
 const saved=items.find(x=>x.ticker===selected);
 const profile=universe.get(selected);
 const s=saved||(profile?{ticker:selected,name:profile.name,type:selected==="KO"?"consumer":"growth",inputs:{}}:null);
 if(!s){$("detail").innerHTML='<div class="empty">点击左侧已加入的股票，查看当前估值、实际财报和目标比较。</div>';return;}
 const f=financial(s),r=f.r||{},fm=r.financialMeta?.fields||{};
 const ttmEnd=fm.ttmEPS?.end||"",annualEnd=fm.eps?.end||"";
 const filed=fm.ttmEPS?.filed||((!ttmEnd||ttmEnd===annualEnd)?(fm.eps?.filed||fm.revenue?.filed):null)||"本期报告提交日期尚未同步";
 const origin=r.priceSource||oneField(s,"price").origin;
 const ptext=r.priceDate||"日期未知";
 const secs=r.financialMeta?.source||"尚未同步到后台SEC财报缓存；公司可能已有公开年报";
 const foreign=r.financialError||r.priceError||"";
 const editor=(label,key,tip,def="")=>'<label class="field"><span>'+esc(label)+'</span><input data-field="'+esc(key)+'" value="'+esc(s.inputs?.[key]??def)+'" type="number" step="any" placeholder="'+esc(tip)+'"></label>';
 const model=s.type==="cigar"?editor("个人估算合理价（美元/股）","manualFair","可留空"):
    s.type==="small"?editor("预计营业收入年增速（%）","revGrowth","自行预测")+editor("预计未来净利润率（%）","margin","自行预测")+editor("预测年数","years","3 或 5","3")+editor("可比公司PS上限","psLimit","请参照同行")+editor("未来PE上限","forwardLimit","例：20","20"):"";
 const html='<div class="detail-title"><div><h2>'+esc(s.name)+' <span class="muted">'+esc(s.ticker)+'</span></h2>'+
  '<div class="small muted">分类：'+esc(TYPE[s.type].name)+' · 股价来源：'+esc(origin)+'</div></div>'+
  '<div class="buttons"><button id="reloadOne" type="button">↻ 更新该股票数据</button>'+
  (saved?'<button id="removeOne" type="button" class="danger">移出观察区</button>':"")+'</div></div>'+
  companyProfile(s.ticker)+
  '<div class="datebox"><strong>行情日期：'+esc(ptext)+'</strong>'+
  '<span>'+esc(r.embeddedAsOf?"页面内置备份 · "+chinaTime(r.embeddedAsOf):
   "公开数据缓存生成（北京时间）： "+chinaTime(cacheDate))+'</span>'+
  '<span>财报截止：'+esc(fm.ttmEPS?.end||fm.eps?.end||fm.revenue?.end||"未知")+' · SEC提交：'+esc(filed)+'</span></div>'+
  '<h3>现在的真实指标</h3><div class="metrics">'+
  cell("最近已取得收盘价",f.p,"美元",ptext)+
  cell("市值",f.cap,"亿美元",f.cap===null?"需要股价及总股数":"股价×披露股数")+
  cell("股票总股数",f.shares,"亿股",period(r,"shares"))+
  cell("TTM PE",f.peTTM,"倍",period(r,"ttmEPS"))+
  cell("TTM稀释EPS",f.eps,"美元",period(r,"ttmEPS"))+
  cell("年度EPS",f.annualEPS,"美元",period(r,"eps"))+
  cell("ROE（年报口径）",f.roe,"%",period(r,"roe"))+
  cell("最近完整财年营业收入",f.revenue,"亿美元",period(r,"revenue"))+
  cell("年度净利润",f.income,"亿美元",period(r,"netIncome"))+
  cell("自由现金流（经营现金流减PP&E资本开支）",verifiedFCF(r),"亿美元",period(r,"fcf"))+
  (value(r.companyFCF)!==null?cell("公司披露自由现金流（另列口径）",value(r.companyFCF),"亿美元",period(r,"companyFCF")):"")+
  cell("净资产",f.eq,"亿美元",period(r,"equity"))+
  cell("历史营收增长率",value(r.historicalRevenueGrowth),"%","已发生，不是预测")+
  (s.type==="cigar"?
   cell("现金及等价物",value(r.cash),"亿美元",period(r,"cash"))+
   cell("已披露有息债务估算",value(r.debt),"亿美元",period(r,"debt"))+
   cell("流动资产",value(r.currentAssets),"亿美元",period(r,"currentAssets"))+
   cell("全部负债",value(r.liabilities),"亿美元",period(r,"liabilities"))+
   cell("EBITDA近似值",value(r.ebitda),"亿美元",period(r,"ebitda")):"")+
  '</div><div class="note">数据来源：'+esc(secs)+
  '. 年度EPS、年报ROE、收入和净利润不一定是最近季度或TTM口径。'+
  (r.reportCurrency==="TWD"?" 原财报币种TWD；ADS每份代表5股普通股；"+(r.fx?"按 "+esc(r.fx.date)+" 汇率 "+esc(r.fx.TWDperUSD)+" TWD/USD 统一折算美元；市值按ADS等价股数估算。":"汇率缺失，美元财务值不展示。"):"")+
  (r.reportCurrency==="CAD"?" 原财报币种CAD；"+(r.fx?"按 "+esc(r.fx.date)+" 央行汇率 "+esc(r.fx.CADperUSD)+" CAD/USD 统一折算美元（非美元原始财报）；TTM与年报均保留原期间。":"汇率缺失，美元财务值不展示。"):"")+
  (r.splitBasis?" EPS已按核实的拆股口径处理。":"")+
  (r.financialMeta?.fields?.companyFCF?.note?" 公司FCF口径："+esc(r.financialMeta.fields.companyFCF.note)+"。":"")+
  (foreign?' 最新读取异常：'+esc(foreign):"")+'</div>'+growthPlot(s,f)+burryPlot(s,f)+
  '<h3>'+(s.type==="consumer"?"消费股：估值隐含增长率与ROE":"你的目标与当前比较")+'</h3><div class="compare-list">'+statuses(s,f)+'</div>'+
  (model?'<h3>你设定的预测／目标</h3><p class="small muted">未来增长率、行业估值上限等预测值不会凭空从历史报表推算。</p><div class="editor">'+model+'</div>':'')+
  (saved?'<h3>个人观察笔记</h3><textarea id="memo" rows="3" placeholder="记录你看好的原因和需要验证的风险">'+esc(s.inputs?.memo||"")+'</textarea>':"")+
  '<div class="small muted">任何无法可靠取得的指标都会显示「—」，不会假定为0或编造数据。黄色标线和横向进度条已移除。</div>'+
  '<div id="buffettSupplement"></div>';
 $("detail").innerHTML=html;
 // Keep original classification criteria independent of the supplemental valuation renderer.
 try{$("buffettSupplement").innerHTML=s.ticker==="KO"?koBuffettAudit(s,f):intrinsicPanel(s,f);}
 catch(error){$("buffettSupplement").textContent="巴菲特附加估值暂时无法显示，原有分类与达标判断不受影响："+String(error?.message||error);}

 $("reloadOne").addEventListener("click",()=>refreshOne(s.ticker));
 $("removeOne")?.addEventListener("click",()=>{
  items=items.filter(x=>x.ticker!==s.ticker);selected=items.find(x=>x.type===currentType)?.ticker||null;persist();render();
 });
 $("detail").querySelectorAll("[data-field]").forEach(el=>el.addEventListener("change",()=>{
  s.inputs[el.dataset.field]=el.value;persist();render();
 }));
 $("memo")?.addEventListener("change",e=>{s.inputs.memo=e.target.value;persist()});
}
function render(){enforce();renderCategories();renderList();renderDetails()}
function normalizeRows(rows){
 for(const row of rows){
  if(!Array.isArray(row)||!row[0]||!row[1])continue;
  const ticker=String(row[1]).trim().toUpperCase();
  if(!ticker)continue;
  const prev=universe.get(ticker)||{};
  universe.set(ticker,{ticker,name:row[0],alias:prev.alias||"",cik:row[3]||prev.cik||null,exchange:row[2]||""});
 }
 for(const [name,ticker,alias,cik] of FALLBACK){
  const last=universe.get(ticker)||{};
  universe.set(ticker,{ticker,name:last.name||name,alias,cik:last.cik||cik,exchange:last.exchange||""});
 }
}
async function getData(file){
 // Prefer the version actually published alongside this page. GitHub's raw
 // cache can briefly lag the successful Pages deployment after a refresh.
 const urls=[file+"?v="+Date.now(),BASE+file+"?v="+Date.now()];
 for(const url of urls){
  try{
   const r=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout?.(8000)});
   if(r.ok)return await r.json();
  }catch{}
 }
 throw Error("数据文件获取失败："+file);
}
function applyPublishedStock(ticker,incoming){
 const old=stocks.get(ticker);
 const preferOld=(old?.financialMeta?.updatedAt||"")>(incoming.financialMeta?.updatedAt||"");
 const merged=BACKEND_ONLY.has(ticker)&&incoming.financialMeta?{...incoming}:preferOld?mergeRecords(incoming,old):mergeRecords(old,incoming);
 const quote=(old?.priceDate||"")>(incoming.priceDate||"")?old:incoming;
 for(const key of ["price","priceDate","priceSource","priceHistory","low52"]){
  if(quote?.[key]!=null)merged[key]=quote[key];
 }
 if(!preferOld&&incoming.annualHistory?.revenue?.length)delete merged.embeddedAsOf;
 stocks.set(ticker,merged);
}
function applyPublishedSnapshot(data){
 if((data.updatedAt||"")>cacheDate)cacheDate=data.updatedAt;
 for(const [ticker,record] of Object.entries(data.stocks||{}))
  applyPublishedStock(ticker.toUpperCase(),record);
 cacheCount=stocks.size;
}
async function init(){
 items=read();
 normalizeRows([]);
 if(!stocks.has("KO"))stocks.set("KO",structuredClone(KO_CORE_FALLBACK));
 for(const [ticker,record] of Object.entries(companySnapshot.stocks)){
  if(!stocks.has(ticker))stocks.set(ticker,{...record,embeddedAsOf:companySnapshot.updatedAt});
 }
 const requested=new URLSearchParams(location.search).get("ticker")?.toUpperCase();
 if(!selected&&universe.has(requested)){
  selected=requested;
  chooseSymbol(universe.get(requested));
 }
 render();
 if(requested&&selected===requested&&location.hash==="#detail")
  requestAnimationFrame(()=>$("detail").scrollIntoView());
 await Promise.allSettled([
  getData("fundamentals.json").then(data=>{
   applyPublishedSnapshot(data);
   hasLoaded=true;
   $("dataStatus").textContent="已读取 "+cacheCount+" 只股票的公开行情及财报。";
   render();if(picked)showSelection();
  }).catch(()=>{
   $("dataStatus").textContent="公开缓存暂时无法读取，KO、TJX、DXCM、ZEPP 可查看标注日期的页面内置财务备份。";
  }),
  getData("symbols.json").then(data=>{
   normalizeRows(data.rows||[]);
   $("universeStatus").textContent="可搜索 "+universe.size.toLocaleString()+" 个股票代码，精确代码优先，其余名称优先；数据覆盖不等于代码覆盖。";
   render();if(picked)showSelection();else if($("query").value.trim())drawResults();
  }).catch(()=>{
   $("universeStatus").textContent="当前使用常用股票名称目录，完整 SEC 列表暂无响应。";
  })
 ]);
}
function resultsFor(q){
 const raw=q.trim();q=raw.toLowerCase();if(!q)return [];
 const all=Array.from(universe.values());
 // If the user types an exact ticker in any case (e.g. amd), resolve that
 // ticker before fuzzy company-name hits like Amdocs (DOX). Company names
 // such as Uber still take the regular name-first path.
 const exact=universe.get(raw.toUpperCase());
 if(exact&&/^[A-Z0-9.^-]{1,10}$/i.test(raw)){
  return [exact,...all.filter(x=>x.ticker!==exact.ticker&&
   ((x.name+" "+x.alias).toLowerCase().includes(q)||x.ticker.toLowerCase().includes(q)))].slice(0,10);
 }
 const name=all.filter(x=>(x.name+" "+x.alias).toLowerCase().includes(q));
 if(name.length)return name.sort((a,b)=>Number(b.name.toLowerCase().startsWith(q))-Number(a.name.toLowerCase().startsWith(q))).slice(0,10);
 let code=all.filter(x=>x.ticker.toLowerCase().includes(q));
 if(q==="ndrs")code=[universe.get("NRDS"),...code].filter(Boolean);
 return code.slice(0,10);
}
function drawResults(){
 const q=$("query").value,list=resultsFor(q);
 $("suggestions").hidden=!list.length;
 $("suggestions").innerHTML=list.map(x=>{
  const d=stocks.get(x.ticker),cap=verifiedCap(d);
  return '<button data-ticker="'+esc(x.ticker)+'"><span>'+esc(x.name)+' <small>'+esc(x.alias||"")+'</small></span>'+
   '<strong>'+esc(x.ticker)+'</strong><small>'+(cap===null?"市值待查询":amount(cap,0)+"亿美元")+
   (d?.priceDate?" · "+esc(d.priceDate):"")+'</small></button>';
 }).join("");
 $("suggestions").querySelectorAll("button").forEach(btn=>btn.addEventListener("click",()=>{
  const target=universe.get(btn.dataset.ticker);if(target)chooseSymbol(target);
 }));
}
function showSelection(){
 if(!picked)return;
 const d=stocks.get(picked.ticker),cap=verifiedCap(d);
 $("selection").innerHTML='<strong>'+esc(picked.name)+' · '+esc(picked.ticker)+'</strong><div>股价：'+
 (d?.price>0?"$"+amount(d.price):"等待查询")+" · 日期："+esc(d?.priceDate||"待查询")+
 " · 市值："+(cap===null?"待查询":amount(cap,0)+"亿美元")+
 ' · TTM PE：'+(d?.ttmEPS>0&&d?.price>0?amount(d.price/d.ttmEPS)+"倍":"待财报")+'</div>';
 if(cap!==null&&cap>LIMIT){$("newType").value="giant";$("newType").disabled=true;
   $("selection").innerHTML+="<small>市值＞5000亿美元，自动归入巨无霸。</small>";}
 else {$("newType").disabled=false;if($("newType").value==="giant")$("newType").value="growth";
   $("selection").innerHTML+="<small>"+(cap===null?"市值暂无法核实；可以先作为非巨无霸观察。":"未超过5000亿美元，可选择其他类别。")+"</small>";}
 if(!d?.financialMeta)$("selection").innerHTML+="<small>尚无已同步的SEC年报缓存；临时公开接口查询可能失败，并不表示该公司没有财报。</small>";
 $("addStock").disabled=false;
}
async function chooseWithData(t){
 choose(t);await loadOnDemand(t.ticker);if(picked?.ticker===t.ticker)showSelection();
}
function mergeRecords(a,b){
 const out={...(a||{})};
 for(const [k,v] of Object.entries(b||{})){
  if(v!==null&&v!==undefined&&v!=="")out[k]=v;
 }
 if(a?.annualHistory||b?.annualHistory)
  out.annualHistory=mergeAnnualHistory(a?.annualHistory,b?.annualHistory);
 if(a?.financialMeta?.fields||b?.financialMeta?.fields){
  out.financialMeta={...(a?.financialMeta||{}),...(b?.financialMeta||{}),fields:{...(a?.financialMeta?.fields||{}),...(b?.financialMeta?.fields||{})}};
 }
 return out;
}
function chooseFact(facts,tags,unit,kind="annual",period=null){
 let best=null;
 for(const tag of tags){
  const entries=facts?.["us-gaap"]?.[tag]?.units?.[unit]||facts?.dei?.[tag]?.units?.[unit]||[];
  for(const e of entries){
   if(!["10-K","10-K/A","10-Q","10-Q/A"].includes(e.form)||!e.end)continue;
   const v=value(e.val);if(v===null)continue;
   const days=e.start?(Date.parse(e.end)-Date.parse(e.start))/86400000:null;
   const pass=kind==="annual"?e.form.startsWith("10-K")&&days>=330&&days<=390:
      kind==="instant"?!e.start:
      e.form.startsWith("10-Q")&&days>=65&&days<=115;
   if(!pass||(period&&(e.start!==period.start||e.end!==period.end)))continue;
   if(!best||e.end>best.end||(e.end===best.end&&(e.filed||"")>(best.filed||"")))
    best={value:v,end:e.end,filed:e.filed||"",start:e.start||null,tag};
  }
 }
 return best;
}
function ttmFromFacts(facts){
 const entries=[];
 for(const tag of ["EarningsPerShareDiluted","EarningsPerShareBasic"]){
  for(const x of facts?.["us-gaap"]?.[tag]?.units?.["USD/shares"]||[]){
   const v=value(x.val);
   if(v===null||!x.start||!x.end||!["10-K","10-K/A","10-Q","10-Q/A"].includes(x.form))continue;
   const days=(Date.parse(x.end)-Date.parse(x.start))/86400000;
   if(days>=65&&days<=390)entries.push({...x,value:v,days,tag});
  }
 }
 const fy=entries.filter(e=>e.form.startsWith("10-K")&&e.days>=330)
 .sort((a,b)=>b.end.localeCompare(a.end)||(b.filed||"").localeCompare(a.filed||""))[0];
 if(!fy)return null;
 const cur=entries.filter(e=>e.form.startsWith("10-Q")&&e.end>fy.end&&
    (Date.parse(e.end)-Date.parse(fy.end))/86400000<=320&&
    Math.abs((Date.parse(e.start)-Date.parse(fy.end))/86400000)<=12)
 .sort((a,b)=>b.end.localeCompare(a.end)||b.days-a.days)[0];
 if(!cur)return {value:fy.value,end:fy.end,filed:fy.filed||"",method:"最新完整财政年度10-K"};
 const prior=entries.filter(e=>e.form.startsWith("10-Q")&&e.end<=fy.end&&
  Math.abs(e.days-cur.days)<=14&&Math.abs((Date.parse(e.start)-Date.parse(fy.start))/86400000)<=12)
 .sort((a,b)=>b.end.localeCompare(a.end))[0];
 if(!prior)return null;
 return {value:fy.value+cur.value-prior.value,end:cur.end,filed:cur.filed||"",
 method:"完整财年EPS＋当前年累计EPS－上年同段累计EPS（近似）"};
}
function annualSeriesFromFacts(facts,tags,unit,divisor=1){
 const byEnd=new Map();
 for(let priority=0;priority<tags.length;priority++){
  const tag=tags[priority];
  for(const e of facts?.["us-gaap"]?.[tag]?.units?.[unit]||[]){
   const v=value(e.val);
   if(v===null||!e.start||!e.end||!["10-K","10-K/A"].includes(e.form))continue;
   const days=(Date.parse(e.end)-Date.parse(e.start))/86400000;
   if(days<330||days>390)continue;
   const prior=byEnd.get(e.end);
   const filed=e.filed||"";
   if(!prior||filed>prior.filed||(filed===prior.filed&&priority<prior.priority))
    byEnd.set(e.end,{start:e.start,end:e.end,value:Math.round(v/divisor*100000)/100000,filed,priority});
  }
 }
 return [...byEnd.values()].sort((a,b)=>b.end.localeCompare(a.end))
  .slice(0,6).map(({start,end,value})=>({start,end,value}));
}
function fromSecFacts(facts,cik){
 const specs={
  eps:[["EarningsPerShareDiluted","EarningsPerShareBasic"],"USD/shares","annual"],
  roe:null,
  revenue:[["RevenueFromContractWithCustomerExcludingAssessedTax","RevenueFromContractWithCustomerIncludingAssessedTax","Revenues","SalesRevenueNet"],"USD","annual"],
  netIncome:[["NetIncomeLoss","ProfitLoss"],"USD","annual"],
  equity:[["StockholdersEquity","StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],"USD","instant"],
  cash:[["CashAndCashEquivalentsAtCarryingValue"],"USD","instant"],
  dividend:[["CommonStockDividendsPerShareDeclared"],"USD/shares","annual"],
  liabilities:[["Liabilities"],"USD","instant"],
  currentAssets:[["AssetsCurrent"],"USD","instant"],
  opIncome:[["OperatingIncomeLoss"],"USD","annual"],
  depreciation:[["DepreciationDepletionAndAmortization","DepreciationDepletionAndAmortizationPropertyPlantAndEquipment"],"USD","annual"],
  longDebt:[["LongTermDebtNoncurrent","LongTermDebt"],"USD","instant"],
  currentDebt:[["LongTermDebtCurrent","LongTermDebtAndCapitalLeaseObligationsCurrent"],"USD","instant"],
  shortDebt:[["ShortTermBorrowings"],"USD","instant"],
  cfo:[["NetCashProvidedByUsedInOperatingActivities"],"USD","annual"],
  capex:[["PaymentsToAcquireProductiveAssets","PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets","PaymentsToAcquirePropertyPlantAndEquipment"],"USD","annual"],
  shares:[["EntityCommonStockSharesOutstanding","CommonStockSharesOutstanding"],"shares","instant"]
 };
 const out={},meta={};
 for(const [key,req] of Object.entries(specs)){
  if(!req)continue;
  const anchor=key==="capex"?meta.cfo:key==="depreciation"?meta.opIncome:null;
  if((key==="capex"||key==="depreciation")&&!anchor)continue;
  const item=chooseFact(facts,...req,anchor);
  if(!item)continue;
  out[key]=key==="eps"||key==="dividend"?item.value:item.value/1e8;
  meta[key]={start:item.start,end:item.end,filed:item.filed,tag:item.tag};
 }
 if(Number.isFinite(out.cfo)&&Number.isFinite(out.capex)&&meta.cfo?.start&&meta.cfo.start===meta.capex?.start&&meta.cfo.end===meta.capex?.end){out.fcf=out.cfo-Math.abs(out.capex);meta.fcf={start:meta.cfo.start,end:meta.cfo.end,filed:[meta.cfo.filed,meta.capex.filed].sort().at(-1),note:"同财年经营现金流减资本支出"};}
 if(Number.isFinite(out.opIncome)&&Number.isFinite(out.depreciation)&&meta.opIncome?.end===meta.depreciation?.end){
  out.ebitda=out.opIncome+out.depreciation;
  meta.ebitda={end:meta.opIncome.end,note:"营业利润＋折旧摊销近似值；非调整后EBITDA"};
 }
 const debtKeys=["longDebt","currentDebt","shortDebt"].filter(k=>Number.isFinite(out[k]));
 if(debtKeys.length){
  const cur=meta.longDebt?.tag==="LongTermDebt"?0:(out.currentDebt||0);
  out.debt=(out.longDebt||0)+cur+(out.shortDebt||0);
  meta.debt={end:meta.longDebt?.end||meta.currentDebt?.end||meta.shortDebt?.end||"",note:"已报告的有息债务合计；部分租赁负债可能遗漏"};
 }
 if(Number.isFinite(out.netIncome)&&out.equity>0){out.roe=out.netIncome/out.equity*100;meta.roe={end:meta.netIncome?.end||""};}
 const ttm=ttmFromFacts(facts);
 if(ttm){out.ttmEPS=ttm.value;meta.ttmEPS={end:ttm.end,filed:ttm.filed,method:ttm.method};}
 const annualHistory={
  cfo:annualSeriesFromFacts(facts,["NetCashProvidedByUsedInOperatingActivities"],"USD",1e8),
  capex:annualSeriesFromFacts(facts,["PaymentsToAcquireProductiveAssets","PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets","PaymentsToAcquirePropertyPlantAndEquipment"],"USD",1e8),
  netIncome:annualSeriesFromFacts(facts,["NetIncomeLoss","NetIncomeLossAvailableToCommonStockholdersBasic","ProfitLoss"],"USD",1e8),
  revenue:annualSeriesFromFacts(facts,["RevenueFromContractWithCustomerExcludingAssessedTax","RevenueFromContractWithCustomerIncludingAssessedTax","Revenues","SalesRevenueNet"],"USD",1e8),
  eps:annualSeriesFromFacts(facts,["EarningsPerShareDiluted","EarningsPerShareBasic"],"USD/shares")
 };
 if(Object.values(annualHistory).some(v=>v.length))out.annualHistory=annualHistory;
 out.financialMeta={source:"SEC EDGAR XBRL companyfacts",cik,fields:meta,updatedAt:new Date().toISOString()};
 return out;
}
async function jsonFetch(url){
 const r=await fetch(url,{cache:"no-store",signal:AbortSignal.timeout(8000)});if(!r.ok)throw Error("HTTP "+r.status);return r.json();
}
// A GitHub Pages page cannot call SEC's CORS-disabled API reliably. On a
// manual refresh, prefer the dated file produced by the scheduled GitHub
// Actions backend; only attempt best-effort browser fetch for uncached stocks.
async function refreshOne(ticker){
 $("dataStatus").textContent=ticker+" 正在重读后台已发布的财报和行情…";
 try{
  const latest=await getData("fundamentals.json"),next=latest.stocks?.[ticker];
  if(next){
   applyPublishedStock(ticker,next);
   if((latest.updatedAt||"")>cacheDate)cacheDate=latest.updatedAt;
   cacheCount=Math.max(cacheCount,Object.keys(latest.stocks||{}).length);
   render();

  }
 }catch{}
 await loadOnDemand(ticker,true);
}
async function loadOnDemand(ticker,force=false){
 ticker=ticker.toUpperCase();
 const exists=stocks.get(ticker);
 const history=exists?.annualHistory;
 const hasHistory=history?.revenue?.length&&(history.eps?.length||history.reportedEPS?.length);
 if(!force&&exists?.price>0&&hasHistory&&(ticker==="KO"||BACKEND_ONLY.has(ticker)||(history?.cfo?.length&&history?.capex?.length)))return;
 if(queryPromises.has(ticker))return queryPromises.get(ticker);
 const promise=(async()=>{
  $("dataStatus").textContent="正在查询 "+ticker+" 最新可取得的收盘价与财报…";
  const sym=universe.get(ticker)||{},old=stocks.get(ticker)||{},fresh={ticker,name:sym.name||old.name||ticker};
  let got=0,errors=[];
  const tasks=[];
  function publishPartial(fields){
   const live=stocks.get(ticker)||old;
   const partial=mergeRecords(live,fields);
   if((live.priceDate||"")>(fields.priceDate||"")){
    for(const key of ["price","priceDate","priceSource","priceHistory","low52"])if(live[key]!=null)partial[key]=live[key];
   }
   stocks.set(ticker,partial);
   render();if(picked?.ticker===ticker)showSelection();
  }
  if(force||!old.price){
   tasks.push((async()=>{
     const target=encodeURIComponent(ticker.replace(".","-"));
     for(const url of ["https://proxy.cors.dev/https://query1.finance.yahoo.com/v8/finance/chart/"+target+"?range=1y&interval=1d",
      "https://proxy.cors.dev/https://query2.finance.yahoo.com/v8/finance/chart/"+target+"?range=1y&interval=1d"]){
      try{
       const j=await jsonFetch(url),r=j.chart?.result?.[0];if(!r)continue;
       const quotes=r.indicators?.quote?.[0]?.close||[],times=r.timestamp||[];
       const pairs=times.map((t,i)=>({t,p:value(quotes[i])})).filter(x=>x.p>0);
       if(!pairs.length)continue;
       const last=pairs.at(-1);fresh.price=last.p;
       fresh.priceDate=new Date(last.t*1000).toLocaleDateString("sv-SE",{timeZone:"America/New_York"});
       fresh.priceSource="Yahoo chart日收盘（公开接口，可能延迟）";
       if(pairs.length>=20)fresh.priceHistory=pairs.slice(-260).map(x=>[
        new Date(x.t*1000).toLocaleDateString("sv-SE",{timeZone:"America/New_York"}),
        Math.round(x.p*10000)/10000]);
       if(old.priceDate&&fresh.priceDate<old.priceDate){
        delete fresh.price;delete fresh.priceDate;delete fresh.priceSource;delete fresh.priceHistory;
        continue;
       }
       const low=value(r.meta?.fiftyTwoWeekLow);
       if(low>0)fresh.low52=low;
       publishPartial({...fresh});got++;break;
      }catch(e){errors.push("股价："+String(e.message).slice(0,70));}
     }
   })());
  }
  if(ticker!=="KO"&&!BACKEND_ONLY.has(ticker)&&(!hasHistory||!history?.cfo?.length||!history?.capex?.length||(force&&!history?.reportedEPS?.length))){
   tasks.push((async()=>{
     const cik=sym.cik||old.financialMeta?.cik||({DXCM:1093557,ZEPP:1720446})[ticker];
     if(!cik){errors.push("SEC缺少CIK映射");return;}
     const path="https://data.sec.gov/api/xbrl/companyfacts/CIK"+String(cik).padStart(10,"0")+".json";
     for(const url of ["https://proxy.cors.dev/"+path,path]){
      try{const j=await jsonFetch(url);
       const facts=fromSecFacts(j.facts||{},cik);
       if(!Object.keys(facts.financialMeta?.fields||{}).length)throw Error("未找到可用的 SEC 财报字段");
       Object.assign(fresh,facts);publishPartial(facts);got++;break;
      }catch(e){errors.push("财报："+String(e.message).slice(0,70));}
     }
   })());
  }
  await Promise.allSettled(tasks);
  if(fresh.priceDate&&old.priceDate&&fresh.priceDate<old.priceDate){delete fresh.price;delete fresh.priceDate;delete fresh.priceSource;}
  // During async requests the main cache may finish loading; never replace it with an early empty snapshot.
  const live=stocks.get(ticker)||old;
  const combined=mergeRecords(live,fresh);
  if((live.priceDate||"")>(fresh.priceDate||"")){
   for(const key of ["price","priceDate","priceSource","priceHistory","low52"])if(live[key]!=null)combined[key]=live[key];
  }
  if(got){stocks.set(ticker,combined);}
  else if(!exists)stocks.set(ticker,{...old,name:sym.name||ticker,priceError:errors.join("；")});
  if(errors.length&&stocks.has(ticker))stocks.get(ticker).fetchWarning=errors.join("；");
  enforce();$("dataStatus").textContent=ticker+" 查询结束 · "+(got?"已取得部分/全部新数据":"公开接口暂不可用")+
   "。自动缓存股票总数："+cacheCount+"。";
  render();if(picked?.ticker===ticker)showSelection();
 })().finally(()=>queryPromises.delete(ticker));
 queryPromises.set(ticker,promise);return promise;
}
function chooseSymbol(t){
 picked=t;$("query").value=t.name;$("suggestions").hidden=true;
 $("addStock").disabled=true;
 $("selection").textContent="正在加载 "+t.ticker+"…";
 showSelection();
 loadOnDemand(t.ticker).finally(()=>{if(picked?.ticker===t.ticker)showSelection();});
}
$("query").addEventListener("input",()=>{picked=null;drawResults();$("selection").textContent="请从候选结果中点击股票。"});
$("query").addEventListener("keydown",e=>{
 if(e.key==="Enter"){const a=resultsFor($("query").value);if(a.length){e.preventDefault();chooseSymbol(a[0]);}}
 if(e.key==="Escape")$("suggestions").hidden=true;
});
document.addEventListener("click",e=>{if(!e.target.closest(".searchblock"))$("suggestions").hidden=true;});
$("addStock").addEventListener("click",()=>{
 if(!picked)return;
 const ticker=picked.ticker,r=stocks.get(ticker),cap=verifiedCap(r);
 const type=cap!==null&&cap>LIMIT?"giant":$("newType").value==="giant"?"growth":$("newType").value;
 let s=items.find(x=>x.ticker===ticker);
 if(!s){s={ticker,id:ticker,name:picked.name,type,inputs:{},createdAt:new Date().toISOString()};items.unshift(s);}
 else s.type=type;
 selected=ticker;currentType=type;persist();render();
});
$("export").addEventListener("click",()=>{
 const url=URL.createObjectURL(new Blob([JSON.stringify({format:"us-stock-watch-categories-v1",items,exportedAt:new Date().toISOString()},null,2)],{type:"application/json"}));
 const a=document.createElement("a");a.href=url;a.download="us-stock-watchlist.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),800);
});
$("import").addEventListener("click",()=>$("importFile").click());
$("importFile").addEventListener("change",async e=>{
 const file=e.target.files?.[0];if(!file)return;
 try{
  if(file.size>3e6)throw Error("文件超过3MB");
  const data=JSON.parse(await file.text()),arr=Array.isArray(data)?data:data.items;
  if(!Array.isArray(arr))throw Error("无法识别观察区列表");
  let count=0;
  for(const row of arr.slice(0,300)){
   if(!row||!row.ticker||!row.name)continue;
   const ticker=String(row.ticker).toUpperCase();
   if(items.some(x=>x.ticker===ticker))continue;
   const type=row.type==="white"?"giant":TYPE[row.type]?row.type:"growth";
   items.push({id:ticker,ticker,name:row.name,type,inputs:row.inputs||{}});count++;
  }
  persist();render();$("saveInfo").textContent="成功导入 "+count+" 只，不覆盖已有研究记录。";
 }catch(error){$("saveInfo").textContent="导入失败："+error.message;}
 e.target.value="";
});
$("newType").addEventListener("change",showSelection);
document.addEventListener("market:refresh",async event=>{
 loadBuffettTreasury();
 const snapshot=event.detail?.us;
 if(snapshot&&snapshot.stocks){
  applyPublishedSnapshot(snapshot);
  $("dataStatus").textContent="已重新读取美股公开缓存："+cacheCount+"只 · 数据文件生成："+cacheDate;
  render();if(picked)showSelection();
 }else await init();
 const active=selected||picked?.ticker;
 if(active)await loadOnDemand(active,true);
});
companySnapshot=JSON.parse($("companySnapshot")?.textContent||'{"stocks":{},"profiles":{}}');
init();
if(window.WorkbenchCloudSync){
 cloudWatchSync=window.WorkbenchCloudSync.mount({key:KEY,keyOf:x=>String(x?.ticker||"").toUpperCase(),get:()=>items,
 set:rows=>{localStorage.setItem(KEY,JSON.stringify(rows));items=rows;if(!items.some(x=>x.ticker===selected))selected=items.find(x=>x.type===currentType)?.ticker||null;render()},
 reload:()=>{items=read();if(!items.some(x=>x.ticker===selected))selected=items.find(x=>x.type===currentType)?.ticker||null;render()}});
}
loadBuffettTreasury();
})();
