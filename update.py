"""Global Market Dashboard data update (Python 3.11+).

Data are end-of-day snapshots, not real-time quotes. Public website use may
require separate rights from upstream data providers; check their terms.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd
import requests

OUTPUT = Path('data.json')
NOW = datetime.now(timezone.utc)
USER_AGENT = 'GlobalMarketDashboard/3.0 (personal educational market research)'
INDEX_COUNTRY = {'S&P 500': 'US', 'NASDAQ 100': 'US', 'KOSPI 200': 'KR', 'KOSDAQ 150': 'KR'}
INDEX_EXPECTED = {'S&P 500': (450, 550), 'NASDAQ 100': (90, 120),
                  'KOSPI 200': (195, 205), 'KOSDAQ 150': (145, 155)}
US_URLS = {
    'S&P 500': [
        'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies',
        'https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv',
    ],
    'NASDAQ 100': [
        'https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies',
        'https://raw.githubusercontent.com/Gary-Strauss/NASDAQ100_Constituents/master/data/nasdaq100_constituents.csv',
    ],
}
MARKETS = {
    'KOSPI': '^KS11', 'KOSDAQ': '^KQ11',
    'NASDAQ Composite': '^IXIC', 'NASDAQ 100': '^NDX',
    'S&P 500': '^GSPC', 'Dow Jones': '^DJI',
    'Russell 2000': '^RUT', 'Nikkei 225': '^N225',
    'Hang Seng': '^HSI', 'EURO STOXX 50': '^STOXX50E',
    'USD/KRW': 'KRW=X', 'USD/JPY': 'JPY=X',
    'EUR/USD': 'EURUSD=X', 'DXY': 'DX-Y.NYB',
    'WTI 선물': 'CL=F', 'Brent 선물': 'BZ=F',
    '금 선물': 'GC=F', '은 선물': 'SI=F',
    '구리 선물': 'HG=F', '천연가스 선물': 'NG=F',
    'VIX': '^VIX',
}
US_SECTORS = {
    '기술': 'XLK', '금융': 'XLF', '에너지': 'XLE',
    '헬스케어': 'XLV', '산업재': 'XLI', '경기소비재': 'XLY',
    '필수소비재': 'XLP', '유틸리티': 'XLU', '소재': 'XLB',
    '부동산': 'XLRE', '커뮤니케이션': 'XLC', '반도체': 'SOXX',
}
KR_SECTORS = {
    '반도체': ['005930.KS', '000660.KS'],
    '2차전지': ['373220.KS', '006400.KS'],
    '자동차': ['005380.KS', '000270.KS'],
    '조선': ['329180.KS', '042660.KS'],
    '방산': ['012450.KS', '047810.KS'],
    '전력기기': ['267260.KS', '010120.KS'],
    '원자력': ['034020.KS', '052690.KS'],
    '바이오': ['207940.KS', '068270.KS'],
    '화학': ['051910.KS', '011170.KS'],
    '철강': ['005490.KS', '004020.KS'],
    '금융': ['105560.KS', '055550.KS'],
    '건설': ['000720.KS', '047040.KS'],
    '로봇': ['277810.KQ', '454910.KS'],
    'AI': ['035420.KS', '035720.KS'],
    '통신': ['017670.KS', '030200.KS'],
}
FRED_SERIES = {
    '미국 국채 2년': 'DGS2', '미국 국채 5년': 'DGS5',
    '미국 국채 10년': 'DGS10', '미국 국채 30년': 'DGS30',
    '미국 기준금리 하단': 'DFEDTARL', '미국 기준금리 상단': 'DFEDTARU',
}

def enabled(name: str, default=True):
    return os.getenv(name, 'true' if default else 'false').strip().lower() in {'1', 'true', 'yes', 'on'}

def retry(fn, attempts=3, pause=1.5):
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(pause * (2 ** i))

def reason(exc):
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f'HTTP {exc.response.status_code}'
    if isinstance(exc, requests.RequestException):
        return f'네트워크 오류: {type(exc).__name__}'
    return f'{type(exc).__name__}: {str(exc)[:170]}'

def finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

def clean(series):
    s = pd.to_numeric(series, errors='coerce').replace([float('inf'), -float('inf')], float('nan'))
    s = s.dropna().sort_index()
    return s.loc[~s.index.duplicated(keep='last')]

def wilder_rsi(series, period=14):
    """Wilder's original arithmetic seed, then recursive smoothing."""
    s = clean(series).astype(float)
    out = pd.Series(float('nan'), index=s.index)
    if len(s) <= period:
        return out
    diffs = s.diff()
    gains, losses = diffs.clip(lower=0), -diffs.clip(upper=0)
    gain = gains.iloc[1:period + 1].mean()
    loss = losses.iloc[1:period + 1].mean()
    def ratio(g, l):
        if g == 0 and l == 0:
            return 50.0
        if l == 0:
            return 100.0
        if g == 0:
            return 0.0
        return 100.0 - 100.0 / (1.0 + g / l)
    out.iloc[period] = ratio(gain, loss)
    for i in range(period + 1, len(s)):
        gain = (gain * (period - 1) + gains.iloc[i]) / period
        loss = (loss * (period - 1) + losses.iloc[i]) / period
        out.iloc[i] = ratio(gain, loss)
    return out

def classify(r, prev, low=30, high=70):
    if not finite(r) or not finite(prev):
        return []
    signals = []
    if prev > low >= r: signals.append('신규 과매도')
    if prev <= low < r: signals.append('과매도 탈출')
    if prev < high <= r: signals.append('신규 과매수')
    if prev >= high > r: signals.append('과매수 탈출')
    if r <= low and r < prev: signals.append('과매도 심화')
    if r <= low and r > prev: signals.append('과매도 회복 중')
    if r >= high and r > prev: signals.append('과매수 심화')
    if r >= high and r < prev: signals.append('과매수 완화')
    return signals

def pct(s, n):
    return float((s.iloc[-1] / s.iloc[-1-n] - 1) * 100) if len(s) > n and s.iloc[-1-n] else None

def hist(s, limit=252):
    return [{'date': str(pd.Timestamp(d).date()), 'value': round(float(v), 5)}
            for d, v in s.dropna().tail(limit).items()]

def summary(series, rate=False):
    s = clean(series)
    if len(s) < 2: raise ValueError('데이터 2개 미만')
    prev_year = s[s.index.year < s.index[-1].year]
    return {
        'value': float(s.iloc[-1]), 'change': float(s.iloc[-1] - s.iloc[-2]),
        'change_pct': None if rate else pct(s, 1),
        'change_bp': float((s.iloc[-1] - s.iloc[-2]) * 100) if rate else None,
        'return_5d': None if rate else pct(s, 5),
        'return_20d': None if rate else pct(s, 20),
        'ytd': None if rate or len(prev_year) == 0 or not prev_year.iloc[-1] else
               float((s.iloc[-1] / prev_year.iloc[-1] - 1) * 100),
        'date': str(pd.Timestamp(s.index[-1]).date()), 'history': hist(s),
        'rate': rate, 'stale': False,
    }

def completed_session(country, now=None):
    """Last session whose closing bell has already passed (no provisional RSI)."""
    now = pd.Timestamp(now or datetime.now(timezone.utc)).tz_convert('UTC')
    tz = ZoneInfo('America/New_York' if country == 'US' else 'Asia/Seoul')
    cal = xcals.get_calendar('XNYS' if country == 'US' else 'XKRX')
    day = pd.Timestamp(now.tz_convert(tz).date())
    session = cal.date_to_session(day, direction='previous')
    if now < cal.session_close(session):
        session = cal.previous_session(session)
    return session.date()

def normal_ticker(v):
    ticker = re.sub(r'\[.*?\]', '', str(v)).strip().upper().replace('.', '-')
    return ticker if re.fullmatch(r'[A-Z][A-Z0-9-]{0,12}', ticker) else ''

def get_html(url):
    def attempt():
        r = requests.get(url, headers={'User-Agent': USER_AGENT}, timeout=35)
        r.raise_for_status()
        return r.text
    return retry(attempt)

def flatten_columns(frame):
    frame = frame.copy()
    frame.columns = [' '.join(map(str, c)) if isinstance(c, tuple) else str(c)
                     for c in frame.columns]
    return frame

def choose_column(columns, candidates):
    for target in candidates:
        for c in columns:
            name = re.sub(r'\s+', ' ', str(c)).strip().lower()
            if name == target.lower() or name.endswith(' ' + target.lower()):
                return c
    return None

def us_constituents():
    """Read two independently maintained universes, with a CSV mirror fallback."""
    out, counts, evidence = {}, {}, {}
    for index, urls in US_URLS.items():
        found = None
        last_error = None
        for url in urls:
            try:
                content = get_html(url)
                tables = ([pd.read_csv(StringIO(content))] if url.endswith('.csv')
                          else pd.read_html(StringIO(content)))
                for raw in tables:
                    table = flatten_columns(raw)
                    sym = choose_column(table.columns, ['Symbol', 'Ticker', 'Ticker symbol'])
                    nm = choose_column(table.columns, ['Security', 'Company', 'Company Name'])
                    if sym and nm and len(table) >= INDEX_EXPECTED[index][0]:
                        found = (table, sym, nm, url)
                        break
                if found is not None:
                    break
                last_error = ValueError('구성 종목 표 또는 필수 열 없음')
            except Exception as exc:
                last_error = exc
        if found is None:
            raise ValueError(f'{index} 구성 종목 수집 실패: {reason(last_error)}')
        table, symbol_col, name_col, url = found
        sector_col = choose_column(table.columns, ['GICS Sector', 'GICS_Sector', 'ICB Industry', 'Sector'])
        industry_col = choose_column(table.columns, ['GICS Sub-Industry', 'GICS_Sub_Industry', 'ICB Subsector', 'Industry'])
        ex_col = choose_column(table.columns, ['Exchange'])
        source_sector_type = 'GICS' if index == 'S&P 500' else 'ICB/제3자 분류 (GICS와 구분)'
        distinct = set()
        for _, record in table.iterrows():
            ticker = normal_ticker(record[symbol_col])
            if not ticker: continue
            distinct.add(ticker)
            sector = str(record[sector_col]).strip() if sector_col else '미분류'
            industry = str(record[industry_col]).strip() if industry_col else ''
            name = str(record[name_col]).strip()
            exchange = (str(record[ex_col]).strip() if ex_col else
                        'NASDAQ' if index == 'NASDAQ 100' else '미확인')
            if ticker not in out:
                out[ticker] = {
                    'ticker': ticker, 'name': name, 'market': 'US', 'country': 'US',
                    'sector': sector, 'industry': industry, 'sector_type': source_sector_type,
                    'exchange': exchange, 'index_memberships': [], 'markets': [],
                }
            row = out[ticker]
            row['index_memberships'].append(index)
            row['markets'].append(index)
            if index == 'S&P 500':
                row.update(sector=sector, industry=industry, sector_type='GICS', exchange=exchange)
        counts[index] = len(distinct)
        low, high = INDEX_EXPECTED[index]
        if not low <= counts[index] <= high:
            raise ValueError(f'{index}: 비정상 구성 종목 수 {counts[index]}')
        evidence[index] = {'source': url, 'retrieved_at': NOW.isoformat(),
                           'count': counts[index], 'fallback': url != urls[0],
                           'source_updated_at': None if url != urls[0] else '게시 페이지 기준 (개별 수정일 미확인)'}
    return out, counts, evidence

def kr_constituents():
    from pykrx import stock
    session = completed_session('KR')
    date = pd.Timestamp(session).strftime('%Y%m%d')
    codes = {'KOSPI 200': ('1028', '.KS'), 'KOSDAQ 150': ('2203', '.KQ')}
    out, counts, evidence = {}, {}, {}
    for index, (code, suffix) in codes.items():
        values = retry(lambda: stock.get_index_portfolio_deposit_file(code, date=date))
        tickers = sorted(set(str(x).zfill(6) for x in values))
        low, high = INDEX_EXPECTED[index]
        if not low <= len(tickers) <= high:
            raise ValueError(f'{index}: 비정상 구성 종목 수 {len(tickers)}')
        counts[index] = len(tickers)
        evidence[index] = {'source': f'pykrx/KRX {code}', 'retrieved_at': NOW.isoformat(),
                           'count': len(tickers), 'source_session': str(session)}
        for key in tickers:
            ticker = key + suffix
            try: name = stock.get_market_ticker_name(key) or key
            except Exception: name = key
            themes = [label for label, group in KR_SECTORS.items() if ticker in group]
            if ticker not in out:
                out[ticker] = {'ticker': ticker, 'name': name, 'market': 'KR', 'country': 'KR',
                               'sector': themes[0] if themes else '미분류',
                               'industry': '', 'sector_type': '자체 테마 표본', 'themes': themes,
                               'exchange': 'KOSPI' if suffix == '.KS' else 'KOSDAQ',
                               'index_memberships': [], 'markets': []}
            out[ticker]['index_memberships'].append(index)
            out[ticker]['markets'].append(index)
    return out, counts, evidence

def download_prices(tickers, batch_size=25):
    """Download in limited batches; retain per-symbol failures, not fake zeroes."""
    import yfinance as yf
    out, errors = {}, {}
    unique = sorted(set(tickers))
    for start in range(0, len(unique), batch_size):
        batch = unique[start:start + batch_size]
        try:
            raw = retry(lambda: yf.download(batch, period='2y', interval='1d',
                       auto_adjust=True, actions=False, group_by='ticker',
                       threads=3, progress=False, timeout=25), attempts=2)
            if raw is None or raw.empty:
                raise ValueError('빈 가격 응답')
            for ticker in batch:
                try:
                    if isinstance(raw.columns, pd.MultiIndex):
                        if ticker in raw.columns.get_level_values(0):
                            frame = raw[ticker].copy()
                        elif ticker in raw.columns.get_level_values(1):
                            frame = raw.xs(ticker, axis=1, level=1).copy()
                        else:
                            raise KeyError('Ticker column missing')
                    else:
                        if len(batch) != 1: raise ValueError('복수 종목 데이터 구분 실패')
                        frame = raw.copy()
                    if 'Close' not in frame:
                        raise KeyError('Close missing')
                    if clean(frame['Close']).empty: raise ValueError('종가 없음')
                    if getattr(frame.index, 'tz', None) is not None:
                        frame.index = frame.index.tz_localize(None)
                    out[ticker] = frame
                except Exception as exc:
                    errors[ticker] = reason(exc)
        except Exception as exc:
            for ticker in batch: errors[ticker] = reason(exc)
        if start + batch_size < len(unique):
            time.sleep(0.3)
    return out, errors

def analyze_stock(meta, frame, session):
    frame = frame.copy()
    frame.index = pd.DatetimeIndex(frame.index)
    if frame.index.tz is not None: frame.index = frame.index.tz_localize(None)
    frame = frame[frame.index.date <= session]
    close = clean(frame['Close']); close = close[close > 0]
    if len(close) < 30: raise ValueError('RSI 계산에 필요한 가격 데이터 부족')
    # EOD calendar: allow last price before target session only when explicitly stale.
    if close.index[-1].date() != session:
        raise ValueError(f'확정 거래일 {session} 종가 누락 (마지막 {close.index[-1].date()})')
    frame = frame.reindex(close.index)
    if 'Volume' in frame and pd.notna(frame['Volume'].iloc[-1]) and frame['Volume'].iloc[-1] == 0:
        raise ValueError('거래량 0 / 거래 정지 가능성')
    r = wilder_rsi(close).dropna()
    if len(r) < 2: raise ValueError('RSI 과거값 부족')
    value, previous = float(r.iloc[-1]), float(r.iloc[-2])
    row = dict(meta)
    row.update(value=float(close.iloc[-1]), previous_close=float(close.iloc[-2]),
               change_pct=pct(close, 1), return_5d=pct(close, 5),
               return_20d=pct(close, 20), rsi=value, previous_rsi=previous,
               rsi_change=value-previous, signals=classify(value, previous),
               date=str(session), history=hist(close, 252), rsi_history=hist(r, 90),
               observations=len(close), price_basis='Yahoo auto_adjust=True / 일봉 조정종가',
               quality='마지막 확정 거래일 기준', source='Yahoo Finance (yfinance)',
               updated_at=NOW.isoformat(), stale=False, error=None)
    for days in (20, 60, 200):
        mean = float(close.tail(days).mean()) if len(close) >= days else None
        row[f'ma{days}'] = mean
        row[f'ma{days}_gap'] = (value := (float(close.iloc[-1]) / mean - 1) * 100) if mean and mean > 0 else None
    for field, key, operation in [('High', 'high52_gap', 'max'), ('Low', 'low52_gap', 'min')]:
        row[key] = None
        if field in frame and len(close) >= 252:
            values = pd.to_numeric(frame[field].tail(252), errors='coerce').dropna()
            if len(values) >= 240:
                x = float(getattr(values, operation)())
                if x > 0: row[key] = (float(close.iloc[-1]) / x - 1) * 100
    row['volume'] = None
    row['volume_ratio'] = None
    if 'Volume' in frame:
        vol = pd.to_numeric(frame['Volume'], errors='coerce').tail(21)
        if len(vol) and pd.notna(vol.iloc[-1]): row['volume'] = float(vol.iloc[-1])
        if len(vol) == 21 and vol.notna().all() and (vol >= 0).all():
            mean = float(vol.iloc[:-1].mean())
            if mean > 0: row['volume_ratio'] = float(vol.iloc[-1]) / mean
    return row

def valid_rsi(row):
    return bool(row) and not row.get('stale', False) and finite(row.get('rsi')) and 0 <= row['rsi'] <= 100

def rsi_statistics(rows):
    valid = [x for x in rows if valid_rsi(x)]
    values = [x['rsi'] for x in valid]
    n = len(values)
    def pct_of(v): return v / n * 100 if n else None
    def mean(k):
        arr = [x.get(k) for x in valid if finite(x.get(k))]
        return sum(arr) / len(arr) if arr else None
    low = sum(x <= 30 for x in values); high = sum(x >= 70 for x in values)
    return {'total': len(rows), 'valid': n, 'failed': len(rows)-n,
            'coverage': n / len(rows) * 100 if rows else None,
            'oversold': low, 'overbought': high,
            'oversold_pct': pct_of(low), 'overbought_pct': pct_of(high),
            'extreme_oversold': sum(x <= 20 for x in values),
            'extreme_overbought': sum(x >= 80 for x in values),
            'extreme_oversold_pct': pct_of(sum(x <= 20 for x in values)),
            'extreme_overbought_pct': pct_of(sum(x >= 80 for x in values)),
            'neutral': sum(30 < x < 70 for x in values),
            'average_rsi': mean('rsi'), 'median_rsi': float(pd.Series(values).median()) if n else None,
            'average_change': mean('change_pct'), 'average_return_20d': mean('return_20d')}

def retain_stale(previous, failure):
    """Old values are visible as stale but excluded from current statistics."""
    return {**previous, 'stale': True, 'error': str(failure)[:250]}

def normalize_memberships(meta, country):
    row = dict(meta)
    memberships = []
    for field in ('index_memberships', 'markets', 'indices', 'index'):
        values = row.get(field) or []
        if isinstance(values, str): values = [values]
        if not isinstance(values, (list, tuple)): continue
        for value in values:
            key = re.sub(r'[^A-Z0-9]', '', str(value).upper())
            canonical = {'SP500': 'S&P 500', 'SANDP500': 'S&P 500',
                         'NASDAQ100': 'NASDAQ 100', 'NDX': 'NASDAQ 100',
                         'KOSPI200': 'KOSPI 200', 'KOSDAQ150': 'KOSDAQ 150'}.get(key)
            if canonical and INDEX_COUNTRY[canonical] == country and canonical not in memberships:
                memberships.append(canonical)
    row.update(market=country, country=country, index_memberships=memberships, markets=memberships.copy())
    return row

def country_universe(data, country):
    old = {t: normalize_memberships(meta, country) for t, meta in (data.get('universe') or {}).items()
           if isinstance(meta, dict) and (meta.get('market') or meta.get('country')) == country}
    cache_complete = bool(old) and all(row['index_memberships'] for row in old.values()) and all(
        INDEX_EXPECTED[k][0] <= sum(k in row['index_memberships'] for row in old.values()) <= INDEX_EXPECTED[k][1]
        for k, c in INDEX_COUNTRY.items() if c == country)
    ts = data.setdefault('universe_updated_at', {})
    evidence = data.setdefault('universe_sources', {})
    source_info = {k: v for k, v in evidence.items() if INDEX_COUNTRY.get(k) == country}
    newest = None
    try: newest = datetime.fromisoformat(ts[country].replace('Z', '+00:00'))
    except (KeyError, ValueError, TypeError): pass
    if cache_complete and newest and (NOW - newest).total_seconds() < 6 * 86400:
        is_primary = bool(source_info) and all(not v.get('fallback') for v in source_info.values())
        return old, is_primary, '기존 목록 캐시 사용 (6일 이내)' + (' / 예비 출처 사용' if not is_primary else ''), source_info
    try:
        result, counts, sources = us_constituents() if country == 'US' else kr_constituents()
        if not result: raise ValueError('구성 종목 빈 목록')
        ts[country] = NOW.isoformat()
        evidence.update(sources)
        primary = all(not v.get('fallback') for v in sources.values())
        return result, primary, ('신규 목록 수집 성공' if primary else
                                 '예비 출처 목록 사용 / 구성 종목 최신성 별도 확인 필요'), sources
    except Exception as exc:
        return old, False, f'구성 종목 수집 실패: {reason(exc)} / 이전 목록 {len(old)}개 사용', source_info

def collect_rsi(data):
    result = dict(data.get('stocks') or {})
    universe = {}
    summary_by_country = {}
    sessions = {}
    statuses = data['status']
    summaries = {}
    sector_summary = {}
    old_history = data.get('rsi_history', {}) or {}
    history = dict(old_history)
    flags = {'US': enabled('ALLOW_MEMBERS'), 'KR': enabled('ALLOW_KR_MEMBERS')}
    # Country permission/setting never suppresses the other country's attempt.
    for country in ('US', 'KR'):
        if not enabled('ALLOW_YAHOO') or not flags[country]:
            summary_by_country[country] = {'total': 0, 'success': 0, 'failed': 0,
                'state': 'disabled', 'reason': '필수 수집 옵션 비활성', 'date': None}
            statuses[country + ' RSI'] = '수집 비활성'; continue
        selected, refreshed, note, source_info = country_universe(data, country)
        statuses[country + ' 구성 종목'] = note
        universe.update(selected)
        if not selected:
            summary_by_country[country] = {'total': 0, 'success': 0, 'failed': 0,
                'state': 'failed', 'reason': note, 'date': None, 'universe_ok': False,
                'universe_source': source_info}
            statuses[country + ' RSI'] = '구성 종목 0개 / 분석 불가'; continue
        try:
            session = completed_session(country)
            sessions[country] = str(session)
        except Exception as exc:
            note = '거래소 달력 오류: ' + reason(exc)
            for ticker, meta in selected.items(): result[ticker] = retain_stale({**result.get(ticker, {}), **meta}, note)
            summary_by_country[country] = {'total': len(selected), 'success': 0,
                'failed': len(selected), 'state': 'failed', 'reason': note,
                'date': None, 'universe_ok': refreshed, 'universe_source': source_info}
            statuses[country + ' RSI'] = note; continue
        pending = []
        for ticker, meta in selected.items():
            prior = result.get(ticker, {})
            if prior.get('date') == str(session) and valid_rsi(prior):
                result[ticker] = {**prior, **meta}
            else:
                pending.append(ticker)
        prices, errors = download_prices(pending) if pending else ({}, {})
        for ticker in pending:
            meta = selected[ticker]
            try:
                if ticker not in prices:
                    raise ValueError(errors.get(ticker, '주가 수집 실패'))
                result[ticker] = analyze_stock(meta, prices[ticker], session)
            except Exception as exc:
                result[ticker] = retain_stale({**result.get(ticker, {}), **meta}, reason(exc))
        rows = [result[t] for t in selected]
        valid_count = sum(valid_rsi(row) for row in rows)
        state = ('failed' if valid_count == 0 else
                 'ok' if valid_count == len(selected) and refreshed else 'partial')
        reasons = [x.get('error') for x in rows if x.get('stale') and x.get('error')]
        summary_by_country[country] = {
            'total': len(selected), 'success': valid_count, 'failed': len(selected)-valid_count,
            'state': state, 'date': str(session), 'universe_ok': refreshed,
            'reason': note if not refreshed else (reasons[0] if reasons else ''),
            'universe_source': source_info,
            'index_counts': {key: len([t for t in selected.values() if key in t.get('index_memberships', [])])
                             for key in INDEX_COUNTRY if INDEX_COUNTRY[key] == country},
        }
        statuses[country + ' RSI'] = f'{valid_count}/{len(selected)} 분석 / {state}'
    # Every stock shown in current analysis must be a current constituent.
    result = {ticker: result[ticker] for ticker in universe if ticker in result}
    data['stocks'] = result
    data['universe'] = universe
    all_success = sum(x.get('success', 0) for x in summary_by_country.values())
    all_total = sum(x.get('total', 0) for x in summary_by_country.values())
    data['rsi_coverage'] = {
        'total': all_total, 'success': all_success, 'failed': all_total-all_success,
        'date': NOW.isoformat(), 'sessions': sessions,
        'countries': summary_by_country,
        'state': 'failed' if all_success == 0 else
                 'ok' if all(x.get('state') == 'ok' for x in summary_by_country.values()) else 'partial',
    }
    for index, country in INDEX_COUNTRY.items():
        members = [row for row in result.values() if index in row.get('index_memberships', [])]
        stat = rsi_statistics(members)
        stat['date'] = sessions.get(country)
        summaries[index] = stat
        if stat['valid']:
            point = {'date': str(sessions[country]), 'oversold_pct': stat['oversold_pct'],
                     'overbought_pct': stat['overbought_pct'], 'average_rsi': stat['average_rsi']}
            previous = [p for p in history.get(index, []) if p.get('date') != point['date']]
            history[index] = (previous + [point])[-90:]
    for country in ('US', 'KR'):
        groups = {}
        for row in result.values():
            if row.get('market') == country:
                groups.setdefault(row.get('sector') or '미분류', []).append(row)
        sector_summary[country] = {k: rsi_statistics(v) for k, v in groups.items()}
    data['rsi_summary'] = summaries
    data['sector_rsi'] = sector_summary
    data['rsi_history'] = history
    statuses['RSI'] = f"{data['rsi_coverage']['state']} / US: {summary_by_country['US']['state']} / KR: {summary_by_country['KR']['state']}"
    print('RSI by market:', json.dumps({k: {z: v.get(z) for z in ('total', 'success', 'failed', 'state', 'reason')}
                                        for k, v in summary_by_country.items()}, ensure_ascii=False))

def stale_copy(old, message):
    return {**old, 'stale': True, 'error': message} if isinstance(old, dict) else {'stale': True, 'error': message}

def collect_market(data):
    if not enabled('ALLOW_YAHOO'):
        data['status']['Yahoo Finance'] = '옵션 비활성'; return
    selected = set(MARKETS.values()) | set(US_SECTORS.values())
    for group in KR_SECTORS.values(): selected.update(group)
    prices, errors = download_prices(selected)
    total, success = len(MARKETS)+len(US_SECTORS), 0
    for dest, mapping in (('market', MARKETS), ('sectors_us', US_SECTORS)):
        for label, ticker in mapping.items():
            try:
                item = summary(prices[ticker]['Close'])
                item.update(source='Yahoo Finance', ticker=ticker,
                            quality='일봉 / 최신 확정시세 여부 개별 확인')
                data[dest][label] = item
                success += 1
            except Exception as exc:
                data[dest][label] = stale_copy(data[dest].get(label), errors.get(ticker, reason(exc)))
    for label, sample in KR_SECTORS.items():
        rows = []
        for ticker in sample:
            try: rows.append({'ticker': ticker, **summary(prices[ticker]['Close'])})
            except Exception: pass
        if len(rows) == len(sample) and len({row['date'] for row in rows}) == 1:
            average = sum(row['change_pct'] for row in rows)/len(rows)
            data['sectors_kr'][label] = {
                'value': average, 'change_pct': average, 'members': rows,
                'coverage': f'{len(rows)}/{len(sample)}', 'date': rows[0]['date'],
                'source': '자체 테마 표본 / 동일가중', 'unit': '%', 'stale': False,
            }
        else:
            data['sectors_kr'][label] = stale_copy(data['sectors_kr'].get(label), '표본 일부 누락 또는 기준일 불일치')
    data['status']['Yahoo Finance'] = f'경제지표 {success}/{total} 정상'

def collect_macro(data):
    if not enabled('ALLOW_FRED', default=False):
        data['status']['FRED'] = '비활성 (저작권/이용 약관 확인 후 ALLOW_FRED=true)'; return
    success = 0
    for name, code in FRED_SERIES.items():
        try:
            def request():
                response = requests.get('https://fred.stlouisfed.org/graph/fredgraph.csv',
                                        params={'id': code}, timeout=25,
                                        headers={'User-Agent': USER_AGENT})
                response.raise_for_status(); return response.text
            df = pd.read_csv(StringIO(retry(request)))
            series = clean(pd.Series(df.iloc[:, 1].values, index=pd.to_datetime(df.iloc[:, 0])))
            data['macro'][name] = {**summary(series, rate=True), 'source': 'FRED/' + code}
            success += 1
        except Exception as exc:
            data['macro'][name] = stale_copy(data['macro'].get(name), reason(exc))
    data['status']['FRED'] = f'{success}/{len(FRED_SERIES)} 정상'

def collect_cnn(previous):
    if not enabled('ALLOW_CNN'):
        return stale_copy(previous, 'CNN 데이터 수집 옵션 비활성')
    url = 'https://production.dataviz.cnn.io/index/fearandgreed/graphdata'
    try:
        def request():
            response = requests.get(url, headers={
                'User-Agent': 'Mozilla/5.0 (compatible; MarketDashboard/3.0)',
                'Referer': 'https://www.cnn.com/markets/fear-and-greed',
                'Accept': 'application/json'}, timeout=30)
            response.raise_for_status(); return response.json()
        payload = retry(request, attempts=2)
        source = payload.get('fear_and_greed', {})
        score = source.get('score')
        if not finite(score) or not 0 <= score <= 100:
            raise ValueError('CNN Fear & Greed 점수 오류')
        points = payload.get('fear_and_greed_historical', {}).get('data', [])
        history = []
        for p in points[-365:]:
            if not finite(p.get('y')): continue
            dt = p.get('x')
            if not finite(dt): continue
            history.append({'date': datetime.fromtimestamp(dt / 1000, tz=timezone.utc).strftime('%Y-%m-%d'),
                            'value': float(p['y'])})
        return {'value': float(score), 'rating': source.get('rating', ''),
                'previous_close': source.get('previous_close'),
                'previous_1_week': source.get('previous_1_week'),
                'previous_1_month': source.get('previous_1_month'),
                'previous_1_year': source.get('previous_1_year'),
                'date': str(source.get('timestamp', NOW.isoformat())),
                'history': history, 'status': 'CNN 데이터 정상', 'source': url, 'stale': False}
    except Exception as exc:
        fallback = stale_copy(previous, reason(exc))
        fallback['status'] = 'CNN 수집 실패 / 마지막 정상 데이터 참고'
        return fallback

def validate(obj):
    if isinstance(obj, dict):
        for v in obj.values(): validate(v)
    elif isinstance(obj, list):
        for v in obj: validate(v)
    elif isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError('JSON non-finite number')

def self_test():
    x = pd.Series(range(30))
    assert wilder_rsi(x).iloc[-1] == 100
    assert wilder_rsi(pd.Series(range(30, 0, -1))).iloc[-1] == 0
    assert wilder_rsi(pd.Series([10] * 30)).iloc[-1] == 50
    seed = [44.34,44.09,44.15,43.61,44.33,44.83,45.10,45.42,45.84,46.08,45.89,46.03,45.61,46.28,46.28]
    assert abs(wilder_rsi(pd.Series(seed)).iloc[-1] - 70.464135) < 0.001
    assert '신규 과매수' in classify(70, 69)
    assert '과매도 탈출' in classify(31, 30)
    rows = [{'rsi': 20}, {'rsi': 30}, {'rsi': 50}, {'rsi': 70}, {'rsi': 80},
            {'rsi': 10, 'stale': True}]
    s = rsi_statistics(rows)
    assert (s['total'], s['valid'], s['oversold'], s['overbought']) == (6, 5, 2, 2)
    d = pd.bdate_range('2024-01-01', periods=300)
    close = pd.Series(range(100, 400), index=d)
    f = pd.DataFrame({'Close': close, 'High': close + 1,
                      'Low': close - 1, 'Volume': 1000})
    row = analyze_stock({'ticker':'TEST','market':'US'}, f, d[-1].date())
    assert row['rsi'] == 100 and row['ma200'] and row['volume_ratio'] == 1
    assert normal_ticker('BRK.B') == 'BRK-B'
    assert normal_ticker('005930.KS') == ''  # KR tickers do not pass US normalizer
    assert normalize_memberships({'markets':['S&P 500','NASDAQ100']}, 'US')['index_memberships'] == ['S&P 500','NASDAQ 100']
    assert normalize_memberships({}, 'US')['index_memberships'] == []
    print('PASS: Wilder RSI, classifications, statistics, stock row, symbol normalization')

def main():
    try:
        data = json.loads(OUTPUT.read_text(encoding='utf-8'))
        if not isinstance(data, dict): data = {}
    except (ValueError, OSError):
        data = {}
    for key in ('market','macro','sectors_us','sectors_kr','stocks','universe',
                'universe_updated_at','universe_sources','rsi_summary','sector_rsi',
                'rsi_history','rsi_coverage'):
        data.setdefault(key, {})
    data['status'] = {}
    data['version'] = '3.0.1'
    data['updated_at'] = NOW.isoformat()
    collect_macro(data)
    try: collect_market(data)
    except Exception as exc: data['status']['Yahoo Finance'] = '경제지표 수집 오류: ' + reason(exc)
    data['fear_greed'] = collect_cnn(data.get('fear_greed'))
    data['status']['CNN Fear & Greed'] = data['fear_greed'].get('status', '')
    try: collect_rsi(data)
    except Exception as exc:
        data['status']['RSI'] = 'RSI 계산 오류: ' + reason(exc)
        for row in data.get('stocks', {}).values(): row['stale'] = True
        data['rsi_coverage'] = {'state': 'failed', 'total': 0, 'success': 0, 'failed': 0,
                                'countries': {country: {'state': 'failed','total': 0,'success': 0,
                                                       'failed': 0,'reason': reason(exc)}
                                              for country in ('US', 'KR')}}
    data['status']['ECOS'] = '미연동'
    total_market = sum(1 for key in ('market','macro','sectors_us','sectors_kr')
                       for row in data[key].values() if isinstance(row,dict) and not row.get('stale'))
    data['status']['전체 수집'] = '유효 데이터 있음 / 시장별 상태 확인' if total_market or data.get('rsi_coverage', {}).get('success') else '유효 데이터 없음'
    validate(data)
    temporary = OUTPUT.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False,
                                    separators=(',', ':')), encoding='utf-8')
    temporary.replace(OUTPUT)
    print('Market indicators:', total_market, 'RSI coverage:', data['rsi_coverage'].get('state'))

if __name__ == '__main__':
    if '--self-test' in sys.argv:
        self_test()
    else:
        main()
