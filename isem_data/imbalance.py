"""SEMO's half-hourly imbalance prices: the price every imbalance is settled at.

| Dataset            | SEMO report                              | One row per          |
|--------------------|------------------------------------------|----------------------|
| `imbalance_prices` | BM-026 Imbalance Price Report (half-hour) | half-hour and series |

Unlike the other SEMO reports, this one is a separate small file for every half-hour
(48 a trading day), published about half an hour after the period ends:

    <PUB_30MinAvgImbalPrc ROW="1" TradeDate="2026-12-20" StartTime="2026-12-19T23:30:00"
        EndTime="2026-12-20T00:00:00" NetImbalanceVolume="-45.875"
        ImbalanceSettlementPrice="36.18"/>

The price is the average of the half-hour's six five-minute imbalance prices (BM-025).
The net imbalance volume is MWh over the half-hour: positive when the system was short
(EirGrid had to add energy), negative when it was long. On 18 Dec 2026 the two moved
together (correlation 0.88): short half-hours had the high prices.

Times are UTC, and a file's name ends with its half-hour's start (..._202612192330.xml).

SEMO keeps these files online for only about two weeks, so the daily download is the
only way to build up a history. Saved in the tidy shape (timestamp_utc, region, series,
value), region "SEM", series imbalance_price_eur_mwh and net_imbalance_volume_mwh.
"""

import re
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import semo, storage, web

DATASET = "imbalance_prices"
REPORT = "BM-026"
REGION = "SEM"
SERIES = {
    "ImbalanceSettlementPrice": "imbalance_price_eur_mwh",
    "NetImbalanceVolume": "net_imbalance_volume_mwh",
}
COLUMNS = ["timestamp_utc", "region", "series", "value"]

# The half-hour a file covers, from the end of its name.
NAME_TIME = re.compile(r"_(\d{12})\.xml$")


def start_of(name: str) -> pd.Timestamp | None:
    """The UTC start of the half-hour a file covers, read from its name."""
    match = NAME_TIME.search(name)
    if not match:
        return None
    return pd.Timestamp(datetime.strptime(match.group(1), "%Y%m%d%H%M"), tz="UTC")


def parse(text: str) -> pd.DataFrame:
    """One file's half-hour as tidy rows (one per series). Empty cells are left out."""
    rows = []
    for element in ET.fromstring(text):
        attrs = element.attrib
        if not attrs.get("StartTime"):
            continue
        time_utc = pd.Timestamp(attrs["StartTime"], tz="UTC")
        for attribute, series in SERIES.items():
            value = attrs.get(attribute, "")
            if value != "":
                rows.append(
                    {
                        "timestamp_utc": time_utc,
                        "region": REGION,
                        "series": series,
                        "value": float(value),
                    }
                )
    return pd.DataFrame(rows, columns=COLUMNS)


def list_day(day: date) -> list[str]:
    """The names of a trading day's files, oldest first."""
    params = {
        "DPuG_ID": REPORT,
        "Date": day.isoformat(),
        "page_size": 500,
        "sort_by": "PublishTime",
        "order_by": "ASC",
    }
    answer = web.get(semo.LIST_URL, params=params, timeout=60).json()
    return [item["ResourceName"] for item in answer["items"]]


def saved_times(data_dir: Path) -> set:
    """The half-hours already saved, so a daily run downloads only the new files."""
    path = data_dir / f"{DATASET}.parquet"
    if not path.exists():
        return set()
    df = pd.read_parquet(path, columns=["timestamp_utc", "series"])
    return set(df.loc[df["series"] == SERIES["ImbalanceSettlementPrice"], "timestamp_utc"])


def fetch(
    start: date, end: date, data_dir: Path = storage.DATA_DIR, pause: float = 0.2
) -> pd.DataFrame:
    """Every half-hour from trading day `start` to `end` that isn't saved yet.

    Today's trading day is included when `end` reaches it, so each run also picks up the
    half-hours published so far. Days SEMO no longer has are skipped with a warning."""
    have = saved_times(data_dir)
    frames = []
    day = start
    while day <= end:
        names = list_day(day)
        if not names and day < date.today() - timedelta(days=1):
            print(f"warning: SEMO has no {REPORT} files for {day} (kept online about two weeks)")
        for name in names:
            if start_of(name) in have:
                continue
            frames.append(parse(semo.download(name)))
            time.sleep(pause)  # small files, but 48 a day
        day += timedelta(days=1)
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    return pd.concat(frames, ignore_index=True)


def default_end(end: date, now: datetime | None = None) -> date:
    """Run on to the current trading day (23:00 Irish time starts the next one)."""
    now = now or datetime.now(timezone.utc)
    today = (pd.Timestamp(now).tz_convert("Europe/Dublin") + pd.Timedelta(hours=1)).date()
    return max(end, today)
