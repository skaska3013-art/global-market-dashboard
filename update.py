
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
ALLOW_KR_MEMBERS = os.getenv("ALLOW_KR_MEMBERS", "") == "true"
ALLOW_CNN = os.getenv("ALLOW_CNN", "") == "true"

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

INDEX_NAMES = [
    "S&P 500",
    "NASDAQ 100",
    "KOSPI 200",
    "KOSDAQ 150",
]


def retry(fn, attempts=3):
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(2 ** i)


def error_reason(error):
    if isinstance(error, requests.HTTPError):
        code = error.response.status_code
        if code == 429:
            return "API 호출 제한"
        if code in (401, 403):
            return f"인증 또는 접근 제한 HTTP {code}"
        return f"HTTP {code}"

    if isinstance(error, requests.RequestException):
        return "네트워크 오류"

    return type(error).__name__


def clean(series):
    s = pd.to_numeric(series, errors="coerce")
    s = s.replace(
        [float("inf"), -float("inf")],
        float("nan"),
    )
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
        gain = (
            gain*(period-1) + gains.iloc[i]
        ) / period

        loss = (
            loss*(period-1) + losses.iloc[i]
        ) / period

        result.iloc[i] = value(gain, loss)

    return result


def pct(s, n):
    if len(s) <= n or s.iloc[-n-1] == 0:
        return None

    return float(
        (s.iloc[-1] / s.iloc[-n-1] - 1) * 100
    )


def history(s, n=252, rounded=True):
    return [
        {
            "date": str(pd.Timestamp(d).date()),
            "value": (
                round(float(v), 4)
                if rounded else float(v)
            ),
        }
        for d, v in s.tail(n).items()
    ]


def summary(s, rate=False):
    s = clean(s)

    if len(s) < 2:
        raise ValueError("Insufficient observations")

    prev_year = s[
        s.index.year < s.index[-1].year
    ]

    return {
        "value": float(s.iloc[-1]),
        "change": float(s.iloc[-1]-s.iloc[-2]),
        "change_pct": None if rate else pct(s, 1),
        "change_bp": (
            float((s.iloc[-1]-s.iloc[-2])*100)
            if rate else None
        ),
        "return_5d": None if rate else pct(s, 5),
        "return_20d": None if rate else pct(s, 20),
        "ytd": (
            None
            if rate or prev_year.empty
            or prev_year.iloc[-1] == 0
            else float(
                (s.iloc[-1]/prev_year.iloc[-1]-1)*100
            )
        ),
        "date": str(s.index[-1].date()),
        "history": history(s),
        "rate": rate,
        "stale": False,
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
                    if isinstance(
                        raw.columns, pd.MultiIndex
                    ):
                        frame = raw[ticker].copy()
                    elif len(batch) == 1:
                        frame = raw.copy()
                    else:
                        continue

                    frame = frame.dropna(
                        subset=["Close"]
                    )
                    frame = frame.sort_index()
                    frame = frame[
                        ~frame.index.duplicated(
                            keep="last"
                        )
                    ]

                    if len(frame) >= 2:
                        result[ticker] = frame

                except (KeyError, ValueError):
                    continue

        except Exception as error:
            print(
                "Price batch failed:",
                error_reason(error),
            )

        time.sleep(2)

    return result


def completed_session(country):
    cal = xcals.get_calendar(
        "XKRX" if country == "KR" else "XNYS"
    )

    local = pd.Timestamp(NOW).tz_convert(
        "Asia/Seoul" if country == "KR"
        else "America/New_York"
    )

    session = cal.date_to_session(
        pd.Timestamp(local.date()),
        direction="previous",
    )

    if pd.Timestamp(NOW) < cal.session_close(session):
        session = cal.previous_session(session)

    return session.date()


def completed_us_session():
    return completed_session("US")


def constituents():
    urls = {
        "S&P 500":
            "https://en.wikipedia.org/wiki/"
            "List_of_S%26P_500_companies",

        "NASDAQ 100":
            "https://en.wikipedia.org/wiki/Nasdaq-100",
    }

    members = {}

    for market, url in urls.items():
        def request():
            response = requests.get(
                url,
                timeout=30,
                headers={
                    "User-Agent":
                    "PersonalMarketDashboard/2.0"
                },
            )
            response.raise_for_status()
            return response

        response = retry(request)
        tables = pd.read_html(
            StringIO(response.text)
        )

        found = None

        for table in tables:
            if isinstance(
                table.columns, pd.MultiIndex
            ):
                continue

            cols = {
                str(c).strip().lower(): c
                for c in table.columns
            }

            symbol = cols.get(
                "symbol", cols.get("ticker")
            )

            minimum = (
                450 if market == "S&P 500" else 90
            )

            if (
                symbol is not None
                and len(table) >= minimum
            ):
                found = (table, cols, symbol)
                break

        if found is None:
            raise ValueError(
                f"{market} constituent table missing"
            )

        table, cols, symbol = found

        for _, row in table.iterrows():
            ticker = str(
                row[symbol]
            ).strip().replace(".", "-")

            if not ticker or ticker == "nan":
                continue

            name_col = cols.get(
                "security", cols.get("company")
            )

            sector_col = cols.get(
                "gics sector",
                cols.get(
                    "sector", cols.get("industry")
                ),
            )

            item = members.setdefault(ticker, {
                "ticker": ticker,
                "name": (
                    str(row[name_col])
                    if name_col else ticker
                ),
                "sector": "미분류",
                "sector_type": "구성 종목 출처 분류",
                "country": "US",
                "markets": [],
            })

            if sector_col and pd.notna(
                row[sector_col]
            ):
                if (
                    market == "S&P 500"
                    or item["sector"] == "미분류"
                ):
                    item["sector"] = str(
                        row[sector_col]
                    )

            if market not in item["markets"]:
                item["markets"].append(market)

    return members


def korean_constituents():
    from pykrx import stock

    date = completed_session(
        "KR"
    ).strftime("%Y%m%d")

    members = {}

    indices = {
        "KOSPI 200": ("1028", ".KS", 200),
        "KOSDAQ 150": ("2203", ".KQ", 150),
    }

    for market, config in indices.items():
        code, suffix, expected = config

        tickers = retry(
            lambda: stock.get_index_portfolio_deposit_file(
                code, date=date
            )
        )

        tickers = sorted(set(tickers))

        if len(tickers) != expected:
            raise ValueError(
                f"{market}: unexpected member count"
            )

        for ticker in tickers:
            symbol = ticker + suffix

            try:
                name = stock.get_market_ticker_name(
                    ticker
                ) or ticker
            except Exception:
                name = ticker

            themes = [
                sector
                for sector, symbols
                in KR_SECTORS.items()
                if symbol in symbols
            ]

            members[symbol] = {
                "ticker": symbol,
                "name": name,
                "sector": (
                    themes[0]
                    if themes else "미분류"
                ),
                "sector_type": "자체 테마 표본",
                "themes": themes,
                "country": "KR",
                "markets": [market],
            }

    return members


def classify(r, prev, low=30, high=70):
    signals = []

    if prev > low and r <= low:
        signals.append("신규 과매도")

    if prev <= low and r > low:
        signals.append("과매도 탈출")

    if prev < high and r >= high:
        signals.append("신규 과매수")

    if prev >= high and r < high:
        signals.append("과매수 탈출")

    if r <= low:
        if r < prev:
            signals.append("과매도 심화")
        elif r > prev:
            signals.append("과매도 회복 중")

    if r >= high:
        if r > prev:
            signals.append("과매수 심화")
        elif r < prev:
            signals.append("과매수 완화")

    return signals


def analyze_stock(meta, frame, session):
    frame = frame[
        frame.index.date <= session
    ].copy()

    close = clean(frame["Close"])
    close = close[close > 0]

    if len(close) < 30:
        raise ValueError("RSI 데이터 부족")

    if close.index[-1].date() != session:
        raise ValueError(
            "최신 거래일 누락 또는 거래정지 가능"
        )

    frame = frame.reindex(close.index)

    if "Volume" in frame:
        last_volume = frame["Volume"].iloc[-1]

        if pd.notna(last_volume) and last_volume == 0:
            raise ValueError(
                "거래량 0 / 거래정지 가능"
            )

    r = wilder_rsi(close).dropna()

    current = float(r.iloc[-1])
    previous = float(r.iloc[-2])

    result = {
        **meta,
        **summary(close),
        "rsi": current,
        "previous_rsi": previous,
        "rsi_change": current-previous,
        "rsi_change_5d": (
            float(r.iloc[-1]-r.iloc[-6])
            if len(r) >= 6 else None
        ),
        "rsi_change_20d": (
            float(r.iloc[-1]-r.iloc[-21])
            if len(r) >= 21 else None
        ),
        "signals": classify(current, previous),
        "rsi_history": history(
            r, 252, rounded=False
        ),
        "source": "Yahoo Finance",
        "stale": False,
        "observations": len(close),
        "quality": (
            "확정 일봉 / 수정주가"
            if len(close) >= 250
            else "250거래일 미만 / 초기값 영향 가능"
        ),
        "last_success_at": NOW.isoformat(),
    }

    streak = 0

    for value in reversed(r.tolist()):
        if (
            current <= 30 and value <= 30
        ) or (
            current >= 70 and value >= 70
        ):
            streak += 1
        else:
            break

    result["streak"] = streak

    for period in [20, 60, 200]:
        average = (
            float(close.tail(period).mean())
            if len(close) >= period else None
        )

        result[f"ma{period}"] = average

        result[f"ma{period}_gap"] = (
            float(
                (close.iloc[-1]/average-1)*100
            )
            if average and average > 0
            else None
        )

    for column, key, method in [
        ("High", "high52_gap", "max"),
        ("Low", "low52_gap", "min"),
    ]:
        result[key] = None

        if column not in frame:
            continue

        cutoff = (
            close.index[-1]
            - pd.Timedelta(weeks=52)
        )

        values = pd.to_numeric(
            frame.loc[
                frame.index > cutoff, column
            ],
            errors="coerce",
        )

        if (
            close.index[0] <= cutoff
            and len(values)
            and values.notna().all()
        ):
            base = float(
                getattr(values, method)()
            )

            if base > 0:
                result[key] = float(
                    (close.iloc[-1]/base-1)*100
                )

    result["volume"] = None
    result["volume_ratio"] = None

    if "Volume" in frame:
        volume = pd.to_numeric(
            frame["Volume"],
            errors="coerce",
        ).tail(21)

        if len(volume) and pd.notna(
            volume.iloc[-1]
        ):
            result["volume"] = float(
                volume.iloc[-1]
            )

        if (
            len(volume) == 21
            and volume.notna().all()
            and (volume >= 0).all()
        ):
            average = float(
                volume.iloc[:-1].mean()
            )

            if average > 0:
                result["volume_ratio"] = float(
                    volume.iloc[-1]/average
                )

    return result


def fred(series):
    def request():
        response = requests.get(
            "https://fred.stlouisfed.org/"
            "graph/fredgraph.csv",
            params={"id": series},
            timeout=30,
        )
        response.raise_for_status()
        return response

    response = retry(request)

    frame = pd.read_csv(
        StringIO(response.text)
    )

    dates = pd.to_datetime(frame.iloc[:, 0])

    return clean(pd.Series(
        frame.iloc[:, 1].values,
        index=dates,
    ))


def collect_cnn(previous=None):
    result = {
        "value": None,
        "source": "CNN Fear & Greed Index",
        "status": "재배포 권한 확인 대기",
        "history": [],
        "stale": False,
    }

    if not ALLOW_CNN:
        return result

    try:
        def request():
            response = requests.get(
                "https://production.dataviz.cnn.io/"
                "index/fearandgreed/graphdata",
                headers={
                    "User-Agent":
                        "PersonalMarketDashboard/2.0",
                    "Accept": "application/json",
                },
                timeout=30,
            )
            response.raise_for_status()
            return response

        payload = retry(request).json()
        current = payload["fear_and_greed"]

        score = float(current["score"])

        if (
            not math.isfinite(score)
            or not 0 <= score <= 100
        ):
            raise ValueError("Invalid CNN score")

        result.update({
            "value": score,
            "rating": current.get("rating"),
            "date": current.get("timestamp"),
            "status": "정상",
            "last_success_at": NOW.isoformat(),
        })

        for key in [
            "previous_close",
            "previous_1_week",
            "previous_1_month",
            "previous_1_year",
        ]:
            try:
                value = float(current[key])

                result[key] = (
                    value if 0 <= value <= 100
                    else None
                )

            except (
                KeyError, ValueError, TypeError
            ):
                result[key] = None

        points = {}

        for row in payload.get(
            "fear_and_greed_historical", {}
        ).get("data", []):
            try:
                value = float(row["y"])

                if not 0 <= value <= 100:
                    continue

                date = datetime.fromtimestamp(
                    float(row["x"])/1000,
                    tz=timezone.utc,
                ).date().isoformat()

                points[date] = value

            except (
                KeyError, TypeError, ValueError,
                OverflowError, OSError
            ):
                continue

        result["history"] = [
            {"date": d, "value": points[d]}
            for d in sorted(points)[-365:]
        ]

        return result

    except Exception as error:
        reason = error_reason(error)

        if (
            previous
            and previous.get("value") is not None
        ):
            return {
                **previous,
                "status": reason + " / 이전 값 유지",
                "stale": True,
            }

        result["status"] = reason
        return result


def mark_stale(group, name, reason):
    if name in group:
        group[name]["stale"] = True
        group[name]["quality"] = (
            reason + " / 이전 값 유지"
        )


def collect_macro(data):
    status = data["status"]

    if not ALLOW_FRED:
        data["macro"] = {}
        status["FRED"] = "재배포 권한 확인 대기"
        return

    success = 0

    for name, series in FRED_SERIES.items():
        try:
            data["macro"][name] = {
                **summary(
                    fred(series), rate=True
                ),
                "source": "FRED / " + series,
            }

            status[name] = "정상"
            success += 1

        except Exception as error:
            reason = error_reason(error)
            mark_stale(data["macro"], name, reason)
            status[name] = reason

    status["FRED"] = (
        f"{success}/{len(FRED_SERIES)} 수집 성공"
    )


def collect_market(data):
    status = data["status"]

    if not ALLOW_YAHOO:
        for key in [
            "market", "sectors_us", "sectors_kr"
        ]:
            data[key] = {}

        status["Yahoo Finance"] = (
            "재배포 권한 확인 대기"
        )
        return

    tickers = (
        list(MARKETS.values())
        + list(US_SECTORS.values())
        + [
            t
            for group in KR_SECTORS.values()
            for t in group
        ]
    )

    prices = download_prices(tickers)
    success = 0

    for group, mapping in [
        ("market", MARKETS),
        ("sectors_us", US_SECTORS),
    ]:
        for name, ticker in mapping.items():
            try:
                data[group][name] = {
                    **summary(
                        prices[ticker]["Close"]
                    ),
                    "source": "Yahoo Finance",
                    "ticker": ticker,
                    "quality":
                        "일봉 / 장중 미확정 가능",
                }

                status[name] = "정상"
                success += 1

            except Exception as error:
                reason = error_reason(error)

                mark_stale(
                    data[group], name, reason
                )

                status[name] = reason

    for name, symbols in KR_SECTORS.items():
        rows = []

        for ticker in symbols:
            try:
                row = summary(
                    prices[ticker]["Close"]
                )
                rows.append({
                    "ticker": ticker,
                    **row,
                })
            except Exception:
                continue

        dates = {
            row["date"] for row in rows
        }

        if (
            len(rows) == len(symbols)
            and len(dates) == 1
        ):
            returns = [
                row["change_pct"]
                for row in rows
            ]

            average = sum(returns)/len(returns)

            data["sectors_kr"][name] = {
                "value": average,
                "change_pct": average,
                "members": rows,
                "coverage":
                    f"{len(rows)}/{len(symbols)}",
                "date": rows[0]["date"],
                "source": "자체 테마 표본 / 동일가중",
                "unit": "%",
                "stale": False,
            }

        else:
            mark_stale(
                data["sectors_kr"],
                name,
                "표본 일부 누락 또는 기준일 불일치",
            )

    total = len(MARKETS)+len(US_SECTORS)

    status["Yahoo Finance"] = (
        f"경제지표 {success}/{total} 수집 성공"
    )


def refresh_universe(data, country, loader):
    cache = data.setdefault("universe", {})
    timestamps = data.setdefault(
        "universe_updated_at", {}
    )

    previous = {
        ticker: item
        for ticker, item in cache.items()
        if item.get("country") == country
    }

    try:
        age = (
            NOW
            - datetime.fromisoformat(
                timestamps[country]
            )
        ).total_seconds()/86400
    except (KeyError, ValueError, TypeError):
        age = 999

    if previous and age < 7:
        return previous, True

    try:
        fresh = loader()

        if not fresh:
            raise ValueError("Empty universe")

        timestamps[country] = NOW.isoformat()

        return fresh, True

    except Exception as error:
        data["status"][
            f"{country} 구성 종목"
        ] = (
            error_reason(error)
            + " / 이전 목록 사용"
        )

        return previous, False


def valid_rsi(row):
    value = row.get("rsi")

    return (
        isinstance(value, (int, float))
        and math.isfinite(value)
        and 0 <= value <= 100
        and not row.get("stale", False)
    )


def rsi_statistics(rows):
    valid = [
        row for row in rows
        if valid_rsi(row)
    ]

    values = [
        row["rsi"] for row in valid
    ]

    n = len(values)

    def share(count):
        return count/n*100 if n else None

    def mean_field(key):
        nums = [
            row[key]
            for row in valid
            if isinstance(
                row.get(key), (int, float)
            )
            and math.isfinite(row[key])
        ]

        return (
            sum(nums)/len(nums)
            if nums else None
        )

    low = sum(v <= 30 for v in values)
    high = sum(v >= 70 for v in values)

    return {
        "total": len(rows),
        "valid": n,
        "coverage": (
            n/len(rows)*100 if rows else None
        ),
        "oversold": low,
        "overbought": high,
        "oversold_pct": share(low),
        "overbought_pct": share(high),
        "extreme_oversold_pct": share(
            sum(v <= 20 for v in values)
        ),
        "extreme_overbought_pct": share(
            sum(v >= 80 for v in values)
        ),
        "average_rsi": (
            sum(values)/n if n else None
        ),
        "median_rsi": (
            float(pd.Series(values).median())
            if n else None
        ),
        "average_change": mean_field(
            "change_pct"
        ),
        "average_return_20d": mean_field(
            "return_20d"
        ),
    }


def collect_rsi(data):
    status = data["status"]

    if not ALLOW_YAHOO or not ALLOW_MEMBERS:
        for key in [
            "stocks", "universe",
            "universe_updated_at",
            "rsi_summary", "rsi_history",
            "sector_rsi", "rsi_coverage",
        ]:
            data[key] = {}

        status["RSI"] = (
            "재배포 권한 확인 대기"
        )
        return

    old = data.get("stocks", {})
    members = {}
    stocks = {}
    country_status = {}
    sessions = {}

    loaders = [
        ("US", constituents),
    ]

    if ALLOW_KR_MEMBERS:
        loaders.append(
            ("KR", korean_constituents)
        )
    else:
        status["KR 구성 종목"] = (
            "재배포 권한 확인 대기"
        )

    for country, loader in loaders:
        selected, refresh_ok = refresh_universe(
            data, country, loader
        )

        members.update(selected)

        try:
            session = completed_session(country)
            sessions[country] = str(session)

        except Exception as error:
            for ticker, meta in selected.items():
                stocks[ticker] = {
                    **old.get(ticker, {}),
                    **meta,
                    "stale": True,
                    "error": error_reason(error),
                }

            country_status[country] = {
                "total": len(selected),
                "success": 0,
                "failed": len(selected),
                "universe_ok": refresh_ok,
            }
            continue

        pending = []

        for ticker, meta in selected.items():
            previous = old.get(ticker, {})

            if (
                previous.get("date") == str(session)
                and valid_rsi(previous)
                and "ma200" in previous
                and "observations" in previous
            ):
                stocks[ticker] = {
                    **previous,
                    **meta,
                }

            else:
                pending.append(ticker)

        prices = download_prices(pending)

        for ticker in pending:
            meta = selected[ticker]

            try:
                if ticker not in prices:
                    raise ValueError(
                        "종목 가격 수집 실패"
                    )

                stocks[ticker] = analyze_stock(
                    meta,
                    prices[ticker],
                    session,
                )

            except Exception as error:
                stocks[ticker] = {
                    **old.get(ticker, {}),
                    **meta,
                    "stale": True,
                    "error": str(error)
                        if isinstance(error, ValueError)
                        else error_reason(error),
                }

        success = sum(
            valid_rsi(stocks[ticker])
            for ticker in selected
        )

        country_status[country] = {
            "total": len(selected),
            "success": success,
            "failed": len(selected)-success,
            "date": str(session),
            "universe_ok": refresh_ok,
        }

        if not selected:
            status[f"{country} RSI"] = (
                "구성 종목 수집 실패"
            )
        else:
            status[f"{country} RSI"] = (
                f"{success}/{len(selected)} 정상"
            )

    data["universe"] = members
    data["stocks"] = stocks

    if not ALLOW_KR_MEMBERS:
        data.get(
            "universe_updated_at", {}
        ).pop("KR", None)

    success = sum(
        valid_rsi(row)
        for row in stocks.values()
    )

    data["rsi_coverage"] = {
        "total": len(members),
        "success": success,
        "failed": len(members)-success,
        "date": NOW.isoformat(),
        "sessions": sessions,
        "countries": country_status,
    }

    status["RSI"] = (
        "전체 수집 실패"
        if success == 0
        else "정상"
        if (
            success == len(members)
            and all(
                x["universe_ok"]
                and x["total"] > 0
                for x in country_status.values()
            )
        )
        else "일부 수집 실패"
    )

    summaries = {}
    sectors = {}
    past = data.get("rsi_history", {})

    for market in INDEX_NAMES:
        rows = [
            row for row in stocks.values()
            if market in row.get("markets", [])
        ]

        country = (
            "KR" if market.startswith("KOS")
            else "US"
        )

        if country == "KR" and not ALLOW_KR_MEMBERS:
            past.pop(market, None)
            continue

        stats = rsi_statistics(rows)

        stats["date"] = sessions.get(country)

        summaries[market] = stats

        if (
            stats["valid"] > 0
            and stats["date"]
            and country_status.get(
                country, {}
            ).get("universe_ok")
        ):
            points = {
                p["date"]: p
                for p in past.get(market, [])
            }

            points[stats["date"]] = {
                "date": stats["date"],
                "oversold_pct":
                    stats["oversold_pct"],
                "overbought_pct":
                    stats["overbought_pct"],
                "valid": stats["valid"],
                "total": stats["total"],
            }

            past[market] = [
                points[d]
                for d in sorted(points)[-252:]
            ]

    for row in stocks.values():
        key = (
            row.get("country", "")
            + " / "
            + row.get("sector", "미분류")
        )

        sectors.setdefault(key, []).append(row)

    data["rsi_summary"] = summaries

    data["sector_rsi"] = {
        key: rsi_statistics(rows)
        for key, rows in sectors.items()
    }

    data["rsi_history"] = past


def validate(obj):
    if isinstance(obj, dict):
        for value in obj.values():
            validate(value)

    elif isinstance(obj, list):
        for value in obj:
            validate(value)

    elif isinstance(obj, float):
        if not math.isfinite(obj):
            raise ValueError(
                "Non-finite JSON value"
            )


def main():
    try:
        data = json.loads(
            OUTPUT.read_text(encoding="utf-8")
        )

        if not isinstance(data, dict):
            data = {}

    except (FileNotFoundError, ValueError):
        data = {}

    for key in [
        "market", "macro",
        "sectors_us", "sectors_kr",
        "stocks", "universe",
        "rsi_summary", "sector_rsi",
        "rsi_history", "rsi_coverage",
    ]:
        data.setdefault(key, {})

    data["status"] = {}
    data["version"] = "2.0"
    data["updated_at"] = NOW.isoformat()

    collect_macro(data)
    collect_market(data)

    data["fear_greed"] = collect_cnn(
        data.get("fear_greed")
    )

    data["status"]["CNN Fear & Greed"] = (
        data["fear_greed"]["status"]
    )

    try:
        collect_rsi(data)

    except Exception as error:
        data["status"]["RSI"] = (
            error_reason(error)
            + " / 이전 데이터 확인 필요"
        )

        for row in data.get(
            "stocks", {}
        ).values():
            row["stale"] = True

        data["rsi_summary"] = {}
        data["sector_rsi"] = {}

        data["rsi_coverage"] = {
            "total": len(data.get("stocks", {})),
            "success": 0,
            "failed": len(data.get("stocks", {})),
            "date": NOW.isoformat(),
        }

    data["status"]["ECOS"] = "미연동"

    market_count = sum(
        not row.get("stale", False)
        for key in [
            "market", "macro",
            "sectors_us", "sectors_kr",
        ]
        for row in data[key].values()
    )

    stock_count = sum(
        valid_rsi(row)
        for row in data["stocks"].values()
    )

    cnn_ok = (
        data["fear_greed"].get("value")
        is not None
        and not data["fear_greed"].get("stale")
    )

    data["status"]["전체 수집"] = (
        "유효 데이터 있음 / 공급처별 상태 확인"
        if market_count or stock_count or cnn_ok
        else "유효 데이터 없음"
    )

    validate(data)

    temp = OUTPUT.with_suffix(".tmp")

    temp.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )

    temp.replace(OUTPUT)

    print(
        "Market observations:", market_count,
        "Valid RSI stocks:", stock_count,
        "CNN available:", cnn_ok,
    )


if __name__ == "__main__":
    main()
