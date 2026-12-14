# bababa-ba

Predicts whether next Tuesday's Philippine pump price adjustment will be a **rollback** or a **price hike**
for diesel and gasoline, and roughly by how many pesos per liter.

## Run it

Double-click **`Start bababa-ba.bat`** (or `.venv\Scripts\python app.py`). It opens http://127.0.0.1:8060.

First time on a new computer:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## How it predicts

Pump prices change every Tuesday based on how regional fuel prices (MOPS) moved Monday–Friday of the previous
week versus the week before, in pesos, plus 12% VAT. MOPS isn't free, so the app uses closely related benchmarks
from Yahoo Finance:

| Fuel | Benchmark |
|---|---|
| Gasoline | RBOB gasoline futures (`RB=F`) |
| Diesel | NY Harbor ULSD futures (`HO=F`) |
| Kerosene | Diesel benchmark (`HO=F`) — no free kerosene price exists |
| Pesos | USD/PHP (`PHP=X`) |
| Shown for context | Brent (`BZ=F`), WTI (`CL=F`), natural gas (`NG=F`) |

LPG is listed but not predicted: it changes monthly from Saudi Aramco's contract price, which isn't free.

Mid-week, untraded days are assumed to stay at the latest price, so the estimate firms up as the week goes on.
Record the real announcements in the app to track how accurate it is.

## Self-correction

The benchmarks are US prices; Philippine prices follow Singapore's (MOPS), which can move by a different amount. Example:
for Dec 15, 2026, US diesel fell 8.3% week-on-week, giving a raw estimate of -5.45/L, while the real rollback was
about -4.00/L, which suggests Singapore diesel fell about 30% less than US diesel.

Enter real announcements under "Check the predictions". The app fits `actual = factor x estimate` per fuel over the
last 12 weeks that have both, keeps the factor between 0.3 and 1.5, and shows the corrected prediction (with the raw
one alongside). The local after-Tuesday price estimate uses the corrected figure too.

## Metro Manila pump prices (automatic)

The app downloads the Department of Energy's weekly "Price Monitoring of Liquid Fuels - NCR" report from
https://doe.gov.ph/data-and-prices/liquid-fuels/retail-pump-prices/ncr-pump-prices (newest PDF on the page), reads it,
and averages every brand's low and high price across the surveyed cities (`doe.py`). It's checked every 6 hours, and the
last good copy is saved to `data/doe_latest.json` in case the DOE site is down.

Regular gasoline = RON 91, diesel = Diesel, kerosene = Kerosene. RON 95/97/100 and Diesel Plus are shown but not
predicted. "After Tuesday" = DOE average + any adjustments since the survey week (real ones you recorded, otherwise
estimated) + the predicted change. If the DOE changes its page or PDF layout, this part may need updating.

## Local station prices

World benchmarks show the *change*, not what you pay at the pump. To get real pump prices, enter what stations near you
charge under **Local station prices**. The app takes the newest price from each station (same name + area = same
station), keeps only prices seen since the last Tuesday adjustment, and averages them. It then adds the predicted change
to estimate the price after the next Tuesday. If every price is older than the last adjustment, the average is still
shown but marked as out of date.

## Files

- `fuel.py` — data download, peso-per-liter conversion, weekly forecast logic.
- `app.py` — web server and API.
- `static/index.html` — the page.
- `data/actuals.json` — real announcements you've entered.
- `data/stations.json` — local station prices you've entered.
- `data/doe_latest.json` — last DOE Metro Manila report read.
- `doe.py` — finds and reads the DOE weekly report.
- `tests/` — run with `.venv\Scripts\python -m pytest -q`.
