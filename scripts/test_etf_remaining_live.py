"""Targeted missing author UI acceptance on live real-data iframes.
No vendor calls, no screenshots or quote-row logging."""
import json,os
from playwright.sync_api import sync_playwright
BASE="https://huashihao94-ux.github.io/us-market-workbench/"
def evalf(frame,js):return frame.locator("html").evaluate("(el)=>("+js+")")
def main():
    done=[]
    def check(name,p):
        assert p,name
        done.append(name)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=["--no-sandbox"])
        page=browser.new_page()
        page.goto(BASE+"etf.html?v=remaining-author-20261229",wait_until="load",timeout=90000)
        page.locator("#etfPassword").fill(os.environ["WORKBENCH_DATA_KEY"])
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("document.querySelector('#etfDataMode').textContent.includes('双市场真实行情已解锁')",timeout=120000)
        af=page.frame_locator("#af");uf=page.frame_locator("#uf")
        af.locator("#scatter svg").wait_for(timeout=90000)
        af.locator("#ref").select_option("512890.SH")
        af.locator("#liq").select_option("10");af.locator("#dd").select_option(".25");af.locator("#cor").select_option(".6")
        # independent expectation from the backend full-data pack, not rendered metrics/eligible helpers
        a_expected="""(()=>{let items=Object.entries(D.etfs).filter(([t,x])=>x.metrics[year]&&cats.has(x.category)&&x.averageAmount*100>=10&&(t===BASE||x.metrics[year][2]>=-.25-1e-9));let g=new Map();for(const [t,x] of items){let k=JSON.stringify(x.groupKey),old=g.get(k);if(!old||x.averageAmount>old[1].averageAmount)g.set(k,[t,x])}return {all:items.map(x=>x[0]).sort(),merged:items.filter(([t,x])=>[BASE,selected,$('ref').value].includes(t)||g.get(JSON.stringify(x.groupKey))[0]===t).map(x=>x[0]).sort()}})()"""
        expected=evalf(af,a_expected)
        check("A_actual_filter_sample",len(expected["all"])>0 and len(expected["merged"])>0)
        af.locator("#merge").select_option("0")
        observed=evalf(af,"Array.from(document.querySelectorAll('#scatter circle[data-t]'),x=>x.dataset.t).sort()")
        check("A_turnover_drawdown_category_filter",observed==expected["all"])
        af.locator("#merge").select_option("1")
        observed=evalf(af,"Array.from(document.querySelectorAll('#scatter circle[data-t]'),x=>x.dataset.t).sort()")
        check("A_index_category_enhanced_group_merge",observed==expected["merged"])
        af.locator("#only").click()
        candidate=evalf(af,"(()=>Array.from(document.querySelectorAll('#scatter circle[data-t]'),x=>x.dataset.t).filter(t=>t!==BASE&&D.etfs[t].metrics[year][0]>D.etfs[BASE].metrics[year][0]&&D.etfs[t].metrics[year][1]<=.6).sort((a,b)=>D.etfs[b].metrics[year][0]-D.etfs[a].metrics[year][0]||a.localeCompare(b)))()")
        actual=evalf(af,"Array.from(document.querySelectorAll('#table tr[data-t]'),x=>x.dataset.t)")
        check("A_candidate_predicate_and_first50",actual==candidate[:50])
        af.locator("#all").click()
        if af.locator("#more").is_visible():
            af.locator("#more").click()
            check("A_next100_pagination",af.locator("#table tr[data-t]").count()==min(150,len(expected["merged"])))
        af.locator("#pfTab").click();af.locator("#clear").click()
        for t in ["512890.SH","510300.SH","510210.SH"]:
            af.locator("#addTicker").select_option(t);af.locator("#add").click()
        af.locator("#equal").click()
        check("A_equal_rounding_tail",evalf(af,"hold.length===3&&Math.abs(hold[0].w-33.34)<1e-8&&hold.slice(1).every(x=>Math.abs(x.w-33.33)<1e-8)"))
        page.locator("#u").click();uf.locator("#scatter svg").wait_for(timeout=90000)
        uf.locator("#liq").select_option("20");uf.locator("#dd").select_option(".25");uf.locator("#cor").select_option(".4")
        expect_u=evalf(uf,"Object.entries(D.etfs).filter(([t,e])=>e.metrics[year]&&e.liquidity>=20&&cats.has(e.category)&&(t==='SPY'||e.metrics[year][2]>=-.25-1e-9)).map(x=>x[0]).sort()")
        check("US_actual_filter_sample",len(expect_u)>0)
        observed=evalf(uf,"Array.from(document.querySelectorAll('#scatter circle[data-point]'),x=>x.dataset.point).sort()")
        check("US_turnover_drawdown_category_filter",expect_u==observed)
        uf.locator("#cor").select_option(".8")
        check("US_candidate_threshold_does_not_remove_scatter",evalf(uf,"Array.from(document.querySelectorAll('#scatter circle[data-point]'),x=>x.dataset.point).sort()")==expect_u)
        uf.locator("#only").click()
        expected_u=evalf(uf,"(()=>Object.entries(D.etfs).filter(([t,e])=>t!=='SPY'&&e.metrics[year]&&e.liquidity>=20&&cats.has(e.category)&&e.metrics[year][2]>=-.25-1e-9&&e.metrics[year][0]>D.etfs.SPY.metrics[year][0]&&e.metrics[year][1]<=.8).sort((a,b)=>b[1].metrics[year][0]-a[1].metrics[year][0]).map(x=>x[0]))()")
        check("US_candidate_predicate_and_first50",evalf(uf,"Array.from(document.querySelectorAll('#table tr[data-t]'),x=>x.dataset.t)")==expected_u[:50])
        uf.locator("#tabPortfolio").click();uf.locator("#clear").click()
        third=evalf(uf,"keys.find(t=>!['SPY','AGG'].includes(t)&&E[t].s0+E[t].s.length===D.weeks.length&&E[t].metrics['5'])")
        for t in ["SPY","AGG",third]:
            uf.locator("#addTicker").select_option(t);uf.locator("#add").click()
        uf.locator("#equal").click()
        check("US_equal_rounding_tail",evalf(uf,"hold.length===3&&hold[0].w===33.4&&hold.slice(1).every(x=>x.w===33.3)"))
        young=evalf(uf,"keys.find(t=>E[t].s0>E.SPY.s0&&E[t].s0+E[t].s.length===D.weeks.length&&D.weeks.length-E[t].s0>=27)")
        check("US_real_younger_comparison_fixture",bool(young))
        uf.locator("#clear").click();uf.locator("#addTicker").select_option(young);uf.locator("#add").click()
        uf.locator("#pw").select_option("all");uf.locator("#pname").fill("author-younger");uf.locator("#save").click()
        uf.locator("#clear").click();uf.locator("#addTicker").select_option("SPY");uf.locator("#add").click()
        uf.locator("#saved").select_option("author-younger");uf.locator("#compare").click()
        expected_start=uf.locator("html").evaluate("(el,t)=>D.weeks[E[t].s0]",young)
        check("US_compare_common_date_moves_all",expected_start in uf.locator("#pout p.muted").inner_text() and "对比 author-younger" in uf.locator("#pout").inner_text())
        browser.close()
    print(json.dumps({"checksPassed":len(done),"checks":done},ensure_ascii=False))
if __name__=="__main__":main()
