// Review-only sidecar; not called by selection or publication. Inputs must already be
// calculated at one explicit signal under author §§2.1 and 4.1. Source gaps are
// per-stock/per-field flags supplied by the upstream audit; this code certifies no source.
// Results are aggregate, with no values/identifiers. Missing optional factors still pass.
// 'excluded' means not verified in this diagnostic, not an instruction to mutate author replay.
function assess(rows) {
  /* Read-only admission diagnostic. §§2.1, 4.1, 6.1, 7.1. */
  const mandatory=["M1","M2","M3","Q1","Q2","Q3","G1","G2","V1","V2","V3","D"];
  const output={complete:0,excluded:0,unknownPitFields:0,unknownDividend:0,missingOptional:0};
  for (const row of rows) {
    const values=row.values??{};
    const pit=new Set(row.unverifiedFinancialFields??[]);
    const fin=mandatory.filter(k=>k!=="D"&&pit.has(k));
    output.unknownPitFields+=fin.length;
    const state=row.dividendEvidence;
    const dividend=state==="confirmed_no_event"?0:state==="confirmed_valid_events"&&Number.isFinite(values.D)&&values.D>=0?values.D:null;
    if(dividend===null)output.unknownDividend++;
    output.missingOptional+=["L","J"].filter(k=>!Number.isFinite(values[k])).length;
    const candidate=dividend!==null&&fin.length===0&&mandatory.filter(k=>k!=="D").every(k=>Number.isFinite(values[k]));
    output[candidate?"complete":"excluded"]++;
  }
  return output;
}
function fixtures(){
const fields=Object.fromEntries("M1 M2 M3 Q1 Q2 Q3 G1 G2 V1 V2 V3".split(" ").map(k=>[k,1]));
const good={values:fields,dividendEvidence:"confirmed_no_event"};
const assert=(ok,msg)=>{if(!ok)throw Error(msg)};
assert(assess([good]).complete===1,"no-event and optional L/J");
assert(assess([{...good,dividendEvidence:"unverified",values:{...fields,D:0}}]).unknownDividend===1,"raw zero cannot pass");
assert(assess([{...good,dividendEvidence:"incomplete_event"}]).excluded===1,"known incomplete");
assert(assess([{...good,dividendEvidence:"confirmed_valid_events",values:{...fields,D:.01}}]).complete===1,"validated cash");
assert(assess([{...good,unverifiedFinancialFields:["M1"]},good]).complete===1,"uncertainty only affects source row");
assert(assess([{...good,unverifiedFinancialFields:["optional_sync"]}]).complete===1,"exclude only mandatory");
assert(assess([{...good,values:{...fields,M1:Infinity}}]).excluded===1,"nonfinite");
assert(assess([{...good,dividendEvidence:"confirmed_valid_events",values:{...fields,D:-.01}}]).excluded===1,"negative");
return 8;
}
if (require.main===module) console.log(JSON.stringify({fixturesPassed:fixtures(),reviewOnly:true}));
module.exports={assess};
