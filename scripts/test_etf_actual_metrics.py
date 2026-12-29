"""Live real-data metric cross-checks, no quote rows or account content logged."""
import os,json
from playwright.sync_api import sync_playwright
BASE="https://huashihao94-ux.github.io/us-market-workbench/"
def e(frame,js,arg=None):
    return frame.locator("html").evaluate("(el,arg)=>("+js+")",arg)
def main():
    done=[]
    def check(name,p):
        assert p,name
        done.append(name)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=["--no-sandbox"])
        page=browser.new_page()
        page.goto(BASE+"etf.html?v=actual-metrics-20261229",wait_until="load",timeout=90000)
        page.locator("#etfPassword").fill(os.environ["WORKBENCH_DATA_KEY"])
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("document.querySelector('#etfDataMode').textContent.includes('双市场真实行情已解锁')",timeout=120000)
        a=page.frame_locator("#af");u=page.frame_locator("#uf");a.locator("#scatter svg").wait_for(timeout=90000)
        # Use the actual A real-data series and the deployed account to compare with backend full precision overview indicators.
        out=e(a,"""(()=>{let i=cut('3'),n=0,max=0;for(let t of ['512890.SH','510300.SH','510210.SH','159915.SZ']){let p=E[t].p,acc=simulate(dates,[p],[1],i,'N','fixed',0),m=stats(acc.nav,dates.slice(i),E[BASE].p.slice(i)),exp=D.etfs[t].metrics['3'];for(let [j,k] of ['sharpe','corr','mdd','cagr','vol'].entries()){let d=Math.abs(m[k]-exp[j]);if(!Number.isFinite(d))return null;max=Math.max(max,d);n++}}return {n,max}})()""")
        check("A_four_single_etf_same_period_20_metrics",out is not None and out["n"]==20 and out["max"]<1e-5)
        # Select a fixed target via real search, then vary the four reference dropdown values.
        a.locator("#search").fill("510300");a.locator("#results button[data-t='510300.SH']").click()
        refs=['512890.SH','510300.SH','510210.SH','159915.SZ']
        reference_values=[]
        for ref in refs:
            a.locator("#ref").select_option(ref)
            result=e(a,"""(()=>{let t='510300.SH',i=cut('3'),target=E[t].p.slice(i),r=E[arg].p.slice(i);let x=target.slice(1).map((v,j)=>v/target[j]-1),y=r.slice(1).map((v,j)=>v/r[j]-1),xm=x.reduce((s,v)=>s+v,0)/x.length,ym=y.reduce((s,v)=>s+v,0)/y.length;let num=x.reduce((s,v,j)=>s+(v-xm)*(y[j]-ym),0),xx=x.reduce((s,v)=>s+(v-xm)**2,0),yy=y.reduce((s,v)=>s+(v-ym)**2,0),cor=num/Math.sqrt(xx*yy),actual=metrics(t,i,arg),fixed=D.etfs[t].metrics['3'];return {corrOk:Math.abs(actual.corr-cor)<1e-6,unchanged:['sharpe','mdd','cagr','vol'].every((k,j)=>actual[k]===fixed[[0,2,3,4][j]]),shown:actual.corr.toFixed(2),value:actual.corr}})()""",ref)
            check("A_ref_pearson_and_fixed_"+ref,result["corrOk"] and result["unchanged"] and result["shown"] in a.locator("#detail").inner_text())
            reference_values.append(result["value"])
        check("A_reference_actually_changes_coefficient",max(reference_values)-min(reference_values)>.01)
        # Actual A fee/inverse account identities over a shared calendar.
        accounting=e(a,"""(()=>{let t=['512890.SH','510300.SH'],i=cut('3'),acc=simulate(dates,t.map(x=>E[x].p),[.4,.2],i,'M','inverse',.0003),rs=acc.nav.slice(1).map((v,j)=>v/acc.nav[j]-1),max=0;for(let j=0;j<rs.length;j++){max=Math.max(max,Math.abs(rs[j]-acc.contrib.reduce((z,c)=>z+c[j],0)-acc.costContrib[j]))}return {days:rs.length,max,rc:acc.rc.reduce((z,v)=>z+v,0)+acc.feeRC}})()""")
        check("A_actual_fee_and_daily_attribution",accounting["days"]>=60 and accounting["max"]<1e-10 and abs(accounting["rc"]-1)<1e-8)
        # US risk contribution is a fixed-target covariance decomposition, not an account P&L percentage.
        page.locator("#u").click();u.locator("#scatter svg").wait_for(timeout=90000)
        u.locator("#tabPortfolio").click();u.locator("#clear").click()
        for t in ["SPY","AGG"]:
            u.locator("#addTicker").select_option(t);u.locator("#add").click()
        u.locator("#equal").click();u.locator("#pw").select_option("3")
        expected=e(u,"""(()=>{const i=Math.max(E.SPY.s0,E.AGG.s0,cut('3')),ps=['SPY','AGG'].map(t=>E[t].s.slice(i-E[t].s0)),r=ps.map(x=>x.slice(1).map((v,j)=>v/x[j]-1)),mu=r.map(x=>x.reduce((s,v)=>s+v,0)/x.length),C=r.map((x,j)=>r.map((y,k)=>x.reduce((s,v,l)=>s+(v-mu[j])*(y[l]-mu[k]),0)/(x.length-1))),mv=C.map(x=>.5*x[0]+.5*x[1]),V=.5*mv[0]+.5*mv[1];return {rc:mv.map(v=>.5*v/V),start:D.weeks[i]}})()""")
        table=u.locator("#pout h2").filter(has_text="固定目标权重风险贡献").locator("xpath=following-sibling::div[1]").locator("table")
        cells=table.locator("tr").all()
        actual=[float(cells[j].locator("td").nth(2).inner_text().rstrip("%"))/100 for j in [1,2]]
        check("US_actual_static_risk_contribution_2_components",all(abs(x-y)<.000051 for x,y in zip(expected["rc"],actual)) and abs(sum(actual)-1)<.00011 and expected["start"] in u.locator("#pout p.muted").inner_text())
        browser.close()
    print(json.dumps({"checksPassed":len(done),"checks":done,"AoverviewCompared":out,"Aaccounting":accounting},ensure_ascii=False))
if __name__=="__main__":main()
