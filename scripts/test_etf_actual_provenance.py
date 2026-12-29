"""Verify actual source-to-pack samples using only the authenticated existing archive.
Print counts/date ranges/errors, never source price rows or model credentials."""
import json, sqlite3, sys, math
import pandas as pd
import numpy as np
from collections import Counter
def raw_series(db, market, t, cal, T):
    if market=='A':
        q=db.execute("SELECT d,close,factor FROM daily WHERE m='A' AND t=? ORDER BY d",(t,))
        p={pd.Timestamp(d):float(c)*float(f) for d,c,f in q if c and f and c>0 and f>0}
    else:
        local={pd.Timestamp(d):float(v) for d,v in db.execute("SELECT d,adj_close FROM daily WHERE t=? AND adj_close>0",(t,))}
        p=local.copy()
        sh_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='author_sharadar_daily'").fetchone()
        if sh_exists:
            for d,v,a in db.execute("SELECT d,relative_price,anchor_d FROM author_sharadar_daily WHERE t=?",(t,)):
                a=pd.Timestamp(a)
                if a in local and v>0:p[pd.Timestamp(d)]=float(v)*local[a]
    return pd.Series(p,dtype=float).sort_index().reindex(cal).loc[:T]
def a(db,pack):
    codes=['512890.SH','510300.SH','510210.SH','159915.SZ']
    for cat in ['债券','黄金','A股行业主题','海外股票','港股股票','其他商品']:
        option=next((t for t,x in sorted(pack['etfs'].items()) if x['category']==cat and x.get('prices') and x.get('metrics')),None)
        if option:codes.append(option)
    codes=list(dict.fromkeys(codes))
    cal=pd.DatetimeIndex(pd.to_datetime(pack['days']))
    T=pd.Timestamp(pack['asof']);assert cal[-1]==T
    maxerr=0; comparisons=0
    for t in codes:
        x=pack['etfs'][t];p=raw_series(db,'A',t,cal,T)
        good=np.flatnonzero(p.notna().to_numpy())
        assert len(good), "sample missing"
        start=int(good[0])
        for k in range(start+1,len(p)):
            if not math.isfinite(p.iloc[k]):start=k+1
            elif math.isfinite(p.iloc[k-1]) and abs(float(p.iloc[k]/p.iloc[k-1])-1)>.35:start=k
        assert start==x['s0'], "actual continuous tail mismatch"
        z=p.iloc[start:]/p.iloc[start]
        assert len(z)==len(x['prices']) and z.notna().all(), "pack price length or gaps"
        err=float(np.max(np.abs(z.to_numpy()-np.array(x['prices']))))
        maxerr=max(maxerr,err);comparisons+=len(z)
        assert err<5.01e-10,"pack normalized price mismatch"
    kinds=Counter(x['category'] for x in pack['etfs'].values())
    money=[x for x in pack['etfs'].values() if x['category']=='货币']
    assert all(not x['metrics'] and not x['prices'] for x in money),"money must remain catalog-only"
    new_tail=[x for x in pack['etfs'].values() if x.get('prices') and len(x['prices'])<21]
    print(json.dumps({'market':'A','asof':pack['asof'],'sampleProducts':len(codes),'referenceProducts':4,'normalizedPriceComparisons':comparisons,'maxAbsoluteError':maxerr,'moneyCatalogOnly':len(money),'shortTailCount':len(new_tail),'classificationCounts':kinds},ensure_ascii=False))
def us(db,pack):
    source_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='author_sharadar_daily'").fetchone()
    assert source_exists,"primary archive metadata not available"
    calset={pd.Timestamp(d) for d, in db.execute("SELECT d FROM daily WHERE t='SPY' AND adj_close>0")}
    anchor_set=calset.copy()
    calset.update(pd.Timestamp(d) for d,a in db.execute("SELECT d,anchor_d FROM author_sharadar_daily WHERE t='SPY' AND relative_price>0") if pd.Timestamp(a) in anchor_set)
    T=pd.Timestamp(pack['asof']);cal=pd.DatetimeIndex(sorted(d for d in calset if d<=T));assert cal[-1]==T
    p=raw_series(db,'US','BIL',cal,T);w=p.ffill(limit=5).resample('W-FRI').last().loc[:T+pd.Timedelta(days=6)];r=w.pct_change(fill_method=None)
    assert list(w.index.strftime('%Y-%m-%d'))==pack['weeks'],"weekly labels mismatch"
    assert np.allclose(r.fillna(0).to_numpy(),np.array(pack['rfw']),rtol=0,atol=5.01e-7),"BIL cash series mismatch"
    missing=r[r.isna()];windows={str(n):int(r.loc[T-pd.DateOffset(years=n):].isna().sum()) for n in [3,5,10]}
    codes=['SPY','AGG']
    for cat in ['债券','美国股票','国际股票','商品','加密货币','杠杆与反向','行业主题','多资产']:
        option=next((t for t,x in sorted(pack['etfs'].items()) if x['category']==cat and x.get('metrics')),None)
        if option:codes.append(option)
    # one sample in every category represented, rather than assume names
    for cat in sorted(set(x['category'] for x in pack['etfs'].values())):
        option=next(t for t,x in sorted(pack['etfs'].items()) if x['category']==cat and x.get('metrics'))
        codes.append(option)
    codes=list(dict.fromkeys(t for t in codes if t in pack['etfs']))
    comparisons=0;maxerr=0
    for t in codes:
        x=pack['etfs'][t];p=raw_series(db,'US',t,cal,T)
        w=p.ffill(limit=5).resample('W-FRI').last().loc[:T+pd.Timedelta(days=6)]
        z=w.iloc[x['s0']:x['s0']+len(x['s'])].ffill()
        assert z.notna().all() and len(z)==len(x['s']),"weekly sample mismatch"
        expected=np.array([float(format(v,'.6g')) for v in z/z.iloc[0]*100])
        err=float(np.max(np.abs(expected-np.array(x['s']))));maxerr=max(maxerr,err);comparisons+=len(z)
        assert err<1e-8,"weekly normalized price mismatch"
        amount=db.execute("SELECT AVG(amount) FROM author_turnover WHERE t=? AND d>?",(t,(T-pd.Timedelta(days=91)).strftime('%Y-%m-%d'))).fetchone()[0]
        assert round(float(amount)/1e6,2)==x['liquidity'],"stored source turnover mean mismatch"
    print(json.dumps({'market':'US','asof':pack['asof'],'sampleProducts':len(codes),'weeklyPriceComparisons':comparisons,'maxAbsoluteError':maxerr,'cashFallbackWeeksAll':len(missing),'cashFallbackWindows':windows,'missingStart':str(missing.index[0].date()) if len(missing) else None,'missingEnd':str(missing.index[-1].date()) if len(missing) else None,'cashSeriesVerified':True,'liquiditySamplesVerified':len(codes)},ensure_ascii=False))
if __name__=='__main__':
    market,path=sys.argv[1:]
    with sqlite3.connect(f'file:{path}?mode=ro',uri=True) as db:
        pack=json.loads(db.execute('SELECT payload FROM author_etf_snapshot WHERE market=?',(market,)).fetchone()[0])
        (a if market=='A' else us)(db,pack)
