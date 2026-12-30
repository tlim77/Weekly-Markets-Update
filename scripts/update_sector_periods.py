#!/usr/bin/env python3
"""Add 1-day and last-week periods to data/sector-performance.json.

Week-to-date (top level) comes from the daily sector update: latest close vs
previous Friday's regular-session close (preceding session if holiday).
This derives, from Yahoo regular-session daily closes:
  1d        latest close vs prior session close
  last_week previous week's final close vs the Friday before that
"""
import json, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PATH = Path("data/sector-performance.json")
NAMES = {"XLK":"Information Technology","XLC":"Communication Services","XLF":"Financials",
"XLY":"Consumer Discretionary","XLP":"Consumer Staples","XLV":"Health Care","XLI":"Industrials",
"XLE":"Energy","XLB":"Materials","XLRE":"Real Estate","XLU":"Utilities"}

def closes(ticker):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1y&interval=1d&includePrePost=false"
    req = urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        result = json.load(r)["chart"]["result"][0]
    out = {}
    for ts, close in zip(result["timestamp"], result["indicators"]["quote"][0]["close"]):
        if close:
            out[datetime.fromtimestamp(ts, timezone.utc).date().isoformat()] = float(close)
    return out

def period(all_closes, baseline, latest):
    return {"baseline_date": baseline, "latest_close_date": latest, "sectors": [
        {"name": NAMES[t], "ticker": t,
         "change_pct": round((all_closes[t][latest]/all_closes[t][baseline]-1)*100, 4)}
        for t in NAMES]}

def main():
    data = json.loads(PATH.read_text())
    latest, wtd_base = data["latest_close_date"], data["baseline_date"]
    all_closes = {t: closes(t) for t in NAMES}
    sessions = sorted(set.intersection(*[set(c) for c in all_closes.values()]))
    if wtd_base not in sessions:
        # Daily update labels baseline as previous Friday even when it was a
        # holiday; actual baseline close is the preceding session.
        earlier = [x for x in sessions if x < wtd_base]
        if not earlier:
            raise SystemExit(f"Yahoo closes missing baseline {wtd_base}; sessions end {sessions[-1]}")
        wtd_base = earlier[-1]
        data["baseline_date"] = wtd_base
    if latest in sessions:
        prior = sessions[sessions.index(latest)-1]
        one_day = period(all_closes, prior, latest)
    else:
        # Yahoo daily candle for latest session not published yet. On the
        # first session of the week the prior session IS the WTD baseline,
        # so 1-day equals week-to-date exactly.
        prior = wtd_base
        one_day = {"baseline_date": wtd_base, "latest_close_date": latest, "sectors": data["sectors"]}
    # last week: WTD baseline vs the last session on/before 7 days earlier
    base_day = date.fromisoformat(wtd_base)
    friday = base_day + timedelta(days=4 - base_day.weekday())
    target = (friday - timedelta(days=7)).isoformat()
    last_week_base = max(s for s in sessions if s <= target)
    data["periods"] = {
        "wtd": {"baseline_date": wtd_base, "latest_close_date": latest, "sectors": data["sectors"]},
        "1d": one_day,
        "last_week": period(all_closes, last_week_base, wtd_base),
    }
    # YTD: latest close vs final session of previous year.
    year_start = f"{date.fromisoformat(latest).year - 1}-12-31"
    ytd_base = max(x for x in sessions if x <= year_start)
    if latest in sessions:
        data["periods"]["ytd"] = period(all_closes, ytd_base, latest)
    else:
        # Derive latest closes from WTD change vs baseline close.
        derived = {t: {**all_closes[t], latest: all_closes[t][wtd_base] * (1 + next(s["change_pct"] for s in data["sectors"] if s["ticker"] == t) / 100)} for t in NAMES}
        data["periods"]["ytd"] = period(derived, ytd_base, latest)
    PATH.write_text(json.dumps(data, indent=2) + "\n")
    print(f"periods: wtd {wtd_base}->{latest}, 1d {prior}->{latest}, last_week {last_week_base}->{wtd_base}, ytd {ytd_base}->{latest}")

if __name__ == "__main__":
    main()
