"""Browser smoke tests on real private HTML. Do not log price rows or screenshots."""
import argparse,json
from pathlib import Path
from playwright.sync_api import sync_playwright
def main():
    p=argparse.ArgumentParser();p.add_argument("market",choices=["A","US"]);p.add_argument("html",type=Path);p.add_argument("result",type=Path);a=p.parse_args()
    checks=[]
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=["--no-sandbox"])
        page=browser.new_page();errors=[]
        page.on("pageerror",lambda e:errors.append(str(type(e).__name__)))
        page.goto(a.html.resolve().as_uri(),wait_until="load")
        def check(name,predicate):
            if not predicate:raise AssertionError(name)
            checks.append(name)
        check("overview_renders",page.locator("#period").inner_text().strip()!="" and page.locator("#scatter svg").count()>0)
        check("actual_date",page.evaluate("D.asof")!=None)
        check("non_synthetic",page.evaluate("D.synthetic!==true"))
        check("window_data",page.evaluate("Object.keys(D.etfs).length>0"))
        if a.market=="A":
            ac=page.evaluate("D.etfs['512890.SH'].metrics['3'] || D.etfs['512890.SH'].metrics['1']")
            page.locator("#ref").select_option("510300.SH")
            check("reference_does_not_change_fixed_metrics",page.evaluate("D.etfs['512890.SH'].metrics['3'] || D.etfs['512890.SH'].metrics['1']")==ac)
            page.locator("#ref").select_option("512890.SH")
            page.locator("#search").fill("512890")
            check("search",page.locator("#results button").count()>0)
            page.locator("#pfTab").click()
            page.locator("#addTicker").select_option("512890.SH")
            page.locator("#add").click();page.locator("#equal").click()
            check("portfolio_nav",page.locator("#pout svg").count()>0)
            page.locator("#fee").select_option("10")
            check("fees",page.locator("#pout svg").count()>0)
            page.locator("#pname").fill("author-smoke");page.locator("#save").click()
            check("save",page.locator("#saved option").count()>1)
            page.locator("#saved").select_option("author-smoke");page.locator("#compare").click()
            check("compare",page.locator("#pout svg").count()>0)
        else:
            page.locator("#search").fill("SPY")
            check("search",page.locator("#results button").count()>0)
            page.locator("#tabPortfolio").click()
            check("portfolio_nav",page.locator("#pout svg").count()>0)
            page.locator("#reb").select_option("M")
            check("rebalance",page.locator("#pout svg").count()>0)
            page.locator("#pname").fill("author-smoke");page.locator("#save").click()
            check("save",page.locator("#saved option").count()>1)
            page.locator("#saved").select_option("author-smoke");page.locator("#compare").click()
            check("compare",page.locator("#pout svg").count()>0)
        check("no_browser_script_errors",len(errors)==0)
        browser.close()
    a.result.write_text(json.dumps({"market":a.market,"browserSmokePassed":True,"checks":checks},ensure_ascii=False))
    print(json.dumps({"market":a.market,"checksPassed":len(checks),"browserSmokePassed":True},ensure_ascii=False))
if __name__=="__main__":main()
