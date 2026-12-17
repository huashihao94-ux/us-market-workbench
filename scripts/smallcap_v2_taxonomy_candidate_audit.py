"""Count additional historical taxonomy candidates; never change accepted data."""
import json, sqlite3, sys
from pathlib import Path
from collections import Counter
from smallcap_v2_bulk_collect import restore, encrypt
CROSSWALK = {"source_sha256":"45f1d3e1cf324bd150ba4beaa22157c6893dbd797d096abf2c56e59e1f29de6e","codes":["220201","220202","220203","220204","220305","220307","220308","220309","220311","220313","220401","220403","220404","220405","220501","220503","220602","220603","350102","350104","350105","350106","350205","350206","450201","450301","450302","450303","450401","630101"]}
def main(root):
    restore(root/"candidates"/"evidence.enc",root/"source.sqlite")
    restore(root/"overlay"/"industry-overlay.enc",root/"verified.sqlite")
    with sqlite3.connect(root/"verified.sqlite") as db:
        verified={(c,d) for c,d in db.execute("SELECT code,signal FROM verified")}
    counts=Counter()
    years=Counter()
    with sqlite3.connect(root/"source.sqlite") as src, sqlite3.connect(root/"taxonomy.sqlite") as dst:
        dst.execute("CREATE TABLE candidates(code TEXT,signal TEXT,detail TEXT,payload TEXT,PRIMARY KEY(code,signal))")
        for c,d,detail,status,payload in src.execute("SELECT code,signal,industry,status,payload FROM evidence"):
            if (c,d) in verified:continue
            counts["unaccepted"]+=1
            if status!="uniqueDatedSourceUpdatedBySignalCandidate":
                counts["missing_point_in_time_evidence"]+=1
                continue
            obj=json.loads(payload)
            eff=obj.get("sourceEffective")
            updates=obj.get("sourceUpdates",[])
            if not (eff and eff<=d and any(u and u<=d for u in updates)):
                counts["invalid_source_dates"]+=1
                continue
            if "20140101"<=eff<"20210730" and d>="20140101" and detail in CROSSWALK["codes"]:
                counts["exact_code_crosswalk_candidates"]+=1
                years[d[:4]]+=1
                dst.execute("INSERT INTO candidates VALUES(?,?,?,?)",(c,d,detail,payload))
            else:counts["other_dated_candidates"]+=1
    encrypt(root/"taxonomy.sqlite",root/"taxonomy-candidates.enc")
    summary={"counts":dict(counts),"candidate_years":dict(years),"crosswalk_source_sha256":CROSSWALK["source_sha256"],"formal":False,"additional_accepted":0,"notes":"Candidate only: confirm historical taxonomy policy, security identity and original membership before accepting."}
    (root/"taxonomy-summary.json").write_text(json.dumps(summary,indent=2))
    print(json.dumps(summary),flush=True)
if __name__=="__main__":main(Path(sys.argv[1]))
