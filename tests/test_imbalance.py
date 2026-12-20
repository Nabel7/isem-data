"""Tests for SEMO's half-hourly imbalance prices (imbalance.py). The file text is a real
BM-026 file (the half-hour from 23:30 UTC on 19 Dec 2026)."""

from datetime import date, datetime, timezone

import pandas as pd

from isem_data import imbalance, storage

FILE = (
    "<?xml version = '1.0'?>\n"
    '<OutboundData DatasetName="PUB_30MinAvgImbalPrc" DatasetType="HALF_HOURLY"'
    ' Date="2026-12-20" DateType="TRADE" PublishTime="2026-12-20T00:30:04">\n'
    '  <PUB_30MinAvgImbalPrc ROW="1" TradeDate="2026-12-20" StartTime="2026-12-19T23:30:00"'
    ' EndTime="2026-12-20T00:00:00" NetImbalanceVolume="-45.875"'
    ' ImbalanceSettlementPrice="36.18"/>\n'
    "</OutboundData>"
)


def test_a_file_gives_the_price_and_volume_for_its_half_hour():
    df = imbalance.parse(FILE)
    assert list(df.columns) == storage.KEY + ["value"]
    when = pd.Timestamp("2026-12-19T23:30", tz="UTC")
    assert df.set_index("series")["value"].to_dict() == {
        "imbalance_price_eur_mwh": 36.18,
        "net_imbalance_volume_mwh": -45.875,
    }
    assert (df["timestamp_utc"] == when).all() and (df["region"] == "SEM").all()


def test_a_file_name_gives_its_half_hour():
    assert imbalance.start_of("PUB_30MinAvgImbalPrc_202612192330.xml") == pd.Timestamp(
        "2026-12-19T23:30", tz="UTC"
    )
    assert imbalance.start_of("something_else.csv") is None


def test_the_range_runs_on_to_the_current_trading_day():
    # 23:00 Irish time starts the next trading day (Irish time is UTC in winter).
    assert imbalance.default_end(
        date(2026, 12, 18), datetime(2026, 12, 19, 22, 59, tzinfo=timezone.utc)
    ) == date(2026, 12, 19)
    assert imbalance.default_end(
        date(2026, 12, 18), datetime(2026, 12, 19, 23, 0, tzinfo=timezone.utc)
    ) == date(2026, 12, 20)


def test_only_half_hours_not_saved_yet_are_downloaded(tmp_path, monkeypatch):
    names = ["PUB_30MinAvgImbalPrc_202612192300.xml", "PUB_30MinAvgImbalPrc_202612192330.xml"]
    earlier = FILE.replace("23:30:00", "23:00:00").replace(
        'EndTime="2026-12-20T00:00:00"', 'EndTime="2026-12-19T23:30:00"'
    )
    files = {names[0]: earlier, names[1]: FILE}
    downloaded = []
    monkeypatch.setattr(
        imbalance, "list_day", lambda day: names if day == date(2026, 12, 20) else []
    )
    monkeypatch.setattr(
        imbalance.semo, "download", lambda name: downloaded.append(name) or files[name]
    )

    first = imbalance.fetch(date(2026, 12, 20), date(2026, 12, 20), data_dir=tmp_path, pause=0)
    assert len(first) == 4 and downloaded == names
    storage.save(first.iloc[:2], imbalance.DATASET, data_dir=tmp_path)  # only 23:00 saved

    downloaded.clear()
    second = imbalance.fetch(date(2026, 12, 20), date(2026, 12, 20), data_dir=tmp_path, pause=0)
    assert downloaded == [names[1]]
    assert set(second["timestamp_utc"]) == {pd.Timestamp("2026-12-19T23:30", tz="UTC")}
