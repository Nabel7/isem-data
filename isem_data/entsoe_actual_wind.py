"""ENTSO-E's actual wind output: the backup when EirGrid's dashboard has none.

The `wind` and `wind_regions` datasets come from EirGrid's Smart Grid Dashboard. From
11 Dec 2026 its wind feed answered "Upstream unavailable" for days (demand still worked),
and the daily download failed. ENTSO-E's Transparency Platform publishes the same
measurement: actual generation per production type (data item 16.1.B&C), onshore wind,
every half-hour, for Ireland's and Northern Ireland's grids. Over November 2026 it matched
the dashboard almost exactly: Ireland correlation 1.00, totals within 0.1%; Northern
Ireland correlation 0.99, about 3% lower.

So when the dashboard leaves wind readings out, `fill` puts ENTSO-E's in their place.
Readings the dashboard has are never replaced. ENTSO-E's half-hours are split into the
dashboard's 15-minute steps (both quarters get the half-hour's value), and the whole
island is Ireland plus Northern Ireland. Only the actual output is filled: the dashboard's
own wind forecast has no ENTSO-E twin (ENTSO-E's forecast is a different one, kept in
entsoe_wind.py).

The token is handled as in entsoe.py: in a header, never in the web address, and taken
out of every error message.
"""

import xml.etree.ElementTree as ET
from datetime import date, timedelta

import pandas as pd
import requests

from . import entsoe, web

AREAS = {"ROI": "10YIE-1001A00010", "NI": "10Y1001A1001A016"}  # the two grids' control areas
SERIES = "wind_actual_mw"
COLUMNS = ["timestamp_utc", "region", "series", "value"]
QUARTER = pd.Timedelta(minutes=15)


def parse(text: str, region: str) -> pd.DataFrame:
    """ENTSO-E's answer to an actual wind request, as tidy 15-minute rows (COLUMNS).

    No data (yet) gives no rows; any other refusal raises EntsoeError. Unlike prices,
    a point left out is left out: a missing measurement isn't the one before it."""
    root = ET.fromstring(text)
    if root.tag.endswith("Acknowledgement_MarketDocument"):
        reason = root.findtext("a:Reason/a:text", default="", namespaces=entsoe.ACK_NS)
        if reason.startswith(entsoe.NO_DATA):
            return pd.DataFrame(columns=COLUMNS)
        raise entsoe.EntsoeError(f"ENTSO-E refused the request: {reason or 'no reason given'}")
    ns = {"m": root.tag.split("}")[0][1:]}
    rows = []
    for series in root.iterfind("m:TimeSeries", ns):
        if series.findtext("m:MktPSRType/m:psrType", namespaces=ns) != "B19":  # onshore wind
            continue
        # Generation is the series "into" the zone. Northern Ireland also has one "out of"
        # it (the units' own consumption, as ENTSO-E reports it), which isn't output.
        if series.find("m:inBiddingZone_Domain.mRID", ns) is None:
            continue
        for period in series.iterfind("m:Period", ns):
            start = pd.Timestamp(period.findtext("m:timeInterval/m:start", namespaces=ns))
            step = pd.Timedelta(period.findtext("m:resolution", namespaces=ns))
            for point in period.iterfind("m:Point", ns):
                at = start + (int(point.findtext("m:position", namespaces=ns)) - 1) * step
                value = float(point.findtext("m:quantity", namespaces=ns))
                # Split each step into the dashboard's 15-minute readings.
                rows += [(at + i * QUARTER, value) for i in range(max(1, int(step / QUARTER)))]
    if not rows:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.DataFrame(rows, columns=["timestamp_utc", "value"])
    df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True)
    df = df.groupby("timestamp_utc", as_index=False)["value"].mean()
    df["region"] = region
    df["series"] = SERIES
    return df[COLUMNS]


def window(start: date, end: date) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Calendar days `start` to `end`, midnight to midnight Irish time, in UTC (the
    dashboard's days; ENTSO-E's prices use trading days, entsoe.window)."""
    first = pd.Timestamp(start).tz_localize(entsoe.LOCAL_TIME)
    last = pd.Timestamp(end + timedelta(days=1)).tz_localize(entsoe.LOCAL_TIME)
    return first.tz_convert("UTC"), last.tz_convert("UTC")


def fetch(start: date, end: date, token: str | None = None) -> pd.DataFrame:
    """Both grids' actual wind for `start` to `end`, 15-minute rows with region ROI or NI."""
    token = token or entsoe.read_token()
    try:
        first, last = window(start, end)
        parts = []
        for region, area in AREAS.items():
            params = {
                "documentType": "A75",  # actual generation per type
                "processType": "A16",  # realised
                "psrType": "B19",  # onshore wind
                "in_Domain": area,
                "periodStart": first.strftime("%Y%m%d%H%M"),
                "periodEnd": last.strftime("%Y%m%d%H%M"),
            }
            try:
                text = web.get(
                    entsoe.API_URL, params=params, headers={"SECURITY_TOKEN": token}
                ).text
            except requests.HTTPError as error:
                if error.response is not None and "Acknowledgement" in error.response.text:
                    text = error.response.text
                else:
                    raise
            parts.append(parse(text, region))
        df = pd.concat(parts, ignore_index=True)
        return df[(df["timestamp_utc"] >= first) & (df["timestamp_utc"] < last)]
    except Exception as error:
        message = str(error)
        if not isinstance(error, entsoe.EntsoeError):
            message = f"{type(error).__name__}: {message}"
        raise entsoe.EntsoeError(entsoe.scrub(message, token)) from None


def fill(df: pd.DataFrame, start: date, end: date, regions: list[str], saved=None, backup=None):
    """Fill the wind readings missing from the dashboard's `df` with ENTSO-E's.

    `regions` are the dashboard's: "ALL" (the whole island: ENTSO-E's Ireland plus
    Northern Ireland, only where both have a reading) or "ROI" and "NI". Returns the
    table with the filled rows added, and how many were filled. `backup` stands in for
    `fetch` in tests.
    """
    first, last = window(start, end)
    expected = pd.date_range(first, last, freq=QUARTER, inclusive="left")
    # Readings already saved count as had: the backup only fills what nobody has, so it
    # never replaces an earlier day's EirGrid readings when the dashboard fails later.
    known = df if saved is None or saved.empty else pd.concat([df, saved], ignore_index=True)
    have = known.loc[known["series"] == SERIES, ["timestamp_utc", "region"]]
    missing = {
        region: expected.difference(
            pd.DatetimeIndex(have.loc[have["region"] == region, "timestamp_utc"])
        )
        for region in regions
    }
    if not any(len(m) for m in missing.values()):
        return df, 0

    entsoe_rows = (backup or fetch)(start, end)
    by_region = {r: g.set_index("timestamp_utc")["value"] for r, g in entsoe_rows.groupby("region")}
    if "ROI" in by_region and "NI" in by_region:
        by_region["ALL"] = (by_region["ROI"] + by_region["NI"]).dropna()  # both, or neither

    added = []
    for region, times in missing.items():
        values = by_region.get(region, pd.Series(dtype=float)).reindex(times).dropna()
        if values.empty:
            continue
        added.append(
            pd.DataFrame(
                {
                    "timestamp_utc": values.index,
                    "region": region,
                    "series": SERIES,
                    "value": values.to_numpy(),
                }
            )
        )
    if not added:
        return df, 0
    filled = pd.concat(added, ignore_index=True)
    out = pd.concat([df, filled], ignore_index=True) if not df.empty else filled
    return out.sort_values(["timestamp_utc", "region", "series"]).reset_index(drop=True), len(
        filled
    )
