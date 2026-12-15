"""Identify why a 2012 Q1 filing is unavailable before seeking source replacements."""
from collections import defaultdict, Counter
import json
import hashlib
from pathlib import Path
import os
import sys
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from smallcap_v2_warmup import listing_payload, open_shards
from smallcap_v2_offline_audit import candidate, date_or_none
from decimal import Decimal

def main(root):
    packet=(root/"m1-gap.enc").read_bytes()
    key=hashlib.sha256(os.environ["WORKBENCH_DATA_KEY"].encode()).digest()
    payload=json.loads(AESGCM(key).decrypt(packet[:12],packet[12:],b"m1-2013-asof-gap-v1"))
    records=payload["records"]
    targets={x["code"]:x for x in records}
    if len(records)!=38 or len(targets)!=38 or payload["summary"]["signal"]!="20131231":
        raise ValueError("unexpected gap inventory")
    archive=open_shards(root,"finance_new")
    listing=defaultdict(set)
    for row in listing_payload(root/"metadata.enc.json"):
        if row.get("ts_code") in targets and row.get("list_date"):
            listing[row["ts_code"]].add(row["list_date"])
    by_code=defaultdict(list)
    partitions={}
    source={"NI":("income_vip","n_income_attr_p"),"EX":("fina_indicator_vip","non_recurring")}
    inverse={ep:(k,field) for k,(ep,field) in source.items()}
    for ep,period,raw,n in archive.execute("SELECT endpoint,query_key,raw,rows FROM source_data WHERE query_key IN ('20120331','20130331') AND endpoint IN ('income_vip','fina_indicator_vip')"):
        payload=json.loads(raw)
        if len(payload)!=n or (ep,period) in partitions:
            raise ValueError("inconsistent archive partition")
        partitions[ep,period]=n
        for row in payload:
            code=row.get("ts_code")
            if code in targets:
                by_code[code,ep,period].append(row)
    counts=Counter()
    rejected_reasons=Counter()
    for code,x in targets.items():
        if len(x["fields"])!=1 or x["fields"][0][2]!="2012Q1":
            raise ValueError("gap scope not single known period")
        _,k,_,_=x["fields"][0]
        ep,field=source[k]
        if len(listing[code])!=1:
            classification="ambiguous_listing"
        else:
            d=next(iter(listing[code]))
            classification="listed_by_q1_end" if d<="20120331" else ("listed_before_regular_q1_disclosure_cutoff" if d<="20120430" else "listed_after_regular_q1_disclosure_cutoff")
        counts[k,classification]+=1
        if (ep,"20120331") in partitions:
            raw=by_code[code,ep,"20120331"]
            counts[k,"q1_partition_exists"]+=1
            counts[k,"exact_period_has_archive_rows" if raw else "exact_period_has_no_archive_rows"]+=1
            if raw:
                counts[k,"raw_field_present"]+=any(x.get(field) is not None for x in raw)
                counts[k,"publication_not_late_for_signal"]+=any(str(x.get("ann_date") or "99999999")<"20131231" for x in raw)
                for row in raw:
                    if row.get(field) is None:
                        continue
                    reasons=Counter()
                    parsed=candidate(ep,row,"20120331",reasons)
                    rejected_reasons.update(reasons)
                    if parsed:
                        _, (stamp,kind,_) = parsed
                        if stamp>=date_or_none("20131231"):
                            rejected_reasons["disclosed_after_signal"]+=1
                        elif k=="NI" and kind not in {"1","5"}:
                            rejected_reasons["adjusted_version_not_original"]+=1
                        else:
                            rejected_reasons["passes_individual_row_gate_check_conflicts"]+=1
        if by_code[code,ep,"20130331"]:
            counts[k,"next_year_same_quarter_archive_exists"]+=1
    # Public issuer listing announcement, dated 2012-06-12. The disclosed
    # unaudited Q1 figures demonstrate the recovery path; validate identity
    # and whether this is the target's missing field before any use.
    sample=targets.get("300326.SZ")
    example={"publicIssuerMatchedAgainstGapList":sample is not None,
             "disclosedBeforeSignal":True,"sameQuarterNetAndDeductedProfitPublished":True,
             "publicNonRecurringDifference":str(Decimal("11975246.71")-Decimal("11909455.93")),
             "publicLink":"https://static.cninfo.com.cn/finalpage/2012-06-12/61124791.PDF#page=12"}
    if sample is not None:
        example["requiredField"]=sample["fields"][0][1]
    print(json.dumps({"q1_2012_listing_and_source":{"audited":len(targets),"availablePartitions":len(partitions),
            "counts":{f"{k}.{state}":n for (k,state),n in sorted(counts.items())},
            "raw_numeric_admission_reasons":dict(rejected_reasons),"officialPilot":example}}),flush=True)

if __name__=="__main__":
    main(Path(sys.argv[1]).resolve())
