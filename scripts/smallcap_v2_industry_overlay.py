"""Merge verified dated Shenwan membership without overwriting existing categories."""
import json,sqlite3,sys
from pathlib import Path
from collections import defaultdict,Counter
from smallcap_v2_bulk_collect import restore,encrypt
from smallcap_v2_2024_minimal_research import metadata,historical_listings,active_listing_start,lift,present
TAXONOMY=json.loads("{\"new\":{\"11\":\"农林牧渔\",\"22\":\"基础化工\",\"23\":\"钢铁\",\"24\":\"有色金属\",\"27\":\"电子\",\"28\":\"汽车\",\"33\":\"家用电器\",\"34\":\"食品饮料\",\"35\":\"纺织服饰\",\"36\":\"轻工制造\",\"37\":\"医药生物\",\"41\":\"公用事业\",\"42\":\"交通运输\",\"43\":\"房地产\",\"45\":\"商贸零售\",\"46\":\"社会服务\",\"48\":\"银行\",\"49\":\"非银金融\",\"51\":\"综合\",\"61\":\"建筑材料\",\"62\":\"建筑装饰\",\"63\":\"电力设备\",\"64\":\"机械设备\",\"65\":\"国防军工\",\"71\":\"计算机\",\"72\":\"传媒\",\"73\":\"通信\",\"74\":\"煤炭\",\"75\":\"石油石化\",\"76\":\"环保\",\"77\":\"美容护理\"},\"old\":{\"11\":\"农林牧渔\",\"21\":\"采掘\",\"22\":\"化工\",\"23\":\"钢铁\",\"24\":\"有色金属\",\"27\":\"电子\",\"28\":\"汽车\",\"33\":\"家用电器\",\"34\":\"食品饮料\",\"35\":\"纺织服装\",\"36\":\"轻工制造\",\"37\":\"医药生物\",\"41\":\"公用事业\",\"42\":\"交通运输\",\"43\":\"房地产\",\"45\":\"商业贸易\",\"46\":\"休闲服务\",\"48\":\"银行\",\"49\":\"非银金融\",\"51\":\"综合\",\"61\":\"建筑材料\",\"62\":\"建筑装饰\",\"63\":\"电气设备\",\"64\":\"机械设备\",\"65\":\"国防军工\",\"71\":\"计算机\",\"72\":\"传媒\",\"73\":\"通信\"}}")
def load_verified_industry(root):
    arc=root/"industry-overlay.enc"
    if not arc.is_file():return {}
    p=root/"industry-overlay.sqlite";restore(arc,p)
    with sqlite3.connect(p) as db:
        result={(code,day):industry for code,day,industry in db.execute("SELECT code,signal,industry FROM verified")}
    p.unlink()
    return result
def build(root,out):
    meta=metadata(root);listing=historical_listings(meta);numeric=defaultdict(set);existing=defaultdict(list)
    for c in listing:numeric[c.split(".")[0]].add(c)
    for key,rows in meta["industryIntervals"].items():
        for r in rows:
            a,b=r.get("in_date"),r.get("out_date")
            if r.get("ts_code") and present(a) and (not b or present(b)):
                existing[lift(r["ts_code"])].append((a,b or "",key))
    status=json.loads((root/"metadata-status.json").read_text())
    names=defaultdict(set)
    for key,v in status["industryIntervals"].items():
        if key in meta["industryIntervals"]:names[v["name"]].add(key)
    p=root/"source.sqlite";restore(root/"industry-candidates.enc",p)
    dest=root/"verified.sqlite";counts=Counter()
    with sqlite3.connect(p) as source,sqlite3.connect(dest) as db:
        db.execute("CREATE TABLE verified(code TEXT,signal TEXT,industry TEXT,PRIMARY KEY(code,signal))")
        for c,d,detail,state,payload in source.execute("SELECT code,signal,industry,status,payload FROM evidence"):
            counts["reviewed"]+=1
            if state!="uniqueDatedSourceUpdatedBySignalCandidate":
                counts["notPointInTimeVerified"]+=1;continue
            obj=json.loads(payload);raw=obj["rawCode"];eff=obj["sourceEffective"]
            if not (eff<=d and any(u and u<=d for u in obj["sourceUpdates"])):
                counts["invalidSourceDates"]+=1;continue
            active={k for k in numeric[raw] if active_listing_start(listing,k,d) is not None}
            if active!={c}:counts["ambiguousOrUnverifiedSecurityIdentity"]+=1;continue
            prefix=detail[:2];new=TAXONOMY["new"].get(prefix);old=TAXONOMY["old"].get(prefix)
            if not new or d<"20140101" or (eff<"20210730" and old!=new):
                counts["taxonomyTransitionNeedsVerification"]+=1;continue
            keys=names[new]
            if len(keys)!=1:counts["industryNameMappingUnresolved"]+=1;continue
            original={key for a,b,key in existing[c] if a<=d and (not b or d<b)}
            if original:counts["existingIndustryConflictOrAlreadyPresent"]+=1;continue
            db.execute("INSERT INTO verified VALUES(?,?,?)",(c,d,next(iter(keys))))
            counts["acceptedExactSignalIndustry"]+=1
    encrypt(dest,out)
    print(json.dumps({"officialIndustryMerge":dict(counts),"overlayReadyForReplay":True}),flush=True)
if __name__=="__main__":build(Path(sys.argv[1]),Path(sys.argv[2]))
