"""Dashboard V3.3; snapshots, not live quotes. Verify redistribution rights."""
import argparse, copy, json, math, os, re, time
from datetime import datetime, timezone, timedelta
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd
import requests
import exchange_calendars as xc

OUT = Path('data.json')
NOW = pd.Timestamp.now(tz='UTC')
STAMP = NOW.isoformat()
OK, MIN = .98, .90
MARKETS = dict(zip(['KOSPI','KOSDAQ','NASDAQ Composite','NASDAQ 100','S&P 500','Dow Jones','Russell 2000','Nikkei 225','Hang Seng','EURO STOXX 50','USD/KRW','USD/JPY','EUR/USD','DXY','WTI 선물','Brent 선물','금 선물','은 선물','구리 선물','천연가스 선물','VIX'], '^KS11 ^KQ11 ^IXIC ^NDX ^GSPC ^DJI ^RUT ^N225 ^HSI ^STOXX50E KRW=X JPY=X EURUSD=X DX-Y.NYB CL=F BZ=F GC=F SI=F HG=F NG=F ^VIX'.split()))
US_SECTORS = dict(zip('기술 금융 에너지 헬스케어 산업재 경기소비재 필수소비재 유틸리티 소재 부동산 커뮤니케이션 반도체'.split(),'XLK XLF XLE XLV XLI XLY XLP XLU XLB XLRE XLC SOXX'.split()))
KR_SECTORS = {k:v.split() for k,v in {
'반도체':'005930.KS 000660.KS','2차전지':'373220.KS 006400.KS','자동차':'005380.KS 000270.KS','조선':'329180.KS 042660.KS','방산':'012450.KS 047810.KS','전력기기':'267260.KS 010120.KS','원자력':'034020.KS 052690.KS','바이오':'207940.KS 068270.KS','화학':'051910.KS 011170.KS','철강':'005490.KS 004020.KS','금융':'105560.KS 055550.KS','건설':'000720.KS 047040.KS','로봇':'277810.KQ 454910.KS','AI':'035420.KS 035720.KS','통신':'017670.KS 030200.KS'}.items()}
FRED = dict(zip(['미국 국채 2년','미국 국채 5년','미국 국채 10년','미국 국채 30년','미국 기준금리 하단','미국 기준금리 상단'],'DGS2 DGS5 DGS10 DGS30 DFEDTARL DFEDTARU'.split()))
INDEXES = {'S&P 500':('US',450,550),'NASDAQ 100':('US',90,120),'KOSPI 200':('KR',195,205),'KOSDAQ 150':('KR',145,155)}
US_ETF = {k:v.split() for k,v in {
'대표 지수':'SPY QQQ DIA IWM','기술주':'XLK VGT','반도체':'SOXX SMH','금융':'XLF KRE','에너지':'XLE XOP','헬스케어·바이오':'XLV XBI','산업재':'XLI','소재':'XLB','필수소비재':'XLP','경기소비재':'XLY','유틸리티':'XLU','통신서비스':'XLC','부동산':'XLRE VNQ','AI·로봇':'BOTZ ROBO','방산':'ITA XAR','원자력·우라늄':'URA URNM','친환경에너지':'ICLN TAN','2차전지':'LIT','금·은·구리':'GLD SLV COPX','농산물':'DBA','국채':'TLT IEF SHY','비트코인':'IBIT FBTC','신흥국·중국':'EEM FXI KWEB','레버리지':'TQQQ SOXL','인버스':'SQQQ SOXS'}.items()}
# Order: specific themes before broad ones. Name-based classification, not holdings audit.
KR_RULES = [('레버리지','레버리지'),('인버스','인버스'),('AI 반도체','AI.*반도체|반도체.*AI|HBM'),('반도체 장비','반도체.*장비|반도체.*소부장'),('반도체','반도체'),('배터리 소재','2차전지.*소재|배터리.*소재'),('2차전지','2차전지|배터리'),('전기차','전기차'),('조선 기자재','조선.*기자재'),('조선','조선'),('우주항공','우주|항공'),('방산','방산'),('전력기기','전력기기|전력설비'),('전력인프라','전력.*인프라|전력망'),('원자력','원자력|원전'),('자율주행','자율주행'),('자동차','자동차'),('바이오','바이오'),('헬스케어','헬스케어'),('금융고배당','금융.*배당|은행.*배당'),('은행','은행'),('증권','증권'),('보험','보험'),('화학','화학'),('철강','철강'),('화장품','화장품'),('음식료','음식료|푸드'),('엔터테인먼트','엔터|미디어'),('로봇','로봇'),('AI','AI|인공지능'),('고배당','고배당'),('국고채30년','국고채.*30년|국채.*30년'),('국고채10년','국고채.*10년|국채.*10년'),('국고채3년','국고채.*3년|국채.*3년'),('금','금현물|골드|금선물'),('은','은선물|실버'),('구리','구리'),('원유','원유'),('코스닥150','코스닥150'),('코스피200',r'\b200\b|코스피200')]
KEYS = 'market macro sectors_us sectors_kr stocks universe universe_updated_at universe_sources rsi_summary sector_rsi rsi_history rsi_coverage status fear_greed bitcoin etfs etf_universe etf_meta quality'.split()

def num(x):
    try:
        y=float(x); return y if math.isfinite(y) else None
    except (TypeError,ValueError): return None

def ratio(a,b):
    a,b=num(a),num(b)
    return (a/b-1)*100 if a is not None and b is not None and b!=0 else None

def clean(s):
    return pd.to_numeric(s,errors='coerce').replace([float('inf'),-float('inf')],float('nan')).dropna().sort_index()

def pct(s,n): return ratio(s.iloc[-1],s.iloc[-1-n]) if len(s)>n else None

def ytd(s):
    old=s[s.index.year<s.index[-1].year]
    return ratio(s.iloc[-1],old.iloc[-1]) if len(old) else None

def hist(s,n=370): return [{'date':str(t),'value':float(v)} for t,v in clean(s).tail(n).items()]

def wilder(s,n=14):
    s=clean(s); out=pd.Series(float('nan'),index=s.index)
    if len(s)<=n: return out
    d=s.diff().iloc[1:]; g=d.clip(lower=0); l=-d.clip(upper=0)
    a,b=g.iloc[:n].mean(),l.iloc[:n].mean()
    for i in range(n,len(s)):
        if i>n: a=(a*(n-1)+g.iloc[i-1])/n; b=(b*(n-1)+l.iloc[i-1])/n
        out.iloc[i]=50 if a==b==0 else 100 if b==0 else 100-100/(1+a/b)
    return out

def retry(fn,n=2):
    for i in range(n):
        try: return fn()
        except Exception:
            if i==n-1: raise
            time.sleep(2**i*2)

def err(e): return type(e).__name__+': '+str(e)[:180]
def stale(old,e): return {**(old or {}),'stale':True,'error':str(e),'attempted_at':STAMP}
def enabled(k,default=True): return os.getenv(k,str(default)).lower()=='true'
def age(s):
    try:
        v=(NOW-pd.Timestamp(s)).total_seconds()/86400; return v if math.isfinite(v) else 999
    except Exception: return 999

def cal(c): return xc.get_calendar('XNYS' if c=='US' else 'XKRX')
def session(c,now=None):
    t=pd.Timestamp(now if now is not None else NOW); a=cal(c)
    local=t.tz_convert('America/New_York' if c=='US' else 'Asia/Seoul')
    d=a.date_to_session(str(local.date()),direction='previous')
    if t<a.session_close(d)+pd.Timedelta(minutes=20): d=a.previous_session(d)
    return str(d.date())

def is_open(c):
    a=cal(c); t=NOW.floor('min')
    return bool(a.is_open_on_minute(t))

def frame(f):
    f=f.copy(); f.index=pd.DatetimeIndex(f.index).tz_localize(None).normalize()
    return f[~f.index.duplicated(keep='last')].sort_index()

def download(tickers,period='2y',adjust=False):
    import yfinance as yf
    out,errors={},{}; ts=sorted(set(tickers))
    def batch(group):
        raw=yf.download(group,period=period,interval='1d',auto_adjust=adjust,actions=False,group_by='ticker',threads=3,progress=False,timeout=25)
        if raw is None or raw.empty: raise ValueError('empty response')
        for t in group:
            try:
                f=(raw[t] if t in raw.columns.get_level_values(0) else raw.xs(t,axis=1,level=1)) if isinstance(raw.columns,pd.MultiIndex) else raw
                if not isinstance(raw.columns,pd.MultiIndex) and len(group)!=1: raise ValueError('ambiguous ticker')
                if clean(f['Close']).empty: raise ValueError('no close')
                out[t]=frame(f); errors.pop(t,None)
            except Exception as e: errors[t]=err(e)
    for i in range(0,len(ts),25):
        group=ts[i:i+25]
        try: retry(lambda:batch(group))
        except Exception as e: errors.update({t:err(e) for t in group})
        time.sleep(.3)
    # Bound retry traffic during a provider-wide outage.
    for t in [x for x in ts if x not in out][:20]:
        try: batch([t])
        except Exception as e: errors[t]=err(e)
        time.sleep(.6)
    return out,errors

def summary(s,rate=False):
    s=clean(s)
    if len(s)<2: raise ValueError('insufficient price data')
    return dict(value=float(s.iloc[-1]),change=float(s.iloc[-1]-s.iloc[-2]),change_pct=None if rate else pct(s,1),change_bp=float((s.iloc[-1]-s.iloc[-2])*100) if rate else None,return_5d=None if rate else pct(s,5),return_20d=None if rate else pct(s,20),ytd=None if rate else ytd(s),date=str(s.index[-1].date()),history=hist(s),rate=rate,stale=False,updated_at=STAMP,last_success=STAMP)

def analyze(meta,f,day,etf=False):
    f=frame(f).loc[:day]
    if etf and not {'Adj Close','Close','Volume'}.issubset(f.columns): raise ValueError('ETF adjusted price or volume missing')
    s=clean(f['Adj Close'] if 'Adj Close' in f else f['Close']); s=s[s>0]
    if len(s)<30: raise ValueError('RSI 계산에 필요한 가격 데이터 부족')
    if str(s.index[-1].date())!=day: raise ValueError('확정 거래일 종가 누락')
    f=f.reindex(s.index); raw=clean(f['Close']); v=clean(f['Volume']) if 'Volume' in f else pd.Series(dtype=float)
    if len(v) and v.index[-1]==s.index[-1] and v.iloc[-1]<=0: raise ValueError('거래량 0 / 거래정지 가능성')
    r=wilder(s).dropna(); a,b=float(r.iloc[-1]),float(r.iloc[-2]); row={**meta,**summary(s)}
    if meta.get('country') in ('US','KR'):
        prev=str(cal(meta['country']).previous_session(day).date())
        if str(r.index[-2].date())!=prev: b=None
    row.update(rsi=a,previous_rsi=b,rsi_change=a-b if b is not None else None,previous_close=float(s.iloc[-2]),rsi_history=hist(r,90),observations=len(s),source='Yahoo Finance / yfinance',price_basis='배당·분할 조정종가',return_60d=pct(s,60),volume=num(v.get(s.index[-1])),volume_ratio=None,turnover=None,turnover_ratio=None,high52_gap=None,low52_gap=None)
    for n in (20,60,200):
        m=num(s.tail(n).mean()) if len(s)>=n else None
        row.update({f'ma{n}':m,f'ma{n}_gap':ratio(s.iloc[-1],m)})
    if len(s)>=252:
        factor=f['Adj Close']/f['Close'] if 'Adj Close' in f else 1
        for col,key,fn in [('High','high52_gap','max'),('Low','low52_gap','min')]:
            if col in f:
                z=clean((f[col]*factor).tail(252))
                if len(z)>=240: row[key]=ratio(s.iloc[-1],getattr(z,fn)())
    if len(v.tail(21))==21 and v.index[-1]==s.index[-1]:
        m=v.iloc[-21:-1].mean(); row['volume_ratio']=num(v.iloc[-1]/m) if m>0 else None
    if 'Adj Close' in f and 'Volume' in f:
        tv=(f['Close']*f['Volume']).tail(21); row['value']=num(raw.get(s.index[-1])) if etf else float(s.iloc[-1]); row['adjusted_close']=float(s.iloc[-1]); row['turnover']=num(tv.iloc[-1]); row['turnover_basis']='추정: 비조정 종가 × 거래량'
        if etf and (row['value'] is None or row['value']<=0 or row['turnover'] is None): raise ValueError('ETF raw price/volume missing')
        if len(tv)==21 and tv.notna().all() and tv.iloc[:-1].mean()>0: row['turnover_ratio']=num(tv.iloc[-1]/tv.iloc[:-1].mean())
    return row

def get(url,params=None):
    def req():
        r=requests.get(url,params=params,headers={'User-Agent':'Mozilla/5.0 MarketDashboard/3.3','Referer':'https://www.cnn.com/markets/fear-and-greed'},timeout=30); r.raise_for_status(); return r
    return retry(req)

def universe(data,c,day):
    old={t:m for t,m in data['universe'].items() if (m.get('country') or m.get('market'))==c}
    def valid(u): return all(lo<=sum(k in m.get('index_memberships',m.get('markets',[])) for m in u.values())<=hi for k,(country,lo,hi) in INDEXES.items() if c==country)
    if valid(old) and age(data['universe_updated_at'].get(c))<6: return old
    try:
        out={}; sources={}
        if c=='US':
            urls={'S&P 500':['https://en.wikipedia.org/wiki/List_of_S%26P_500_companies','https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv'],'NASDAQ 100':['https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies','https://raw.githubusercontent.com/Gary-Strauss/NASDAQ100_Constituents/master/data/nasdaq100_constituents.csv']}
            for k,links in urls.items():
                for url in links:
                    try:
                        txt=get(url).text; tables=[pd.read_csv(StringIO(txt))] if url.endswith('.csv') else pd.read_html(StringIO(txt)); found={}
                        for f in tables:
                            f.columns=[' '.join(map(str,x)) if isinstance(x,tuple) else str(x) for x in f.columns]
                            def col(*names): return next((x for x in f.columns if x.lower() in names),None)
                            t=col('ticker','symbol'); n=col('company','security','name','company name'); sec=col('gics sector','sector','icb industry'); ind=col('gics sub-industry','icb subsector','industry')
                            if not t or not n: continue
                            for _,r in f.iterrows():
                                ticker=re.sub(r'\[.*?\]','',str(r[t])).strip().upper().replace('.','-')
                                if re.fullmatch(r'[A-Z][A-Z0-9-]{0,12}',ticker): found[ticker]={'ticker':ticker,'name':str(r[n]),'sector':str(r[sec]) if sec and pd.notna(r[sec]) else '미분류','industry':str(r[ind]) if ind and pd.notna(r[ind]) else '', 'sector_type':'GICS' if sec and sec.lower().startswith('gics') else 'ICB' if sec and sec.lower().startswith('icb') else '출처 분류'}
                            if INDEXES[k][1]<=len(found)<=INDEXES[k][2]: break
                            found={}
                        if not found: raise ValueError('constituent count invalid')
                        break
                    except Exception as e: print(k,err(e)); found={}
                if not found: raise ValueError(k+' universe unavailable')
                sources[k]={'source':url,'retrieved_at':STAMP,'count':len(found),'fallback':url!=links[0]}
                for t,m in found.items():
                    if t not in out: out[t]={**m,'country':c,'market':c,'index_memberships':[]}
                    out[t]['index_memberships'].append(k)
        else:
            from pykrx import stock
            for k,code,suffix in [('KOSPI 200','1028','.KS'),('KOSDAQ 150','2203','.KQ')]:
                codes=retry(lambda:stock.get_index_portfolio_deposit_file(code,date=day.replace('-','')))
                sources[k]={'source':'pykrx/KRX '+code,'retrieved_at':STAMP,'count':len(set(codes))}
                for code in set(codes):
                    t=str(code).zfill(6)+suffix; themes=[k for k,v in KR_SECTORS.items() if t in v]
                    try: name=stock.get_market_ticker_name(code)
                    except Exception: name=code
                    out.setdefault(t,dict(ticker=t,name=name,country=c,market=c,sector=themes[0] if themes else '미분류',sector_type='자체 테마 표본',index_memberships=[]))['index_memberships'].append(k)
        if not valid(out): raise ValueError('constituent count invalid')
        for m in out.values(): m['markets']=m['index_memberships'][:]
        data['universe_updated_at'][c]=STAMP; data['universe_sources'].update(sources)
        return out
    except Exception as e:
        data['status'][c+' universe']=err(e)+' / previous universe'; print(c,err(e))
        if valid(old) and age(data['universe_updated_at'].get(c))<14: return old
        raise

def valid(row,day=None): return not row.get('stale') and isinstance(row.get('rsi'),(int,float)) and num(row.get('rsi')) is not None and 0<=row['rsi']<=100 and (day is None or row.get('date')==day)

def coverage(rows,day):
    rows=list(rows); n=len(rows); good=sum(valid(r,day) for r in rows); excluded=sum(bool(r.get('excluded')) and not valid(r,day) for r in rows); failed=n-good-excluded
    rate=good/(n-excluded) if n>excluded else 0
    return dict(total=n,success=good,failed=failed,excluded=excluded,rate=rate,state='ok' if rate>=OK else 'partial' if rate>=MIN else 'failed',date=day,attempted_at=STAMP)

def statistics(rows,day):
    a=[r['rsi'] for r in rows if valid(r,day)]; n=len(a)
    return dict(total=len(rows),valid=n,failed=len(rows)-n,average_rsi=sum(a)/n if n else None,median_rsi=num(pd.Series(a,dtype=float).median()),oversold=sum(x<=30 for x in a),overbought=sum(x>=70 for x in a),oversold_pct=100*sum(x<=30 for x in a)/n if n else None,overbought_pct=100*sum(x>=70 for x in a)/n if n else None,date=day)

def collect_stocks(d,c,day):
    u=universe(d,c,day); old=d['stocks']; pending=[t for t in u if not valid(old.get(t,{}),day)]; fs,es=download(pending,adjust=False) if pending else ({},{})
    rows={}
    for t,m in u.items():
        if t not in pending: rows[t]={**old[t],**m}; continue
        try: rows[t]=analyze(m,fs[t],day)
        except Exception as e: rows[t]=stale({**old.get(t,{}),**m},es.get(t,err(e)))
    for key,part in [('stocks',rows),('universe',u)]:
        d[key]={**{t:r for t,r in d[key].items() if (r.get('country') or r.get('market'))!=c},**part}
    cov=coverage(rows.values(),day); cov['index_counts']={k:sum(k in m.get('index_memberships',[]) for m in u.values()) for k,(country,_,__) in INDEXES.items() if country==c}; cov['universe_source']={k:d['universe_sources'].get(k) for k in cov['index_counts']}; cov['universe_ok']=age(d['universe_updated_at'].get(c))<6
    d['rsi_coverage'].setdefault('countries',{})[c]=cov
    for k in cov['index_counts']:
        d['rsi_summary'][k]=statistics([r for r in rows.values() if k in r.get('index_memberships',[])],day)
        a=[r['rsi'] for r in rows.values() if k in r.get('index_memberships',[]) and valid(r,day)]
        if a:
            p=dict(date=day,oversold_pct=100*sum(x<=30 for x in a)/len(a),overbought_pct=100*sum(x>=70 for x in a)/len(a),average_rsi=sum(a)/len(a)); d['rsi_history'][k]=([x for x in d['rsi_history'].get(k,[]) if x['date']!=day]+[p])[-90:]
    groups={}
    for r in rows.values(): groups.setdefault(r.get('sector','미분류'),[]).append(r)
    d['sector_rsi'][c]={k:statistics(v,day) for k,v in groups.items()}
    print(c,'RSI',cov['success'],'/',cov['total']); return cov

def kr_etfs(day):
    from pykrx import stock
    a=cal('KR'); sessions=a.sessions_in_range(str(pd.Timestamp(day)-pd.Timedelta(days=15))[:10],day)[-5:]
    codes=set(retry(lambda:stock.get_etf_ticker_list(day.replace('-','')))); volumes=[]
    for s in sessions:
        try: volumes.append(stock.get_etf_ohlcv_by_ticker(s.strftime('%Y%m%d'))['거래대금'])
        except Exception: pass
    if not codes or not volumes: raise ValueError('KRX ETF listing/turnover unavailable')
    tv=pd.concat(volumes,axis=1).mean(axis=1); groups={}
    for code in tv.sort_values(ascending=False).index:
        if code not in codes or not re.fullmatch(r'\d{6}',str(code)) or tv[code]<=0: continue
        name=stock.get_etf_ticker_name(code)
        if not name: continue
        theme=next((k for k,p in KR_RULES if re.search(p,name,re.I)),None)
        if not theme or re.search('커버드콜|채권혼합|혼합형',name): continue
        # Exclude foreign equity from domestic thematic groups; not a holdings verification.
        if theme not in ('금','은','구리','원유') and re.search('미국|중국|일본|글로벌|나스닥|S&P|인도|유럽|해외',name,re.I): continue
        group=groups.setdefault(theme,[]); brand=name.split()[0]
        if len(group)>=2 or any(x['brand']==brand for x in group): continue
        group.append(dict(ticker=str(code)+'.KS',code=str(code),name=name,brand=brand,country='KR',theme=theme,kind=theme if theme in ('레버리지','인버스') else '일반',representative=not group,selection_turnover=num(tv[code]),selection_days=len(volumes)))
    result={m['ticker']:m for g in groups.values() for m in g}
    if len(result)<20: raise ValueError('KR ETF universe too small')
    return result

def etf_universe(d,c,day):
    if c=='US': return {t:dict(ticker=t,name=t,country=c,theme=k,kind=k if k in ('레버리지','인버스') else '일반',representative=i==0) for k,ts in US_ETF.items() for i,t in enumerate(ts)}
    old=d['etf_universe'].get(c,{})
    if old and age(d['etf_meta'].get(c))<6: return old
    try:
        u=kr_etfs(day); d['etf_meta'][c]=STAMP; return u
    except Exception as e:
        d['status']['KR ETF universe']=err(e)
        if old and age(d['etf_meta'].get(c))<14: return old
        raise

def verify_etf(t,m,prior):
    if prior.get('verified') and age(prior.get('verified_at'))<7: return {k:prior[k] for k in ('verified','verified_at','name') if k in prior}
    import yfinance as yf
    q=yf.Ticker(t); q.history(period='5d',timeout=20,raise_errors=True); info=q.get_history_metadata()
    if info.get('symbol')!=t or info.get('instrumentType')!='ETF': raise ValueError('Yahoo ETF symbol/type not verified')
    name=m['name'] if m['country']=='KR' else info.get('longName') or info.get('shortName') or t
    return dict(verified=True,verified_at=STAMP,name=name)

def collect_etfs(d,c,day,quotes=True):
    u=etf_universe(d,c,day); old=d['etfs'].get(c,{}); d['etf_universe'][c]=u
    pending=[t for t in u if not valid(old.get(t,{}),day) or not old.get(t,{}).get('verified') or age(old.get(t,{}).get('verified_at'))>=7]
    fs,es=download(pending) if pending else ({},{}); rows={}
    for t,m in u.items():
        if t not in pending: rows[t]={**old[t],**m,'name':old[t]['name']}; continue
        try:
            f=fs[t]; v=verify_etf(t,m,old.get(t,{})); rows[t]=analyze({**m,**v},f,day,True)
            rows[t].update(quote=num(clean(f['Close']).iloc[-1]),quote_date=str(clean(f['Close']).index[-1].date()),quote_error=None)
            if not quotes and old.get(t,{}).get('quote_date','')>rows[t]['quote_date']:
                rows[t].update({k:old[t].get(k) for k in ('quote','quote_date','quote_error')})
        except Exception as e: rows[t]=stale({**old.get(t,{}),**m},es.get(t,err(e)))
    if quotes and is_open(c):
        qs,qe=download([t for t in rows if t not in pending],period='5d')
        for t,f in qs.items():
            s=clean(f['Close']); rows[t].update(quote=float(s.iloc[-1]),quote_date=str(s.index[-1].date()),quote_error=None)
        for t,e in qe.items(): rows[t]['quote_error']=e
    benchmark='SPY' if c=='US' else next((t for t,m in u.items() if m['theme']=='코스피200' and m['kind']=='일반'),None)
    b=rows.get(benchmark,{})
    for r in rows.values():
        r['benchmark']=benchmark; r['excess']={k:r[k]-b[k] if valid(r,day) and valid(b,day) and num(r.get(k)) is not None and num(b.get(k)) is not None else None for k in ('change_pct','return_5d','return_20d','return_60d','ytd')}
    d['etfs'][c]=rows; return coverage(rows.values(),day)

def market(d):
    maps={'market':MARKETS,'sectors_us':US_SECTORS}; ts=set(MARKETS.values())|set(US_SECTORS.values())|{t for v in KR_SECTORS.values() for t in v}
    full=not d['market'] or d.get('market_full_day')!=str(NOW.date()); fs,es=download(ts,period='2y' if full else '5d',adjust=True)
    def item(t,old):
        s=clean(fs[t]['Close']); prior=pd.Series({pd.Timestamp(p['date']):p['value'] for p in old.get('history',[])},dtype=float)
        s=pd.concat([prior,s]); s=s[~s.index.duplicated(keep='last')].sort_index()
        country='KR' if t.endswith(('.KS','.KQ')) or t in ('^KS11','^KQ11') else 'US' if t in set(US_SECTORS.values())|{'^IXIC','^NDX','^GSPC','^DJI','^RUT','^VIX'} else None
        if (NOW.date()-s.index[-1].date()).days>5 or (country and str(s.index[-1].date())<session(country)): raise ValueError('old market quote')
        return {**summary(s),'ticker':t,'source':'Yahoo Finance','quality':'최신 일봉 스냅샷 / 장중 미확정 가능'}
    for group,m in maps.items():
        for k,t in m.items():
            try: d[group][k]=item(t,d[group].get(k,{}))
            except Exception as e: d[group][k]=stale(d[group].get(k),es.get(t,err(e)))
    for k,ts in KR_SECTORS.items():
        try:
            old={x['ticker']:x for x in d['sectors_kr'].get(k,{}).get('members',[])}; rows=[item(t,old.get(t,{})) for t in ts]
            if len({r['date'] for r in rows})!=1: raise ValueError('sample date mismatch')
            v=sum(r['change_pct'] for r in rows)/len(rows); d['sectors_kr'][k]=dict(value=v,change_pct=v,members=rows,date=rows[0]['date'],source='자체 테마 표본 / 동일가중',unit='%',stale=False,last_success=STAMP)
        except Exception as e: d['sectors_kr'][k]=stale(d['sectors_kr'].get(k),err(e))
    if full and sum(not r.get('stale') for r in d['market'].values())>=MIN*len(MARKETS): d['market_full_day']=str(NOW.date())
    for group,m in {**maps,'sectors_kr':KR_SECTORS}.items():
        n=len(m); good=sum(not d[group].get(k,{'stale':True}).get('stale') for k in m); d['quality'][group]=dict(total=n,success=good,failed=n-good,excluded=0,rate=good/n,state='ok' if good/n>=OK else 'partial' if good/n>=MIN else 'failed',attempted_at=STAMP)

def macro(d):
    if not enabled('ALLOW_FRED',False): d['status']['FRED']='비활성 / 이용 권한 확인 필요'; return
    for k,code in FRED.items():
        try:
            f=pd.read_csv(StringIO(get('https://fred.stlouisfed.org/graph/fredgraph.csv',{'id':code}).text)); s=pd.Series(f[code].values,index=pd.to_datetime(f.iloc[:,0])); d['macro'][k]={**summary(s,True),'source':'FRED '+code}
        except Exception as e: d['macro'][k]=stale(d['macro'].get(k),err(e))

def cnn(d):
    try:
        if not enabled('ALLOW_CNN'): raise ValueError('CNN disabled')
        url='https://production.dataviz.cnn.io/index/fearandgreed/graphdata'; p=get(url).json(); a=p['fear_and_greed']; v=num(a['score'])
        if v is None or not 0<=v<=100 or age(a.get('timestamp'))>7: raise ValueError('invalid or old CNN score')
        d['fear_greed']={**{k:a.get(k) for k in ('rating','previous_close','previous_1_week','previous_1_month','previous_1_year')},'value':v,'date':str(a.get('timestamp','')),'source':url,'history':[dict(date=str(pd.to_datetime(x['x'],unit='ms',utc=True).date()),value=float(x['y'])) for x in p.get('fear_and_greed_historical',{}).get('data',[])[-365:] if num(x.get('y')) is not None],'stale':False,'last_success':STAMP,'status':'정상'}
    except Exception as e: d['fear_greed']=stale(d['fear_greed'],err(e))

def exact_return(s,hours):
    target=s.index[-1]-pd.Timedelta(hours=hours)
    return ratio(s.iloc[-1],s.get(target))

def btc(d):
    import yfinance as yf
    try:
        q=yf.Ticker('BTC-USD'); h=retry(lambda:q.history(period='60d',interval='1h',auto_adjust=False,timeout=25,raise_errors=True)); s=clean(h['Close']); s.index=pd.DatetimeIndex(s.index).tz_convert('UTC')+pd.Timedelta(hours=1); s=s[s.index<=NOW]
        if len(s)<2 or NOW-s.index[-1]>pd.Timedelta(hours=3): raise ValueError('BTC hourly data missing or stale')
        day=str((NOW-pd.Timedelta(days=1)).date()); old=d['bitcoin']; daily=old.get('daily',[])
        if not daily or old.get('rsi_date')!=day:
            f=retry(lambda:q.history(period='2y',interval='1d',auto_adjust=False,timeout=25,raise_errors=True)); f.index=pd.DatetimeIndex(f.index).tz_convert('UTC'); f=frame(f).loc[:day]; close=clean(f['Close']); r=wilder(close).dropna()
            if len(r)<2 or str(close.index[-1].date())!=day: raise ValueError('BTC UTC daily close missing')
            year=f.loc[str(NOW.date()-timedelta(days=364)):day]; high=num(year['High'].max()) if len(year)>=360 else None; low=num(year['Low'].min()) if len(year)>=360 else None
            prev=close[close.index.year<NOW.year]; old={**old,'daily':hist(close,370),'rsi':float(r.iloc[-1]),'rsi_date':day,'daily_close':float(close.iloc[-1]),'high52':high,'low52':low,'ytd_base':num(prev.iloc[-1]) if len(prev) else None}
        fx=d['market'].get('USD/KRW',{}); rate=num(fx.get('value')) if not fx.get('stale') and age(fx.get('last_success'))<2 else None; price=float(s.iloc[-1]); d['bitcoin']={**old,'value':price,'krw':price*rate if rate else None,'fx_date':fx.get('date'),'return_24h':exact_return(s,24),'return_7d':exact_return(s,168),'return_30d':exact_return(s,720),'ytd':ratio(price,old.get('ytd_base')),'high52_gap':ratio(price,old.get('high52')),'hourly':hist(s,745),'date':s.index[-1].isoformat(),'source':'Yahoo Finance BTC-USD / completed hourly close','stale':False,'last_success':STAMP,'updated_at':STAMP}
    except Exception as e: d['bitcoin']=stale(d['bitcoin'],err(e))

def init(old):
    d=copy.deepcopy(old)
    for k in KEYS:
        if k not in d: d[k]={}
        if not isinstance(d[k],dict): raise ValueError('invalid legacy key '+k)
    return d

def validate(d,old=None,mode='all'):
    assert d['version']=='3.3' and all(isinstance(d[k],dict) for k in KEYS)
    json.dumps(d,allow_nan=False)
    for group in [d['stocks'],*d['etfs'].values()]:
        for t,r in group.items():
            assert t==r.get('ticker',t)
            if r.get('rsi') is not None: assert 0<=r['rsi']<=100
            if r.get('value') is not None: assert r['value']>0
    for x in [*d['quality'].values(),*d['rsi_coverage'].get('countries',{}).values()]:
        if 'total' in x: assert x['total']==x['success']+x['failed']+x.get('excluded',0)
    if old:
        keys=('stocks','universe','rsi_history','rsi_coverage') if mode=='price' else ('market','macro','sectors_us','sectors_kr','bitcoin','fear_greed') if mode=='rsi' else ()
        for k in keys:
            if k in old: assert d[k]==old[k], 'partial update lost '+k

def run(mode):
    old=json.loads(OUT.read_text()) if OUT.exists() else {}; d=init(old); d.update(version='3.3',updated_at=STAMP); days={c:session(c) for c in ('US','KR')}; d['expected_sessions']=days; critical=[]
    if mode in ('all','price','auto'):
        market(d); macro(d); cnn(d); btc(d)
        for k in ('market','sectors_us','sectors_kr'):
            if d['quality'][k]['rate']<MIN: critical.append(k)
        if d['bitcoin'].get('stale') or d['bitcoin'].get('return_24h') is None: critical.append('BTC')
        if d['fear_greed'].get('stale') and enabled('ALLOW_CNN'): critical.append('CNN')
    for c,day in days.items():
        if mode in ('all','rsi') or (mode=='auto' and (d['rsi_coverage'].get('countries',{}).get(c,{}).get('date')!=day or d['rsi_coverage'].get('countries',{}).get(c,{}).get('rate',0)<OK or age(d['universe_updated_at'].get(c))>=6)):
            try:
                cov=collect_stocks(d,c,day)
                if cov['rate']<MIN: critical.append(c+' RSI')
            except Exception as e: critical.append(c+' RSI '+err(e))
        try:
            cov=collect_etfs(d,c,day,mode!='rsi'); d['quality'][c+' ETF']=cov
            if cov['rate']<MIN: critical.append(c+' ETF')
        except Exception as e: critical.append(c+' ETF '+err(e))
    if mode!='price':
        cs=d['rsi_coverage'].get('countries',{}); totals={k:sum(x.get(k,0) for x in cs.values()) for k in ('total','success','failed','excluded')}; d['rsi_coverage'].update(totals,sessions=days,state='ok' if all(x.get('state')=='ok' for x in cs.values()) and len(cs)==2 else 'partial')
    if mode in ('price','rsi') and old.get('version')!='3.3': critical.append('first run must be all')
    d['status']['ECOS']='미연동'; d['status']['run_mode']=mode
    validate(d,old,mode)
    report={'critical':critical,'quality':d['quality'],'rsi':d['rsi_coverage'],'errors':{k:{t:r.get('error') for t,r in rows.items() if r.get('stale')} for k,rows in [('stocks',d['stocks']),*d['etfs'].items()]},'status':d['status']}
    Path('diagnostics.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)); print(json.dumps(report,ensure_ascii=False))
    if critical: raise SystemExit('DEPLOY BLOCKED: '+', '.join(critical))
    tmp=OUT.with_suffix('.tmp'); tmp.write_text(json.dumps(d,ensure_ascii=False,allow_nan=False,separators=(',',':'))); os.replace(tmp,OUT)

def self_test():
    assert wilder(pd.Series(range(30))).iloc[-1]==100
    assert wilder(pd.Series(range(30,0,-1))).iloc[-1]==0
    assert wilder(pd.Series([1]*30)).iloc[-1]==50
    seed=[44.34,44.09,44.15,43.61,44.33,44.83,45.10,45.42,45.84,46.08,45.89,46.03,45.61,46.28,46.28]
    assert abs(wilder(pd.Series(seed)).iloc[-1]-70.464135)<.001
    i=pd.bdate_range('2024-01-01',periods=300); s=pd.Series(range(100,400),index=i,dtype=float); f=pd.DataFrame({'Close':s,'Adj Close':s,'High':s+1,'Low':s-1,'Volume':1000}); day=str(i[-1].date()); r=analyze({'ticker':'TEST'},f,day,True)
    for n,k in [(1,'change_pct'),(5,'return_5d'),(20,'return_20d'),(60,'return_60d')]: assert abs(r[k]-ratio(399,399-n))<1e-9
    assert abs(r['turnover_ratio']-399/388.5)<1e-9 and abs(r['high52_gap']-ratio(399,400))<1e-9
    assert abs(r['ytd']-ratio(399,s[s.index.year<2025].iloc[-1]))<1e-9
    h=pd.Series(range(1,26),index=pd.date_range('2024-01-01',periods=25,freq='h',tz='UTC')); assert exact_return(h,24)==2400 and exact_return(h.iloc[1:],24) is None
    assert analyze({'ticker':'TEST'},f, str(i[-2].date()),True)['value']==398
    try: analyze({},f.iloc[:10],day,True); raise AssertionError('short data accepted')
    except ValueError: pass
    assert session('US',pd.Timestamp('2024-07-04T20:00Z'))=='2024-07-03'
    assert coverage([r,stale(r,'test')],day)['success']==1
    d=init({'stocks':{'TEST':r}}); d['version']='3.3'; validate(d,{'stocks':{'TEST':r}},'price')
    assert len(set(t for ts in US_ETF.values() for t in ts))==sum(map(len,US_ETF.values()))
    print('PASS: RSI, returns, YTD, turnover, drawdown, BTC timestamp, session, missing data, merge, ETF uniqueness')

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--mode',choices=['all','price','rsi','auto'],default='all'); p.add_argument('--self-test',action='store_true'); p.add_argument('--validate',action='store_true'); a=p.parse_args()
    if a.self_test: self_test()
    elif a.validate: validate(json.loads(OUT.read_text()))
    else: run(a.mode)
