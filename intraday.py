"""V3.4 additive intraday snapshots; never modifies confirmed analysis."""
import json, os, math
from pathlib import Path
import pandas as pd
import update as u
OUT=Path('quotes.json')
US=set(u.US_SECTORS.values())|{'^IXIC','^NDX','^GSPC','^DJI','^RUT','^VIX'}|{t for ts in u.US_ETF.values() for t in ts}
KR={'^KS11','^KQ11'}|{t for ts in u.KR_SECTORS.values() for t in ts}|{'069500.KS','102110.KS','122630.KS','114800.KS','252710.KS'}

def country(t): return 'US' if t in US else 'KR' if t in KR else None

def window(t,now):
    c=country(t)
    if c:
        a=u.cal(c); day=now.tz_convert('America/New_York' if c=='US' else 'Asia/Seoul').date()
        if not a.is_session(str(day)): return False
        return a.session_open(str(day))<=now<=a.session_close(str(day))+pd.Timedelta(minutes=25)
    return t=='BTC-USD' or now.weekday()<5 or (now.weekday()==6 and now.hour>=22)

def snapshot(f,t,now):
    s=u.clean(f['Close']); idx=pd.DatetimeIndex(s.index)
    if idx.tz is None: raise ValueError('missing source timezone')
    s.index=idx.tz_convert('UTC')+pd.Timedelta(minutes=5); s=s[(s.index<=now)&(s>0)]
    if s.empty or now-s.index[-1]>pd.Timedelta(minutes=45): raise ValueError('missing/really delayed completed bar')
    price=float(s.iloc[-1]); c=country(t); base=None; basis=None
    if t=='BTC-USD':
        base=u.num(s.get(s.index[-1]-pd.Timedelta(hours=24))); basis='24h'
    elif c:
        a=u.cal(c); local=s.index[-1].tz_convert('America/New_York' if c=='US' else 'Asia/Seoul'); day=str(local.date())
        if a.is_session(day):
            prev=a.previous_session(day); base=u.num(s.get(a.session_close(prev))); basis='previous regular close'
            if s.index[-1]>a.session_close(day) or s.index[-1]<=a.session_open(day): raise ValueError('outside regular session')
    return dict(value=price,price_at=s.index[-1].isoformat(),collected_at=now.isoformat(),change_pct=u.ratio(price,base),basis=basis,source='Yahoo Finance / completed 5m bar',stale=False)

def run():
    if os.getenv('PUBLIC_DATA_ALLOWED')!='true': raise SystemExit('Publication permission required')
    import yfinance as yf
    now=pd.Timestamp.now(tz='UTC'); old=json.loads(OUT.read_text()) if OUT.exists() else {}; rows=old.get('quotes',{}); targets=sorted(set(u.MARKETS.values())|US|KR|{'BTC-USD'}); due=[t for t in targets if window(t,now) and (not rows.get(t) or (now-pd.Timestamp(rows[t].get('attempted_at',rows[t].get('collected_at','2000-01-01T00:00Z')))).total_seconds()>= 540)]; success=0
    for i in range(0,len(due),20):
        group=due[i:i+20]
        try: raw=yf.download(group,period='5d',interval='5m',auto_adjust=False,prepost=False,threads=3,group_by='ticker',progress=False,timeout=15)
        except Exception: raw=pd.DataFrame()
        for t in group:
            try:
                f=raw[t] if isinstance(raw.columns,pd.MultiIndex) else raw if len(group)==1 else pd.DataFrame(); r=snapshot(f,t,now)
                if rows.get(t,{}).get('price_at','')>r['price_at']: raise ValueError('older quote')
                rows[t]=r; success+=1
            except Exception as e: rows[t]={**rows.get(t,{}),'stale':True,'error':u.err(e)}
            rows[t]['attempted_at']=now.isoformat()
    if due:
        tmp=OUT.with_suffix('.tmp'); tmp.write_text(json.dumps({'version':'3.4','updated_at':now.isoformat(),'quotes':rows},ensure_ascii=False,allow_nan=False)); os.replace(tmp,OUT)
    print(f'Intraday: {success}/{len(due)} successful; confirmed data unchanged')

if __name__=='__main__': run()
