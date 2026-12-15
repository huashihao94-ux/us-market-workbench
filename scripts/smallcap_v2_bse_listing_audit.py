"""Check whether existing dated listing/industry metadata can support BSE replay."""
from collections import Counter, defaultdict
from datetime import date
import json
import base64
import hashlib
import os
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pathlib import Path
import re
import sys
import subprocess
from urllib.parse import quote
from html.parser import HTMLParser
from urllib.request import Request, urlopen
from smallcap_v2_warmup import listing_payload
from smallcap_v2_offline_audit import date_or_none

OPEN = date(2021, 11, 15)
SIGNALS = (date(2021, 11, 12), date(2021, 11, 15), date(2021, 11, 30),
           date(2023, 10, 31), date(2023, 11, 30), date(2023, 12, 29), date(2024, 1, 31))

def listing_audit(rows):
    symbols = defaultdict(set)
    prefixes = Counter()
    for row in rows:
        code = row.get("ts_code") or ""
        if not re.fullmatch(r"\d{6}\.BJ",code):
            continue
        start = date_or_none(row.get("list_date"))
        end = date_or_none(row.get("delist_date"))
        if start and (not row.get("delist_date") or (end and end>=start)):
            symbols[code].add((start,end))
    for k in symbols:
        prefixes[k[:2]]+=1
    data={}
    for s in SIGNALS:
        active=Counter()
        if s>=OPEN:
            for code, spans in symbols.items():
                holds=[a for a,e in spans if a<=s and (not e or s<e)]
                if holds:
                    active["unique" if len(holds)==1 else "ambiguous"]+=1
                    if min(holds)<OPEN:
                        active["earliestDateBeforeBSE"]+=1
        data[str(s)]=dict(active)
    return {"totalBSECodedNames":len(symbols),"prefixCounts":dict(prefixes),"datedRawListingScope":data,
            "earliestDatesNotProvenBSEAdmission":True,"unifiedIdentityNotYetVerified":True}

class TableRows(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows=[]
        self.row=None
        self.cell=None

    def handle_starttag(self, tag, attrs):
        if tag=="tr":
            self.row=[]
        elif tag in ("td","th") and self.row is not None:
            self.cell=[]

    def handle_data(self,data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self,tag):
        if tag in ("td","th") and self.row is not None and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell=None
        elif tag=="tr" and self.row is not None:
            self.rows.append(self.row)
            self.row=self.cell=None

def parse_crosswalk(html, expected):
    parser=TableRows()
    parser.feed(html)
    result={}
    reverse=set()
    for row in parser.rows:
        if len(row)!=5 or not row[0].isdigit():
            continue
        _,name,stamp,old,new=row
        if not (name and re.fullmatch(r"\d{4}[-/]\d\d?[-/]\d\d?",stamp)
                and re.fullmatch(r"[48]\d{5}",old) and re.fullmatch(r"920\d{3}",new)):
            continue
        if old in result or new in reverse:
            raise ValueError("duplicate security mapping")
        result[old]=new
        reverse.add(new)
    if len(result)!=expected:
        raise ValueError("unexpected count in official source")
    return result

def parse_pdf_table(layout, expected):
    pattern=r"(?m)^[ \t]*(\d{1,3})[ \t]+[^\n]+?[ \t]+(\d{4}[-/]\d\d?[-/]\d\d?)[ \t]+([48]\d{5})[ \t]+(920\d{3})[ \t]*$"
    matches=re.findall(pattern,layout)
    if not (len(matches)==expected
            and {int(i) for i,_,_,_ in matches}==set(range(1,expected+1))
            and len({a for _,_,a,_ in matches})==len({b for _,_,_,b in matches})==expected):
        raise ValueError("incomplete or non-unique PDF crosswalk")
    return {a:b for _,_,a,b in matches}

def capco_pdf(expected):
    url="https://capcofile.oss-cn-beijing.aliyuncs.com/2025/file/"+quote("附件：北交所存量上市公司股票新旧代码对照表.pdf")
    with urlopen(Request(url,headers={"User-Agent":"Mozilla/5.0 Public market-data validation"}),timeout=12) as response:
        if response.geturl()!=url:
            raise ValueError("unexpected archive URL")
        pdf=response.read(5_000_001)
    if len(pdf)>5_000_000 or not pdf.startswith(b"%PDF-"):
        raise ValueError("unexpected archive format")
    result=subprocess.run(["pdftotext","-layout","-enc","UTF-8","-","-"],input=pdf,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,check=True,timeout=15)
    return parse_pdf_table(result.stdout.decode("utf-8"),expected), url

def crosscheck(rows):
    # Reference-only, no vendor credentials sent to the exchange.
    url="https://www.bse.cn/service/code_mapping.html"
    snapshot=Path(__file__).with_name("smallcap_v2_bse_official_codes.json")
    source=json.loads(snapshot.read_text())
    pairs=source["pairs"]
    if (source["source"]!=url or not source["listing_dates_not_used"] or len(pairs)!=248
        or any(not (re.fullmatch(r"[48]\d{5}",old) and re.fullmatch(r"920\d{3}",new)) for old,new in pairs)
        or len({old for old,_ in pairs})!=248 or len({new for _,new in pairs})!=248):
        raise ValueError("invalid pinned official source")
    mapping=dict(pairs)
    codes={x["ts_code"].split(".")[0] for x in rows if re.fullmatch(r"\d{6}\.BJ",x.get("ts_code") or "")}
    return {"source":url,"validated":True,"pairs":len(mapping),"oldOnly":sum(a in codes and b not in codes for a,b in mapping.items()),
            "newOnly":sum(b in codes and a not in codes for a,b in mapping.items()),
            "bothOldAndNew":sum(a in codes and b in codes for a,b in mapping.items()),
            "neither":sum(a not in codes and b not in codes for a,b in mapping.items()),
            "verifiedAdmissionsOrQuoteBridges":False}

def dated_industry_coverage(path, listings):
    env=json.loads(Path(path).read_text())
    if (env.get("version"),env.get("iterations"))!=(1,600000):
        raise ValueError("unexpected metadata envelope")
    dec=lambda k:base64.b64decode(env[k],validate=True)
    key=hashlib.pbkdf2_hmac("sha256",os.environ["WORKBENCH_DATA_KEY"].encode(),dec("salt"),600000,32)
    groups=json.loads(AESGCM(key).decrypt(dec("iv"),dec("ciphertext"),None))["industryIntervals"]
    if len(groups)!=31:
        raise ValueError("unexpected industry taxonomy")
    pairs=json.loads(Path(__file__).with_name("smallcap_v2_bse_official_codes.json").read_text())["pairs"]
    alias={a+".BJ":b+".BJ" for a,b in pairs}
    canon=lambda code:alias.get(code,code)
    indices=defaultdict(set)
    ldates=defaultdict(set)
    for row in listings:
        code=row.get("ts_code") or ""
        if not re.fullmatch(r"\d{6}\.BJ",code): continue
        start=date_or_none(row.get("list_date"))
        end=date_or_none(row.get("delist_date"))
        if start and (not row.get("delist_date") or end and start<=end):
            ldates[canon(code)].add((max(start,OPEN),end))
    for industry, rows in groups.items():
        for row in rows:
            code=row.get("ts_code") or ""
            if not code.endswith(".BJ"): continue
            start=date_or_none(row.get("in_date"))
            end=date_or_none(row.get("out_date"))
            if start and (not row.get("out_date") or end and start<=end):
                indices[canon(code)].add((industry,start,end))
    bysignal={}
    for s in SIGNALS:
        counts=Counter()
        for code, spans in ldates.items():
            active=[True for a,e in spans if a<=s and (not e or s<e)]
            if len(active)!=1:
                counts["ambiguousActive" if active else "inactive"]+=1
                continue
            group={g for g,a,e in indices[code] if a<=s and (not e or s<e)}
            counts["uniqueIndustry" if len(group)==1 else "conflictingIndustry" if group else "noIndustry"]+=1
        bysignal[str(s)]=dict(counts)
    return {"canonicalListingIdentities":len(ldates),"scope":bysignal,
            "vendorMetadataAsOfNotIndependentExchangeAdmissions":True,"bseBeforeOpeningIsExcluded":True}

def main(path):
    rows=listing_payload(Path(path))
    check=listing_audit([{"ts_code":"830111.BJ","list_date":"20200101"},{"ts_code":"830222.BJ","list_date":"20211116"}])
    assert check["datedRawListingScope"]["2021-11-12"]=={}
    assert check["datedRawListingScope"]["2021-11-15"]["unique"]==1
    assert check["datedRawListingScope"]["2021-11-30"]["unique"]==2
    assert parse_crosswalk("<tr><td>1</td><td>样例</td><td>2020/7/27</td><td>831010</td><td>920010</td></tr>",1)=={"831010":"920010"}
    assert parse_pdf_table("   1    样例     2020/7/27   831010   920010",1)=={"831010":"920010"}
    print(json.dumps({"bseExistingListingEvidence":listing_audit(rows),"bseOfficialCrosswalk":crosscheck(rows),"bseDatedIndustryCoverage":dated_industry_coverage(path,rows)}),flush=True)

if __name__=="__main__":
    main(sys.argv[1])
