"""Extract candidate evidence, never write data into the production backtest."""
from collections import Counter
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import HTTPRedirectHandler, build_opener, Request
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

URL = re.compile(r"https://static\.cninfo\.com\.cn/finalpage/(\d{4}-\d{2}-\d{2})/\d+\.PDF", re.I)
PERIOD = re.compile(r"2012年(?:度)?(?:第?[一1]季度|[1１]月(?:至|[-—－])3月|[1１][—－\-～~至]3月)")
NI = re.compile(r"归属于(?:上市公司|母公司)(?:的)?(?:股东|所有者)(?:的)?净利润")
ADJ = re.compile(r"扣除非经常性损益")
AMOUNT = re.compile(r"(?<![\d.,])[-−－]?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}(?![\d.%％])")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def scan(content, issuer):
    identity = bool(re.search(r"(?<!\d)"+re.escape(issuer)+r"(?!\d)", content))
    rows = []
    for page, physical in enumerate(content.split("\f"), 1):
        text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", physical)
        if not PERIOD.search(re.sub(r"\s", "", text)):
            continue
        lines = text.splitlines()
        for i, row in enumerate(lines):
            if not AMOUNT.search(row):
                continue
            context = " ".join(lines[max(i-2,0):i+3])
            tight = re.sub(r"\s", "", context)
            if (NI.search(tight) or ADJ.search(tight)):
                rows.append({"page":page,"row":row.strip()[:350],"neighbors":context[:850],
                             "periodHeaders":[x.strip()[:250] for x in lines if PERIOD.search(re.sub(r"\s","",x))][:5]})
    return identity, rows[:24]

def check():
    sample="股票代码：123456\n2012年第一季度\n归属于上市公司股东的净利润    5,800.01\n扣除非经常性损益后的净利润     -1,002.08\n"
    assert len(scan(sample,"123456")[1])==2
    assert not scan(sample,"555555")[0]
    assert not scan(sample.replace("2012","2013"),"123456")[1]
    assert URL.fullmatch("https://evil.test/finalpage/2012-05-01/234.PDF") is None

def main(catalog, out, fixture=False):
    check()
    key = sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    raw = catalog.read_bytes()
    payload = json.loads(AESGCM(key).decrypt(raw[:12],raw[12:],b"q1-2012-primary-filings-catalog-v1"))
    rows, count = [], Counter()
    catalog_documents = payload["documents"]
    if len(catalog_documents)>40:
        raise ValueError("unexpected document count")
    docs = catalog_documents + ([{"code":"300326","officialDocument":"https://static.cninfo.com.cn/finalpage/2012-06-12/61124791.PDF","disclosed":"2012-06-12","kind":"fixture"}] if fixture else [])
    opener = build_opener(NoRedirect())
    for entry in docs:
        if not re.fullmatch(r"\d{6}",entry["code"]):
            continue
        link = URL.fullmatch(entry["officialDocument"])
        if not link or link[1] != entry["disclosed"] or date.fromisoformat(link[1])>date(2013,12,31):
            count["rejectedDateOrSource"]+=1
            continue
        try:
            with opener.open(Request(link[0],headers={"User-Agent":"Workbench issuer disclosure evidence review"}), timeout=10) as resp:
                pdf = resp.read(24_000_001)
            if len(pdf)>24_000_000 or not pdf.startswith(b"%PDF-"):
                count["rejectedFormatOrSize"]+=1
                continue
            with tempfile.TemporaryDirectory() as tmp:
                local=Path(tmp)/"issuer.pdf"
                local.write_bytes(pdf)
                result=subprocess.run(["pdftotext","-layout","-enc","UTF-8",str(local),"-"],capture_output=True,check=True,timeout=14)
            content=result.stdout.decode("utf-8",errors="replace")
            if entry["kind"]!="fixture":
                count["readablePDFs" if len(content.strip())>=100 else "ocrRequired"]+=1
            identity, matches = scan(content, entry["code"])
            if entry["kind"]=="fixture":
                count["fixtureHit"]+=int(bool(matches))
                continue
            rows.append({**entry,"issuerCodePresent":identity,"evidence":matches})
        except (OSError, subprocess.SubprocessError) as exc:
            count["sourceOrReadError_"+type(exc).__name__]+=1
    summary={"inputDocuments":len(catalog_documents),"documentsWithCandidateRows":sum(bool(x["evidence"]) for x in rows),
             "issuersWithCandidateRows":len({x["code"] for x in rows if x["evidence"]}),
             "approvedPatches":0,"counts":dict(count)}
    nonce=os.urandom(12)
    out.write_bytes(nonce+AESGCM(key).encrypt(nonce,json.dumps({"summary":summary,"documents":rows},ensure_ascii=False).encode(),
                                              b"q1-2012-original-page-evidence-v1"))
    print(json.dumps({"q1_2012_original_page_evidence":summary}),flush=True)

if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:
        check()
    else:
        main(Path(sys.argv[1]),Path(sys.argv[2]),fixture=True)
