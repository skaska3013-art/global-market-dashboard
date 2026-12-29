import json
from pathlib import Path

import pandas as pd
import pytest

import intraday as live


def test_original_rsi_not_replaced():
    import update as u
    u.self_test()


def test_targets_bounded_and_contains_major_etfs():
    cfg = json.loads(Path('tracked_symbols.json').read_text())
    confirmed = json.loads(Path('data.json').read_text()) if Path('data.json').exists() else {'etfs': {}}
    rows = live.targets(cfg, confirmed)
    assert 'SPY' in rows and '^KS11' in rows and 'BTC-USD' in rows
    assert 'AAPL' in rows and '069500.KS' in rows
    assert len(rows) <= 220
    assert len(rows) == len(set(rows))
    assert live.country('BTC-USD') is None
    assert live.country('069500.KS') == 'KR'


def test_holiday_market_session():
    assert live.market_session('AAPL', pd.Timestamp('2024-07-04T15:00:00Z')) is None
    assert live.market_session('AAPL', pd.Timestamp('2024-07-03T15:00:00Z')) == '2024-07-03'
    assert live.market_session('005930.KS', pd.Timestamp('2024-12-25T01:30:00Z')) is None


def test_previous_close_session_not_current_partial():
    f = pd.DataFrame({'Close': [95, 99, 115]}, index=pd.to_datetime(['2024-07-02', '2024-07-03', '2024-07-05']))
    prev, date = live.previous_close_from_daily(f, 'AAPL', '2024-07-05')
    assert (prev, date) == (99, '2024-07-03')


def test_rsi_uses_exactly_one_provisional_bar_and_adjustment():
    hist = [{'date': d.strftime('%Y-%m-%d'), 'value': float(100 + i % 7)}
            for i, d in enumerate(pd.bdate_range('2024-01-01', periods=120))]
    prev_date = hist[-1]['date']
    next_date = (pd.Timestamp(prev_date) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
    a = live.provisional_wilder(hist, 120.0, 0.9, prev_date, next_date)
    b = live.provisional_wilder(hist, 120.0, 1.0, prev_date, next_date)
    assert 0 <= a <= 100 and 0 <= b <= 100 and a != b
    assert live.provisional_wilder(hist, 120, 1, prev_date, prev_date) is None
    assert live.provisional_wilder(hist[:10], 120, 1, prev_date, next_date) is None


def test_snapshot_does_not_use_partial_5m_bar():
    now = pd.Timestamp('2024-07-05T15:04:00Z')
    idx = pd.DatetimeIndex(['2024-07-05T14:55:00Z', '2024-07-05T15:00:00Z'])
    intra = pd.DataFrame({'Close': [102, 999]}, index=idx)
    daily = pd.DataFrame({'Close': [100]}, index=pd.to_datetime(['2024-07-03']))
    out = live.snapshot(intra, daily, 'AAPL', now, {})
    assert out['value'] == 102
    assert out['previous_close'] == 100
    assert out['previous_close_date'] == '2024-07-03'
    assert out['change_pct'] == pytest.approx(2.0)
    assert out['rsi_provisional'] is None


def test_no_fabricated_change_without_previous_close():
    now = pd.Timestamp('2024-07-05T15:04:00Z')
    intra = pd.DataFrame({'Close': [102]}, index=pd.DatetimeIndex(['2024-07-05T14:55:00Z']))
    out = live.snapshot(intra, pd.DataFrame(), 'AAPL', now, {})
    assert out['change_pct'] is None
    assert out['basis'] == 'missing previous regular close'


def test_no_permission_bypass(monkeypatch):
    monkeypatch.delenv('PUBLIC_DATA_ALLOWED', raising=False)
    with pytest.raises(SystemExit, match='Publication permission'):
        live.main()


def test_invalid_custom_symbol_rejected():
    with pytest.raises(ValueError):
        live.targets({'symbols': ['AAPL', '<script>']}, {})
