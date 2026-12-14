"""Metro Manila pump prices from the Department of Energy's weekly survey.

The DOE's "NCR Pump Prices" page lists one PDF per week: "Price Monitoring of Liquid Fuels - NCR".
Each PDF has, per city and product, every brand's lowest and highest price, the overall range,
and the most common price. This module finds the newest report, reads it, and averages it.
"""
from __future__ import annotations

import datetime as dt
import html
import io
import json
import re
import threading
import time
from pathlib import Path
from statistics import mean

import requests

PAGE_URL = "https://doe.gov.ph/data-and-prices/liquid-fuels/retail-pump-prices/ncr-pump-prices"
HEADERS = {"User-Agent": "Mozilla/5.0 (bababa-ba; personal use)"}
CACHE_SECONDS = 6 * 3600
SAVED = Path(__file__).parent / "data" / "doe_latest.json"

# Product rows in the report, longest names first so "DIESEL PLUS" isn't read as "DIESEL".
PRODUCTS = {
    "DIESEL PLUS": "Diesel Plus (premium)",
    "DIESEL": "Diesel",
    "RON 100": "Gasoline RON 100",
    "RON 97": "Gasoline RON 97",
    "RON 95": "Gasoline RON 95 (premium)",
    "RON 91": "Gasoline RON 91 (regular)",
    "KEROSENE": "Kerosene",
}
# Which report product stands for each fuel the app predicts.
FUEL_PRODUCT = {"gasoline": "RON 91", "diesel": "DIESEL", "kerosene": "KEROSENE"}

MONTHS = {m: i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August",
     "September", "October", "November", "December"], start=1)}

_LINK = re.compile(
    r'<strong>(20\d\d)</strong>'
    r'|<a href="([^"]+)"[^>]*>\s*([A-Z][a-z]+) (\d{1,2}) to (?:([A-Z][a-z]+) )?(\d{1,2})\s*</a>')
_NUM = r"\d{1,3}\.\d{1,2}"
_ROW = re.compile(r"^(DIESEL PLUS|DIESEL|RON 100|RON 97|RON 95|RON 91|KEROSENE)\b(.*)$", re.M)

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "value": None}


def list_reports(page_html: str) -> list[dict]:
    """Every weekly report on the DOE page, newest first: {start, end, url}."""
    year, seen, out = None, set(), []
    for m in _LINK.finditer(page_html):
        if m.group(1):
            year = int(m.group(1))
            continue
        url = html.unescape(m.group(2))
        m1, d1, m2, d2 = m.group(3), int(m.group(4)), m.group(5) or m.group(3), int(m.group(6))
        if year is None or m1 not in MONTHS or m2 not in MONTHS or url in seen:
            continue
        seen.add(url)
        end_year = year
        start_year = year - 1 if MONTHS[m1] > MONTHS[m2] else year   # e.g. December 29 to January 4
        try:
            start = dt.date(start_year, MONTHS[m1], d1)
            end = dt.date(end_year, MONTHS[m2], d2)
        except ValueError:
            continue
        out.append({"start": start.isoformat(), "end": end.isoformat(), "url": url})
    return sorted(out, key=lambda r: r["start"], reverse=True)


def parse_report(text: str) -> dict:
    """Average each product over every brand's low and high price in every city."""
    rows: dict[str, dict[str, list[float]]] = {}
    for m in _ROW.finditer(text):
        name, rest = m.group(1), m.group(2)
        nums = [float(x) for x in re.findall(_NUM, rest)]
        if not nums:
            continue
        r = rows.setdefault(name, {"brand": [], "common": [], "cities": []})
        split = re.search(rf"({_NUM})\s+-\s+({_NUM})\s*({_NUM}|#N/A)?\s*$", rest)
        if split:
            brand = [float(x) for x in re.findall(_NUM, rest[:split.start()])]
            if split.group(3) and split.group(3) != "#N/A":
                r["common"].append(float(split.group(3)))
        else:
            brand = nums          # row without an overall-range column: use what's there
        if brand:
            r["brand"] += brand
            r["cities"].append(1)
    products = {}
    for name, r in rows.items():
        if not r["brand"]:
            continue
        products[name] = {
            "label": PRODUCTS[name],
            "average": round(mean(r["brand"]), 2),
            "low": min(r["brand"]), "high": max(r["brand"]),
            "common": round(mean(r["common"]), 2) if r["common"] else None,
            "cities": len(r["cities"]),
        }
    week = re.search(r"For the week of ([^)]+)\)", text)
    monitored = re.search(r"Date of Monitoring:\s*([^\n]+)", text)
    return {
        "week_label": week.group(1).strip() if week else None,
        "monitored": monitored.group(1).strip() if monitored else None,
        "products": products,
    }


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(data)).pages)


def fetch_latest() -> dict:
    page = requests.get(PAGE_URL, headers=HEADERS, timeout=30)
    page.raise_for_status()
    reports = list_reports(page.text)
    if not reports:
        raise ValueError("No weekly reports found on the DOE page")
    latest = reports[0]
    pdf = requests.get(latest["url"], headers=HEADERS, timeout=60)
    pdf.raise_for_status()
    if not pdf.content.startswith(b"%PDF"):
        raise ValueError("The DOE report is not a PDF")
    parsed = parse_report(pdf_text(pdf.content))
    if not parsed["products"]:
        raise ValueError("Could not read prices from the DOE report")
    return {**latest, **parsed, "source": PAGE_URL,
            "fetched": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}


def latest() -> dict:
    """Newest DOE survey, cached for 6 hours. Falls back to the last saved copy if the DOE site is down."""
    with _lock:
        if _cache["value"] and time.time() - _cache["at"] < CACHE_SECONDS:
            return _cache["value"]
        try:
            value = fetch_latest()
            SAVED.parent.mkdir(exist_ok=True)
            SAVED.write_text(json.dumps(value, indent=2), encoding="utf-8")
        except (requests.RequestException, ValueError, ImportError) as e:
            try:
                value = {**json.loads(SAVED.read_text(encoding="utf-8")), "offline": str(e)}
            except (FileNotFoundError, json.JSONDecodeError):
                return {"error": f"Couldn't get the DOE pump price report: {e}"}
        _cache.update(at=time.time(), value=value)
        return value
