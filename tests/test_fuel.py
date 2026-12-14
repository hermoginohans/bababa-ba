import datetime as dt

import pandas as pd
import pytest

import fuel

D = dt.date


def table(prices: dict[str, float], fx: float = 50.0) -> pd.DataFrame:
    """Build a table where each date's diesel/gasoline cost per liter is exactly the given number."""
    idx = pd.to_datetime(list(prices))
    per_l = pd.Series(list(prices.values()), index=idx)
    usd_gal = per_l * fuel.LITERS_PER_GALLON / fx
    raw = {"diesel": usd_gal, "gasoline": usd_gal, "kerosene": usd_gal, "brent": per_l * 0 + 80}
    return fuel.build_table(raw, pd.Series(fx, index=idx))


def week(monday: dt.date, values):
    return {monday + dt.timedelta(days=i): v for i, v in enumerate(values)}


# Nov 30 2026 and Dec 7 2026 are Mondays; Dec 15 is a Tuesday.
PREV = week(D(2026, 11, 30), [60, 60, 60, 60, 60])
BASIS = week(D(2026, 12, 7), [58, 58, 58, 58, 58])


def test_conversion_to_pesos_per_liter():
    df = table({D(2026, 12, 7): 55.0})
    assert df["diesel_php"].iloc[0] == pytest.approx(55.0)


def test_weekends_dropped():
    df = table({D(2026, 12, 5): 1.0, D(2026, 12, 7): 2.0})   # Saturday + Monday
    assert list(df.index.date) == [D(2026, 12, 7)]


def test_final_forecast_on_monday_for_tuesday():
    df = table({**PREV, **BASIS})
    f = fuel.forecast(df, D(2026, 12, 14))                    # Monday
    assert f["effective"] == "2026-12-15"
    assert f["basis_week"] == ["2026-12-07", "2026-12-11"]
    assert f["compared_to"] == ["2026-11-30", "2026-12-04"]
    assert f["stage"] == "final"
    d = f["fuels"]["diesel"]
    assert d["change"] == pytest.approx(-2 * 1.12)            # PHP 2/L cheaper, plus VAT
    assert d["direction"] == "rollback" and d["rounded"] == pytest.approx(-2.25)


def test_saturday_also_targets_coming_tuesday():
    f = fuel.forecast(table({**PREV, **BASIS}), D(2026, 12, 12))
    assert f["effective"] == "2026-12-15" and f["stage"] == "final"


def test_midweek_projection_fills_missing_days_with_latest_price():
    partial = week(D(2026, 12, 7), [60, 66])                  # Mon, Tue known; Wed is "today"
    f = fuel.forecast(table({**PREV, **partial}), D(2026, 12, 9))
    assert f["effective"] == "2026-12-15" and f["days_known"] == 2 and f["stage"] == "early"
    projected = (60 + 66 + 66 * 3) / 5                         # 64.8
    assert f["fuels"]["diesel"]["change"] == pytest.approx((projected - 60) * 1.12)
    assert f["fuels"]["diesel"]["direction"] == "hike"


def test_tuesday_looks_at_following_tuesday():
    f = fuel.forecast(table({**PREV, **BASIS}), D(2026, 12, 15))
    assert f["effective"] == "2026-12-22"
    assert f["basis_week"][0] == "2026-12-14"


def test_classify_and_rounding():
    assert fuel.classify(0.5) == "hike" and fuel.classify(-0.5) == "rollback" and fuel.classify(0.05) == "no_change"
    assert fuel.round_05(1.23) == 1.25 and fuel.round_05(-0.87) == -0.85


def test_history_skips_unfinished_week():
    df = table({**PREV, **BASIS, **week(D(2026, 12, 14), [70])})
    hist = fuel.history(df, today=D(2026, 12, 14))
    assert [h["effective"] for h in hist] == ["2026-12-15"]
    assert hist[0]["diesel"] == pytest.approx(-2.24)


def test_compare_actuals():
    hist = [{"effective": "2026-12-15", "diesel": -2.24, "gasoline": 0.5}]
    acts = [{"effective": "2026-12-15", "diesel": -1.90, "gasoline": -0.30}]
    res = fuel.compare_actuals(hist, acts)
    assert res["compared"] == 2 and res["direction_accuracy"] == 50
    assert res["avg_error"] == pytest.approx((0.34 + 0.80) / 2, abs=0.01)


def test_kerosene_follows_diesel_benchmark():
    f = fuel.forecast(table({**PREV, **BASIS}), D(2026, 12, 14))
    assert f["fuels"]["kerosene"]["change"] == pytest.approx(f["fuels"]["diesel"]["change"])
    assert f["fuels"]["kerosene"]["note"]


def test_market_prices_in_pesos():
    idx = pd.to_datetime([D(2026, 12, 7)])
    raw = {"diesel": pd.Series([2.0], idx), "gasoline": pd.Series([2.0], idx),
           "brent": pd.Series([80.0], idx), "natgas": pd.Series([4.0], idx)}
    df = fuel.build_table(raw, pd.Series([60.0], idx))
    assert df["brent_php"].iloc[0] == pytest.approx(80 * 60 / fuel.LITERS_PER_BARREL)
    assert df["natgas_php"].iloc[0] == pytest.approx(240)


def test_local_average_uses_newest_price_per_station_since_last_tuesday():
    today = dt.date(2026, 12, 17)  # Thursday; last adjustment Tue Dec 15
    entries = [
        {"id": "1", "station": "Petron", "area": "Cubao", "date": "2026-12-10", "diesel": 70.00},  # old, replaced below
        {"id": "2", "station": "petron ", "area": "cubao", "date": "2026-12-16", "diesel": 64.00},
        {"id": "3", "station": "Shell", "area": "Cubao", "date": "2026-12-15", "diesel": 66.00, "gasoline": 61.00},
        {"id": "4", "station": "Caltex", "area": "QC", "date": "2026-12-12", "diesel": 90.00},     # before Tuesday: ignored
    ]
    fc = {"fuels": {"diesel": {"rounded": -1.50}}}
    s = fuel.local_summary(entries, fc, today)
    d = s["fuels"]["diesel"]
    assert s["since"] == "2026-12-15"
    assert d["average"] == 65.00 and d["stations"] == 2 and not d["stale"]
    assert d["low"] == 64.00 and d["high"] == 66.00
    assert d["next_estimate"] == 63.50
    g = s["fuels"]["gasoline"]
    assert g["average"] == 61.00 and g["next_estimate"] is None
    assert "kerosene" not in s["fuels"]


def test_local_average_falls_back_to_old_prices_marked_stale():
    entries = [{"id": "1", "station": "Seaoil", "area": "", "date": "2026-12-01", "gasoline": 60.0}]
    g = fuel.local_summary(entries, None, dt.date(2026, 12, 17))["fuels"]["gasoline"]
    assert g["stale"] and g["average"] == 60.0


def test_calibration_learns_how_much_estimates_overshoot():
    hist = [{"effective": "2026-12-01", "diesel": -2.00, "gasoline": 1.00},
            {"effective": "2026-12-08", "diesel": 4.00, "gasoline": None},
            {"effective": "2026-12-15", "diesel": -5.45, "gasoline": -0.85}]
    actuals = [{"effective": "2026-12-01", "diesel": -1.50, "gasoline": 1.00},
               {"effective": "2026-12-08", "diesel": 3.00, "gasoline": 0.50}]
    cal = fuel.calibration(hist, actuals)
    assert cal["diesel"] == {"factor": 0.75, "weeks": 2}
    assert cal["gasoline"] == {"factor": 1.0, "weeks": 1}  # week with no estimate is skipped
    assert "kerosene" not in cal

    fc = {"fuels": {"diesel": {"change": -5.45, "rounded": -5.45}, "kerosene": {"change": -5.45, "rounded": -5.45}}}
    fuel.apply_calibration(fc, cal)
    assert fc["fuels"]["diesel"]["adjusted"] == -4.10 and fc["fuels"]["diesel"]["adjusted_direction"] == "rollback"
    assert "adjusted" not in fc["fuels"]["kerosene"]
    # local projection uses the corrected change
    s = fuel.local_summary([{"station": "A", "date": "2026-12-14", "diesel": 60.0}], fc, dt.date(2026, 12, 14))
    assert s["fuels"]["diesel"]["next_estimate"] == 55.90


def test_calibration_is_bounded():
    cal = fuel.calibration([{"effective": "2026-12-01", "diesel": 0.10}], [{"effective": "2026-12-01", "diesel": 5.0}])
    assert cal["diesel"]["factor"] == fuel.CAL_MAX


def test_project_price_same_week_only_adds_next_change():
    fc = {"fuels": {"diesel": {"rounded": -5.45, "adjusted": -4.00}}}
    p = fuel.project_price(83.24, dt.date(2026, 12, 8), dt.date(2026, 12, 14), "diesel", [], [], fc, {})
    assert p["steps"] == [] and p["current"] == 83.24 and p["next_estimate"] == 79.24


def test_project_price_catches_up_a_missed_adjustment():
    hist = [{"effective": "2026-12-15", "diesel": -5.45}, {"effective": "2026-12-22", "diesel": 1.00}]
    fc = {"fuels": {"diesel": {"rounded": 1.00}}}
    cal = {"diesel": {"factor": 0.8, "weeks": 3}}
    today = dt.date(2026, 12, 17)  # report from Dec 8-14 is one adjustment behind
    p = fuel.project_price(83.24, dt.date(2026, 12, 8), today, "diesel", hist, [], fc, cal)
    assert p["steps"] == [{"effective": "2026-12-15", "change": -4.35, "source": "estimated"}]
    assert p["current"] == 78.89 and p["next_estimate"] == 79.89
    # a recorded real announcement wins over the estimate
    p = fuel.project_price(83.24, dt.date(2026, 12, 8), today, "diesel", hist,
                           [{"effective": "2026-12-15", "diesel": -4.00}], fc, cal)
    assert p["steps"][0]["source"] == "announced" and p["current"] == 79.24
