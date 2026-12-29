#!/usr/bin/env python3
"""Validate the canonical weekly market dataset before GitHub Pages deployment.

The weekly report automation writes data/weekly-market-data.json. Returns are
recomputed from stored closes so stale or hand-entered percentage figures fail.
"""
import json
import math
import sys
from datetime import date, datetime
from pathlib import Path

PATH = Path("data/weekly-market-data.json")
EXPECTED_SECTORS = {"XLK", "XLC", "XLF", "XLY", "XLP", "XLV", "XLI", "XLE", "XLB", "XLRE", "XLU"}
EXPECTED_INDEXES = {"SP500", "DOW", "NASDAQ", "RUSSELL2000", "STI"}
TOLERANCE = 0.06  # percentage points; allows normal display/source rounding

def fail(message):
    raise SystemExit("WEEKLY DATA VALIDATION FAILED: " + message)

def pct(close, base):
    if not isinstance(close, (int, float)) or not isinstance(base, (int, float)) or base <= 0:
        fail("closing prices and baselines must be positive numbers")
    return (close / base - 1) * 100

def check_return(label, actual, expected):
    if not isinstance(actual, (int, float)) or not math.isfinite(actual):
        fail(f"{label}: missing/non-numeric calculated return")
    if abs(actual - expected) > TOLERANCE:
        fail(f"{label}: stored {actual:.4f}% but close-based calculation is {expected:.4f}%")

def main():
    if not PATH.exists():
        print("Weekly dataset not present yet; validation skipped for this non-weekly deployment.")
        return
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        fail(f"cannot parse {PATH}: {exc}")
    if data.get("schema_version") != 1:
        fail("schema_version must be 1")
    try:
        week_ending = date.fromisoformat(data["week_ending"])
        datetime.fromisoformat(data["prepared_at"].replace("Z", "+00:00"))
    except Exception as exc:
        fail(f"week_ending/prepared_at missing or invalid: {exc}")

    instruments = data.get("instruments")
    if not isinstance(instruments, list) or not instruments:
        fail("instruments must be a non-empty array")
    ids = set()
    seen_indexes, seen_sectors = set(), set()
    for item in instruments:
        ident = item.get("symbol")
        if not ident or ident in ids:
            fail(f"missing or duplicate instrument symbol: {ident}")
        ids.add(ident)
        try:
            observed = date.fromisoformat(item["observation_date"])
            previous_session = date.fromisoformat(item["previous_session_date"])
            prior_week_session = date.fromisoformat(item["prior_week_session_date"])
            year_end_session = date.fromisoformat(item["year_end_session_date"])
        except Exception as exc:
            fail(f"{ident}: observation/baseline session dates missing or invalid: {exc}")
        prior_week_cutoff = week_ending - __import__("datetime").timedelta(days=7)
        year_end_cutoff = date(week_ending.year - 1, 12, 31)
        if observed > week_ending or previous_session >= observed or prior_week_session > prior_week_cutoff or year_end_session > year_end_cutoff:
            fail(f"{ident}: observation or baseline dates violate the reporting-week / holiday fallback rules")
        if not item.get("ticker") or item.get("provider") != "Yahoo Finance":
            fail(f"{ident}: ticker and Yahoo Finance provider provenance are required")
        urls = item.get("source_urls")
        if not isinstance(urls, list) or not urls or not all(isinstance(u, str) and u.startswith("https://") for u in urls):
            fail(f"{ident}: at least one HTTPS source URL is required")
        for field in ("close", "previous_close", "prior_week_close", "year_end_close"):
            if not isinstance(item.get(field), (int, float)) or item[field] <= 0:
                fail(f"{ident}: {field} must be a positive number")
        check_return(f"{ident} daily_change_pct", item.get("daily_change_pct"), pct(item["close"], item["previous_close"]))
        check_return(f"{ident} weekly_change_pct", item.get("weekly_change_pct"), pct(item["close"], item["prior_week_close"]))
        check_return(f"{ident} ytd_change_pct", item.get("ytd_change_pct"), pct(item["close"], item["year_end_close"]))
        kind = item.get("kind")
        if kind == "index":
            seen_indexes.add(ident)
        elif kind == "sector":
            seen_sectors.add(ident)
        else:
            fail(f"{ident}: kind must be index or sector")

    missing_indexes = EXPECTED_INDEXES - seen_indexes
    missing_sectors = EXPECTED_SECTORS - seen_sectors
    if missing_indexes or seen_indexes != EXPECTED_INDEXES:
        fail("benchmark index list must contain exactly the five required indices; missing=" + ", ".join(sorted(missing_indexes)) + ", unexpected=" + ", ".join(sorted(seen_indexes - EXPECTED_INDEXES)))
    if missing_sectors or seen_sectors != EXPECTED_SECTORS:
        fail("sector ETF list must contain exactly the 11 S&P sectors; missing=" + ", ".join(sorted(missing_sectors)) + ", unexpected=" + ", ".join(sorted(seen_sectors - EXPECTED_SECTORS)))

    macro = data.get("macro_observations", [])
    for observation in macro:
        if not observation.get("name") or observation.get("value") is None or not observation.get("unit") or not observation.get("as_of") or not observation.get("source_urls"):
            fail("each macro observation needs name, value, unit, as_of and source_urls")
        if not all(isinstance(u, str) and u.startswith("https://") for u in observation["source_urls"]):
            fail(f"{observation.get('name')}: macro source URLs must use HTTPS")
    # Dashboard sector panel: week-to-date fluctuation vs previous Friday's
    # regular-session close (preceding session if Friday was a holiday).
    # It may either match this canonical weekly dataset exactly, or carry a
    # newer daily update (e.g. Mon vs prior Thu/Fri close). Reject anything
    # else so stale/hand-entered figures still fail deployment.
    dashboard_path = Path("data/sector-performance.json")
    if dashboard_path.exists():
        try:
            dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
        except Exception as exc:
            fail(f"cannot parse {dashboard_path}: {exc}")
        dashboard_items = dashboard.get("sectors")
        if not isinstance(dashboard_items, list):
            fail("dashboard sector data must contain a sectors array")
        dashboard_by_ticker = {item.get("ticker"): item for item in dashboard_items}
        if set(dashboard_by_ticker) != EXPECTED_SECTORS:
            fail("dashboard sector ETF list must contain exactly the 11 canonical sector ETFs")
        if dashboard.get("status") != "verified":
            fail("dashboard sector data status must be verified")
        try:
            baseline = date.fromisoformat(dashboard["baseline_date"])
            latest = date.fromisoformat(dashboard["latest_close_date"])
        except Exception as exc:
            fail(f"dashboard baseline/latest dates missing or invalid: {exc}")
        if baseline >= latest or (latest - baseline).days > 7:
            fail("dashboard sector baseline must be within the week before latest close")
        if baseline.weekday() not in (3, 4):
            fail("dashboard sector baseline must be previous Friday (or Thursday if Friday holiday)")
        sector_items = [item for item in instruments if item.get("kind") == "sector"]
        canonical_baseline = sector_items[0]["prior_week_session_date"]
        canonical_latest = sector_items[0]["observation_date"]
        if dashboard["baseline_date"] == canonical_baseline and dashboard["latest_close_date"] == canonical_latest:
            for item in sector_items:
                actual = dashboard_by_ticker[item["symbol"]].get("change_pct")
                if not isinstance(actual, (int, float)) or abs(actual - item["weekly_change_pct"]) > 0.01:
                    fail(f"dashboard {item['symbol']} conflicts with canonical weekly return")
        for ticker, item in dashboard_by_ticker.items():
            actual = item.get("change_pct")
            if not isinstance(actual, (int, float)) or not math.isfinite(actual) or abs(actual) > 25:
                fail(f"dashboard {ticker}: implausible week-to-date return")

    if len(instruments) != 16:
        fail(f"exactly 16 instruments are required; found {len(instruments)}")
    print(f"Weekly data validation passed for week ending {week_ending}: {len(seen_indexes)} indices, {len(seen_sectors)} sector ETFs, {len(macro)} macro observations.")

if __name__ == "__main__":
    main()
