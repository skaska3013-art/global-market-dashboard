"""Optional KOSPI/KOSDAQ turnover leaderboard adapter for Global Market v3.4.1.

Read-only KIS REST volume-rank API, requesting sort by trade amount.
PUBLICATION IS DISABLED BY DEFAULT. Public market-data redistribution requires
independent verification and permission; a brokerage API key is not a license.
The live KOSPI/KOSDAQ market filter and amount units must be verified with the
actual broker API before enabling publication.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

TARGET = Path('turnover_rankings.json')
BASE = 'https://openapi.koreainvestment.com:9443'
TOKEN_PATH = '/oauth2/tokenP'
RANK_PATH = '/uapi/domestic-stock/v1/quotations/volume-rank'
MARKETS = {'KOSPI': '0001', 'KOSDAQ': '1001'}
LIMIT = 20
CODE = re.compile(r'^[0-9A-Z]{6,8}$')


def as_number(value):
    if value is None or value == '':
        return None
    try:
        x = float(str(value).replace(',', ''))
        return x if x == x and abs(x) != float('inf') else None
    except (TypeError, ValueError):
        return None


def normalize_rows(data, prior=None, multiplier=None):
    """Pure, testable response normalization. No hypothetical sample in production."""
    if not isinstance(data, list):
        raise ValueError('KIS ranking response output is not a list')
    prev = {r['ticker']: r['rank'] for r in (prior or []) if r.get('ticker') and isinstance(r.get('rank'), int)}
    result = []
    unique = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get('mksc_shrn_iscd') or '').strip()
        if not CODE.fullmatch(ticker) or ticker in unique:
            continue
        name = str(row.get('hts_kor_isnm') or '').strip()
        price = as_number(row.get('stck_prpr'))
        amount = as_number(row.get('acml_tr_pbmn'))
        change_pct = as_number(row.get('prdy_ctrt'))
        if not name or amount is None or amount < 0 or price is None or price <= 0:
            continue
        unique.add(ticker)
        result.append({'ticker': ticker, 'name': name[:80], 'price': price,
                       'change_pct': change_pct, 'turnover_raw': amount})
    result.sort(key=lambda r: r['turnover_raw'], reverse=True)
    result = result[:LIMIT]
    for i, row in enumerate(result, 1):
        row['rank'] = i
        row['rank_delta'] = prev[row['ticker']] - i if row['ticker'] in prev else None
        if multiplier is not None:
            row['turnover_krw'] = round(row['turnover_raw'] * multiplier)
    return result


def http_json(url, payload=None, headers=None):
    request = Request(url, data=json.dumps(payload).encode() if payload is not None else None,
                      headers=headers or {}, method='POST' if payload is not None else 'GET')
    with urlopen(request, timeout=20) as res:
        if res.status != 200:
            raise RuntimeError('KIS HTTP ' + str(res.status))
        return json.loads(res.read().decode('utf-8'))


def token(appkey, secret):
    data = http_json(BASE + TOKEN_PATH,
                     {'grant_type': 'client_credentials', 'appkey': appkey, 'appsecret': secret},
                     {'content-type': 'application/json'})
    if not data.get('access_token'):
        raise RuntimeError('KIS token could not be issued')
    return data['access_token']


def request_ranking(appkey, secret, auth, code):
    params = {
        'FID_COND_MRKT_DIV_CODE': 'J',
        'FID_COND_SCR_DIV_CODE': '20171',
        'FID_INPUT_ISCD': code,
        'FID_DIV_CLS_CODE': '1',
        'FID_BLNG_CLS_CODE': '3',  # turnover-ranked, not volume-ranked
        'FID_TRGT_CLS_CODE': '111111111',
        'FID_TRGT_EXLS_CLS_CODE': '0000000000',
        'FID_INPUT_PRICE_1': '', 'FID_INPUT_PRICE_2': '',
        'FID_VOL_CNT': '', 'FID_INPUT_DATE_1': ''
    }
    headers = {'authorization': 'Bearer ' + auth, 'appkey': appkey,
               'appsecret': secret, 'tr_id': 'FHPST01710000', 'custtype': 'P'}
    data = http_json(BASE + RANK_PATH + '?' + urlencode(params), headers=headers)
    if str(data.get('rt_cd')) != '0':
        raise RuntimeError('KIS rank API rejected query (' + str(data.get('msg_cd','unknown')) + ')')
    return data.get('output', data.get('Output'))


def permitted(env):
    return all(env.get(k) == 'true' for k in (
        'PUBLIC_DATA_ALLOWED', 'KIS_RANKINGS_PUBLICATION_ALLOWED',
        'KIS_RANK_MARKET_FILTER_VERIFIED'))


def get_multiplier(env):
    value = (env.get('KIS_TURNOVER_MULTIPLIER') or '').strip()
    if not value:
        return None
    number = as_number(value)
    if number not in (1, 1000, 1000000):
        raise ValueError('KIS_TURNOVER_MULTIPLIER must be 1, 1000 or 1000000 after unit verification')
    return number


def run(env=None, out=TARGET, fetch_token=token, fetch_rank=request_ranking, clock=None):
    env = env if env is not None else os.environ
    if not permitted(env):
        print('Rank collection not enabled: public redistribution/market-filter verification required.')
        return False
    appkey, secret = env.get('KIS_APP_KEY'), env.get('KIS_APP_SECRET')
    if not appkey or not secret:
        print('Rank collection not enabled: GitHub Actions KIS_APP_KEY/KIS_APP_SECRET missing.')
        return False
    # Do not create or overwrite a public ranking snapshot on a non-trading day.
    now = clock or datetime.now(timezone.utc)
    local_now = now.astimezone(__import__('zoneinfo').ZoneInfo('Asia/Seoul'))
    market_day = local_now.date().isoformat()
    if local_now.weekday() >= 5 or not (9 <= local_now.hour <= 15) or (local_now.hour == 15 and local_now.minute > 40):
        print('Outside expected weekday Korean market window; previous verified snapshot retained.')
        return False
    import update as u
    if not u.cal('KR').is_session(market_day):
        print('KR exchange holiday; previous verified snapshot retained.')
        return False
    prior = {}
    if out.exists():
        try:
            prior = json.loads(out.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            prior = {}
    multiplier = get_multiplier(env)
    auth = fetch_token(appkey, secret)
    date = local_now.date().isoformat()
    markets = {}
    for name, code in MARKETS.items():
        old = ((prior.get('markets') or {}).get(name) or {}) if prior.get('session_date') == date else {}
        try:
            raw = fetch_rank(appkey, secret, auth, code)
            rows = normalize_rows(raw, old.get('rows'), multiplier)
            if not rows:
                raise ValueError('empty or invalid market ranking')
            markets[name] = {'status': 'ok', 'rows': rows,
                             'fetched_at': now.isoformat(timespec='seconds')}
        except (ValueError, RuntimeError, OSError) as ex:
            print('KIS ' + name + ' rank request failed: ' + type(ex).__name__ + ' (last good data retained)')
            if old.get('rows'):
                markets[name] = {'status': 'stale', 'rows': old['rows'],
                                 'fetched_at': old.get('fetched_at')}
            else:
                markets[name] = {'status': 'unavailable', 'rows': [], 'fetched_at': None}
        time.sleep(0.3)
    if not any(v['status'] == 'ok' for v in markets.values()):
        print('No successfully updated market ranking; previous JSON untouched.')
        return False
    result = {'schema_version': 1, 'source': 'KIS Open API',
              'exchange_basis': 'KRX', 'session_date': date,
              'updated_at': now.isoformat(timespec='seconds'),
              'amount_unit': 'KRW' if multiplier else 'UNVERIFIED',
              'ranking_basis': 'cumulative_turnover',
              'price_timestamp_note': 'API does not supply verified per-tick timestamps; fetched_at is request time',
              'markets': markets}
    temp = out.with_suffix('.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    temp.replace(out)
    print('KIS turnover rankings: ' + ', '.join(f"{k}={v['status']}:{len(v['rows'])}" for k,v in markets.items()))
    return True


if __name__ == '__main__':
    run()
