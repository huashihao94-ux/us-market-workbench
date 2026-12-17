"""Retry unresolved dividend notices using additional explicit filing language.
Prior accepted identities are excluded. Original identity/date, consistency,
and cash/stock-only certification rules remain unchanged.
"""
import json,re,sqlite3,sys
from pathlib import Path
from collections import Counter
from smallcap_v2_bulk_collect import restore,encrypt
import smallcap_v2_accelerated_source_repair as repair

ORIGINAL=repair.money_and_base
NUM=r"[0-9]+(?:\.[0-9]+)?"
def normalize_explicit_terms(t):
    # Preserve exact original text. Append canonical equivalents only where
    # a literal gross-cash-per-ten-shares term is explicitly labelled taxable.
    patterns=[
        rf"每10股(?:派发|派送|派)(?:人民币)?({NUM})元(?:人民币)?(?:现金红利|现金股利|现金)[（(]含税[）)]",
        rf"每10股(?:派发|派送|派)(?:人民币)?({NUM})元(?:人民币)?[（(]含税[）)](?:现金红利|现金股利|现金)",
        rf"每10股(?:派发|派送|派)(?:现金红利|现金股利|现金)(?:人民币)?({NUM})元(?:人民币)?[（(]含税[）)]",
    ]
    extra=[]
    for pattern in patterns:
        for amount in re.findall(pattern,t):
            extra.append(f"每10股派发现金红利{amount}元（含税）")
    for number in re.findall(r"(?:以|以公司|以本公司|以现有)(?:公司|本公司)?(?:现有|目前|截至[0-9年月日]+)?(?:总股本|股本)(?:为)?([0-9][0-9,]*)股(?:为基数|为分配基数|为权益分派基数)",t):
        extra.append(f"以{number}股为基数")
    # Explicit cash dividend payment day only; not a record or ex-date alias.
    for d in re.findall(r"(?:现金红利发放日|现金红利派发日|现金红利发放日期|现金红利派发日期)[：:]?([0-9]{4})[-/]([0-9]{1,2})[-/]([0-9]{1,2})",t):
        extra.append(f"现金红利发放日{d[0]}年{d[1]}月{d[2]}日")
    return t+"。"+"。".join(extra)

def extended(t,old):
    return ORIGINAL(normalize_explicit_terms(t),old)

def test():
    repair.selftest()
    old={"ts_code":"000001.SZ","end_date":"20131231","record_date":"20140708","ex_date":"20140709","imp_ann_date":"20140701","div_proc":"实施","cash_div_tax":None,"base_share":None,"pay_date":None}
    t="2013年度权益分派，以公司现有总股本100,000股为基数，每10股派1.5元人民币现金（含税），股权登记日2014年7月8日，除权除息日2014年7月9日，现金红利发放日2014-07-09。"
    k,p=extended(t,old)
    assert k=="cash" and p["cash_div_tax"]==.15 and p["base_share"]==10 and p["pay_date"]=="20140709"
    assert extended(t.replace("含税","税后"),old) is None
    assert extended(t+"每10股派2元现金（含税）",old) is None
    assert extended(t.replace("7月8日","7月7日"),old) is None
    assert extended(t,dict(old,cash_div_tax=.2)) is None

def main(root,shard):
    test()
    prior=root/"prior-original.sqlite";restore(root/"prior-original.enc",prior)
    accepted=set()
    for i,p in enumerate(sorted((root/"prior-repairs").glob("*/evidence.enc"))):
        dbpath=root/f"prior-repair-{i}.sqlite";restore(p,dbpath)
        with sqlite3.connect(dbpath) as db:
            accepted.update((c,d,identity) for c,d,identity in db.execute("SELECT code,ex_date,identity FROM repairs"))
    if not accepted:raise ValueError("prior primary notice evidence not loaded")
    with sqlite3.connect(prior) as db:
        targets=db.execute("SELECT code,ex_date,identity FROM evidence WHERE status='unresolved'").fetchall()
        changed=0
        for k in targets:
            if k in accepted:
                db.execute("UPDATE evidence SET status='existing_primary_evidence' WHERE code=? AND ex_date=? AND identity=?",k)
                changed+=1
    encrypt(prior,root/"prior-terms.enc")
    print(json.dumps({"dividendDataRetry":{"previouslyAcceptedExcluded":changed,"remainingRowsAcrossShards":len(targets)-changed,"parserRegression":"passed"}}),flush=True)
    repair.money_and_base=extended
    repair.dividend(root,shard,4)

if __name__=="__main__":
    main(Path(sys.argv[1]),int(sys.argv[2]))
