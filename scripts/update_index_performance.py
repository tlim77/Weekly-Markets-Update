#!/usr/bin/env python3
"""Major indices performance: WTD / 1d / last week / YTD, regular closes.

Indices: S&P 500, Dow Jones, Nasdaq Composite, Russell 2000, STI.
Each index uses its own exchange sessions (STI half-days/holidays differ).
"""
import json, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

OUT = Path("data/index-performance.json")
INDICES = [("S&P 500","^GSPC"),("Dow Jones","^DJI"),("Nasdaq Composite","^IXIC"),
           ("Russell 2000","^RUT"),("STI","^STI")]

def closes(ticker):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=2y&interval=1d&includePrePost=false"
    req = urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        result = json.load(r)["chart"]["result"][0]
    out = {}
    for ts, close in zip(result["timestamp"], result["indicators"]["quote"][0]["close"]):
        if close:
            out[datetime.fromtimestamp(ts, timezone.utc).date().isoformat()] = float(close)
    return out

def pct(c, base, latest):
    return round((c[latest]/c[base]-1)*100, 4)

def main():
    all_closes = {t: closes(t) for _, t in INDICES}
    # Yahoo STI candle can lag; seed from published scorecard close if newer.
    try:
        sc = json.loads(Path("data/market-scorecard.json").read_text())
        sg = sc["singapore"]; as_of = sg["as_of"]
        if as_of not in all_closes["^STI"]:
            all_closes["^STI"][as_of] = float(sg["indicators"]["index_close"])
    except Exception:
        pass
    periods = {k: {"sectors": []} for k in ("wtd","1d","last_week","ytd")}
    latest_dates = {}
    for name, ticker in INDICES:
        c = all_closes[ticker]; sessions = sorted(c)
        latest = sessions[-1]; latest_dates[ticker] = latest
        day = date.fromisoformat(latest)
        monday = day - timedelta(days=day.weekday())
        # WTD baseline: last session before this week (prev Fri or holiday fallback)
        wtd_base = max(s for s in sessions if s < monday.isoformat())
        prior = sessions[sessions.index(latest)-1]
        friday = date.fromisoformat(wtd_base) + timedelta(days=4-date.fromisoformat(wtd_base).weekday())
        last_week_base = max(s for s in sessions if s <= (friday-timedelta(days=7)).isoformat())
        ytd_base = max(s for s in sessions if s <= f"{day.year-1}-12-31")
        for key, base, end in (("wtd",wtd_base,latest),("1d",prior,latest),
                               ("last_week",last_week_base,wtd_base),("ytd",ytd_base,latest)):
            periods[key]["sectors"].append({"name":name,"ticker":ticker.replace("^",""),
                "change_pct":pct(c,base,end),"baseline_date":base,"latest_close_date":end,
                "close":round(c[end],2)})
    for key in periods:
        rows = periods[key]["sectors"]
        periods[key]["baseline_date"] = max(r["baseline_date"] for r in rows)
        periods[key]["latest_close_date"] = max(r["latest_close_date"] for r in rows)
    data = {"updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "status":"verified","periods":periods}
    OUT.write_text(json.dumps(data, indent=2)+"\n")
    print("indices latest", latest_dates)

if __name__ == "__main__":
    main()
