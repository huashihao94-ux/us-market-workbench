"""Size-combo guide v1_20261221: ranking and daily account core.
Inputs are point-in-time observations, not present-day reconstructed membership.
No old V2 dynamic weights or exposure controls are used.
"""
from collections import Counter
import numpy as np
import pandas as pd

def score(s, higher=True):
    return s.rank(method="average", ascending=higher, pct=True)*100

def pools(universe):
    """Rank before eligibility checks. universe contains last positive caps and active listings."""
    u=universe.loc[universe.code.str.endswith((".SH",".SZ")) & universe.MC.gt(0)].copy()
    u=u.sort_values(["MC","code"]).reset_index(drop=True)
    n=len(u); r=np.arange(1,n+1)
    return u.loc[(r>(n+50)//100)&(r<=n//2)].copy(),u.loc[(r>n-50)&(r>n//2)].copy()

def fundamental_rank(changes):
    """Inputs are eligible PIT all-market peers (including BSE), no ST or excluded finance sectors."""
    cols=["revenue_change","gross_margin_change","roe_change"]
    peer=changes.dropna(subset=["industry",*cols]).copy()
    if peer.empty:
        raise ValueError("No valid fundamental cross-section")
    peers=[]
    for _,g in peer.groupby("industry"):
        if len(g)<2:continue
        g=g.copy()
        g["momentum"]=score(pd.concat([score(g[k]) for k in cols],axis=1).mean(axis=1))
        peers.append(g[["code","momentum"]])
    if not peers:raise ValueError("No valid peer groups")
    return pd.concat(peers,ignore_index=True).set_index("code").momentum

def small_scores(base, momentum):
    """base passed non-dividend small-pool eligibility. D=missing excludes after initial ranks."""
    a=base.dropna(subset=["value","quality","volatility"]).copy()
    a["value_score"]=score(a.value);a["quality_score"]=score(a.quality)
    a["vol_score"]=score(a.volatility,False)
    a=a.dropna(subset=["dividend"]).copy()
    a["dividend_score"]=score(a.dividend)
    a["momentum_score"]=a.code.map(momentum).fillna(50)
    a["score"]=a[["value_score","quality_score","vol_score","dividend_score","momentum_score"]].mean(axis=1)
    return a

def downside_beta(x,y):
    a=pd.concat([x.rename("x"),y.rename("y")],axis=1).dropna()
    a=a.loc[a.x.lt(0)]
    if len(a)<60 or a.x.var(ddof=1)<=0:return np.nan
    return a.x.cov(a.y)/a.x.var(ddof=1)

def large_scores(base):
    a=base.dropna(subset=["beta","price_momentum","dividend"]).copy()
    a["score"]=(score(a.beta,False)+score(a.price_momentum)+score(a.dividend))/3
    return a

def choose(small,large=None):
    count=Counter(); picked=[]
    groups=[(small,20)] if large is None else [(small,20),(large,10)]
    for g,n in groups:
        names=[]
        for r in g.sort_values(["score","code"],ascending=[False,True]).itertuples():
            industry=r.industry if pd.notna(r.industry) else "__unclassified__"
            if count[industry]>=3:continue
            count[industry]+=1;names.append(r.code)
            if len(names)==n:break
        if len(names)!=n:raise ValueError("Insufficient eligible companies under industry cap")
        picked.extend(names)
    return tuple(picked)

class Account:
    """Cash and marked holdings; monthly target, daily pending fills."""
    fee=.001
    def __init__(self):
        self.cash=1.;self.h={};self.buy={};self.sell={};self.nav=1.
    def reset(self,names):
        n=len(names)
        if n not in (20,30) or len(set(names))!=n:raise ValueError("Wrong target roster")
        universe=set(self.h)|set(names); weight={c:1/n for c in names}
        a=v=self.cash+sum(self.h.values())
        for _ in range(5):a=v-self.fee*sum(abs(weight.get(c,0)*a-self.h.get(c,0)) for c in universe)
        dif={c:weight.get(c,0)*a-self.h.get(c,0) for c in universe}
        self.buy={c:x for c,x in dif.items() if x>0};self.sell={c:-x for c,x in dif.items() if x<0}
    def step(self,date,returns,can_buy,can_sell,delist=(),names=None):
        prev=self.nav
        for c in delist:
            self.h.pop(c,None);self.buy.pop(c,None);self.sell.pop(c,None)
        if names is not None:self.reset(names)
        reserve=sum(self.buy.values())*1.10*1.001
        for book in (self.h,self.buy,self.sell):
            for c in list(book):
                r=returns.get(c,np.nan); gross=1+(r if np.isfinite(r) else 0.)
                if gross<0:raise ValueError("Invalid gross return")
                book[c]*=gross
        for c in list(self.sell):
            if not can_sell.get(c,False):continue
            amount=min(self.sell[c],self.h.get(c,0.))
            self.cash+=amount*.999;self.h[c]=self.h.get(c,0.)-amount;self.sell[c]-=amount
        ratio=min(1,self.cash/reserve) if reserve>0 else 0
        # A common allocation ratio, then actual cash validation. Never silently finance purchases.
        fills={c:x*ratio for c,x in self.buy.items() if can_buy.get(c,False)}
        charge=sum(fills.values())*1.001
        if charge>self.cash+1e-12:raise ValueError("Insufficient cash under guide allocation rule")
        for c,amount in fills.items():
            self.h[c]=self.h.get(c,0.)+amount;self.buy[c]-=amount
        self.cash-=charge
        self.h={c:x for c,x in self.h.items() if x>1e-14}
        self.buy={c:x for c,x in self.buy.items() if x>1e-14}
        self.sell={c:x for c,x in self.sell.items() if x>1e-14 and c in self.h}
        self.nav=self.cash+sum(self.h.values())
        return dict(date=date,nav=self.nav,daily_return=self.nav/prev-1,stock_weight=sum(self.h.values())/self.nav)

def metrics(rows):
    f=pd.DataFrame(rows);r=f.daily_return.to_numpy()
    dates=pd.to_datetime(f.date,format="%Y%m%d")
    years=((dates.iloc[-1]-dates.iloc[0]).days+1)/365.2425
    nav=f.nav.to_numpy();peaks=np.maximum.accumulate(np.r_[1.,nav])[1:]
    return {"annualized_return":nav[-1]**(1/years)-1,"max_drawdown":float(np.min(nav/peaks-1)),
            "sharpe":float(np.mean(r)/np.std(r,ddof=1)*np.sqrt(252)),"sessions":len(f),"end_nav":nav[-1]}
