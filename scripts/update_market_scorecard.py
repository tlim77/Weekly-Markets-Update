#!/usr/bin/env python3
"""Build the daily US and Singapore market-conditions scorecard.

Prices are daily Yahoo Finance historical closes retrieved with yfinance.
This is a convenience data feed, not an exchange-certified feed. The script
keeps the previous valid market block if a new source fetch fails validation.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import sys
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.request import Request, urlopen

import pandas as pd
import exchange_calendars as xcals
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "market-scorecard.json"
STI_FILE = ROOT / "data" / "sti-constituents.json"
STI_CLOSES_FILE = ROOT / "data" / "sti-closes.json"
SP500_CLOSES_FILE = ROOT / "data" / "sp500-closes.json"
SP500_URL = (
    "https://raw.githubusercontent.com/datasets/"
    "s-and-p-500-companies-financials/main/data/constituents.csv"
)
SECTORS = ["XLK", "XLC", "XLF", "XLY", "XLP", "XLV",
           "XLI", "XLE", "XLB", "XLRE", "XLU"]


def download_sp500_symbols() -> list[str]:
    req = Request(SP500_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(req, timeout=30) as response:
        rows = csv.DictReader(io.StringIO(response.read().decode("utf-8-sig")))
        symbols = []
        for row in rows:
            symbol = (row.get("Symbol") or row.get("symbol") or "").strip()
            if symbol:
                symbols.append(symbol.replace(".", "-"))
    if len(symbols) < 450:
        raise RuntimeError(f"Unexpected S&P 500 universe size: {len(symbols)}")
    return sorted(set(symbols))


def download_prices(tickers: list[str], period: str = "18mo") -> dict[str, pd.Series]:
    """Download in modest batches; tolerate individual ticker failures."""
    result: dict[str, pd.Series] = {}
    unique = list(dict.fromkeys(tickers))
    for start in range(0, len(unique), 70):
        batch = unique[start:start + 70]
        try:
            frame = yf.download(
                tickers=batch,
                period=period,
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False,
                timeout=35,
            )
        except Exception as exc:
            print(f"Batch {start // 70 + 1} download failed: {exc}", file=sys.stderr)
            continue
        if frame is None or frame.empty:
            continue
        for ticker in batch:
            try:
                if isinstance(frame.columns, pd.MultiIndex):
                    levels = [frame.columns.get_level_values(i) for i in range(frame.columns.nlevels)]
                    if ticker in levels[0]:
                        series = frame[ticker]["Close"]
                    elif ticker in levels[-1]:
                        series = frame.xs(ticker, axis=1, level=-1)["Close"]
                    else:
                        continue
                else:
                    if len(batch) != 1 or "Close" not in frame.columns:
                        continue
                    series = frame["Close"]
                series = pd.to_numeric(series, errors="coerce").dropna()
                if not series.empty:
                    series.index = pd.to_datetime(series.index).tz_localize(None)
                    result[ticker] = series[~series.index.duplicated(keep="last")].sort_index()
            except Exception:
                continue
    return result


def latest_on_or_before(series: pd.Series, as_of: pd.Timestamp) -> pd.Series:
    return series.loc[series.index <= as_of]



def load_close_cache(path: Path = STI_CLOSES_FILE) -> dict[str, float]:
    """Verified STI closes recorded by previous scorecard runs.

    Yahoo occasionally omits an interior STI session from its daily history
    (e.g. Tue 22 Dec 2026), which left that day's and the next day's weekly
    bars "pending" even though the closes had already been published here.
    The cache only ever holds closes this job itself published and verified,
    so filling from it never invents data.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {str(day): float(close) for day, close in payload.get("closes", {}).items()}
    except Exception:
        return {}


def record_close(day: pd.Timestamp, close: float, path: Path, label: str) -> None:
    """Persist today's verified index close for future weekly-bar fallback."""
    closes = load_close_cache(path)
    closes[day.strftime("%Y-%m-%d")] = round(float(close), 2)
    payload = {
        "note": f"Verified {label} closes recorded by the scorecard job each run. "
                "Used only to fill a session Yahoo omits from its daily history; never estimated.",
        "closes": dict(sorted(closes.items())),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def fill_cache_gaps(prices: pd.Series, through: pd.Timestamp,
                    path: Path = STI_CLOSES_FILE, label: str = "STI") -> pd.Series:
    """Fill sessions Yahoo omitted using previously published verified closes."""
    filled = prices.copy()
    for day_text, close in load_close_cache(path).items():
        stamp = pd.Timestamp(day_text)
        if stamp <= through and stamp not in filled.index:
            filled.loc[stamp] = close
            print(f"Filled missing {label} close for {day_text} from verified-close cache")
    return filled.sort_index()


# SGX closed days 2027 (exchange_calendars XSES data ends 2026-12-31 even in
# latest release). Half-days 5 Feb, 24 & 31 Dec 2027 are sessions, not listed.
SGX_CLOSED_2027 = {
    "2027-01-01", "2027-02-08", "2027-03-10", "2027-03-26",
    "2027-05-17", "2027-05-20", "2027-08-09", "2027-10-28",
}


def session_dates_between(calendar_name: str, start, end) -> set:
    """Session dates in [start, end], falling back past calendar data end.

    Beyond the bundled calendar's last session, weekdays count as sessions
    except known SGX 2027 closed days for XSES.
    """
    calendar = xcals.get_calendar(calendar_name)
    last = calendar.last_session.date()
    dates = set()
    if start <= last:
        range_end = min(end, last)
        dates = {s.date() for s in calendar.sessions_in_range(start.isoformat(), range_end.isoformat())}
    day = max(start, last + timedelta(days=1))
    while day <= end:
        if day.weekday() < 5 and not (calendar_name == "XSES" and day.isoformat() in SGX_CLOSED_2027):
            dates.add(day)
        day += timedelta(days=1)
    return dates


def weekly_market_status(index_series: pd.Series, calendar_name: str) -> dict:
    """Return Singapore-calendar week's weekday closes, distinguishing holidays from missing data."""
    # Both markets use the Singapore calendar week so their bars reset together
    # at Monday 00:00 Singapore time, even while the US is still on Sunday.
    today = pd.Timestamp.now(tz="Asia/Singapore").date()
    monday = today - timedelta(days=today.weekday())
    friday = monday + timedelta(days=4)
    session_dates = session_dates_between(calendar_name, monday, friday)
    days = []
    prices = index_series.dropna().sort_index().copy()
    if calendar_name == "XSES":
        prices = fill_cache_gaps(prices, pd.Timestamp(friday), STI_CLOSES_FILE, "STI")
    elif calendar_name == "XNYS":
        prices = fill_cache_gaps(prices, pd.Timestamp(friday), SP500_CLOSES_FILE, "S&P 500")
    # Calculate each day's move against the immediately preceding exchange
    # session, never merely the previous row returned by the data provider.
    # Yahoo occasionally omits an interior STI row; using the prior available
    # row would then turn a two-session move into a misleading one-day return.
    calendar = xcals.get_calendar(calendar_name)
    for offset, label in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri"]):
        day = monday + timedelta(days=offset)
        day_text = day.isoformat()
        if day not in session_dates:
            days.append({"day": label, "date": day_text, "status": "holiday"})
            continue
        if day > today:
            days.append({"day": label, "date": day_text, "status": "pending"})
            continue

        stamp = pd.Timestamp(day)
        if stamp not in prices.index and calendar_name == "XSES":
            try:
                _, close = fetch_yahoo_sti_direct(stamp)
                prices.loc[stamp] = close
                prices = prices.sort_index()
            except Exception as exc:
                # Verified fallback for a delayed/missing Yahoo daily candle.
                # 15 Dec 2026 close: 4,759.52 (Investing.com historical data).
                verified_sti_closes = {
                    "2026-12-15": (4759.52, "Investing.com verified historical close")
                }
                fallback = verified_sti_closes.get(day_text)
                if fallback:
                    prices.loc[stamp] = fallback[0]
                    prices = prices.sort_index()
                    print(f"Filled missing STI close for {day_text} from {fallback[1]}")
                else:
                    print(f"Could not fill missing STI close for {day_text}: {exc}", file=sys.stderr)

        prior_sessions = sorted(session_dates_between(
            calendar_name, day - timedelta(days=10), day - timedelta(days=1)))
        if stamp not in prices.index or not prior_sessions:
            days.append({"day": label, "date": day_text, "status": "pending"})
            continue

        previous_day = pd.Timestamp(prior_sessions[-1]).normalize()
        if previous_day not in prices.index and calendar_name == "XSES":
            try:
                _, close = fetch_yahoo_sti_direct(previous_day)
                prices.loc[previous_day] = close
                prices = prices.sort_index()
            except Exception as exc:
                verified_sti_closes = {
                    "2026-12-15": (4759.52, "Investing.com verified historical close")
                }
                fallback = verified_sti_closes.get(previous_day.strftime("%Y-%m-%d"))
                if fallback:
                    prices.loc[previous_day] = fallback[0]
                    prices = prices.sort_index()
                    print(f"Filled previous STI close for {previous_day.date()} from {fallback[1]}")
                else:
                    print(f"Could not fill previous STI close for {previous_day.date()}: {exc}", file=sys.stderr)

        if previous_day not in prices.index:
            days.append({"day": label, "date": day_text, "status": "pending"})
            continue

        change = (float(prices.loc[stamp]) / float(prices.loc[previous_day]) - 1.0) * 100.0
        status = "flat" if abs(change) < 0.00005 else ("up" if change > 0 else "down")
        days.append({"day": label, "date": day_text, "status": status,
                     "change_pct": round(change, 2)})
    return {"week_start": monday.isoformat(), "days": days}


def trend_score(index_series: pd.Series) -> tuple[int, dict]:
    s = index_series.dropna()
    if len(s) < 205:
        raise RuntimeError("Insufficient index history for 200-day trend")
    close = float(s.iloc[-1])
    sma50 = float(s.tail(50).mean())
    sma200 = float(s.tail(200).mean())
    score = (50 if close > sma50 else -50) + (50 if sma50 > sma200 else -50)
    return score, {"close": close, "sma50": sma50, "sma200": sma200,
                   "above_50d": close > sma50, "golden_trend": sma50 > sma200}


def breadth(prices: dict[str, pd.Series], symbols: list[str], as_of: pd.Timestamp,
            minimum_fraction: float) -> tuple[float, int, int]:
    above = 0
    valid = 0
    for symbol in symbols:
        series = prices.get(symbol)
        if series is None:
            continue
        s = latest_on_or_before(series, as_of)
        if len(s) < 55:
            continue
        # Exclude symbols whose latest available close is stale by more than four days.
        if (as_of - s.index[-1]).days > 4:
            continue
        valid += 1
        if float(s.iloc[-1]) > float(s.tail(50).mean()):
            above += 1
    if valid < math.ceil(len(symbols) * minimum_fraction):
        raise RuntimeError(
            f"Insufficient constituent coverage: {valid}/{len(symbols)}"
        )
    return above / valid * 100.0, above, valid


def momentum_score(index_series: pd.Series) -> tuple[float, int]:
    s = index_series.dropna()
    if len(s) < 22:
        raise RuntimeError("Insufficient history for 20-day momentum")
    ret = float(s.iloc[-1] / s.iloc[-21] - 1.0)
    return ret * 100.0, max(-100, min(100, round(ret * 2000)))


def classify(score: float) -> str:
    if score >= 40:
        return "Strongly bullish"
    if score >= 15:
        return "Bullish"
    if score > -15:
        return "Neutral"
    if score > -40:
        return "Bearish"
    return "Strongly bearish"


def vix_label(value: float) -> str:
    if value < 15:
        return "Calm"
    if value <= 20:
        return "Normal"
    if value <= 30:
        return "Elevated"
    return "High Stress"


def singapore_volatility(index_series: pd.Series) -> tuple[str, dict]:
    returns = index_series.pct_change().dropna()

    def measure(window: int) -> tuple[float, str, dict]:
        # Each horizon is compared with its own historical distribution. In
        # particular, 5-day volatility must not be classified against 20-day
        # thresholds because the two rolling measures have different scales.
        rolling = returns.rolling(window).std() * math.sqrt(252) * 100
        valid = rolling.dropna()
        if len(valid) < 252:
            raise RuntimeError(
                f"Insufficient STI history for {window}-day volatility thresholds"
            )
        current = float(valid.iloc[-1])
        history = valid.tail(1260)
        p25, p75, p90 = [
            float(history.quantile(q)) for q in (0.25, 0.75, 0.90)
        ]
        if current < p25:
            label = "Calm"
        elif current < p75:
            label = "Normal"
        elif current < p90:
            label = "Elevated"
        else:
            label = "High Stress"
        thresholds = {
            "calm_below": round(p25, 2),
            "normal_below": round(p75, 2),
            "elevated_below": round(p90, 2),
        }
        return current, label, thresholds

    current_20d, label_20d, thresholds_20d = measure(20)
    current_5d, label_5d, thresholds_5d = measure(5)
    return f"{label_20d} · {current_20d:.1f}% annualised", {
        "realised_20d_annualised_pct": round(current_20d, 2),
        "thresholds_pct": thresholds_20d,
        "realised_5d_annualised_pct": round(current_5d, 2),
        "volatility_5d_label": label_5d,
        "thresholds_5d_pct": thresholds_5d,
        "threshold_method": (
            "Separate rolling 20-day and 5-day annualised realised volatility "
            "measures, each classified against its own trailing five-year "
            "25th, 75th and 90th percentile thresholds."
        )
    }


def select_us_index_series(prices: dict[str, pd.Series],
                            expected_session: pd.Timestamp) -> tuple[pd.Series, str]:
    """Select a completed S&P 500 index close; use SPY only as a rebased last resort."""
    for symbol in ("^SPX", "^GSPC"):
        series = prices.get(symbol)
        if series is None:
            continue
        completed = series.loc[series.index.normalize() <= expected_session].dropna()
        if not completed.empty and completed.index[-1].normalize() == expected_session:
            return completed.copy(), f"Yahoo Finance {symbol}"

    spy = prices.get("SPY")
    if spy is not None:
        spy = spy.loc[spy.index.normalize() <= expected_session].dropna()
        if not spy.empty and spy.index[-1].normalize() == expected_session:
            # Rebase SPY's price history to the latest available S&P 500 index
            # close so the scorecard continues to display index-like levels.
            anchors = []
            for symbol in ("^SPX", "^GSPC"):
                anchor = prices.get(symbol)
                if anchor is None:
                    continue
                common = anchor.dropna().index.intersection(spy.dropna().index)
                if len(common):
                    day = common[-1]
                    anchors.append((day, float(anchor.loc[day]), float(spy.loc[day]), symbol))
            if anchors:
                day, index_close, spy_close, symbol = max(anchors, key=lambda item: item[0])
                if spy_close > 0:
                    rebased = spy * (index_close / spy_close)
                    return rebased, f"Yahoo Finance SPY, rebased to {symbol} on {day.date()}"
    latest = {}
    for symbol in ("^SPX", "^GSPC", "SPY"):
        series = prices.get(symbol)
        latest[symbol] = str(series.dropna().index[-1].date()) if series is not None and not series.dropna().empty else "none"
    raise RuntimeError(
        f"No S&P 500 proxy has a completed close for {expected_session.date()}; "
        f"latest available rows: {latest}"
    )


def build_us() -> tuple[dict, str]:
    symbols = download_sp500_symbols()
    universe = symbols + ["^SPX", "^GSPC", "SPY", "^VIX"] + SECTORS
    prices = download_prices(universe, "18mo")
    if "^VIX" not in prices:
        raise RuntimeError("VIX history unavailable")
    # US scorecard remains anchored to the regular NYSE close. Ignore Yahoo's
    # in-progress daily candle during extended/23-hour trading or manual runs.
    expected_session = latest_completed_session(
        "XNYS", "America/New_York", 16, 15
    )
    index, index_source = select_us_index_series(prices, expected_session)
    as_of = expected_session
    index = latest_on_or_before(index, as_of)
    index = fill_cache_gaps(index, as_of, SP500_CLOSES_FILE, "S&P 500")
    if "SPY" not in index_source:
        record_close(as_of, float(index.loc[as_of]), SP500_CLOSES_FILE, "S&P 500")
    trend, trend_detail = trend_score(index)
    pct_above, above, covered = breadth(prices, symbols, as_of, 0.80)
    sector_above = 0
    sector_valid = 0
    for ticker in SECTORS:
        series = prices.get(ticker)
        if series is None:
            continue
        s = latest_on_or_before(series, as_of)
        if len(s) >= 55 and (as_of - s.index[-1]).days <= 4:
            sector_valid += 1
            if float(s.iloc[-1]) > float(s.tail(50).mean()):
                sector_above += 1
    if sector_valid < 9:
        raise RuntimeError(f"Insufficient sector ETF coverage: {sector_valid}/11")
    sector_pct = sector_above / sector_valid * 100
    sector_component = (sector_pct - 50) * 2
    breadth_component = (pct_above - 50) * 2
    momentum_pct, momentum_component = momentum_score(index)

    # Keep the score calculation auditable: each raw component is normalised
    # to the -100..+100 scale, then multiplied by its published weight.
    weights = {
        "index_trend": 0.35,
        "market_breadth": 0.30,
        "sector_participation": 0.20,
        "momentum": 0.15,
    }
    components = {
        "index_trend": trend,
        "market_breadth": breadth_component,
        "sector_participation": sector_component,
        "momentum": momentum_component,
    }
    contributions = {
        name: components[name] * weight
        for name, weight in weights.items()
    }
    composite = sum(contributions.values())
    if not math.isclose(sum(weights.values()), 1.0, abs_tol=1e-12):
        raise RuntimeError("US score weights do not sum to 100%")
    if not math.isclose(composite, sum(contributions.values()), abs_tol=1e-9):
        raise RuntimeError("US score component reconciliation failed")
    market_state = classify(composite)
    print(
        "US score audit: "
        + "; ".join(
            f"{name}={components[name]:+.2f} × {weights[name]:.0%} "
            f"→ {contributions[name]:+.2f}"
            for name in weights
        )
        + f"; total={composite:+.2f}; state={market_state}"
    )
    vix_series = prices["^VIX"]
    vix_series = latest_on_or_before(vix_series, as_of)
    if vix_series.empty or (as_of - vix_series.index[-1]).days > 4:
        raise RuntimeError("VIX observation is stale")
    vix = float(vix_series.iloc[-1])
    summary = (
        f"{above}/{covered} S&P 500 stocks above their 50-day average; "
        f"{sector_above}/{sector_valid} sectors above their 50-day average; "
        f"S&P 500 20-day momentum {momentum_pct:+.1f}%."
    )
    return {
        "market_state": market_state,
        "summary": summary,
        "score_components": {
            name: {
                "raw_score": round(components[name], 2),
                "weight_pct": round(weights[name] * 100, 2),
                "weighted_contribution": round(contributions[name], 2),
            }
            for name in weights
        },
        "volatility": f"{vix_label(vix)} · VIX {vix:.1f}",
        "as_of": as_of.strftime("%Y-%m-%d"),
        "directional_score": round(composite, 1),
        "indicators": {
            "index_close": round(trend_detail["close"], 2),
            "sma_50": round(trend_detail["sma50"], 2),
            "sma_200": round(trend_detail["sma200"], 2),
            "constituents_above_50d_pct": round(pct_above, 1),
            "constituents_covered": covered,
            "sector_etfs_above_50d": sector_above,
            "sector_etfs_covered": sector_valid,
            "momentum_20d_pct": round(momentum_pct, 2),
            "vix": round(vix, 2)
        },
        "weekly_status": weekly_market_status(index, "XNYS"),
        "index_data_source": index_source
    }, as_of.strftime("%Y-%m-%d")


def fetch_yahoo_sti_direct(target_date: pd.Timestamp) -> tuple[pd.Timestamp, float]:
    """Fetch the exact requested completed STI session from Yahoo's chart endpoint."""

    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/%5ESTI"
        "?range=5y&interval=1d&events=history"
        f"&_={int(datetime.now(timezone.utc).timestamp())}"
    )
    req = Request(url, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    })
    with urlopen(req, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    closes = result["indicators"]["quote"][0].get("close") or []
    exchange_tz = result.get("meta", {}).get("exchangeTimezoneName", "UTC")
    observations = [
        (pd.Timestamp(datetime.fromtimestamp(ts, ZoneInfo(exchange_tz)).date()),
         float(close))
        for ts, close in zip(timestamps, closes)
        if close is not None
    ]
    target = target_date.normalize()
    matching = [item for item in observations if item[0] == target]
    if not matching:
        latest = max((item[0] for item in observations), default=None)
        raise RuntimeError(
            f"Yahoo direct chart endpoint has no close for {target.date()} "
            f"(latest available row: {latest.date() if latest is not None else 'none'})"
        )
    return matching[-1]


def fetch_sgx_sti_close(target_date: pd.Timestamp) -> tuple[pd.Timestamp, float]:
    """Fetch the official STI close from SGX when Yahoo is late.

    Only accepts the SGX indices feed entry whose trading date is exactly
    the expected completed session; never an intraday or stale value.
    """
    req = Request(
        "https://api.sgx.com/indices/v1.0",
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urlopen(req, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    for item in payload.get("data", []):
        if item.get("pid") != ".STI":
            continue
        trading_date = str(item.get("trading_time", ""))[:8]
        if trading_date != target_date.strftime("%Y%m%d"):
            raise RuntimeError(
                f"SGX STI trading date {trading_date or 'missing'} "
                f"is not {target_date.date()}"
            )
        close = float(item.get("lp") or 0)
        if not math.isfinite(close) or close <= 0:
            raise RuntimeError("SGX STI close missing or invalid")
        return target_date.normalize(), close
    raise RuntimeError("SGX indices feed has no STI entry")


def latest_completed_session(
    calendar_name: str,
    timezone_name: str = "Asia/Singapore",
    close_hour: int = 17,
    close_minute: int = 10,
) -> pd.Timestamp:
    """Return the latest session whose regular close and closing buffer have passed."""
    local_now = datetime.now(ZoneInfo(timezone_name))
    today = local_now.date()
    if (local_now.hour, local_now.minute) < (close_hour, close_minute):
        today -= timedelta(days=1)
    sessions = session_dates_between(calendar_name, today - timedelta(days=10), today)
    if not sessions:
        raise RuntimeError(f"No recent sessions returned for {calendar_name}")
    return pd.Timestamp(max(sessions)).normalize()


def build_singapore() -> tuple[dict, str]:
    sti_data = json.loads(STI_FILE.read_text(encoding="utf-8"))
    constituents = sti_data["tickers"]
    symbols = [x["ticker"] for x in constituents]
    prices = download_prices(["^STI"] + symbols, "5y")
    if "^STI" not in prices:
        raise RuntimeError("STI index history unavailable")
    index = prices["^STI"].copy()
    expected_session = latest_completed_session("XSES")

    # Never use an in-progress/current Singapore trading day's candle. The
    # scorecard must reflect the latest completed SGX session, even if Yahoo
    # publishes a row dated today before the market has closed.
    index = index.loc[index.index.normalize() <= expected_session]
    if index.empty or index.index[-1].normalize() < expected_session:
        yfinance_date = index.index[-1].date() if not index.empty else "none"
        print(
            f"Yahoo yfinance STI is stale ({yfinance_date}); "
            f"retrying direct Yahoo chart endpoint for {expected_session.date()}",
            file=sys.stderr,
        )
        try:
            direct_date, direct_close = fetch_yahoo_sti_direct(expected_session)
            if direct_date != expected_session:
                raise RuntimeError(f"Yahoo returned {direct_date.date()} instead of {expected_session.date()}")
            source = "direct Yahoo endpoint"
        except Exception as yahoo_error:
            try:
                direct_date, direct_close = fetch_sgx_sti_close(expected_session)
                source = "SGX official closing value (Yahoo late)"
            except Exception as sgx_error:
                print(f"SGX fallback unavailable: {sgx_error}", file=sys.stderr)
                direct_date = None
            if direct_date is not None:
                pass
            else:
                # One-off verified fallbacks for delayed Yahoo STI publication.
              # 25 Nov: FT historical prices and SGX both reported 4,930.83.
              # 9 Dec: official SGX closing value was 4,906.18.
              verified_sti_closes = {
                  "2026-11-25": (4930.83, "FT/SGX verified historical close"),
                  "2026-12-09": (4906.18, "SGX official closing value")
              }
              fallback = verified_sti_closes.get(expected_session.strftime("%Y-%m-%d"))
              if fallback is None:
                  raise RuntimeError(
                      f"STI data stale: yfinance through {yfinance_date}; "
                      f"direct Yahoo failed: {yahoo_error}"
                  ) from yahoo_error
              direct_close, source = fallback
              direct_date = expected_session
        index.loc[direct_date] = direct_close
        index = index.sort_index()
        print(
            f"STI latest completed close refreshed from {source}: "
            f"{direct_date.date()} = {direct_close:.2f}"
        )
    as_of = expected_session
    index = latest_on_or_before(index, as_of)
    index = fill_cache_gaps(index, as_of, STI_CLOSES_FILE, "STI")
    record_close(as_of, float(index.loc[as_of]), STI_CLOSES_FILE, "STI")
    trend, trend_detail = trend_score(index)
    pct_above, above, covered = breadth(prices, symbols, as_of, 0.75)
    momentum_pct, momentum_component = momentum_score(index)
    # Singapore has no directly comparable 11-sector ETF basket. Renormalise
    # the agreed trend/breadth/momentum weights to total 100%.
    breadth_component = (pct_above - 50) * 2
    composite = trend * .4375 + breadth_component * .375 + momentum_component * .1875
    vol_label, vol_detail = singapore_volatility(index)
    summary = (
        f"{above}/{covered} STI constituents above their 50-day average; "
        f"STI 20-day momentum {momentum_pct:+.1f}%."
    )
    return {
        "market_state": classify(composite),
        "summary": summary,
        "volatility": vol_label,
        "as_of": as_of.strftime("%Y-%m-%d"),
        "directional_score": round(composite, 1),
        "indicators": {
            "index_close": round(trend_detail["close"], 2),
            "sma_50": round(trend_detail["sma50"], 2),
            "sma_200": round(trend_detail["sma200"], 2),
            "constituents_above_50d_pct": round(pct_above, 1),
            "constituents_covered": covered,
            "momentum_20d_pct": round(momentum_pct, 2),
            **vol_detail
        },
        "weekly_status": weekly_market_status(index, "XSES")
    }, as_of.strftime("%Y-%m-%d")


def blank_weekly_status(calendar_name: str) -> dict:
    """New Singapore-calendar week with all bars reset (pending/holiday).

    Lets the Monday Singapore run reset the US 'week at a glance' bars too,
    instead of showing last week's US bars until Tuesday's US run.
    """
    today = pd.Timestamp.now(tz="Asia/Singapore").date()
    monday = today - timedelta(days=today.weekday())
    friday = monday + timedelta(days=4)
    session_dates = session_dates_between(calendar_name, monday, friday)
    days = []
    for offset, label in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri"]):
        day = monday + timedelta(days=offset)
        status = "pending" if day in session_dates else "holiday"
        days.append({"day": label, "date": day.isoformat(), "status": status})
    return {"week_start": monday.isoformat(), "days": days}


def main() -> None:
    parser = argparse.ArgumentParser(description="Update US and/or Singapore market scorecards.")
    parser.add_argument("--market", choices=("both", "us", "singapore"), default="both")
    args = parser.parse_args()
    existing = {}
    if OUT.exists():
        try:
            existing = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    data = {
        "status": "partial",
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "market_data_as_of": existing.get("market_data_as_of") or {},
        "weekly_status": existing.get("weekly_status", {}),
        "us": existing.get("us", {}),
        "singapore": existing.get("singapore", {}),
        "sources": {
            "prices": "Yahoo Finance historical daily closes via yfinance; S&P 500 index priority: ^SPX, then ^GSPC, then SPY rebased to the latest overlapping index close. Delayed/availability may vary.",
            "sp500_universe": SP500_URL,
            "sti_universe": "data/sti-constituents.json; State Street SPDR STI ETF prospectus and FTSE Russell September 2026 review."
        },
        "methodology": {
            "us_weights_pct": {"index_trend": 35, "market_breadth": 30, "sector_participation": 20, "momentum": 15},
            "singapore_weights_pct": {"index_trend": 43.75, "market_breadth": 37.5, "momentum": 18.75},
            "note": "Latest available completed trading session, not a weekly average. Singapore weights are renormalised because there is no directly comparable 11-sector ETF basket."
        },
        "note": "Latest available completed trading-session snapshot. A market block is replaced only after its data passes coverage and freshness checks."
    }
    successful = []
    builders = (("us", build_us), ("singapore", build_singapore))
    if args.market != "both":
        builders = tuple(item for item in builders if item[0] == args.market)
    for key, builder in builders:
        try:
            block, date = builder()
            data[key] = block
            data.setdefault("weekly_status", {})[key] = block.pop("weekly_status")
            data["market_data_as_of"][key] = date
            successful.append(key)
            print(f"{key} scorecard updated for {date}: {block['market_state']}")
        except Exception as exc:
            print(f"{key} scorecard not updated; retaining previous valid block: {exc}", file=sys.stderr)
    if not successful:
        raise RuntimeError("Neither market block passed validation; no scorecard update written.")
    # Reset the other market's weekly bars when a new Singapore-calendar
    # week has started (e.g. Monday's SG run clears last week's US bars).
    today_sgt = pd.Timestamp.now(tz="Asia/Singapore").date()
    current_monday = (today_sgt - timedelta(days=today_sgt.weekday())).isoformat()
    for key, calendar_name in (("us", "XNYS"), ("singapore", "XSES")):
        if key not in successful and data.get("weekly_status", {}).get(key, {}).get("week_start") != current_monday:
            data["weekly_status"][key] = blank_weekly_status(calendar_name)
            print(f"{key} weekly bars reset for week of {current_monday}")
    data["status"] = "verified" if len(successful) == 2 else "partial"
    OUT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated scorecard JSON: {', '.join(successful)}")


if __name__ == "__main__":
    main()
