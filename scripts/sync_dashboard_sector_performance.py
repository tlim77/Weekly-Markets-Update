#!/usr/bin/env python3
"""Generate dashboard sector performance from the canonical weekly dataset.

This keeps the dashboard and weekly report on identical closing prices and
identical prior-Friday (or holiday fallback) baselines.
"""
import json
from pathlib import Path

SOURCE = Path("data/weekly-market-data.json")
OUTPUT = Path("data/sector-performance.json")
EXPECTED = {"XLK", "XLC", "XLF", "XLY", "XLP", "XLV", "XLI", "XLE", "XLB", "XLRE", "XLU"}


def main():
    if not SOURCE.exists():
        raise SystemExit(f"Canonical weekly dataset not found: {SOURCE}")
    data = json.loads(SOURCE.read_text(encoding="utf-8"))
    sectors = [item for item in data.get("instruments", []) if item.get("kind") == "sector"]
    found = {item.get("symbol") for item in sectors}
    if found != EXPECTED:
        raise SystemExit(
            "Canonical sector list mismatch; missing="
            + ", ".join(sorted(EXPECTED - found))
            + "; unexpected="
            + ", ".join(sorted(found - EXPECTED))
        )

    baseline_dates = {item["prior_week_session_date"] for item in sectors}
    latest_dates = {item["observation_date"] for item in sectors}
    if len(baseline_dates) != 1 or len(latest_dates) != 1:
        raise SystemExit("Sector ETFs do not share a common baseline/latest session; refusing mixed-period dashboard data.")

    # Daily sector updates (week-to-date vs previous Fri/Thu regular close)
    # are newer than the canonical weekly dataset during the week; never
    # overwrite a panel whose latest close is after the canonical one.
    if OUTPUT.exists():
        try:
            existing = json.loads(OUTPUT.read_text(encoding="utf-8"))
            if existing.get("latest_close_date", "") > next(iter(latest_dates)):
                print(f"Keeping newer daily sector panel through {existing['latest_close_date']}; canonical ends {next(iter(latest_dates))}.")
                return
        except Exception:
            pass

    output = {
        "updated_at": data["prepared_at"],
        "week_ending": data["week_ending"],
        "baseline_date": next(iter(baseline_dates)),
        "latest_close_date": next(iter(latest_dates)),
        "calculation": "(latest unadjusted close / prior-week unadjusted close - 1) * 100",
        "baseline_rule": data.get("baseline_rule", "Prior Friday close, or preceding available session if Friday is a US market holiday."),
        "source": data.get("price_source", "Yahoo Finance historical daily close; unadjusted Close field"),
        "status": "verified",
        "sectors": [
            {
                "name": item["name"],
                "ticker": item["ticker"],
                "change_pct": round(float(item["weekly_change_pct"]), 4),
            }
            for item in sorted(sectors, key=lambda item: item["symbol"])
        ],
    }
    OUTPUT.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(
        f"Wrote {OUTPUT}: {len(sectors)} sectors, "
        f"{output['baseline_date']} to {output['latest_close_date']}."
    )


if __name__ == "__main__":
    main()
