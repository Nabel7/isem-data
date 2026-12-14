"""Tests for the ENTSO-E backup of EirGrid's wind: reading ENTSO-E's answer, filling only
the readings the dashboard left out, and never letting the backup fail a download.

The fixture is a real answer (Northern Ireland, 25 Nov 2026: a generation series and an
"out of zone" one, half-hourly); answers carry no token."""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from isem_data import __main__ as cli
from isem_data import eirgrid, entsoe, entsoe_actual_wind

FIXTURES = Path(__file__).parent / "fixtures"
NOV25 = (FIXTURES / "entsoe_actual_wind_ni_2026-11-25.xml").read_text()
DAY = date(2026, 11, 25)  # GMT, so Irish midnight is 00:00 UTC


def test_a_day_of_half_hours_gives_96_fifteen_minute_readings():
    df = entsoe_actual_wind.parse(NOV25, "NI")
    assert len(df) == 96
    assert df["timestamp_utc"].iloc[0] == pd.Timestamp("2026-11-25 00:00", tz="UTC")
    assert (df["region"] == "NI").all() and (df["series"] == "wind_actual_mw").all()
    assert df["value"].between(0, 2000).all()


def test_each_half_hour_gives_two_equal_quarters_from_the_generation_series():
    df = entsoe_actual_wind.parse(NOV25, "NI")
    assert df["value"].iloc[0] == df["value"].iloc[1] == 26.138  # the "in" series' first point
    assert df["timestamp_utc"].iloc[1] - df["timestamp_utc"].iloc[0] == pd.Timedelta(minutes=15)


def test_no_data_gives_no_rows():
    no_data = """<?xml version="1.0" encoding="UTF-8"?>
<Acknowledgement_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-1:acknowledgementdocument:7:0">
  <Reason><code>999</code><text>No matching data found for Data item X</text></Reason>
</Acknowledgement_MarketDocument>"""
    assert entsoe_actual_wind.parse(no_data, "ROI").empty


def entsoe_day(roi: float, ni: float):
    """A stand-in for ENTSO-E: a flat day for each grid."""

    def fetch(start, end):
        first, last = entsoe_actual_wind.window(start, end)
        times = pd.date_range(first, last, freq="15min", inclusive="left")
        return pd.concat(
            [
                pd.DataFrame(
                    {"timestamp_utc": times, "region": r, "series": "wind_actual_mw", "value": v}
                )
                for r, v in [("ROI", roi), ("NI", ni)]
            ],
            ignore_index=True,
        )

    return fetch


def dashboard(region: str, hours: int, value: float = 999.0) -> pd.DataFrame:
    """The dashboard's table with only the first `hours` of the day."""
    times = pd.date_range("2026-11-25 00:00", periods=hours * 4, freq="15min", tz="UTC")
    return pd.DataFrame(
        {"timestamp_utc": times, "region": region, "series": "wind_actual_mw", "value": value}
    )


def test_only_the_missing_readings_are_filled_and_the_island_is_the_sum():
    df, filled = entsoe_actual_wind.fill(
        dashboard("ALL", 6), DAY, DAY, ["ALL"], backup=entsoe_day(1000, 200)
    )
    assert filled == 96 - 24
    assert len(df) == 96
    assert (df["value"].iloc[:24] == 999).all()  # the dashboard's own readings stand
    assert (df["value"].iloc[24:] == 1200).all()  # Ireland + Northern Ireland


def test_regions_are_filled_from_their_own_grid():
    empty = pd.DataFrame(columns=eirgrid.COLUMNS)
    df, filled = entsoe_actual_wind.fill(
        empty, DAY, DAY, ["ROI", "NI"], backup=entsoe_day(1000, 200)
    )
    assert filled == 192
    assert df.groupby("region")["value"].first().to_dict() == {"NI": 200, "ROI": 1000}


def test_nothing_missing_means_entsoe_is_not_asked():
    def never(start, end):
        raise AssertionError("ENTSO-E asked when nothing was missing")

    df, filled = entsoe_actual_wind.fill(dashboard("ALL", 24), DAY, DAY, ["ALL"], backup=never)
    assert filled == 0 and len(df) == 96


def test_a_dashboard_outage_no_longer_fails_the_wind_download(tmp_path, monkeypatch):
    monkeypatch.setattr(
        eirgrid, "fetch", lambda dataset, start, end: pd.DataFrame(columns=eirgrid.COLUMNS)
    )
    monkeypatch.setattr(entsoe_actual_wind, "fetch", entsoe_day(1000, 200))
    summary = cli.download("wind", DAY, DAY, tmp_path)
    assert "96 wind reading(s) from ENTSO-E" in summary


def test_the_backup_being_down_leaves_the_dashboard_outage_a_failure(tmp_path, monkeypatch):
    def down(start, end, token=None):
        raise entsoe.EntsoeError("ENTSO-E is down")

    monkeypatch.setattr(
        eirgrid, "fetch", lambda dataset, start, end: pd.DataFrame(columns=eirgrid.COLUMNS)
    )
    monkeypatch.setattr(entsoe_actual_wind, "fetch", down)
    with pytest.raises(cli.NoData):
        cli.download("wind", DAY, DAY, tmp_path)


def test_an_upstream_unavailable_answer_counts_as_no_rows(monkeypatch):
    class Answer:
        def json(self):
            return {"error": "Upstream unavailable"}

    monkeypatch.setattr(eirgrid.web, "get", lambda *a, **k: Answer())
    monkeypatch.setattr(eirgrid, "RETRY_WAITS", [])
    monkeypatch.setattr(eirgrid, "MIN_GAP", 0)
    assert eirgrid.fetch_rows("wind", DAY, DAY) == []


def test_a_dashboard_error_is_filled_from_entsoe_too(tmp_path, monkeypatch):
    def bad_gateway(dataset, start, end):
        raise RuntimeError("502 Server Error: Bad Gateway")

    monkeypatch.setattr(eirgrid, "fetch", bad_gateway)
    monkeypatch.setattr(entsoe_actual_wind, "fetch", entsoe_day(1000, 200))
    summary = cli.download("wind", DAY, DAY, tmp_path)
    assert "96 wind reading(s) from ENTSO-E" in summary


def test_readings_already_saved_are_never_replaced(tmp_path, monkeypatch):
    from isem_data import storage

    storage.save(dashboard("ALL", 12, value=999.0), "wind", data_dir=tmp_path)  # EirGrid, earlier
    monkeypatch.setattr(
        eirgrid, "fetch", lambda dataset, start, end: pd.DataFrame(columns=eirgrid.COLUMNS)
    )
    monkeypatch.setattr(entsoe_actual_wind, "fetch", entsoe_day(1000, 200))
    summary = cli.download("wind", DAY, DAY, tmp_path)
    assert "48 wind reading(s) from ENTSO-E" in summary
    saved = storage.load("wind", tmp_path).sort_values("timestamp_utc")
    assert (saved["value"].iloc[:48] == 999).all() and (saved["value"].iloc[48:] == 1200).all()
