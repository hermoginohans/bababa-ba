"""bababa-ba - fuel price web app.

    python app.py      -> opens http://127.0.0.1:8060
"""
import datetime as dt
import json
import sys
import threading
import uuid
import webbrowser
from pathlib import Path

import pandas as pd
import requests
from flask import Flask, jsonify, request, send_from_directory

import doe
import fuel

ROOT = Path(__file__).parent
ACTUALS_FILE = ROOT / "data" / "actuals.json"
STATIONS_FILE = ROOT / "data" / "stations.json"
HOST, PORT = "127.0.0.1", 8060

app = Flask(__name__, static_folder=None)


def read_actuals() -> list[dict]:
    try:
        return json.loads(ACTUALS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def write_actuals(rows: list[dict]) -> None:
    ACTUALS_FILE.parent.mkdir(exist_ok=True)
    ACTUALS_FILE.write_text(json.dumps(sorted(rows, key=lambda r: r["effective"]), indent=2), encoding="utf-8")


def read_stations() -> list[dict]:
    try:
        return json.loads(STATIONS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def write_stations(rows: list[dict]) -> None:
    STATIONS_FILE.parent.mkdir(exist_ok=True)
    STATIONS_FILE.write_text(json.dumps(sorted(rows, key=lambda r: r["date"], reverse=True), indent=2), encoding="utf-8")


@app.get("/")
def index():
    return send_from_directory(ROOT / "static", "index.html")


@app.get("/api/data")
def data():
    try:
        df = fuel.load_table()
    except (requests.RequestException, KeyError, ValueError) as e:
        return jsonify({"error": f"Could not load market prices: {e}"}), 502

    names = [n for n in {**fuel.FUELS, **fuel.MARKETS} if n in df]
    daily = []
    for d, r in df.iterrows():
        daily.append({
            "date": d.strftime("%Y-%m-%d"),
            "usdphp": round(float(r["usdphp"]), 3),
            "php": {n: (None if pd.isna(r[f"{n}_php"]) else round(float(r[f"{n}_php"]), 3)) for n in names},
            "usd": {n: (None if pd.isna(r[n]) else round(float(r[n]), 4)) for n in names},
        })
    hist = fuel.history(df, fuel.today_manila())
    actuals = read_actuals()
    cal = fuel.calibration(hist, actuals)
    fc = fuel.apply_calibration(fuel.forecast(df, fuel.today_manila()), cal)
    stations = read_stations()
    return jsonify({
        "today": fuel.today_manila().isoformat(),
        "latest_date": daily[-1]["date"] if daily else None,
        "daily": daily,
        "history": hist,
        "forecast": fc,
        "stations": stations,
        "local": fuel.local_summary(stations, fc, fuel.today_manila()),
        "accuracy": fuel.compare_actuals(hist, actuals),
        "calibration": cal,
        "doe": doe_prices(hist, actuals, fc, cal),
        "products": products(df, names),
    })


def doe_prices(hist, actuals, fc, cal) -> dict:
    """Latest DOE Metro Manila survey, with each predicted fuel carried forward past the next adjustment."""
    d = doe.latest()
    if "error" in d:
        return d
    today = fuel.today_manila()
    start = dt.date.fromisoformat(d["start"])
    fuels = {}
    for name, product in doe.FUEL_PRODUCT.items():
        p = d["products"].get(product)
        if p:
            fuels[name] = {**p, "product": product,
                           **fuel.project_price(p["average"], start, today, name, hist, actuals, fc, cal)}
    return {**d, "fuels": fuels}


def products(df, names: list[str]) -> list[dict]:
    """Summary row per product: latest price, in pesos, and how it moved over a week and a month."""
    out = []
    for n in names:
        meta = fuel.FUELS.get(n) or fuel.MARKETS[n]
        col = df[f"{n}_php"].dropna()
        if col.empty:
            continue
        last_day = col.index[-1]

        def change(days):
            past = col[col.index <= last_day - pd.Timedelta(days=days)]
            return None if past.empty else round(float(col.iloc[-1] / past.iloc[-1] - 1) * 100, 2)

        out.append({
            "name": n, "label": meta["label"], "benchmark": meta["benchmark"], "note": meta.get("note"),
            "kind": "pump" if n in fuel.FUELS else "market",
            "usd": round(float(df[n].dropna().iloc[-1]), 4), "usd_unit": meta.get("unit", "gallon"),
            "php": round(float(col.iloc[-1]), 3), "php_unit": meta.get("php_unit", "L"),
            "week_pct": change(7), "month_pct": change(30),
        })
    return out


@app.post("/api/actuals")
def add_actual():
    body = request.get_json(force=True)
    try:
        day = dt.date.fromisoformat(str(body["effective"]))
        row = {"effective": day.isoformat()}
        for name in fuel.FUELS:
            v = body.get(name)
            row[name] = None if v in (None, "") else round(float(v), 2)
    except (KeyError, ValueError):
        return jsonify({"error": "Enter a date and amounts like -1.20 (rollback) or 0.85 (hike)."}), 400
    if all(row[n] is None for n in fuel.FUELS):
        return jsonify({"error": "Enter at least one amount."}), 400
    rows = [r for r in read_actuals() if r["effective"] != row["effective"]] + [row]
    write_actuals(rows)
    return jsonify(row)


@app.delete("/api/actuals/<day>")
def delete_actual(day: str):
    write_actuals([r for r in read_actuals() if r["effective"] != day])
    return jsonify({"deleted": day})


@app.post("/api/stations")
def add_station_price():
    body = request.get_json(force=True)
    station = str(body.get("station", "")).strip()[:60]
    area = str(body.get("area", "")).strip()[:60]
    if not station:
        return jsonify({"error": "Enter the station name (e.g. Petron, Shell, Caltex)."}), 400
    try:
        day = dt.date.fromisoformat(str(body.get("date") or fuel.today_manila().isoformat()))
        row = {"id": uuid.uuid4().hex[:10], "station": station, "area": area, "date": day.isoformat()}
        for name in fuel.FUELS:
            v = body.get(name)
            row[name] = None if v in (None, "") else round(float(v), 2)
    except ValueError:
        return jsonify({"error": "Enter prices per liter like 62.50."}), 400
    prices = [row[n] for n in fuel.FUELS if row[n] is not None]
    if not prices:
        return jsonify({"error": "Enter at least one price."}), 400
    if any(not 20 <= v <= 200 for v in prices):
        return jsonify({"error": "Prices should be pesos per liter, between 20 and 200."}), 400
    if day > fuel.today_manila():
        return jsonify({"error": "The date can't be in the future."}), 400
    write_stations(read_stations() + [row])
    return jsonify(row)


@app.delete("/api/stations/<entry_id>")
def delete_station_price(entry_id: str):
    write_stations([r for r in read_stations() if r.get("id") != entry_id])
    return jsonify({"deleted": entry_id})


if __name__ == "__main__":
    url = f"http://{HOST}:{PORT}"
    print(f"bababa-ba: {url}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host=HOST, port=PORT, debug=False)
