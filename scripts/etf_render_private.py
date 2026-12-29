"""Render author-window pack as a private, standalone local HTML.
The public repository contains only the template and status counts. Data are
obtained exclusively from the user's authenticated SQLite archive.
"""
import argparse,base64,json,re,sqlite3
from pathlib import Path

def js_json(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False).replace("<","\\u003c")

def replace(s,a,b):
    if a not in s:raise ValueError("template_contract_changed: "+a[:80])
    return s.replace(a,b,1)

def patch_a(s,pack):
    s=replace(s,"演示截至 2026-12-08 · 非真实行情","数据截至 "+pack["asof"]+" · 作者R2")
    s=replace(s,"合成数据预览｜所有价格、成交额及风险收益指标均为数学模拟，不可作为投资依据。工作日序列非实际交易日历；正式版须接入复权行情。","真实复权行情｜当前产品的历史比较，不是历史时点选基回测。窗口不满足时不计算；组合使用共同连续区间。")
    s=replace(s,"沪深上市ETF横向比较 · 合成样本","沪深上市ETF横向比较 · 实际数据")
    s=replace(s,'<input id="fee" type="number" min="0" max="100" step="1" value="0" style="width:85px">','<select id="fee"><option value="0">0</option><option value="1">1</option><option value="3">3</option><option value="5">5</option><option value="10">10</option></select>')
    s=replace(s,'<option value="5">近5年</option><option value="all">共同历史</option>','<option value="5">近5年</option><option value="10">近10年</option><option value="all">基准连续期</option>')
    s=replace(s,'<div class="scroll" id="table"></div><h2>03','<div class="scroll" id="table"></div><button id="more">显示更多</button><h2>03')
    s=replace(s,'<button id="clear">清空</button>','<button id="clear">清空</button><button id="newCombo">新建组合</button>')
    s=replace(s,'<button id="del">删除</button>','<button id="del">删除</button><button id="export">导出组合</button><button id="import">导入组合</button><input type="file" accept="application/json,.json" id="importFile" hidden>')
    start=s.index("classes=['A股宽基'")
    end=s.index("function metrics",start)
    s=s[:start]+"""classes=["A股宽基","A股红利与低波","A股其他风格","A股行业主题","港股股票","海外股票","跨市场股票","债券","黄金","其他商品","货币"];
const D="""+js_json(pack)+""";
const dates=D.days,end=D.asof,E={};for(const [t,x] of Object.entries(D.etfs)){E[t]={t,name:x.name,fullName:x.fullName,index:x.indexCode||t,indexName:x.indexName||'',group:JSON.stringify(x.groupKey),category:x.category,liq:x.averageAmount*100,s0:x.s0,p:Array(x.s0).fill(NaN).concat(x.prices),metrics:x.metrics}}
const keys=Object.keys(E).sort(),norm=p=>p.map(x=>x/p[0]*100),cut=y=>D.winIndex[y]??-1,valid=t=>E[t]&&E[t].category!=='货币'&&E[t].p.length-E[t].s0>=21,options=ts=>ts.map(t=>'<option value="'+esc(t)+'">'+esc(t+' '+E[t].name)+'</option>').join('');
let year=cut('3')>=0?'3':cut('1')>=0?'1':'all',cats=new Set(classes.filter(x=>x!=='货币')),only=true,selected=BASE,hold=[],mode='fixed',auto=true,saved={},cmp='',limit=50,sortKey='sharpe',sortDir=1;
function cleanHold(h){let seen=new Set();return (Array.isArray(h)?h:[]).filter(x=>x&&valid(x.t)&&!seen.has(x.t)&&seen.add(x.t)).map(x=>({t:x.t,w:Math.max(0,Math.min(100,Number(x.w)||0))}))}
try{const p=JSON.parse(localStorage.getItem('aetf.real.v1')||'{}');saved=p.saved||{};hold=cleanHold(p.hold);mode=p.mode==='inverse'?'inverse':'fixed';auto=p.auto!==false;cmp=p.cmp||'';if(p.cur){if(['M','Q','Y','N'].includes(p.cur.reb))$('reb').value=p.cur.reb;if(['0','1','3','5','10'].includes(String(p.cur.fee)))$('fee').value=String(p.cur.fee);if(typeof p.cur.name==='string')$('pname').value=p.cur.name}}catch(e){}
function persist(){try{localStorage.setItem('aetf.real.v1',JSON.stringify({saved,hold,mode,auto,cmp,cur:{reb:$('reb').value,fee:+$('fee').value,per:$('pw').value,name:$('pname').value}}))}catch(e){$('period').dataset.storageError='1';if(!$('storageError')){let n=document.createElement('p');n.id='storageError';n.textContent='本地保存失败：请导出组合备份。';$('holdings').after(n)}}}
$('ref').innerHTML=options(keys.filter(t=>valid(t)||D.correlationRefs.includes(t)));$('ref').value=BASE;$('addTicker').innerHTML=options(keys.filter(valid));
const comboCut=y=>{if(y==='all')return 0;const d=String(+end.slice(0,4)-Number(y))+end.slice(4),k=dates.findIndex(x=>x>d);return k<0?dates.length-1:Math.max(0,k-1)};for(let o of $('pw').options)o.disabled=false;$('pw').value=year;try{let c=JSON.parse(localStorage.getItem('aetf.real.v1')||'{}').cur;if(c&&Array.from($('pw').options).some(o=>o.value===c.per))$('pw').value=c.per}catch(e){}
"""+s[end:]
    a=s.index("function metrics");b=s.index("function chart",a)
    s=s[:a]+"""function metrics(t,i,ref=$('ref').value){const e=E[t],r=E[ref],w=Object.keys(D.winIndex).find(k=>D.winIndex[k]===i),m=e?.metrics[w];if(!m)return {sharpe:null,corr:null,mdd:null,cagr:null,vol:null};const c=ref===BASE?m[1]:r&&r.s0<=i&&r.p.length===dates.length&&dates.length-i>=21&&sd(ret(r.p.slice(i)))>1e-10?corr(ret(e.p.slice(i)),ret(r.p.slice(i))):null;return {sharpe:m[0],corr:c,mdd:m[2],cagr:m[3],vol:m[4]}}
"""+s[b:]
    # Remaining A guide §10: all-catalog/complete-window counts and sortable table.
    s=replace(s,"m.mdd>=-+$('dd').value)","m.mdd>=-+$('dd').value-1e-9)")
    s=replace(s,"[[rows.length,'入图只数']","[[keys.length,'名录总数'],[keys.filter(t=>E[t].metrics[year]).length,'窗口有效数'],[rows.length,'入图只数']")
    s=replace(s,"<th>ETF / 类别</th><th>夏普</th><th>相关性</th><th>年化收益</th><th>最大回撤</th><th>成交额(百万)</th>","<th>ETF / 类别</th><th><button data-sort=sharpe>夏普</button></th><th><button data-sort=corr>相关性</button></th><th><button data-sort=cagr>年化收益</button></th><th><button data-sort=mdd>最大回撤</button></th><th><button data-sort=liq>成交额(百万)</button></th>")
    s=replace(s,"function scatter(rows,b){let lo=","function scatter(rows,b){let pm=null;try{let i=cut(year),h=hold.filter(x=>x.w>0),w=h.map(x=>x.w/100),r=E[$('ref').value];if(h.length&&sum(w)<=1+1e-10&&dates.length-i>=61&&r&&r.s0<=i&&h.every(x=>E[x.t].s0+(mode==='inverse'?60:0)<=i)){let a=simulate(dates,h.map(x=>E[x.t].p),w,i,$('reb').value,mode,+$('fee').value/10000),m=stats(a.nav,dates.slice(i),r.p.slice(i));if(Number.isFinite(m.sharpe)&&Number.isFinite(m.corr))pm=m}}catch(e){}let lo=")
    s=replace(s,"...rows.map(x=>x.m.sharpe))-.1","...rows.map(x=>x.m.sharpe),pm?.sharpe??0)-.1")
    s=replace(s,"...rows.map(x=>x.m.sharpe),b.sharpe)+.1","...rows.map(x=>x.m.sharpe),b.sharpe,pm?.sharpe??0)+.1")
    s=replace(s,"h+='<text x=\"440\"","if(pm)h+=`<circle id=\"portfolioMarker\" cx=\"${X(pm.sharpe)}\" cy=\"${Y(pm.corr)}\" r=\"7\" stroke=\"#b27359\" stroke-width=\"2\" fill=\"white\"><title>当前组合（同窗口）</title></circle>`;h+='<text x=\"440\"")
    s=replace(s,"if(p)portfolio()}","if(p)portfolio();else render()}")
    s=replace(s,"let k=x.e.index+'|'+x.e.category;","let k=x.e.group;")
    s=replace(s,"let display=only?cand:rows;","let display=(only?cand:rows).slice().sort((a,b)=>sortDir*(sortKey==='liq'?b.e.liq-a.e.liq:b.m[sortKey]-a.m[sortKey])||a.e.t.localeCompare(b.e.t)).slice(0,limit);$('more').hidden=(only?cand:rows).length<=limit;")
    s=replace(s,"detail(selected)}","$('table').querySelectorAll('[data-sort]').forEach(b=>b.onclick=()=>{let k=b.dataset.sort;sortDir=sortKey===k?-sortDir:1;sortKey=k;limit=50;render()});detail(selected)}")
    s=replace(s,"year=b.dataset.y;render()","year=b.dataset.y;limit=50;render()")
    a=s.index("function detail");b=s.index("function add(t)",a)
    s=s[:a]+"""function detail(t){if(!E[t])return;selected=t;let e=E[t],i=cut(year),m=metrics(t,i),note='';if(m.sharpe===null){note='当前窗口没有有效指标。';let next=['3','1','5','all'].find(k=>e.metrics[k]&&cut(k)>=0);if(next){note+='可比较窗口：'+next;}}let start=Math.max(i,e.s0,E[BASE].s0);let show=start<dates.length-1&&e.p.length===dates.length;let data=show?chart([{name:e.name,v:norm(e.p.slice(start))},{name:'红利低波',v:norm(E[BASE].p.slice(start))}]):'';$('detail').innerHTML='<b>'+esc(t+' '+e.name)+'</b> · '+esc(e.category)+' '+(valid(t)?'<button id="detailAdd">加入组合</button>':'')+'<p>'+esc(note)+'</p><div class="stats">'+[['夏普',fmt(m.sharpe)],['年化收益',pct(m.cagr)],['最大回撤',pct(m.mdd)],['相关性',fmt(m.corr)]].map(([k,v])=>'<div><small>'+k+'</small><strong>'+v+'</strong></div>').join('')+'</div>'+data;if($('detailAdd'))$('detailAdd').onclick=()=>add(t)}
"""+s[b:]
    s=replace(s,"if(!hold.some(x=>x.t===t)){hold.push({t,w:0});equal()}","if(valid(t)&&!hold.some(x=>x.t===t)){hold.push({t,w:0});if(mode==='inverse')latestInverse();else if(auto)equal()}")
    s=replace(s,"mode='fixed'}function tabs","mode='fixed';auto=true}function latestInverse(){if(!hold.length)return;let budget=sum(hold.map(h=>h.w))||100;if(budget>100+1e-8)return;let target;try{target=inverse(hold.map(x=>E[x.t].p),dates.length-1,budget)}catch(e){target=hold.map(()=>budget/hold.length)}let weights=target.map(x=>Math.round(x*100)/100);weights[0]=Math.round((budget-sum(weights.slice(1)))*100)/100;hold.forEach((x,i)=>x.w=weights[i])}function tabs")
    s=replace(s,"mode='fixed';portfolio()","mode='fixed';auto=false;portfolio()")
    s=replace(s,"hold.splice(+el.dataset.remove,1);portfolio()","hold.splice(+el.dataset.remove,1);if(mode==='inverse')latestInverse();else if(auto)equal();portfolio()")
    s=replace(s,"let fee=+$('fee').value/10000,reb=$('reb').value,i=Math.max(cut($('pw').value),mode==='inverse'?60:0),other=saved[cmp];if(other?.mode==='inverse')i=Math.max(i,60);let ref=E[$('ref').value].p.slice(i),base=norm(E[BASE].p.slice(i));","let fee=+$('fee').value/10000,reb=$('reb').value,requested=comboCut($('pw').value),i=Math.max(requested,E[BASE].s0,...h.map(x=>E[x.t].s0+(mode==='inverse'?60:0))),other=saved[cmp];if(other){other={...other,hold:cleanHold(other.hold)};i=Math.max(i,...other.hold.filter(x=>x.w>0).map(x=>E[x.t].s0+(other.mode==='inverse'?60:0)))}if(dates.length-i<61){$('pout').textContent='共同区间不足61个价格点，无法按作者规则回测。';return}let r=E[$('ref').value],ref=r&&r.s0<=i&&r.p.length===dates.length&&sd(ret(r.p.slice(i)))>1e-10?r.p.slice(i):null,base=norm(E[BASE].p.slice(i)),anniversary=$('pw').value==='all'?null:String(+end.slice(0,4)-Number($('pw').value))+end.slice(4),shortened=i>requested||(anniversary!==null&&anniversary<dates[0]);")
    s=replace(s,"共同区间 ${dates[i]} 至 ${end} · 初始净值100", "共同区间 ${dates[i]} 至 ${end} ${shortened?'· 历史不足，已按基准、成分共同连续历史或逆波动预热缩短区间':''} ${ref?'':'· 当前参照历史或有效波动不足，相关性缺失；组合区间及其他指标不变'} · 初始净值100")
    s=replace(s,"let b=metrics(BASE,i),all=", "let chosenRef=E[$('ref').value];if(!chosenRef||chosenRef.s0>i||chosenRef.p.length!==dates.length||!(sd(ret(chosenRef.p.slice(i)))>1e-10))$('period').textContent+=' · 当前参照历史或有效波动不足，相关性缺失；请更换参照或缩短观察窗口';let b=metrics(BASE,i),all=")
    s=replace(s,"keys.filter(t=>[t,E[t].name,E[t].index].join(' ').toLowerCase().includes(q)).slice(0,12)","keys.filter(t=>[t,E[t].name,E[t].fullName,E[t].index,E[t].indexName].some(v=>q.split(/\\s+/).every(w=>String(v||'').toLowerCase().includes(w)))).sort((a,b)=>Number(b.toLowerCase().startsWith(q))-Number(a.toLowerCase().startsWith(q))||E[b].liq-E[a].liq||a.localeCompare(b)).slice(0,16)")
    s=replace(s,"selected=t;cats.add(E[t].category);","selected=t;if(!E[t].metrics[year]){let w=['3','1','5','all'].find(k=>E[t].metrics[k]&&cut(k)>=0);if(w)year=w;}cats.add(E[t].category);")
    s=replace(s,"mode='inverse';portfolio()","mode='inverse';auto=false;latestInverse();portfolio()")
    s=replace(s,"hold=[];portfolio()","hold=[];auto=true;mode='fixed';portfolio()")
    s=replace(s,"if(!n||!hold.length)return;saved[n]","if(!n||!hold.length||['__proto__','constructor','prototype'].includes(n))return;saved[n]")
    s=replace(s,"hold=s.hold.map(h=>({...h}));mode=s.mode;","hold=cleanHold(s.hold);mode=s.mode==='inverse'?'inverse':'fixed';auto=false;")
    s=replace(s,"$('fee').value=s.fee*10000;portfolio()", "$('fee').value=String(Math.round(s.fee*10000));$('pname').value=$('saved').value;portfolio()")
    s=replace(s,"for(let id of ['reb','pw','fee'])$(id).onchange=calculate", "for(let id of ['reb','pw','fee'])$(id).onchange=()=>{persist();calculate()};$('pname').onchange=persist")

    s=replace(s,"$('only').onclick=()=>{only=true;render()};$('all').onclick=()=>{only=false;render()};","$('only').onclick=()=>{only=true;limit=50;render()};$('all').onclick=()=>{only=false;limit=50;render()};$('more').onclick=()=>{limit+=100;render()};")
    s=replace(s,"render();portfolio();\n</script>","""$('export').onclick=()=>{const blob=new Blob([JSON.stringify({version:'aetfdash.v1',ruleVersion:D.ruleVersion,saved,hold,mode,auto,cmp,cur:{h:hold,mode,auto,cmp,reb:$('reb').value,fee:+$('fee').value,per:$('pw').value,name:$('pname').value}})],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='AETF-combinations.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),500)};$('import').onclick=()=>$('importFile').click();$('importFile').onchange=async()=>{try{const raw=JSON.parse(await $('importFile').files[0].text());if(raw.ruleVersion!==D.ruleVersion||raw.version&&raw.version!=='aetfdash.v1')throw Error('version');const good=Object.create(null);for(const [name,c] of Object.entries(raw.saved||{})){if(!name||['__proto__','constructor','prototype'].includes(name)||!c||!['M','Q','Y','N'].includes(c.reb)||![0,.0001,.0003,.0005,.001].includes(c.fee))continue;let h=cleanHold(c.hold);if(h.length&&sum(h.map(x=>x.w))<=100)good[name]={hold:h,reb:c.reb,fee:c.fee,mode:c.mode==='inverse'?'inverse':'fixed'}}saved={...saved,...good};portfolio()}catch(e){$('pout').textContent='组合备份无效，未导入。'}};$('newCombo').onclick=()=>{hold=[];mode='fixed';auto=true;$('pname').value='';portfolio()};if(mode==='inverse')latestInverse();render();portfolio();
</script>""")
    return s

def patch_us(s,pack):
    if not pack.get("etfs",{}).get("SPY"):raise ValueError("US_SPY_not_in_pack")
    s,n=re.subn(r'(<script id="dataset" type="application/json">)[\s\S]*?(</script>)',lambda m:m[1]+js_json(pack)+m[2],s,count=1)
    if n!=1:raise ValueError("US_dataset_template_missing")
    # Only raw private pack is substituted; the public preview stays synthetic.
    s=s.replace("hold=[{t:'SPY',w:60},{t:'AGG',w:30}]","hold=[{t:'SPY',w:100}]")
    s=s.replace("c.h||[{t:'SPY',w:60},{t:'AGG',w:30}]","c.h||[{t:'SPY',w:100}]")
    s=replace(s,'<button id="clear">清空</button>','<button id="clear">清空</button><button id="newCombo">新建组合</button>')
    s=replace(s,"$('clear').onclick=()=>{hold=[];auto=true;portfolio()};","$('clear').onclick=()=>{hold=[];auto=true;portfolio()};$('newCombo').onclick=()=>{hold=[];auto=true;$('pname').value='';portfolio()};")
    s=replace(s,"if(!n||!hold.length)return;saved[n]","if(!n||!hold.length||['__proto__','constructor','prototype'].includes(n))return;saved[n]")
    # Author §9: explain automatic filters changed by exact search navigation.
    s=replace(s,"function locate(t){if(!E[t].metrics[year])", "function locate(t){const old={year,liq:$('liq').value,dd:$('dd').value,cat:cats.has(E[t].category)};if(!E[t].metrics[year])")
    s=replace(s,"$('search').value=t;detail(t)}$('search').oninput", """$('search').value=t;detail(t);let changes=[];if(old.year!==year)changes.push('窗口 '+old.year+'年 → '+year+'年');if(old.liq!==$('liq').value)changes.push('成交额门槛 '+old.liq+' → '+$('liq').value+' 百万美元');if(old.dd!==$('dd').value)changes.push('最大回撤上限取消');if(!old.cat)changes.push('已勾选类别 '+E[t].category);if(changes.length){const note=document.createElement('p');note.id='locateNote';note.textContent='搜索定位已调整：'+changes.join('；');$('detail').prepend(note)}}$('search').oninput""")
    # Author §15: calculate on the overview window, do not clip valid portfolio points.
    start=s.index("let pos=hold.filter(x=>x.w>0),i=cut(year);")
    end=s.index("a+='<text x=",start)
    marker=s[start:end]
    pre=marker[:marker.index("if(Number.isFinite(m[0])")]
    pre=pre.replace("let pos=", "let pm=null,pos=")
    pre+="if(Number.isFinite(m[0])&&Number.isFinite(m[1]))pm=m}"
    s=s[:start]+"""if(pm)a+=`<path id="portfolioMarker" d="M${X(pm[0])} ${Y(pm[1])-7}l7 7 -7 7 -7 -7z" fill="#e0a13d"><title>当前组合（全景窗口）</title></path>`;"""+s[end:]
    s=replace(s,"function scatter(ts,b){let vals=", "function scatter(ts,b){"+pre+"let vals=")
    s=replace(s,"...vals,b?.[0]??0)-.1","...vals,b?.[0]??0,pm?.[0]??0)-.1")
    s=replace(s,"...vals,b?.[0]??0)+.1","...vals,b?.[0]??0,pm?.[0]??0)+.1")
    s=s.replace("etfdash.v1","etfdash.real.v1")
    return s

def render(repo_html,market,pack):
    raw=Path(repo_html).read_text()
    m=re.search(r"const pages=(\[.*?\]);const \$",raw,re.S)
    if not m:raise ValueError("public_template_not_found")
    inner=base64.b64decode(json.loads(m[1])[0 if market=="A" else 1]).decode()
    return patch_a(inner,pack) if market=="A" else patch_us(inner,pack)

def main():
    ap=argparse.ArgumentParser();ap.add_argument("market",choices=["A","US"]);ap.add_argument("db",type=Path);ap.add_argument("output",type=Path);ap.add_argument("--template",type=Path,default=Path("etf.html"));a=ap.parse_args()
    with sqlite3.connect(a.db) as db:
        row=db.execute("SELECT asof,payload FROM author_etf_snapshot WHERE market=?",(a.market,)).fetchone()
        if not row:raise ValueError("author_pack_missing")
        pack=json.loads(row[1])
        # §10: raw catalog index names are part of the searchable full roster.
        # Enrich the rendered private pack directly from the authenticated archive;
        # no vendor refresh is required to repair older snapshots.
        if a.market=="A":
            for code,raw_info in db.execute("SELECT t,info FROM catalog WHERE m='A'"):
                if code in pack["etfs"]:
                    info=json.loads(raw_info)
                    pack["etfs"][code]["indexName"]=str(info.get("index_name") or "")
        html=render(a.template,a.market,pack)
        a.output.write_text(html,encoding="utf-8")
        # The original SQLite holds the HTML until encryption. No public prices.
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS author_etf_dashboard(market TEXT PRIMARY KEY,asof TEXT,html TEXT)")
            db.execute("INSERT OR REPLACE INTO author_etf_dashboard VALUES(?,?,?)",(a.market,row[0],html))
    print(json.dumps({"market":a.market,"asof":row[0],"rendered":True,"products":len(pack["etfs"]),"synthetic":False},ensure_ascii=False))
if __name__=="__main__":main()
