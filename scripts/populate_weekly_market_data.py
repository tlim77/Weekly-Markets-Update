#!/usr/bin/env python3
"""Build the canonical weekly dataset from Yahoo Finance historical closes.

Each instrument is dated independently. If its market is closed on Friday,
the latest available session on or before the report week-ending date is used
(e.g. Thursday for a Friday holiday). Baselines are selected from actual
historical sessions, never inferred from percentage changes.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yfinance as yf

OUT = Path("data/weekly-market-data.json")
SGT = ZoneInfo("Asia/Singapore")
INSTRUMENTS = [
    ("SP500", "^GSPC", "index", "S&P 500", "USD"),
    ("DOW", "^DJI", "index", "Dow Jones Industrial Average", "USD"),
    ("NASDAQ", "^IXIC", "index", "Nasdaq Composite", "USD"),
    ("RUSSELL2000", "^RUT", "index", "Russell 2000", "USD"),
    ("STI", "^STI", "index", "Straits Times Index", "SGD"),
    ("XLK", "XLK", "sector", "Information Technology", "USD"),
    ("XLC", "XLC", "sector", "Communication Services", "USD"),
    ("XLF", "XLF", "sector", "Financials", "USD"),
    ("XLY", "XLY", "sector", "Consumer Discretionary", "USD"),
    ("XLP", "XLP", "sector", "Consumer Staples", "USD"),
    ("XLV", "XLV", "sector", "Health Care", "USD"),
    ("XLI", "XLI", "sector", "Industrials", "USD"),
    ("XLE", "XLE", "sector", "Energy", "USD"),
    ("XLB", "XLB", "sector", "Materials", "USD"),
    ("XLRE", "XLRE", "sector", "Real Estate", "USD"),
    ("XLU", "XLU", "sector", "Utilities", "USD"),
]


def close_rows(ticker: str, start: date, end_exclusive: date):
    history = yf.Ticker(ticker).history(
        start=start.isoformat(),
        end=end_exclusive.isoformat(),
        interval="1d",
        auto_adjust=False,
        prepost=False,  # regular trading hours only; no pre/post-market
        actions=False,
    )
    rows = []
    if history is None or history.empty or "Close" not in history:
        return rows
    for stamp, row in history.iterrows():
        session_date = stamp.date() if hasattr(stamp, "date") else date.fromisoformat(str(stamp)[:10])
        value = float(row["Close"])
        if math.isfinite(value) and value > 0:
            rows.append((session_date, value))
    rows.sort(key=lambda item: item[0])
    return rows


def at_or_before(rows, cutoff: date, label: str):
    candidates = [entry for entry in rows if entry[0] <= cutoff]
    if not candidates:
        raise RuntimeError(f"No verified historical close for {label} on or before {cutoff}")
    return candidates[-1]


def pct(close: float, baseline: float) -> float:
    return round((close / baseline - 1.0) * 100.0, 6)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--week-ending", help="Calendar Friday ending the report week (YYYY-MM-DD)")
    args = parser.parse_args()

    today_sgt = datetime.now(SGT).date()
    if args.week_ending:
        week_ending = date.fromisoformat(args.week_ending)
    else:
        # Most recent Friday in Singapore, including today if today is Friday.
        week_ending = today_sgt - timedelta(days=(today_sgt.weekday() - 4) % 7)
    if week_ending > today_sgt or week_ending.weekday() != 4:
        raise SystemExit("--week-ending must be a Friday no later than today in Singapore")

    prior_week_cutoff = week_ending - timedelta(days=7)
    year_end_cutoff = date(week_ending.year - 1, 12, 31)
    fetch_start = date(week_ending.year - 1, 12, 20)
    fetch_end = week_ending + timedelta(days=1)

    records = []
    for symbol, ticker, kind, name, currency in INSTRUMENTS:
        rows = close_rows(ticker, fetch_start, fetch_end)
        if len(rows) < 4:
            raise RuntimeError(f"{symbol}: insufficient historical close observations from Yahoo Finance")
        latest_date, latest_close = at_or_before(rows, week_ending, f"{symbol} latest close")
        previous_date, previous_close = at_or_before(rows, latest_date - timedelta(days=1), f"{symbol} previous close")
        prior_week_date, prior_week_close = at_or_before(rows, prior_week_cutoff, f"{symbol} prior-week baseline")
        year_end_date, year_end_close = at_or_before(rows, year_end_cutoff, f"{symbol} year-end baseline")
        source_url = f"https://finance.yahoo.com/quote/{ticker.replace('^', '%5E')}/history/"
        records.append({
            "symbol": symbol,
            "ticker": ticker,
            "name": name,
            "kind": kind,
            "currency": currency,
            "provider": "Yahoo Finance",
            "observation_date": latest_date.isoformat(),
            "close": round(latest_close, 6),
            "previous_session_date": previous_date.isoformat(),
            "previous_close": round(previous_close, 6),
            "prior_week_session_date": prior_week_date.isoformat(),
            "prior_week_close": round(prior_week_close, 6),
            "year_end_session_date": year_end_date.isoformat(),
            "year_end_close": round(year_end_close, 6),
            "daily_change_pct": pct(latest_close, previous_close),
            "weekly_change_pct": pct(latest_close, prior_week_close),
            "ytd_change_pct": pct(latest_close, year_end_close),
            "source_urls": [source_url],
        })

    data = {
        "schema_version": 1,
        "week_ending": week_ending.isoformat(),
        "prepared_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "price_source": "Yahoo Finance historical daily close; unadjusted Close field",
        "holiday_rule": "For each instrument independently, use its latest actual trading-session close on or before the calendar Friday. A Friday market holiday therefore uses Thursday (or the preceding available session).",
        "baseline_rule": "Previous available session; latest available close on or before the preceding Friday; and latest available close on or before 31 December of the prior year.",
        "instruments": records,
        "macro_observations": [],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {OUT} for week ending {week_ending}: {len(records)} instruments.")
    for item in records:
        print(f"{item['symbol']}: {item['observation_date']} close={item['close']} "
              f"daily={item['daily_change_pct']:+.2f}% weekly={item['weekly_change_pct']:+.2f}% "
              f"YTD={item['ytd_change_pct']:+.2f}%")


if __name__ == "__main__":
    main()
