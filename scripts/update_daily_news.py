#!/usr/bin/env python3
"""Fetch a small daily set of current-affairs headlines from public RSS feeds.

This job is intentionally independent of the market scorecard. It uses no API
keys and writes only data/daily-news.json. If feeds fail or return too little
usable content, the existing published file is left untouched.
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "daily-news.json"
FEEDS = [
    ("CNA", "Singapore", "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml"),
    ("BBC News", "Global", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    ("NPR", "US", "https://feeds.npr.org/1001/rss.xml"),
]
MAX_PER_CATEGORY = 2
MAX_ITEMS = 6
MAX_AGE_HOURS = 48

def clean_text(value: str) -> str:
    return re.sub(r"\\s+", " ", value or "").strip()

def parse_feed(source: str, default_category: str, url: str) -> list[dict]:
    request = Request(url, headers={"User-Agent": "TheMarketFrame/1.0 (daily headlines; RSS reader)", "Accept": "application/rss+xml, application/xml, text/xml"})
    with urlopen(request, timeout=25) as response:
        payload = response.read()
    root = ET.fromstring(payload)
    entries = root.findall(".//item")
    if not entries:
        entries = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    items = []
    for entry in entries:
        def field(name: str) -> str:
            node = entry.find(name)
            if node is None:
                node = entry.find("{http://www.w3.org/2005/Atom}" + name)
            return clean_text(node.text if node is not None and node.text else "")
        title = field("title")
        link = field("link")
        if not link:
            link_node = entry.find("{http://www.w3.org/2005/Atom}link")
            if link_node is not None:
                link = link_node.attrib.get("href", "")
        published = field("pubDate") or field("published") or field("updated")
        if not title or not link or not link.startswith("https://"):
            continue
        published_iso = ""
        if published:
            try:
                dt = parsedate_to_datetime(published)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age_hours = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600
                if age_hours > MAX_AGE_HOURS or age_hours < -2:
                    continue
                published_iso = dt.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
        items.append({
            "category": default_category,
            "title": title,
            "url": link,
            "source": source,
            "published_at": published_iso,
        })
    return items

def main() -> None:
    collected: list[dict] = []
    failures = []
    for source, category, url in FEEDS:
        try:
            batch = parse_feed(source, category, url)
            print(f"{source}: {len(batch)} recent headlines")
            collected.extend(batch)
        except Exception as exc:
            failures.append(f"{source}: {exc}")
            print(f"Feed failed — {source}: {exc}", file=sys.stderr)

    # Preserve feed ordering, remove duplicates, and take a balanced selection.
    seen = set()
    unique = []
    for item in collected:
        key = re.sub(r"[^a-z0-9]+", "", item["title"].lower())
        if key and key not in seen:
            seen.add(key)
            unique.append(item)

    selected = []
    for category in ("Singapore", "US", "Global"):
        selected.extend([x for x in unique if x["category"] == category][:MAX_PER_CATEGORY])
    if len(selected) < 4:
        for item in unique:
            if item not in selected:
                selected.append(item)
            if len(selected) >= MAX_ITEMS:
                break
    selected = selected[:MAX_ITEMS]

    if len(selected) < 3:
        detail = "; ".join(failures) if failures else "RSS feeds returned fewer than three usable headlines"
        raise RuntimeError(f"Not enough current headlines; retaining previous file. {detail}")

    now = datetime.now(timezone.utc)
    payload = {
        "updated_at": now.isoformat(),
        "updated_at_sgt": now.astimezone(ZoneInfo("Asia/Singapore")).strftime("%d %b %Y, %I:%M %p SGT"),
        "items": selected,
        "sources": sorted({item["source"] for item in selected}),
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    print(f"Published {len(selected)} headlines from {len(payload['sources'])} sources.")

if __name__ == "__main__":
    main()
