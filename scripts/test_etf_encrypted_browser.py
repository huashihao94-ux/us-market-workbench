"""Check actual encrypted dashboard via the public wrapper on localhost; never log data or key."""
import argparse, functools, http.server, os, shutil, tempfile, threading
from pathlib import Path
from playwright.sync_api import sync_playwright

class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self,*args): pass

def main():
    p=argparse.ArgumentParser();p.add_argument('market',choices=['A','US']);p.add_argument('snapshot',type=Path);p.add_argument('asof');a=p.parse_args()
    suffix=a.market.lower();frame_id='af' if a.market=='A' else 'uf';button='a' if a.market=='A' else 'u'
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        for name in ['etf.html','etf-private-view.js']:shutil.copyfile(name,root/name)
        shutil.copyfile(a.snapshot,root/f'private-etf-dashboard-{suffix}.enc.json')
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(QuietHandler,directory=tmp))
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with sync_playwright() as pw:
                browser=pw.chromium.launch(headless=True,args=['--no-sandbox']);page=browser.new_page();errors=[]
                page.on('pageerror',lambda e:errors.append(type(e).__name__))
                page.goto(f'http://127.0.0.1:{server.server_port}/etf.html',wait_until='load');page.locator('#'+button).click()
                page.locator('#etfPassword').fill('intentionally-invalid-test-password');page.locator('#etfUnlock button[type=submit]').click()
                page.wait_for_function("document.querySelector('#etfUnlockStatus').textContent.includes('未解锁（密码')",timeout=120000)
                assert '尚未解锁' in page.locator('#etfDataMode').inner_text()
                page.locator('#etfPassword').fill(os.environ['WORKBENCH_DATA_KEY']);page.locator('#etfUnlock button[type=submit]').click()
                page.wait_for_function("([m,day])=>document.querySelector('#etfUnlockStatus').textContent.includes(m+' 截至 '+day)",arg=[a.market,a.asof],timeout=120000)
                frame=page.frame_locator('#'+frame_id);frame.locator('#scatter svg').wait_for(timeout=120000)
                assert frame.locator('html').evaluate('(el)=>D.synthetic!==true && Object.keys(D.etfs).length>0')
                assert frame.locator('html').evaluate('(el)=>D.asof')==a.asof
                assert '仅 '+a.market+' 真实行情' in page.locator('#etfDataMode').inner_text()
                page.locator('#etfLock').click();assert '已锁定' in page.locator('#etfUnlockStatus').inner_text()
                assert page.evaluate("sessionStorage.getItem('workbench-view-session-v1')") is None
                assert not errors,errors
                browser.close()
        finally:server.shutdown();server.server_close()
    print('Encrypted online wrapper browser test PASS:',a.market,a.asof)
if __name__=='__main__':main()
