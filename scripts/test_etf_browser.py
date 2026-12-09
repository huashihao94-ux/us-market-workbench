from playwright.sync_api import sync_playwright
URL="http://127.0.0.1:8765/"
with sync_playwright() as p:
    browser=p.chromium.launch()
    page=browser.new_page(viewport={"width":1440,"height":1000})
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto(URL+"us-investment-center.html",wait_until="domcontentloaded")
    page.locator('nav a[href="etf.html"]').click()
    page.wait_for_url("**/etf.html")
    assert "合成行情" in page.locator("header").inner_text()
    for market,button,frame_id,portfolio,code,nav in [
        ("A","a","af","pfTab","512890.SH","累计净值"),
        ("US","u","uf","tabPortfolio","SPY","净值走势")]:
        page.locator("#"+button).click()
        frame=page.frame_locator("#"+frame_id)
        frame.locator("#scatter svg").wait_for()
        assert frame.locator("#scatter circle").count()>0
        frame.locator("#cor").select_option(".4")
        frame.locator("#cor").select_option(".6")
        frame.locator("#search").fill(code)
        frame.locator("#results button").first.wait_for()
        frame.locator("#results button").first.click()
        frame.locator("#detailAdd").wait_for()
        frame.locator("#"+portfolio).click()
        frame.locator("#addTicker").select_option(code)
        frame.locator("#add").click()
        frame.locator("#equal").click()
        frame.get_by_role("heading",name=nav,exact=True).wait_for()
        frame.locator("#reb").select_option("Q")
        frame.locator("#inverse").click()
        frame.get_by_role("heading",name=nav,exact=True).wait_for()
        assert frame.locator("#pout svg").count()>=2
        frame.locator("#pname").fill("ETF-"+market+"-smoke")
        frame.locator("#save").click()
        assert "ETF-"+market+"-smoke" in frame.locator("#saved").inner_text()
        print(market,"PASS: search, filters, portfolio, rebalance, inverse, charts, save")
    page.locator("#a").click()
    assert page.locator("#af").is_visible() and not page.locator("#uf").is_visible()
    assert not errors,errors
    browser.close()
print("PASS: ETF synthetic preview UI; not a real-data acceptance")
