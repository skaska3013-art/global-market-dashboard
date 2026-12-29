from datetime import datetime, timezone
from pathlib import Path

import turnover_rank as t


def row(ticker, amount, price='45000', name='Example', change='2.20'):
    return {'mksc_shrn_iscd': ticker, 'hts_kor_isnm': name,
            'stck_prpr': price, 'acml_tr_pbmn': amount, 'prdy_ctrt': change}


def test_sort_by_cumulative_traded_value_not_volume():
    rows = t.normalize_rows([row('111111', '100'), row('222222', '500')])
    assert [x['ticker'] for x in rows] == ['222222', '111111']
    assert [x['rank'] for x in rows] == [1, 2]


def test_no_fake_krw_without_unit_verification():
    rows = t.normalize_rows([row('111111', '100')])
    assert rows[0]['turnover_raw'] == 100
    assert 'turnover_krw' not in rows[0]
    assert t.normalize_rows([row('111111', '100')], multiplier=1000000)[0]['turnover_krw'] == 100000000


def test_excludes_bad_rows_and_de_dupes():
    rows = t.normalize_rows([row('BAD!', '999'), row('111111', '-100'), row('222222','500'),row('222222','600')])
    assert len(rows) == 1 and rows[0]['ticker'] == '222222'


def test_rank_delta():
    old = [{'ticker': '111111', 'rank': 4}, {'ticker': '222222', 'rank': 1}]
    rows = t.normalize_rows([row('111111', 400), row('222222',300)], old)
    assert rows[0]['rank_delta'] == 3
    assert rows[1]['rank_delta'] == -1


def test_publication_denied_by_default():
    assert not t.permitted({})
    assert not t.permitted({'PUBLIC_DATA_ALLOWED': 'true'})
    assert t.permitted({'PUBLIC_DATA_ALLOWED': 'true',
        'KIS_RANKINGS_PUBLICATION_ALLOWED': 'true',
        'KIS_RANK_MARKET_FILTER_VERIFIED': 'true'})


def test_no_network_or_public_file_without_rights(tmp_path):
    out=tmp_path/'turnover_rankings.json'
    ok=t.run({},out=out,fetch_token=lambda *_: (_ for _ in ()).throw(Exception('should not call')))
    assert not ok and not out.exists()


def test_end_to_end_with_injected_offline_provider(tmp_path):
    out=tmp_path/'turnover_rankings.json'
    env={'PUBLIC_DATA_ALLOWED':'true','KIS_RANKINGS_PUBLICATION_ALLOWED':'true',
         'KIS_RANK_MARKET_FILTER_VERIFIED':'true','KIS_APP_KEY':'fake',
         'KIS_APP_SECRET':'fake','KIS_TURNOVER_MULTIPLIER':'1'}
    def fetch(_,__,___,market):
        return [row('111111' if market=='0001' else '222222', '1000000000')]
    ok=t.run(env,out=out,fetch_token=lambda *_:'fake',fetch_rank=fetch,
             clock=datetime(2026,12,28,2,20,tzinfo=timezone.utc))
    import json
    payload=json.loads(out.read_text())
    assert ok and payload['markets']['KOSPI']['rows'][0]['turnover_krw']==1000000000
    assert payload['markets']['KOSDAQ']['rows'][0]['ticker']=='222222'
    assert payload['session_date']=='2026-12-28'


def test_market_window_skips_weekend(tmp_path):
    out=tmp_path/'turnover_rankings.json'
    env={'PUBLIC_DATA_ALLOWED':'true','KIS_RANKINGS_PUBLICATION_ALLOWED':'true',
         'KIS_RANK_MARKET_FILTER_VERIFIED':'true','KIS_APP_KEY':'fake','KIS_APP_SECRET':'fake'}
    ok=t.run(env,out=out,fetch_token=lambda *_: (_ for _ in ()).throw(Exception('no live token')),
             clock=datetime(2026,12,27,2,20,tzinfo=timezone.utc))
    assert not ok and not out.exists()
