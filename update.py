
import os
import json
import math
import time
from pathlib import Path
from datetime import datetime, timezone
from io import StringIO

import pandas as pd
import requests
import yfinance as yf
import exchange_calendars as xcals

OUTPUT = Path("data.json")
NOW = datetime.now(timezone.utc)

ALLOW_YAHOO = os.getenv("ALLOW_YAHOO", "") == "true"
ALLOW_FRED = os.getenv("ALLOW_FRED", "") == "true"
ALLOW_MEMBERS = os.getenv("ALLOW_MEMBERS", "") == "true"

MARKETS = {
    "KOSPI": "^KS11",
    "KOSDAQ": "^KQ11",
    "NASDAQ Composite": "^IXIC",
    "NASDAQ 100": "^NDX",
    "S&P 500": "^GSPC",
    "Dow Jones": "^DJI",
    "Russell 2000": "^RUT",
    "Nikkei 225": "^N225",
    "Hang Seng": "^HSI",
    "EURO STOXX 50": "^STOXX50E",
    "USD/KRW": "KRW=X",
    "USD/JPY": "JPY=X",
    "EUR/USD": "EURUSD=X",
    "DXY": "DX-Y.NYB",
    "WTI 선물": "CL=F",
    "Brent 선물": "BZ=F",
    "금 선물": "GC=F",
    "은 선물": "SI=F",
    "구리 선물": "HG=F",
    "천연가스 선물": "NG=F",
    "VIX": "^VIX",
}

US_SECTORS = {
    "기술": "XLK",
    "금융": "XLF",
    "에너지": "XLE",
    "헬스케어": "XLV",
    "산업재": "XLI",
    "경기소비재": "XLY",
    "필수소비재": "XLP",
    "유틸리티": "XLU",
    "소재": "XLB",
    "부동산": "XLRE",
    "커뮤니케이션": "XLC",
    "반도체": "SOXX",
}

KR_SECTORS = {
    "반도체": ["005930.KS", "000660.KS"],
    "2차전지": ["373220.KS", "006400.KS"],
    "자동차": ["005380.KS", "000270.KS"],
    "조선": ["329180.KS", "042660.KS"],
    "방산": ["012450.KS", "047810.KS"],
    "전력기기": ["267260.KS", "010120.KS"],
    "원자력": ["034020.KS", "052690.KS"],
    "바이오": ["207940.KS", "068270.KS"],
    "화학": ["051910.KS", "011170.KS"],
    "철강": ["005490.KS", "004020.KS"],
    "금융": ["105560.KS", "055550.KS"],
    "건설": ["000720.KS", "047040.KS"],
    "로봇": ["277810.KQ", "454910.KS"],
    "AI": ["035420.KS", "035720.KS"],
    "통신": ["017670.KS", "030200.KS"],
}

FRED_SERIES = {
    "미국 국채 2년": "DGS2",
    "미국 국채 5년": "DGS5",
    "미국 국채 10년": "DGS10",
    "미국 국채 30년": "DGS30",
    "미국 기준금리 하단": "DFEDTARL",
    "미국 기준금리 상단": "DFEDTARU",
}

def retry(fn, attempts=3):
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(2 ** i)

def clean(series):
    s = pd.to_numeric(series, errors="coerce")
    s = s.replace([float("inf"), -float("inf")], float("nan"))
    s = s.dropna().sort_index()
    return s[~s.index.duplicated(keep="last")]

def wilder_rsi(series, period=14):
    s = clean(series)
    result = pd.Series(float("nan"), index=s.index)

    if len(s) <= period:
        return result

    delta = s.diff()
    gains = delta.clip(lower=0)
    losses = -delta.clip(upper=0)

    gain = gains.iloc[1:period+1].mean()
    loss = losses.iloc[1:period+1].mean()

    def value(g, l):
        if g == 0 and l == 0:
            return 50.0
        if l == 0:
            return 100.0
        if g == 0:
            return 0.0
        return 100 - 100 / (1 + g/l)

    result.iloc[period] = value(gain, loss)

    for i in range(period+1, len(s)):
        gain = (gain*(period-1) + gains.iloc[i])/period
        loss = (loss*(period-1) + losses.iloc[i])/period
        result.iloc[i] = value(gain, loss)

    return result

def pct(s, n):
    if len(s) <= n or s.iloc[-n-1] == 0:
        return None
    return round((s.iloc[-1]/s.iloc[-n-1]-1)*100, 4)

def history(s, n=252):
    return [
        {"date": str(d.date()), "value": round(float(v), 4)}
        for d, v in s.tail(n).items()
    ]

def summary(s, rate=False):
    s = clean(s)
    if len(s) < 2:
        raise ValueError("Insufficient observations")

    prev_year = s[s.index.year < s.index[-1].year]

    return {
        "value": float(s.iloc[-1]),
        "change": float(s.iloc[-1]-s.iloc[-2]),
        "change_pct": None if rate else pct(s, 1),
        "change_bp": float((s.iloc[-1]-s.iloc[-2])*100) if rate else None,
        "return_5d": None if rate else pct(s, 5),
        "return_20d": None if rate else pct(s, 20),
        "ytd": (
            None if rate or prev_year.empty
            else float((s.iloc[-1]/prev_year.iloc[-1]-1)*100)
        ),
        "date": str(s.index[-1].date()),
        "history": history(s),
        "rate": rate,
    }

def download_prices(tickers):
    result = {}
    tickers = sorted(set(tickers))

    for i in range(0, len(tickers), 40):
        batch = tickers[i:i+40]
        try:
            raw = retry(lambda: yf.download(
                batch,
                period="2y",
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                threads=4,
                progress=False,
                timeout=20,
            ))

            for ticker in batch:
                try:
                    frame = raw[ticker] if isinstance(
                        raw.columns, pd.MultiIndex
                    ) else raw

                    frame = frame.dropna(subset=["Close"])
                    frame = frame.sort_index()
                    frame = frame[~frame.index.duplicated(keep="last")]

                    if len(frame) >= 2:
                        result[ticker] = frame
                except (KeyError, ValueError):
                    continue
        except Exception:
            pass

        time.sleep(2)

    return result

def completed_us_session():
    cal = xcals.get_calendar("XNYS")
    day = pd.Timestamp(NOW.date())
    session = cal.date_to_session(day, direction="previous")

    if pd.Timestamp(NOW) < cal.session_close(session):
        session = cal.previous_session(session)

    return session.date()

def constituents():
    urls = {
        "S&P 500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
        "NASDAQ 100": "https://en.wikipedia.org/wiki/Nasdaq-100",
    }

    members = {}

    for market, url in urls.items():
        response = retry(lambda: requests.get(
            url,
            timeout=30,
            headers={"User-Agent": "PersonalMarketDashboard/1.0"}
        ))
        response.raise_for_status()

        tables = pd.read_html(StringIO(response.text))
        found = None

        for table in tables:
            if isinstance(table.columns, pd.MultiIndex):
                continue
            cols = {str(c).lower(): c for c in table.columns}
            symbol = cols.get("symbol", cols.get("ticker"))

            if symbol is not None and len(table) >= 90:
                found = (table, cols, symbol)
                break

        if found is None:
            raise ValueError("Constituent table not found")

        table, cols, symbol = found

        for _, row in table.iterrows():
            ticker = str(row[symbol]).strip().replace(".", "-")

            if not ticker or ticker == "nan":
                continue

            name_col = cols.get("security", cols.get("company"))
            sector_col = cols.get("gics sector", cols.get("sector"))

            item = members.setdefault(ticker, {
                "ticker": ticker,
                "name": str(row[name_col]) if name_col else ticker,
                "sector": "미분류",
                "markets": [],
            })

            if sector_col:
                item["sector"] = str(row[sector_col])

            item["markets"].append(market)

    return members

def classify(r, prev):
    signals = []
    if prev > 30 and r <= 30:
        signals.append("신규 과매도")
    if prev <= 30 and r > 30:
        signals.append("과매도 탈출")
    if prev < 70 and r >= 70:
        signals.append("신규 과매수")
    if prev >= 70 and r < 70:
        signals.append("과매수 탈출")
    return signals

def analyze_stock(meta, frame, session):
    frame = frame[frame.index.date <= session]
    close = clean(frame["Close"])

    if len(close) < 30 or close.index[-1].date() != session:
        raise ValueError("Missing completed session")

    r = wilder_rsi(close).dropna()

    if len(r) < 2:
        raise ValueError("Insufficient RSI history")

    current, previous = float(r.iloc[-1]), float(r.iloc[-2])

    streak = 0
    for value in reversed(r.tolist()):
        if (current <= 30 and value <= 30) or (
            current >= 70 and value >= 70
        ):
            streak += 1
        else:
            break

    volume = clean(frame["Volume"])
    average = volume.iloc[-21:-1].mean()

    return {
        **meta,
        **summary(close),
        "rsi": current,
        "previous_rsi": previous,
        "rsi_change": current-previous,
        "signals": classify(current, previous),
        "streak": streak,
        "volume": float(volume.iloc[-1]) if len(volume) else None,
        "volume_ratio": (
            float(volume.iloc[-1]/average)
            if len(volume) >= 21 and average > 0 else None
        ),
        "rsi_history": history(r),
    }

def fred(series):
    response = retry(lambda: requests.get(
        "https://fred.stlouisfed.org/graph/fredgraph.csv",
        params={"id": series},
        timeout=30,
    ))
    response.raise_for_status()
    frame = pd.read_csv(StringIO(response.text))
    dates = pd.to_datetime(frame.iloc[:, 0])
    return clean(pd.Series(frame.iloc[:, 1].values, index=dates))

def validate(obj):
    if isinstance(obj, dict):
        for value in obj.values():
            validate(value)
    elif isinstance(obj, list):
        for value in obj:
            validate(value)
    elif isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError("Non-finite JSON value")

def main():
    try:
        data = json.loads(OUTPUT.read_text())
    except (FileNotFoundError, ValueError):
        data = {}

    data.setdefault("market", {})
    data.setdefault("macro", {})
    data.setdefault("sectors_us", {})
    data.setdefault("sectors_kr", {})
    data.setdefault("stocks", {})
    data["status"] = {}
    data["updated_at"] = NOW.isoformat()

    status = data["status"]

    if ALLOW_FRED:
        for name, series in FRED_SERIES.items():
            try:
                data["macro"][name] = {
                    **summary(fred(series), rate=True),
                    "source": "FRED / " + series,
                }
                status[name] = "정상"
            except Exception:
                status[name] = "수집 실패 / 이전 값 유지"
    else:
        data["macro"] = {}
        status["FRED"] = "재배포 권한 확인 대기"

    if ALLOW_YAHOO:
        tickers = list(MARKETS.values()) + list(US_SECTORS.values())
        tickers += [t for group in KR_SECTORS.values() for t in group]
        prices = download_prices(tickers)

        for group, mapping in [
            ("market", MARKETS),
            ("sectors_us", US_SECTORS),
        ]:
            for name, ticker in mapping.items():
                try:
                    data[group][name] = {
                        **summary(prices[ticker]["Close"]),
                        "source": "Yahoo Finance",
                        "ticker": ticker,
                        "quality": "일봉 / 장중 미확정 가능",
                    }
                    status[name] = "정상"
                except Exception:
                    status[name] = "수집 실패 / 이전 값 유지"

        for name, tickers in KR_SECTORS.items():
            rows = []
            for ticker in tickers:
                try:
                    row = summary(prices[ticker]["Close"])
                    rows.append({"ticker": ticker, **row})
                except Exception:
                    continue

            if rows:
                returns = [r["change_pct"] for r in rows]
                data["sectors_kr"][name] = {
                    "value": sum(returns)/len(returns),
                    "change_pct": sum(returns)/len(returns),
                    "members": rows,
                    "coverage": f"{len(rows)}/{len(tickers)}",
                    "date": max(r["date"] for r in rows),
                    "source": "자체 테마 표본 / 동일가중",
                }

        if ALLOW_MEMBERS:
            try:
                members = constituents()
                session = completed_us_session()
                prices = download_prices(list(members))
                stocks = {}

                for ticker, meta in members.items():
                    try:
                        stocks[ticker] = analyze_stock(
                            meta, prices[ticker], session
                        )
                    except Exception:
                        continue

                if stocks:
                    data["stocks"] = stocks

                data["rsi_coverage"] = {
                    "total": len(members),
                    "success": len(stocks),
                    "failed": len(members)-len(stocks),
                    "date": str(session),
                }
                status["RSI"] = (
                    "정상" if len(stocks) == len(members)
                    else "일부 또는 전체 수집 실패"
                )
            except Exception:
                status["RSI"] = "수집 실패 / 이전 값 유지"
        else:
            data["stocks"] = {}
            status["RSI"] = "구성 종목 이용 조건 확인 대기"
    else:
        for key in ["market", "sectors_us", "sectors_kr", "stocks"]:
            data[key] = {}
        status["Yahoo Finance"] = "재배포 권한 확인 대기"

    status["ECOS"] = "미연동"
    status["CNN Fear & Greed"] = "미연동"

    validate(data)
    temp = OUTPUT.with_suffix(".tmp")
    temp.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False),
        encoding="utf-8",
    )
    temp.replace(OUTPUT)

if __name__ == "__main__":
    main()
