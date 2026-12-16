// Usage: node scripts/a-smallcap-score-compare.mjs OLD_FIXED_LOG CORRECTED_LOG
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';

function record(log, key) {
  const found = log.split(/\r?\n/).flatMap(line => {
    const from = line.indexOf('{');
    if (from < 0) return [];
    try { const x = JSON.parse(line.slice(from)); return x[key] ? [x[key]] : []; }
    catch { return []; }
  });
  assert.ok(found.length <= 1, 'Ambiguous aggregate: '+key);
  return found[0];
}
const finite = (...xs) => xs.forEach(x => assert.ok(Number.isFinite(x),'Missing/non-finite statistic'));
const pp = (x,y) => Number(((x-y)*100).toFixed(4));
const published2024 = {full:0.103,dynamic:0.191};
const publishedDrawdown = {full:0.491,dynamic:0.273};
function compare(oldLog, newLog) {
  const key='fullV2ContinuousResearch', a=record(oldLog,key), b=record(newLog,key);
  if (!a || !b) return {status:'missing_continuous_account_aggregate', formal:false};
  for (const v of [a,b]) {
    assert.equal(v.months,155);
    assert.equal(v.preheatMonths,12);
    assert.equal(v.firstExecution,'20140102');
    assert.equal(v.lastSession,'20261130');
  }
  const out={formal:false,status:'research_comparison',jan2024:null,calendar2024:{},wholePathAtAuthorCutoff:null};
  if (Number.isFinite(a['2024JanuaryTarget']) && Number.isFinite(b['2024JanuaryTarget'])) {
    out.jan2024={old:a['2024JanuaryTarget'],corrected:b['2024JanuaryTarget'],author:0.30};
  }
  for (const k of ['full','dynamic']) {
    const x=a[k]?.['2024'], y=b[k]?.['2024'];
    for (const z of [x,y]) { assert.equal(z?.end,'20241231'); assert.equal(z.sessions,242); finite(z.return,z.maxDrawdown); }
    out.calendar2024[k]={oldReturn:x.return,correctedReturn:y.return,authorReturn:published2024[k],changeReturnPP:pp(y.return,x.return),gapToAuthorPP:pp(y.return,published2024[k]),oldDrawdown:x.maxDrawdown,correctedDrawdown:y.maxDrawdown};
  }
  const ak=record(oldLog,'continuousAccountRiskAudit'), bk=record(newLog,'continuousAccountRiskAudit');
  if (ak?.months===155 && bk?.months===155 && ak.windows?.['20261127'] && bk.windows?.['20261127']) {
    const cutoff='20261127';
    out.wholePathAtAuthorCutoff = Object.fromEntries(['full','dynamic'].map(k=>{
      const x=ak.windows[cutoff][k], y=bk.windows[cutoff][k];
      for (const z of [x,y]) {
        finite(z?.return,z?.drawdown); assert.ok(z.drawdown<=0);
        assert.ok(/^\d{8}$/.test(z.peak)&&/^\d{8}$/.test(z.trough)&&z.peak<=z.trough&&z.trough<=cutoff);
      }
      return [k,{oldDrawdown:x.drawdown,correctedDrawdown:y.drawdown,deeperThanAuthorPP:pp(-y.drawdown,publishedDrawdown[k])}];
    }));
  }
  return out;
}
if (process.argv[2]==='--test') {
  const y={return:0.2,maxDrawdown:-0.2,sessions:242,end:'20241231'};
  const account={months:155,preheatMonths:12,firstExecution:'20140102',lastSession:'20261130',full:{'2024':y},dynamic:{'2024':y},formal:true};
  const line=x=>JSON.stringify({fullV2ContinuousResearch:x});
  const ok=compare(line(account),line(account));
  assert.equal(ok.formal,false);assert.equal(ok.wholePathAtAuthorCutoff,null);
  assert.equal(ok.calendar2024.full.gapToAuthorPP,9.7);
  assert.throws(()=>compare(line(account),line({...account,lastSession:'20261127'})));
  assert.throws(()=>compare(line(account),line({...account,full:{'2024':{...y,end:'20141231'}}})));
  assert.throws(()=>compare(line(account),line(account)+'\n'+line(account)));
  assert.equal(compare(line(account),'job still running').status,'missing_continuous_account_aggregate');
  console.log('6 comparator assertions passed');
} else {
  assert.equal(process.argv.length,4,'Provide two workflow logs or --test');
  console.log(JSON.stringify(compare(...process.argv.slice(2).map(x=>readFileSync(x,'utf8')))));
}
