"""Only verify both date labels on deployed ETF wrapper; no acquisition or backtest."""
import os,time
from playwright.sync_api import sync_playwright
BASE="https://huashihao94-ux.github.io/us-market-workbench/"
def main():
    with sync_playwright() as pw:
        b=pw.chromium.launch(headless=True,args=["--no-sandbox"])
        p=b.new_page()
        deadline=time.monotonic()+480
        while True:
            p.goto(BASE+"etf.html?dates="+str(time.time_ns()),wait_until="domcontentloaded",timeout=90000)
            if p.locator("#etfDateUS").count():break
            if time.monotonic()>deadline:raise RuntimeError("date header not deployed")
            time.sleep(15)
        for m,s in (("A","a"),("US","us")):
            p.locator("#etfDate"+m).wait_for()
            p.wait_for_function("(m)=>document.querySelector('#etfDateNote'+m).textContent.length>0",arg=m)
            r=p.request.get(BASE+"etf-private-dashboard-"+s+"-status.json?dates="+str(time.time_ns()))
            assert r.ok
            d=r.json()
            if d.get("publicDashboardReady") and d.get("liveBrowserVerified"):
                assert p.locator("#etfDate"+m).inner_text()==d["asof"],m+" published date differs"
                assert "待解锁" in p.locator("#etfDateNote"+m).inner_text()
        p.locator("#etfPassword").fill(os.environ["WORKBENCH_DATA_KEY"])
        p.locator("#etfUnlock button[type=submit]").click()
        p.wait_for_function("document.querySelector('#etfDataMode').textContent.includes('双市场真实行情已解锁')",timeout=180000)
        for m,f,button in (("A","af","a"),("US","uf","u")):
            p.locator("#"+button).click()
            frame=p.frame_locator("#"+f)
            frame.locator("#scatter svg").wait_for(timeout=90000)
            asof=frame.locator("html").evaluate("(el)=>D.synthetic!==true && D.asof")
            assert asof and p.locator("#etfDate"+m).inner_text()==asof,m+" date differs from actual authenticated chart"
            assert "当前真实数据" in p.locator("#etfDateNote"+m).inner_text()
            print("PASS",m,asof)
        p.locator("#etfLock").click()
        assert "尚未解锁" in p.locator("#etfDataMode").inner_text()
        for m in ("A","US"):assert "当前真实数据" not in p.locator("#etfDateNote"+m).inner_text()
        print("PASS both market dates, market switching and lock")
        b.close()
if __name__=="__main__":main()
