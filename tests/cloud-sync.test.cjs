/* Run: node --test tests/cloud-sync.test.cjs */
const {test}=require("node:test");
const assert=require("node:assert/strict");
const {entries,merge,asList,same,validateEnvelope,commitRow}=require("../cloud-sync.js");
const row=(ticker,extra={})=>({ticker,name:ticker,...extra});
const E=(...items)=>entries(items,x=>x.ticker);
test("first device merge keeps nonoverlapping stocks and nested inputs",()=>{
 const m=merge({},E(row("A",{inputs:{memo:"local"}}),row("B")),E(row("A",{inputs:{price:12}}),row("C")));
 assert.equal(Object.keys(m.records).length,3);
 assert.deepEqual(m.records["stock:A"].inputs,{memo:"local",price:12});
});
test("cloud tombstone prevents stale offline or unmigrated device resurrection",()=>{
 const b=E(row("A"));assert.equal(merge(b,b,{"stock:A":null}).records["stock:A"],null);
 assert.equal(merge({},b,{"stock:A":null}).records["stock:A"],null);
});
test("intentional re-add is possible after witnessing tombstone",()=>{
 assert.equal(merge({"stock:A":null},E(row("A")),{"stock:A":null}).records["stock:A"].ticker,"A");
});
test("unrelated nested edits from two devices survive",()=>{
 const b=E(row("A",{inputs:{memo:"before",price:9}})),l=E(row("A",{inputs:{memo:"local",price:9}})),r=E(row("A",{inputs:{memo:"before",price:11}}));
 const m=merge(b,l,r);assert.deepEqual(m.records["stock:A"].inputs,{memo:"local",price:11});assert.equal(m.conflicts.length,0);
});
test("same-field conflict keeps remote value and reports conflict",()=>{
 const b=E(row("A",{inputs:{memo:"before"}})),l=E(row("A",{inputs:{memo:"local"}})),r=E(row("A",{inputs:{memo:"remote"}}));
 const m=merge(b,l,r);assert.equal(m.records["stock:A"].inputs.memo,"remote");assert.equal(m.conflicts.length,1);
});
test("deletion and unrelated remote addition are both preserved",()=>{
 const b=E(row("A")),m=merge(b,E(),E(row("A"),row("B")));
 assert.equal(m.records["stock:A"],null);assert.equal(m.records["stock:B"].ticker,"B");
});
test("cloud-only stock is downloaded instead of treated as deletion",()=>{
 assert.equal(asList(merge({},E(),E(row("B"))).records,E()).length,1);
});
test("unexpected missing remote record fails closed",()=>{
 assert.throws(()=>merge(E(row("A")),E(row("A")),{}),/缺失/);
});
test("malformed cloud payload fails closed",()=>{
 assert.throws(()=>validateEnvelope({version:1,revision:"r",records:{"stock:B":row("A")}},x=>x.ticker),/校验/);
});
test("comparison ignores object key ordering",()=>assert.ok(same({a:1,b:2},{b:2,a:1})));
test("A-share code identity and first migration",()=>{
 const x=entries([{code:"000001",name:"平安银行",dividend10:"2.5"}],x=>x.code),y=entries([{code:"000001",name:"平安银行",source:"公告"},{code:"600036",name:"招商银行"}],x=>x.code);
 const m=merge({},x,y);assert.equal(m.records["stock:000001"].dividend10,"2.5");assert.equal(Object.keys(m.records).length,2);
});

function mockWrite(response){
 const filters=[];let payload,mode;
 const q={update(x){mode="update";payload=x;return q},insert(x){mode="insert";payload=x;return q},eq(k,v){filters.push([k,v]);return q},select(){return q},async maybeSingle(){return typeof response==="function"?response(payload):response}};
 return {client:{from(table){assert.equal(table,"investment_data");return q}},filters,mode:()=>mode};
}
test("CAS lost race returns retry, never an unconditional overwrite",async()=>{
 const x=mockWrite({data:null,error:null}),r={revision:"old",records:E(row("A"))};
 const out=await commitRow(x.client,"owner","market",{},r,E(row("B")),()=>"new");
 assert.equal(out.retry,true);
 assert.deepEqual(x.filters,[["user_id","owner"],["data_key","market"],["data_value->>revision","old"]]);
});
test("simultaneous initial insert catches duplicate primary key and retries",async()=>{
 const x=mockWrite({data:null,error:{code:"23505"}});
 const out=await commitRow(x.client,"owner","market",null,{records:{}},E(row("A")),()=>"new");
 assert.equal(out.retry,true);assert.equal(x.mode(),"insert");
});
test("successful CAS validates returned revision; denied writes fail",async()=>{
 const r={revision:"old",records:E(row("A"))},x=mockWrite(payload=>({data:{data_value:payload.data_value},error:null}));
 const out=await commitRow(x.client,"owner","market",{},r,E(row("B")),()=>"new");
 assert.equal(out.committed.revision,"new");
 const denied=mockWrite({data:null,error:Error("RLS denied")});
 await assert.rejects(()=>commitRow(denied.client,"owner","market",{},r,E(row("B")),()=>"new"),/RLS denied/);
});
test("unchanged cloud revision does not issue a write",async()=>{
 const r={revision:"old",records:E(row("A"))};
 const out=await commitRow({from(){throw Error("unexpected write")}},"owner","market",{},r,r.records,()=>"new");
 assert.equal(out.committed,r);
});
