"""V3.4.1 additive delayed/intraday snapshots (no change to confirmed data.json).

Data publication must be permitted before running in a public site. Quotes are
not real-time exchange feeds. Watchlists and alert settings stay in the browser.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import update as u

OUT = Path('quotes.json')
CONFIRMED = Path('data.json')
CONFIG = Path('tracked_symbols.json')
VERSION = '3.4.1'
VALID_TICKER = re.compile(r'^[A-Z0-9^.=\-]{1,24}$')
US = set(u.US_SECTORS.values()) | {'^IXIC', '^NDX', '^GSPC', '^DJI', '^RUT', '^VIX'}
KR = {'^KS11', '^KQ11'} | {t for ts in u.KR_SECTORS.values() for t in ts}
MARKET_MAP = {v: k for k, v in u.MARKETS.items()}


def safe_num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def read_json(path, default):
    if not path.exists():
        return default
    try:
        result = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise ValueError(f'invalid {path.name}: {exc}') from exc
    return result


def country(t):
    if t == 'BTC-USD':
        return None
    if t in KR or t.endswith(('.KS', '.KQ')):
        return 'KR'
    if t in US or t.startswith('^') or VALID_TICKER.fullmatch(t) and ('=' not in t and not t.endswith('=F')):
        # Non-US index symbols in MARKET_MAP are handled as OTHER below.
        if t in ('^N225', '^HSI', '^STOXX50E'):
            return None
        return 'US'
    return None


def ticker_group(t):
    if t == 'BTC-USD':
        return 'crypto'
    if t in MARKET_MAP and country(t) is None:
        return 'other'
    if country(t):
        return 'equity'
    return 'other'


def market_session(t, now):
    c = country(t)
    if not c:
        return None
    calendar = u.cal(c)
    local = now.tz_convert('Asia/Seoul' if c == 'KR' else 'America/New_York')
    date = str(local.date())
    if not calendar.is_session(date):
        return None
    if not (calendar.session_open(date) <= now <= calendar.session_close(date) + pd.Timedelta(minutes=25)):
        return None
    return date


def due(t, now, prior):
    if ticker_group(t) == 'equity' and market_session(t, now) is None:
        return False
    # Never mistake BTC's 24/7 clock for equity trading hours.
    if ticker_group(t) == 'other' and now.weekday() == 5:
        return False
    last = prior.get('attempted_at') or prior.get('collected_at')
    if last:
        try:
            delay = (now - pd.Timestamp(last)).total_seconds()
            if delay < (900 if ticker_group(t) == 'other' else 540):
                return False
        except (ValueError, TypeError):
            pass
    return True


def targets(config, confirmed):
    if not isinstance(config, dict) or not isinstance(config.get('symbols'), list):
        raise ValueError('tracked_symbols.json: invalid symbols')
    max_symbols = min(300, max(1, int(config.get('max_total_symbols', 220))))
    core = set(u.MARKETS.values()) | set(u.US_SECTORS.values()) | {
        t for ts in u.US_ETF.values() for t in ts
    } | KR | {'BTC-USD'}
    extra = config['symbols']
    if len(extra) > 100 or any(not isinstance(t, str) or not VALID_TICKER.fullmatch(t) for t in extra):
        raise ValueError('too many or invalid tracked tickers')
    core.update(extra)
    # KR ETF universe from the confirmed, already published analysis (bounded).
    kr_etfs = list((confirmed.get('etfs', {}).get('KR') or {}).values())
    kr_etfs.sort(key=lambda r: safe_num(r.get('selection_turnover')) or 0, reverse=True)
    limit = min(60, max(0, int(config.get('max_kr_etfs_from_existing_data', 25))))
    core.update(str(r.get('ticker')) for r in kr_etfs[:limit] if r.get('ticker'))
    core = {t for t in core if VALID_TICKER.fullmatch(t)}
    if len(core) > max_symbols:
        raise ValueError(f'{len(core)} targets exceed max_total_symbols={max_symbols}; raise cap deliberately or reduce universe')
    return sorted(core)


def pick_frame(raw, ticker, group):
    if raw is None or raw.empty:
        raise ValueError('empty provider response')
    if isinstance(raw.columns, pd.MultiIndex):
        if ticker in raw.columns.get_level_values(0):
            return raw[ticker]
        if ticker in raw.columns.get_level_values(1):
            return raw.xs(ticker, level=1, axis=1)
        raise ValueError('symbol absent from provider batch')
    if len(group) == 1:
        return raw
    raise ValueError('ambiguous batch response')


def confirmed_record(confirmed, ticker):
    if ticker == 'BTC-USD':
        return confirmed.get('bitcoin') or {}
    for group in ('stocks', 'sectors_us'):
        if ticker in (confirmed.get(group) or {}):
            return confirmed[group][ticker]
    for group in ('US', 'KR'):
        entry = (confirmed.get('etfs') or {}).get(group, {}).get(ticker)
        if entry:
            return entry
    for row in (confirmed.get('market') or {}).values():
        if row.get('ticker') == ticker:
            return row
    return {}


def previous_close_from_daily(daily, ticker, session_date):
    """Require exact previous exchange session (no partial current-day daily bar)."""
    c = country(ticker)
    if not c or session_date is None:
        return None, None
    cal = u.cal(c)
    prev_day = str(cal.previous_session(session_date).date())
    if 'Close' not in daily:
        return None, prev_day
    s = u.clean(daily['Close'])
    for idx, val in s.items():
        if str(pd.Timestamp(idx).date()) == prev_day:
            return safe_num(val), prev_day
    return None, prev_day


def provisional_wilder(history, latest, ratio_factor=1, reference_date=None, candidate_date=None):
    """Append exactly one provisional daily close; history must end at last confirmed day."""
    if not reference_date or not candidate_date or reference_date >= candidate_date:
        return None
    if not isinstance(history, list) or len(history) < 30:
        return None
    if not math.isfinite(latest) or latest <= 0 or not math.isfinite(ratio_factor) or ratio_factor <= 0:
        return None
    try:
        rows = [(str(p['date'])[:10], safe_num(p['value'])) for p in history]
        if any(v is None or v <= 0 for _, v in rows) or len(set(d for d, _ in rows)) != len(rows):
            return None
        if rows[-1][0] != reference_date or rows[-1][0] >= candidate_date:
            return None
        values = [v for _, v in rows] + [latest * ratio_factor]
        result = u.wilder(pd.Series(values, dtype='float64')).iloc[-1]
        return float(result) if pd.notna(result) and 0 <= result <= 100 else None
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def provisional_for(confirmed, ticker, price, session_date, previous_close, previous_date):
    record = confirmed_record(confirmed, ticker)
    hist = record.get('history', [])
    if ticker == 'BTC-USD':
        hist = record.get('daily', [])
        last_date = str(hist[-1].get('date', ''))[:10] if hist else ''
        prior_date = (pd.Timestamp(session_date) - pd.Timedelta(days=1)).date().isoformat()
        if last_date != prior_date:
            return None
        return provisional_wilder(hist, price, 1.0, last_date, session_date)
    if not previous_close or not previous_date or record.get('date') != previous_date or not hist:
        return None
    if not isinstance(record.get('rsi'), (int, float)):
        return None
    # Ratio converts an unadjusted intraday print into the historical adjusted
    # price basis. Only safe when reference bar is the actual previous session.
    adjusted_reference = safe_num(hist[-1].get('value'))
    factor = adjusted_reference / previous_close if adjusted_reference and previous_close else None
    if factor is None or not (0.05 <= factor <= 20):
        return None
    return provisional_wilder(hist, price, factor, previous_date, session_date)


def snapshot(intraday, daily, ticker, now, confirmed):
    if 'Close' not in intraday:
        raise ValueError('intraday close missing')
    s = u.clean(intraday['Close'])
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is None:
        raise ValueError('intraday timezone missing')
    s.index = idx.tz_convert('UTC') + pd.Timedelta(minutes=5)  # bar completion time
    s = s[(s.index <= now) & (s > 0)]
    if s.empty:
        raise ValueError('no completed intraday bar')
    at = s.index[-1]
    if now - at > pd.Timedelta(minutes=45):
        raise ValueError('bar older than 45 minutes')
    price = float(s.iloc[-1])
    group = ticker_group(ticker)
    market = country(ticker)
    base, base_date, basis, session_date = None, None, None, None
    if group == 'equity':
        session_date = market_session(ticker, now)
        if session_date is None:
            raise ValueError('not in regular market session')
        cal = u.cal(market)
        if not (cal.session_open(session_date) < at <= cal.session_close(session_date) + pd.Timedelta(minutes=5)):
            raise ValueError('last bar outside regular session')
        base, base_date = previous_close_from_daily(daily, ticker, session_date)
        basis = 'previous regular close' if base else 'missing previous regular close'
    elif group == 'crypto':
        session_date = str(at.tz_convert('UTC').date())
        target = at - pd.Timedelta(hours=24)
        nearest = s.loc[(s.index >= target - pd.Timedelta(minutes=10)) & (s.index <= target + pd.Timedelta(minutes=10))]
        base = safe_num(nearest.iloc[-1]) if len(nearest) else None
        basis = 'rolling 24h' if base else 'missing rolling 24h price'
    else:
        session_date = str(at.tz_convert('UTC').date())
        basis = 'price only (reference close unverified)'
    change = u.ratio(price, base)
    rsi = provisional_for(confirmed, ticker, price, session_date, base, base_date)
    return {
        'value': price,
        'price_at': at.isoformat(), 'collected_at': now.isoformat(),
        'session_date': session_date, 'previous_close': base,
        'previous_close_date': base_date, 'change_pct': change,
        'basis': basis, 'rsi_provisional': rsi,
        'rsi_basis': 'Wilder(14) adjusted daily + one provisional close' if rsi is not None else 'unavailable',
        'source': 'Yahoo Finance / completed 5m bar; may be delayed',
        'stale': False, 'market': market or group,
    }


def main():
    if os.getenv('PUBLIC_DATA_ALLOWED') != 'true':
        raise SystemExit('Publication permission must be verified (PUBLIC_DATA_ALLOWED not true)')
    import yfinance as yf
    now = pd.Timestamp.now(tz='UTC')
    confirmed = read_json(CONFIRMED, {})
    cfg = read_json(CONFIG, {})
    old = read_json(OUT, {'quotes': {}})
    rows = old.get('quotes') or {}
    symbols = targets(cfg, confirmed)
    pending = [t for t in symbols if due(t, now, rows.get(t) or {})]
    worked, failed = 0, 0
    for start in range(0, len(pending), 12):
        group = pending[start:start+12]
        try:
            intraday = yf.download(group, period='5d', interval='5m', auto_adjust=False,
                                   prepost=False, threads=3, group_by='ticker', progress=False, timeout=18)
        except Exception:
            intraday = pd.DataFrame()
        # Daily reference fetched separately to prevent comparing intraday raw
        # prints with adjusted or incomplete daily bars.
        market_tickers = [t for t in group if country(t)]
        try:
            daily = yf.download(market_tickers, period='12d', interval='1d', auto_adjust=False,
                                prepost=False, threads=3, group_by='ticker', progress=False, timeout=18) if market_tickers else None
        except Exception:
            daily = None
        for ticker in group:
            prior = rows.get(ticker) or {}
            try:
                f = pick_frame(intraday, ticker, group)
                daily_f = pick_frame(daily, ticker, market_tickers) if ticker in market_tickers and daily is not None else pd.DataFrame()
                new = snapshot(f, daily_f, ticker, now, confirmed)
                if prior.get('price_at') and pd.Timestamp(new['price_at']) < pd.Timestamp(prior['price_at']):
                    raise ValueError('new price older than last published price')
                rows[ticker] = new
                worked += 1
            except Exception as exc:
                rows[ticker] = {
                    **prior,
                    'stale': True, 'error': u.err(exc),
                    'collected_at': prior.get('collected_at'),
                }
                failed += 1
            rows[ticker]['attempted_at'] = now.isoformat()
        time.sleep(0.25)
    output = {'version': VERSION, 'updated_at': now.isoformat(), 'target_count': len(symbols),
              'attempted_count': len(pending), 'success_count': worked,
              'failure_count': failed, 'quotes': rows}
    # Atomic write; keep the last known-good price when its collection fails.
    if pending or not OUT.exists():
        temp = OUT.with_suffix('.tmp')
        temp.write_text(json.dumps(output, ensure_ascii=False, allow_nan=False, separators=(',', ':')), encoding='utf-8')
        os.replace(temp, OUT)
    print(f'V3.4.1: targets={len(symbols)}, attempted={len(pending)}, good={worked}, failed={failed}')


if __name__ == '__main__':
    main()
