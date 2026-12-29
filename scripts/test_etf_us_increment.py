"""Test the production incremental merge function without vendor calls."""
import ast,math
from pathlib import Path
tree=ast.parse(Path(__file__).with_name("etf_us_history_collect.py").read_text())
ns={"math":math}
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ("positive","merge_increment")]
exec(compile(ast.Module(body=nodes,type_ignores=[]),"<production-increment>","exec"),ns)
merge=ns["merge_increment"]
old={"2026-01-01":(100,1000,100),"2026-01-02":(102,1020,102),"2026-01-03":(104,1040,104)}
raw={"2026-01-02":(102,None),"2026-01-03":(104,1040),"2026-01-04":(105,1050)}
adj={d:c*.5 for d,(c,_) in raw.items()}
m=merge(old,raw,adj,"2026-01-02")
assert m["2026-01-01"]==(100,1000,50)
assert m["2026-01-02"]==(102,1020,51)
assert len(m)==4
assert merge(old,raw,{**adj,"2026-01-02":52},"2026-01-02") is None
assert merge(old,{**raw,"2026-01-02":(103,1020)},adj,"2026-01-02") is None
assert merge(old,{"2026-01-03":raw["2026-01-03"]},{"2026-01-03":52},"2026-01-02") is None
assert merge(old,raw,adj,"2026-01-04") is None
assert len(merge({},raw,adj,"2016-01-01"))==3
print("PASS: incremental overlap, cash-distribution rebase, turnover preservation, unsafe overlap rejection, new ETF")
