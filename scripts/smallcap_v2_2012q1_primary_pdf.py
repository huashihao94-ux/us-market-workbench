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

# Triage only. These conditions identify a document worth manual review;
# they never establish an exact current-column value or a production patch.
def paired_pages(evidence):
    by_page={}
    for rec in evidence:
        row=re.sub(r"\s","",rec["row"])
        neighbors=re.sub(r"\s","",rec["neighbors"])
        if rec["periodEvidence"]!="page" or not rec["periodHeaders"]:
            continue
        if not re.search(r"单位[：:]?(?:人民币)?(?:万元|千元|元)",neighbors):
            continue
        if not re.search(r"本报告期|本期金额|本期数|本季度",neighbors):
            continue
        if NI.search(row) and not ADJ.search(row):
            by_page.setdefault(rec["page"],set()).add("NI")
        if ADJ.search(row) and "净利润" in row:
            by_page.setdefault(rec["page"],set()).add("AP")
    return sorted(p for p,kinds in by_page.items() if kinds=={"NI","AP"})

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def scan(content, issuer):
    identity = bool(re.search(r"(?<!\d)"+re.escape(issuer)+r"(?!\d)", content))
    rows = []
    tight_document=re.sub(r"\s","",content)
    document_quarter=bool(PERIOD.search(tight_document[:5000]))
    quarter_titles=re.compile(r"主要会计数据|主要财务指标|非经常性损益项目|合并利润表")
    for page, physical in enumerate(content.split("\f"), 1):
        text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", physical)
        compact=re.sub(r"\s", "", text)
        explicit_period=bool(PERIOD.search(compact))
        # Later statements in an original quarterly report may carry the
        # period on the opening page only. Keep lower-confidence context in
        # the encrypted queue, never a patch or a selected current column.
        section_only=(document_quarter and bool(quarter_titles.search(compact)))
        if not (explicit_period or section_only):
            continue
        lines = text.splitlines()
        for i, row in enumerate(lines):
            if not AMOUNT.search(row):
                continue
            context = " ".join(lines[max(i-2,0):i+3])
            tight = re.sub(r"\s", "", context)
            if (NI.search(tight) or ADJ.search(tight)):
                rows.append({"page":page,"periodEvidence":"page" if explicit_period else "document_title_and_section", "row":row.strip()[:350],"neighbors":context[:850],
                             "periodHeaders":[x.strip()[:250] for x in lines if PERIOD.search(re.sub(r"\s","",x))][:5]})
    return identity, rows[:24]

def check():
    sample="股票代码：123456\n2012年第一季度\n归属于上市公司股东的净利润    5,800.01\n扣除非经常性损益后的净利润     -1,002.08\n"
    assert len(scan(sample,"123456")[1])==2
    assert not scan(sample,"555555")[0]
    assert not scan(sample.replace("2012","2013"),"123456")[1]
    no_local_period="股票代码：123456 2012年度第一季度\f主要会计数据\n归属于上市公司股东的净利润    5,800.01"
    assert scan(no_local_period,"123456")[1][0]["periodEvidence"]=="document_title_and_section"
    assert not scan(no_local_period.replace("主要会计数据","附注"),"123456")[1]
    strict_sample="股票代码：123456\n2012年第一季度\n单位：元 本报告期 上年同期\n归属于上市公司股东的净利润    5,800.01\n扣除非经常性损益后的净利润     -1,002.08\n"
    assert paired_pages(scan(strict_sample,"123456")[1])==[1]
    assert paired_pages(scan(strict_sample.replace("本报告期","上下期"),"123456")[1])==[]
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
            rows.append({**entry,"issuerCodePresent":identity,"evidence":matches,"pairedExplicitUnitCurrentHeaderPages":paired_pages(matches) if identity else []})
        except (OSError, subprocess.SubprocessError) as exc:
            count["sourceOrReadError_"+type(exc).__name__]+=1
    summary={"inputDocuments":len(catalog_documents),"documentsWithCandidateRows":sum(bool(x["evidence"]) for x in rows),
             "issuersWithCandidateRows":len({x["code"] for x in rows if x["evidence"]}),
             "issuerCodeConfirmedInCandidateDocuments":sum(x["issuerCodePresent"] and bool(x["evidence"]) for x in rows),
             "candidateDocumentsWithPairedExplicitUnitCurrentHeaders":sum(bool(x["pairedExplicitUnitCurrentHeaderPages"]) for x in rows),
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
