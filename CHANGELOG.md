# Changelog

## Unreleased

### Added
- `metered_d5`: SEMO's meter data re-issued five days later, which fills in the false all-day zeros in the next-day file (`metered`). The dispatch down figures use it where it exists and the next-day file otherwise (`balancing.latest_metered`). Farm-days that still read zero all day with no D+5 to correct them are listed in `meta.json` (`meter_source.uncorrected_zero_days`), marked in `farm_daily.csv` (`uncorrected_zero`) and on farm pages, and the new `meter_zeros` check warns when D+5 is missing where it should be.
- `python -m isem_data.backfill_meter_d5` loads D+5 meter files saved on disk into the archive (SEMO only keeps about 3 months online).
- `python -m isem_data.checks` checks the archive after each daily download and writes `data/checks.json`: `freshness` (every dataset as recent as usual), `missing_days` (no day without data, apart from those in `isem_data/known_gaps.csv`) and `stuck_switches` (no day with most farms held down and almost no instructions, the sign of the 27-28 Oct 2026 gap). A failed check makes `scripts/daily_update.sh` end with `FAILED` and a notification.

### Changed
- `storage.save()` takes a `key` (the columns that identify a row), so datasets shaped differently from the tidy table can be saved too. Saved rows are now sorted by that key, i.e. by time first.
- **Breaking:** the value column is now called `value` (was `value_mw`), and series names carry their unit: `wind_actual_mw`, `wind_forecast_mw`, `demand_actual_mw`. This lets prices and other units share the same table shape. Delete your `data/` folder and download again; saving into an old-style file now stops with a message saying so.

### Fixed
- A start date after the end date now stops with a clear error instead of a pandas traceback.
- Data is saved to the project's `data/` folder wherever the command is run from. Use `--data-dir` to choose another folder.

### Added
- `notebooks/01_prices_and_drivers.ipynb`: a first look at a year of prices, wind and demand, ending with a plan for forecasting. `pip install -e ".[notebooks]"` installs Jupyter and matplotlib.
- Daily updates on macOS: `scripts/daily_update.sh` downloads the last 7 days of every dataset, and `scripts/install_daily_update.sh` schedules it with launchd for 14:00 every day, logging to `logs/daily_update.log`.
- `python -m isem_data --datasets orders` saves each company's cleared day-ahead orders to `data/orders.parquet`, read from the same SEMO files as prices by the new `semo.parse_orders()`. One row per order and half-hour; `quantity_mw` is + bought, − sold.
- `python -m isem_data --datasets prices` downloads SEMO day-ahead prices and volumes into `data/prices.parquet`. It lists SEMO's files, downloads one per delivery day (warning about missing days) and reads them with the new parser. Prices are now part of the default download.
- `semo.parse_market_result()` reads a SEMO day-ahead results file into the tidy table: half-hourly prices (`dam_price_eur_mwh`) and volumes (`dam_volume_mw`) for ROI and NI. Company order results in the same file are skipped for now.
- Downloads warn about missing readings (`warning: wind_actual_mw is missing 4 reading(s) from ...`) instead of silently leaving gaps.

## 0.1.0 (2026-11-03)
- First version: EirGrid wind and demand into Parquet.
