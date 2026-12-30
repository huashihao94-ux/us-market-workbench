"""Verify the published ciphertext and its real-data view over HTTPS, not a demo."""
import argparse,hashlib,json,os,time,urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright
BASE="https://huashihao94-ux.github.io/us-market-workbench/"
def main():
    p=argparse.ArgumentParser();p.add_argument("market",choices=["A","US"]);p.add_argument("status",type=Path);p.add_argument("snapshot",type=Path);a=p.parse_args()
    expected=json.loads(a.status.read_text())["asof"]
    suffix=a.market.lower(); digest=hashlib.sha256(a.snapshot.read_bytes()).hexdigest()
    deadline=time.monotonic()+480
    while time.monotonic()<deadline:
        try:
            url=BASE+"private-etf-dashboard-"+suffix+".enc.json?v="+digest[:16]
            with urllib.request.urlopen(url,timeout=30) as r:
                actual=hashlib.sha256(r.read()).hexdigest()
            if actual==digest:break
        except Exception:pass
        time.sleep(15)
    else:raise RuntimeError("Published ciphertext not deployed before timeout")
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,args=["--no-sandbox"]);page=browser.new_page()
        page.goto(BASE+"etf.html?v="+digest[:16],wait_until="load",timeout=90000)
        assert page.url.startswith(BASE)
        page.locator("#"+("a" if a.market=="A" else "u")).click()
        page.locator("#etfPassword").fill(os.environ["WORKBENCH_DATA_KEY"])
        page.locator("#etfUnlock button[type=submit]").click()
        page.wait_for_function("([m,d])=>document.querySelector('#etfUnlockStatus').textContent.includes(m+' 截至 '+d)",arg=[a.market,expected],timeout=120000)
        frame=page.frame_locator("#"+("af" if a.market=="A" else "uf"))
        frame.locator("#scatter svg").wait_for(timeout=90000)
        assert frame.locator("html").evaluate("(el)=>D.synthetic!==true && Object.keys(D.etfs).length>0 && D.asof") == expected
        assert page.locator("#etfDate"+a.market).inner_text()==expected
        assert "当前真实数据" in page.locator("#etfDateNote"+a.market).inner_text()
        browser.close()
    print("PASS: live HTTPS ciphertext matches publication; authenticated actual data and chart",a.market,expected)
if __name__=="__main__":main()
