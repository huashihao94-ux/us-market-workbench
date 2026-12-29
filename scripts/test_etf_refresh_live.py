"""Actual HTTPS refresh regression. No vendor calls or private row logging."""
import json,os,time,urllib.request
from playwright.sync_api import sync_playwright
BASE="https://huashihao94-ux.github.io/us-market-workbench/"
def main():
    deadline=time.monotonic()+480
    while time.monotonic()<deadline:
        try:
            with urllib.request.urlopen(BASE+"etf.html?v=20261229-refresh-test",timeout=30) as r:
                if b"etf-private-view.js?v=20261229-refresh" in r.read():break
        except Exception:pass
        time.sleep(15)
    else:raise RuntimeError("Updated wrapper not deployed")
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=["--no-sandbox"])
        page=browser.new_page()
        page.goto(BASE+"etf.html?v=20261229-refresh-test",wait_until="load",timeout=90000)
        page.locator("#etfPassword").fill(os.environ["WORKBENCH_DATA_KEY"])
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("document.querySelector('#etfDataMode').textContent.includes('双市场真实行情已解锁')",timeout=120000)
        def read_market(frame):
            page.frame_locator(frame).locator("#scatter svg").wait_for(state="attached",timeout=90000)
            return page.frame_locator(frame).locator("html").evaluate("(el)=>({asof:typeof D==='object'?D.asof:null,real:typeof D==='object'&&D.synthetic!==true&&Object.keys(D.etfs).length>0})")
        before={id:read_market(id) for id in ["#af","#uf"]}
        assert all(x["asof"] and x["real"] for x in before.values()),"initial real pages"
        rule="**/private-etf-dashboard-*.enc.json*"
        page.route(rule,lambda route:route.fulfill(status=503,body="test outage"))
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("document.querySelector('#etfUnlockStatus').textContent.split('刷新失败').length===3",timeout=120000)
        assert {id:read_market(id) for id in before}==before,"failed refresh must preserve both verified pages"
        assert "双市场真实行情已解锁" in page.locator("#etfDataMode").inner_text()
        page.unroute(rule)
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("(()=>{const s=document.querySelector('#etfUnlockStatus').textContent;return s.includes('A 截至')&&s.includes('US 截至')&&!s.includes('正在')&&!s.includes('失败')})()",timeout=120000)
        assert all(read_market(id)["real"] and read_market(id)["asof"]>=before[id]["asof"] for id in before),"recovery"
        page.locator("#etfLock").click()
        assert "尚未解锁" in page.locator("#etfDataMode").inner_text()
        page.route(rule,lambda route:route.fulfill(status=503,body="test outage"))
        page.locator("#etfPassword").fill(os.environ["WORKBENCH_DATA_KEY"])
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("document.querySelector('#etfUnlockStatus').textContent.split('未解锁').length===3",timeout=120000)
        assert "尚未解锁" in page.locator("#etfDataMode").inner_text()
        browser.close()
    print(json.dumps({"checksPassed":4,"checks":["initial actual views","503 retains verified views","recovery loads both real markets","locked/initial failure does not claim real data"]},ensure_ascii=False))
if __name__=="__main__":main()
