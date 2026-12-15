"""Primary-source check for historic listed issuers' implemented noncash actions."""
import datetime as dt
import html
import re
import subprocess
import unicodedata
from urllib.parse import urljoin, urlparse
import tempfile
from pathlib import Path

import requests

API="https://www.cninfo.com.cn/new/hisAnnouncement/query"
PAGE="https://www.cninfo.com.cn/new/disclosure/list/search"
STATIC="https://static.cninfo.com.cn/"
TITLE=re.compile(r"(?:权益分派|利润分配|分红派息|转增股本).{0,24}实施公告")
NO_CASH=re.compile(r"不(?:进行|实施|派发|分配|另行派发|向.{0,12}派发)(?:任何)?现金(?:红利|股利|分红|派息)?|不派现|不送红股,?不派发现金")
SENDS_CASH=re.compile(r"(?:派发?|支付|分配)现金(?:红利|股利)?(?:人民币)?[1-9]\d*(?:\.\d+)?元|(?:派发?|支付|分配)现金(?:红利|股利)?(?:人民币)?0\.\d*[1-9]\d*元")
STOCK=re.compile(r"每(?:10|十)股.{0,25}(?:转增|送)(?:红股)?[1-9]\d*(?:\.\d+)?股|每股.{0,12}(?:转增|送)(?:红股)?(?:[1-9]\d*(?:\.\d+)?|0\.\d*[1-9]\d*)股")

def event_day(s):
    return dt.datetime.strptime(str(s),"%Y%m%d").date()

def matches_label_date(t, label, day):
    d=event_day(day)
    pat=rf"{d.year}(?:年|[-./])0?{d.month}(?:月|[-./])0?{d.day}(?:日|(?!\d))"
    return bool(re.search(label+r"[^。；;]{0,32}"+pat,t))

def certifies(text,row):
    t=re.sub(r"\s+","",unicodedata.normalize("NFKC",text))
    if not (matches_label_date(t,"股权登记日",row["record_date"])
            and matches_label_date(t,"除权(?:除息)?日",row["ex_date"])):
        return False
    # Restrict content to nearby clauses and reject any positive cash line.
    return bool(NO_CASH.search(t) and STOCK.search(t) and not SENDS_CASH.search(t))

def notice_index(session, day):
    date=event_day(day).isoformat()
    data={"pageNum":"1","pageSize":"30","column":"szse","tabName":"fulltext","plate":"",
          "stock":"","searchkey":"实施公告","secid":"","category":"","trade":"",
          "seDate":date+"~"+date,"sortName":"","sortType":"","isHLtitle":"false"}
    http=session.post(API,data=data,timeout=6)
    http.raise_for_status()
    body=http.json()
    return body.get("announcements") or []

def verify(session,index_cache,row):
    day=str(row["imp_ann_date"])
    if day not in index_cache:
        index_cache[day]=notice_index(session,day)
    code=row["ts_code"].split(".")[0]
    matching=[]
    for notice in index_cache[day]:
        title=re.sub("<[^>]+>","",html.unescape(notice.get("announcementTitle","")))
        if str(notice.get("secCode",""))!=code or not TITLE.search(title):
            continue
        path=notice.get("adjunctUrl","")
        url=urljoin(STATIC,path)
        if urlparse(url).hostname!="static.cninfo.com.cn" or not path.lower().endswith(".pdf"):
            continue
        matching.append(url)
    if len(set(matching))!=1:
        return "no_unique_issuer_notice"
    with session.get(matching[0],timeout=6,stream=True,allow_redirects=False) as resp:
        resp.raise_for_status()
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"filing.pdf"
            n=0
            with path.open("wb") as f:
                for part in resp.iter_content(65536):
                    n+=len(part)
                    if n>5_000_000:
                        return "pdf_too_large"
                    f.write(part)
            p=subprocess.run(["pdftotext","-layout",str(path),"-"],capture_output=True,timeout=8)
            if p.returncode:
                return "pdf_unreadable"
    return "stock_only" if certifies(p.stdout.decode("utf-8",errors="replace"),row) else "notice_not_clear_enough"

def build_session():
    s=requests.Session()
    s.headers.update({"User-Agent":"Mozilla/5.0 (compatible; investment research notice lookup)",
                      "Referer":PAGE,"Origin":"https://www.cninfo.com.cn","X-Requested-With":"XMLHttpRequest"})
    return s
