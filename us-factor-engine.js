// Independent factor research prototype. Normalized private inputs only; no network or order execution.
const USFactor = (function factorEngine(){
 const finite=x=>typeof x==="number"&&Number.isFinite(x), pos=x=>finite(x)&&x>0;
 const mean=a=>a.reduce((s,x)=>s+x,0)/a.length;
 const qtile=(a,p)=>{a=[...a].sort((x,y)=>x-y);if(!a.length)throw Error("NYSE样本缺失");let j=(a.length-1)*p,i=Math.floor(j);return a[i]+(a[Math.min(i+1,a.length-1)]-a[i])*(j-i)};
 const stdev=a=>a.length>1?Math.sqrt(a.reduce((s,x)=>s+(x-mean(a))**2,0)/(a.length-1)):NaN;
 const shift=(m,n)=>{let [y,k]=m.split("-").map(Number),d=new Date(Date.UTC(y,k-1+n,1));return d.toISOString().slice(0,7)};
 const assert=(b,m)=>{if(!b)throw Error(m)};
 const date=x=>typeof x==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(x);
 const eligible=s=>s.domestic===true&&s.common===true&&s.primary===true&&typeof s.name==="string"&&!/\bLP\.?$/i.test(s.name.trim())&&pos(s.marketCap);
 function weights(rows){
  assert(rows.length===10,"候选不足10只，暂停生成组合");
  assert(rows.every(x=>pos(x.vol)),"波动数据不足");
  let left=1,free=[...rows],out=[];
  while(free.length){
   const sum=free.reduce((a,x)=>a+1/x.vol,0);
   const capped=free.filter(x=>left/x.vol/sum>0.25+1e-12);
   if(!capped.length){out.push(...free.map(x=>({...x,weight:left/x.vol/sum})));break}
   for(const x of capped){out.push({...x,weight:0.25});left-=0.25}
   free=free.filter(x=>!capped.includes(x));
  }
  assert(Math.abs(out.reduce((s,x)=>s+x.weight,0)-1)<1e-8,"权重和异常");
  return out;
 }
 function select(snapshot){
  assert(snapshot&&date(snapshot.asOf)&&snapshot.universeComplete===true,"需要完整月末全市场快照及明确截至日");
  const {asOf,stocks,sessions}=snapshot;
  assert(Array.isArray(stocks)&&Array.isArray(sessions)&&sessions.length>=253,"需要完整交易日历及全市场数据");
  assert(sessions.every((d,i)=>date(d)&&d<=asOf&&(!i||d>sessions[i-1]))&&sessions.at(-1)===asOf,"交易日历错误");
  assert(new Set(stocks.map(s=>s.id)).size===stocks.length&&stocks.every(s=>typeof s.id==="string"&&s.id),"证券标识重复或缺失");
  const basic=stocks.filter(eligible);
  const threshold=qtile(basic.filter(s=>s.exchange==="NYSE").map(s=>s.marketCap),.7);
  const dayset=new Set(sessions),recent=sessions.slice(-253),last20=sessions.slice(-20);
  const pool=[];
  let rejected=0;
  for(const s of basic){
   if(s.marketCap<threshold||!date(s.filedAt)||s.filedAt>asOf||Date.parse(asOf)-Date.parse(s.filedAt)>270*86400000||!pos(s.netIncomeQuarter)||!pos(s.netIncomeTTM)){rejected++;continue}
   if(!Array.isArray(s.bars)){rejected++;continue}
   const b=new Map();for(const row of s.bars){assert(date(row.date)&&row.date<=asOf&&dayset.has(row.date)&&!b.has(row.date),"行情日期错误或重复 "+s.id);b.set(row.date,row)}
   if(!last20.every(d=>b.has(d)&&pos(b.get(d).rawClose)&&finite(b.get(d).volume)&&b.get(d).volume>=0)){rejected++;continue}
   if(mean(last20.map(d=>b.get(d).rawClose*b.get(d).volume))<5e6){rejected++;continue}
   let returns=[];for(let i=1;i<recent.length;i++){const a=b.get(recent[i-1])?.adjClose,c=b.get(recent[i])?.adjClose;if(pos(a)&&pos(c)){let r=c/a-1;if(Math.abs(r)<=5)returns.push(r)}}
   let vol=returns.length>=126?stdev(returns):null;
   let momentum=null;
   const m=asOf.slice(0,7),mp=s.monthlyAdjusted||{};
   let months=Array.from({length:12},(_,i)=>mp[shift(m,i-12)]);
   if(months.every(pos)&&months.slice(1).every((x,i)=>Math.abs(x/months[i]-1)<=25))momentum=months[11]/months[0]-1;
   pool.push({id:s.id,ticker:s.ticker||s.id,industry:s.industry||null,vol,momentum,zeros:returns.length?returns.filter(x=>x===0).length/returns.length:null,multiples:s.multiples||{},marketCap:s.marketCap});
  }
  const ranks=new Map(pool.map(x=>[x.id,[]]));
  for(const k of ["pe","pb","ps","evEbitda"]){
   const a=pool.filter(x=>pos(x.multiples[k])).sort((x,y)=>1/x.multiples[k]-1/y.multiples[k]);
   for(let i=0;i<a.length;){let j=i+1;while(j<a.length&&a[j].multiples[k]===a[i].multiples[k])j++;const r=a.length===1?.5:(i+j-1)/2/(a.length-1);for(let p=i;p<j;p++)ranks.get(a[p].id).push(r);i=j}
  }
  for(const x of pool){const r=ranks.get(x.id);x.value=r.length?mean(r):null}
  const tie=(a,b)=>a.id.localeCompare(b.id);
  const v=weights(pool.filter(x=>pos(x.vol)&&finite(x.value)).sort((a,b)=>b.value-a.value||tie(a,b)).slice(0,10));
  const m=weights(pool.filter(x=>pos(x.vol)&&finite(x.momentum)).sort((a,b)=>b.momentum-a.momentum||tie(a,b)).slice(0,10));
  const seen=new Set(),low=[];for(const x of pool.filter(x=>pos(x.vol)&&x.zeros<=.5&&x.industry).sort((a,b)=>a.vol-b.vol||tie(a,b))){if(seen.has(x.industry))continue;seen.add(x.industry);low.push(x);if(low.length===10)break}
  const l=weights(low);
  return {asOf,threshold,poolCount:pool.length,rejected,legs:{value:v,momentum:m,lowvol:l}};
 }
 function combine(legs,keys){const map=new Map();for(const k of keys)for(const row of legs[k]){const a=map.get(row.id)||{id:row.id,ticker:row.ticker,weight:0,legs:[]};a.weight+=row.weight/keys.length;a.legs.push(k);map.set(row.id,a)}return [...map.values()].sort((a,b)=>b.weight-a.weight)}
 const variants={value:["value"],momentum:["momentum"],lowvol:["lowvol"],dual:["value","lowvol"],triple:["value","momentum","lowvol"]};
 function backtest(periods){
  assert(Array.isArray(periods)&&periods.length>0,"缺少历史持有期");
  const tracks=Object.fromEntries([...Object.keys(variants),"SPY"].map(k=>[k,[]]));
  let last=null;for(const p of periods){
   assert(p&&p.snapshot&&typeof p.month==="string"&&shift(p.snapshot.asOf.slice(0,7),1)===p.month&&(!last||shift(last,1)===p.month),"历史月份不连续或信号与持有期错位");last=p.month;
   assert(finite(p.spyReturn)&&p.spyReturn>=-1&&finite(p.rfReturn),"基准或无风险收益缺失");
   const result=select(p.snapshot);
   for(const [k,keys] of Object.entries(variants)){
    const holdings=combine(result.legs,keys);
    let r=0;for(const h of holdings){const ret=p.returns?.[h.id];assert(finite(ret)&&ret>=-1,"缺少真实持有期收益（含退市处理） "+p.month+" "+h.id);r+=h.weight*ret}
    tracks[k].push({month:p.month,r,rf:p.rfReturn});
   }
   tracks.SPY.push({month:p.month,r:p.spyReturn,rf:p.rfReturn});
  }
  return Object.fromEntries(Object.entries(tracks).map(([k,a])=>{let nav=1,peak=1,dd=0;const curve=a.map(x=>{nav*=1+x.r;peak=Math.max(peak,nav);dd=Math.min(dd,nav/peak-1);return {month:x.month,nav}});const excess=a.map(x=>x.r-x.rf),sd=stdev(excess);return [k,{months:a.length,cagr:nav**(12/a.length)-1,drawdown:dd,sharpe:pos(sd)?mean(excess)/sd*Math.sqrt(12):null,curve}]}))
 }
 return {select,combine,backtest,variants,weights,shift};
})();
if(typeof module!=="undefined")module.exports=USFactor;
