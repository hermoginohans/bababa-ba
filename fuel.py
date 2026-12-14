"""Philippine fuel price movement estimator.

How pump prices move in the Philippines
---------------------------------------
Oil companies adjust prices every Tuesday (6 AM). The size of the change follows how the
regional benchmark (Mean of Platts Singapore, "MOPS") moved during the previous Monday-Friday
compared with the week before, converted to pesos at that week's exchange rate, plus 12% VAT.

MOPS itself is paywalled, so this module uses free, closely related world benchmarks instead:
  * Diesel   -> NY Harbor ULSD futures (HO=F, USD per gallon)
  * Gasoline -> RBOB gasoline futures   (RB=F, USD per gallon)
  * Context  -> Brent crude futures     (BZ=F, USD per barrel)
  * Pesos    -> USD/PHP exchange rate   (PHP=X)
They usually move in the same direction as MOPS, but the size of the move can differ, so the
result is an estimate. Record the real announcements in the app to see how close it gets.
"""
from __future__ import annotations

import datetime as dt
import threading
import time

import pandas as pd
import requests

LITERS_PER_GALLON = 3.785411784
LITERS_PER_BARREL = 158.987294928
VAT = 1.12
NO_CHANGE_BAND = 0.10          # estimates smaller than this (PHP/L) are "little or no change"
MANILA = dt.timezone(dt.timedelta(hours=8))

# Pump products with a weekly Tuesday adjustment (estimated from a world benchmark).
FUELS = {
    "gasoline": {"ticker": "RB=F", "per": LITERS_PER_GALLON, "label": "Gasoline",
                 "benchmark": "RBOB gasoline futures"},
    "diesel":   {"ticker": "HO=F", "per": LITERS_PER_GALLON, "label": "Diesel",
                 "benchmark": "NY Harbor ULSD futures"},
    "kerosene": {"ticker": "HO=F", "per": LITERS_PER_GALLON, "label": "Kerosene",
                 "benchmark": "NY Harbor ULSD futures (diesel benchmark)",
                 "note": "No free kerosene price exists, so this uses the diesel benchmark. "
                         "Kerosene usually moves close to diesel, but its estimate matches diesel's."},
}
# World market prices shown for context (no PH weekly adjustment of their own).
MARKETS = {
    "brent":  {"ticker": "BZ=F", "per": LITERS_PER_BARREL, "label": "Brent crude",
               "benchmark": "ICE Brent futures", "unit": "barrel", "php_unit": "L"},
    "wti":    {"ticker": "CL=F", "per": LITERS_PER_BARREL, "label": "WTI crude",
               "benchmark": "NYMEX WTI futures", "unit": "barrel", "php_unit": "L"},
    "natgas": {"ticker": "NG=F", "per": 1.0, "label": "Natural gas",
               "benchmark": "NYMEX Henry Hub futures", "unit": "MMBtu", "php_unit": "MMBtu"},
}
CRUDE = MARKETS["brent"]
FX_TICKER = "PHP=X"

_CACHE: dict[str, tuple[float, pd.Series]] = {}
_CACHE_SECONDS = 15 * 60
_lock = threading.Lock()


# ---------------------------------------------------------------- data

def fetch_series(ticker: str, range_: str = "2y") -> pd.Series:
    """Daily closing prices from Yahoo Finance, indexed by trading date (exchange local time)."""
    key = f"{ticker}:{range_}"
    with _lock:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < _CACHE_SECONDS:
            return hit[1]
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
        params={"range": range_, "interval": "1d"},
        headers={"User-Agent": "Mozilla/5.0 (fuel-price-watch)"},
        timeout=20,
    )
    r.raise_for_status()
    result = r.json()["chart"]["result"][0]
    offset = result["meta"].get("gmtoffset", 0)
    dates = [dt.datetime.fromtimestamp(t + offset, dt.timezone.utc).date() for t in result["timestamp"]]
    closes = result["indicators"]["quote"][0]["close"]
    s = pd.Series(closes, index=pd.to_datetime(dates), dtype="float64").dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    with _lock:
        _CACHE[key] = (time.time(), s)
    return s


def build_table(raw: dict[str, pd.Series], fx: pd.Series) -> pd.DataFrame:
    """Combine benchmark prices and USD/PHP into pesos (per liter, or per MMBtu for gas). Weekdays only.

    `raw` maps product name (from FUELS / MARKETS) to its USD price series. Columns out:
    <name> (USD), <name>_php (pesos per unit), usdphp.
    """
    df = pd.DataFrame({name: raw[name] for name in raw})
    df = df[df.index.day_of_week < 5]
    fx_on_days = fx.reindex(fx.index.union(df.index)).ffill().bfill().reindex(df.index)
    df["usdphp"] = fx_on_days
    for name in raw:
        meta = FUELS.get(name) or MARKETS.get(name)
        df[f"{name}_php"] = df[name] * df["usdphp"] / meta["per"]
    return df.dropna(subset=[f"{n}_php" for n in FUELS if n in raw])


def load_table() -> pd.DataFrame:
    raw = {name: fetch_series(meta["ticker"]) for name, meta in {**FUELS, **MARKETS}.items()}
    return build_table(raw, fetch_series(FX_TICKER))


# ---------------------------------------------------------------- weekly logic

def monday_of(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def classify(change: float) -> str:
    if change >= NO_CHANGE_BAND:
        return "hike"
    if change <= -NO_CHANGE_BAND:
        return "rollback"
    return "no_change"


def round_05(x: float) -> float:
    """Pump adjustments are announced in 5-centavo steps."""
    return round(round(x / 0.05) * 0.05, 2)


def _week(df: pd.DataFrame, monday: dt.date) -> pd.DataFrame:
    start, end = pd.Timestamp(monday), pd.Timestamp(monday + dt.timedelta(days=4))
    return df[(df.index >= start) & (df.index <= end)]


def history(df: pd.DataFrame, today: dt.date | None = None) -> list[dict]:
    """Estimated adjustment for each Tuesday whose basis week is over (by `today`)."""
    out = []
    mondays = sorted({monday_of(d.date()) for d in df.index})
    for prev_mon, mon in zip(mondays, mondays[1:]):
        if (mon - prev_mon).days != 7:
            continue
        if today is not None and today <= mon + dt.timedelta(days=4):
            continue   # basis week still in progress: that's the forecast's job
        a, b = _week(df, prev_mon), _week(df, mon)
        tuesday = mon + dt.timedelta(days=8)
        row = {"effective": tuesday.isoformat(), "basis_week": mon.isoformat(), "days": len(b)}
        for name in FUELS:
            if f"{name}_php" in df:
                change = (b[f"{name}_php"].mean() - a[f"{name}_php"].mean()) * VAT
                row[name] = round(float(change), 3)
        out.append(row)
    return out


def forecast(df: pd.DataFrame, today: dt.date) -> dict:
    """Estimate the adjustment taking effect on the coming Tuesday.

    That Tuesday's change is based on the Monday-Friday that ends 4 days before it, compared with
    the week before. If that week is still in progress, missing days are assumed to stay at the
    latest known price (a projection that firms up as the week goes on).
    """
    days_ahead = (1 - today.weekday()) % 7 or 7          # next Tuesday, never today
    tuesday = today + dt.timedelta(days=days_ahead)
    basis_mon = tuesday - dt.timedelta(days=8)
    prev_mon = basis_mon - dt.timedelta(days=7)
    basis, prev = _week(df, basis_mon), _week(df, prev_mon)
    week_over = today > basis_mon + dt.timedelta(days=4)
    known = len(basis)
    remaining = 0 if week_over else max(0, 5 - known)

    fuels = {}
    for name, meta in FUELS.items():
        col = f"{name}_php"
        if prev.empty or df.empty or col not in df:
            continue
        latest = float(df[col].iloc[-1])
        total = float(basis[col].sum()) + latest * remaining
        n = known + remaining
        projected = total / n if n else latest
        change = (projected - float(prev[col].mean())) * VAT
        fuels[name] = {
            "label": meta["label"], "benchmark": meta["benchmark"], "note": meta.get("note"),
            "change": round(change, 3), "rounded": round_05(change), "direction": classify(change),
            "this_week_avg": round(projected, 3), "last_week_avg": round(float(prev[col].mean()), 3),
        }

    if week_over or known >= 5:
        stage, stage_label = "final", "Final estimate - the basis week is complete"
    elif known >= 3:
        stage, stage_label = "likely", f"Likely - {known} of 5 trading days in"
    else:
        stage, stage_label = "early", f"Early look - only {known} of 5 trading days in"
    return {
        "effective": tuesday.isoformat(),
        "basis_week": [basis_mon.isoformat(), (basis_mon + dt.timedelta(days=4)).isoformat()],
        "compared_to": [prev_mon.isoformat(), (prev_mon + dt.timedelta(days=4)).isoformat()],
        "days_known": known, "stage": stage, "stage_label": stage_label, "fuels": fuels,
    }


def compare_actuals(hist: list[dict], actuals: list[dict]) -> dict:
    """How the estimates did against real announcements the user recorded."""
    by_date = {h["effective"]: h for h in hist}
    rows, hits, errors = [], 0, []
    for a in sorted(actuals, key=lambda x: x["effective"], reverse=True):
        est = by_date.get(a["effective"])
        row = {"effective": a["effective"]}
        for name in FUELS:
            actual = a.get(name)
            guess = est.get(name) if est else None
            row[name] = {"actual": actual, "estimate": guess}
            if actual is not None and guess is not None:
                same = classify(actual) == classify(guess)
                hits += same
                errors.append(abs(actual - guess))
                row[name]["direction_ok"] = same
        rows.append(row)
    n = len(errors)
    return {"rows": rows, "compared": n,
            "direction_accuracy": round(hits / n * 100) if n else None,
            "avg_error": round(sum(errors) / n, 2) if n else None}


CAL_MIN, CAL_MAX = 0.3, 1.5     # keep a learned correction within sane bounds
CAL_WEEKS = 12                  # learn from the most recent announcements only


def calibration(hist: list[dict], actuals: list[dict]) -> dict:
    """How real announcements compare with the raw estimates, per fuel.

    Factor = least-squares fit of actual = factor x estimate (through zero), over the most
    recent weeks that have both. 0.75 means real changes have been about 75% of the estimate.
    """
    by_date = {h["effective"]: h for h in hist}
    out = {}
    for name in FUELS:
        pairs = []
        for a in sorted(actuals, key=lambda x: x["effective"], reverse=True):
            est = (by_date.get(a["effective"]) or {}).get(name)
            if a.get(name) is not None and est:
                pairs.append((est, a[name]))
        pairs = pairs[:CAL_WEEKS]
        denom = sum(e * e for e, _ in pairs)
        if not pairs or denom == 0:
            continue
        factor = sum(e * a for e, a in pairs) / denom
        out[name] = {"factor": round(min(CAL_MAX, max(CAL_MIN, factor)), 3), "weeks": len(pairs)}
    return out


def apply_calibration(fc: dict, cal: dict) -> dict:
    """Add an 'adjusted' estimate to each forecast fuel that has a learned correction."""
    for name, x in fc.get("fuels", {}).items():
        c = cal.get(name)
        if c:
            adj = round_05(x["change"] * c["factor"])
            x.update(adjusted=adj, adjusted_direction=classify(adj), factor=c["factor"], factor_weeks=c["weeks"])
    return fc


def project_price(price: float, as_of: dt.date, today: dt.date, name: str,
                  hist: list[dict], actuals: list[dict], fc: dict, cal: dict) -> dict:
    """Carry a pump price observed in the week starting `as_of` forward to today, then past the next adjustment.

    Each Tuesday after `as_of` (up to today) applies that week's change: the real announcement if one
    was recorded, otherwise the estimate (scaled by the learned correction, if any).
    """
    real = {a["effective"]: a.get(name) for a in actuals}
    est = {h["effective"]: h.get(name) for h in hist}
    factor = (cal.get(name) or {}).get("factor", 1.0)
    steps, t = [], as_of + dt.timedelta(days=(1 - as_of.weekday()) % 7 or 7)
    while t <= today:
        iso = t.isoformat()
        if real.get(iso) is not None:
            steps.append({"effective": iso, "change": real[iso], "source": "announced"})
        elif est.get(iso) is not None:
            steps.append({"effective": iso, "change": round_05(est[iso] * factor), "source": "estimated"})
        t += dt.timedelta(days=7)
    current = price + sum(s["change"] for s in steps)
    x = fc.get("fuels", {}).get(name, {})
    change = x.get("adjusted", x.get("rounded"))
    return {"current": round(current, 2), "steps": steps,
            "next_estimate": None if change is None else round(current + change, 2)}


def last_tuesday(today: dt.date) -> dt.date:
    """The most recent Tuesday on or before today: the day the current pump prices took effect."""
    return today - dt.timedelta(days=(today.weekday() - 1) % 7)


def station_key(entry: dict) -> str:
    return f"{entry.get('station', '').strip().lower()}|{entry.get('area', '').strip().lower()}"


def local_summary(entries: list[dict], fc: dict | None, today: dt.date) -> dict:
    """Average local pump price per fuel, from prices the user recorded at stations.

    Uses only the newest price per station, and only prices recorded since the last
    Tuesday adjustment (older ones are out of date). If none are that fresh, it falls
    back to the newest per station and marks the result stale. Then it adds the
    predicted change to estimate the price after the next adjustment.
    """
    since = last_tuesday(today)
    out = {}
    for name in FUELS:
        latest: dict[str, dict] = {}
        for e in entries:
            if e.get(name) is None:
                continue
            k = station_key(e)
            if k not in latest or e["date"] > latest[k]["date"]:
                latest[k] = e
        if not latest:
            continue
        fresh = [e for e in latest.values() if dt.date.fromisoformat(e["date"]) >= since]
        used = fresh or list(latest.values())
        prices = [float(e[name]) for e in used]
        avg = sum(prices) / len(prices)
        x = (fc or {}).get("fuels", {}).get(name, {})
        change = x.get("adjusted", x.get("rounded"))
        out[name] = {
            "average": round(avg, 2), "low": min(prices), "high": max(prices),
            "stations": len(used), "stale": not fresh,
            "oldest": min(e["date"] for e in used), "newest": max(e["date"] for e in used),
            "next_estimate": None if change is None else round(avg + change, 2),
        }
    return {"since": since.isoformat(), "fuels": out}


def today_manila() -> dt.date:
    return dt.datetime.now(MANILA).date()
