"""Tests for SEMO's D+5 meter data, which corrects the false all-day zeros in D+1.

Two wind farms over 10 and 11 Nov 2026 (winter: Irish time = UTC). In the next-day (D1)
file both read zero all day on the 10th, and GU_B on the 11th too. The five-days-later
(D5) file exists for the 10th only, where GU_A really made 5 MWh a half-hour and GU_B
was off.
"""

from datetime import date, timedelta

import pandas as pd

from isem_data import backfill_meter_d5, balancing, checks, dispatch_down, semo, storage, tracker

D10 = pd.date_range("2026-11-10", periods=48, freq="30min", tz="UTC")
D11 = pd.date_range("2026-11-11", periods=48, freq="30min", tz="UTC")


def readings(times, unit, mwh):
    return pd.DataFrame(
        {
            "timestamp_utc": times,
            "participant": "PT",
            "unit": unit,
            "unit_type": "WIND",
            "region": "ROI",
            "metered_mwh": mwh,
        }
    )


D1 = pd.concat(
    [
        readings(D10, "GU_A", 0.0),
        readings(D10, "GU_B", 0.0),
        readings(D11, "GU_A", 4.0),
        readings(D11, "GU_B", 0.0),
    ],
    ignore_index=True,
)
D5 = pd.concat([readings(D10, "GU_A", 5.0), readings(D10, "GU_B", 0.0)], ignore_index=True)


def availability():
    times = D10.append(D11)
    return pd.concat(
        [
            pd.DataFrame({"timestamp_utc": times, "unit": unit, "availability_mw": 20.0})
            for unit in ["GU_A", "GU_B"]
        ],
        ignore_index=True,
    )


INSTRUCTIONS = pd.DataFrame(
    {
        "timestamp_utc": [pd.Timestamp("2026-11-09 23:00", tz="UTC")],
        "unit": ["GU_A"],
        "instruction_code": ["WIND"],
        "combination_code": ["CURL"],
    }
)
UNITS = pd.DataFrame({"unit": ["GU_A", "GU_B"], "fuel_type": "WIND", "company": ["A", "B"]})


def farms_from(metered):
    return dispatch_down.farm_half_hours(availability(), metered, INSTRUCTIONS, UNITS)


# --- the dataset ---


def test_d5_is_its_own_dataset_with_the_same_columns_from_other_files():
    report = balancing.REPORTS["metered_d5"]
    assert report["files"] == "PUB_DailyMeterDataD5"
    assert report["columns"] == balancing.REPORTS["metered"]["columns"]
    assert report["key"] == ["timestamp_utc", "unit"]
    assert report["lag_days"] == 5
    assert "metered_d5" in balancing.DATASETS


def test_new_d5_days_are_not_called_missing_yet(monkeypatch, capsys):
    today = date.today()
    monkeypatch.setattr(semo, "list_files", lambda files, since=None: {})
    report = balancing.REPORTS["metered_d5"]
    semo.fetch(
        today - timedelta(days=7),
        today - timedelta(days=1),
        files=report["files"],
        lag_days=report["lag_days"],
    )
    assert capsys.readouterr().out.count("warning") == 2  # only days more than 5 days back


# --- choosing between D1 and D5 ---


def test_d5_is_used_where_it_exists_and_d1_elsewhere():
    both = balancing.latest_metered(D1, D5)
    d10 = both[both["timestamp_utc"].isin(D10)]
    d11 = both[both["timestamp_utc"].isin(D11)]
    assert set(d10["meter_source"]) == {"D5"}
    assert set(d11["meter_source"]) == {"D1"}
    assert d10.loc[d10["unit"] == "GU_A", "metered_mwh"].eq(5.0).all()  # the false zeros are gone
    assert len(both) == len(D1)  # no half-hour twice


def test_a_unit_missing_from_d5_keeps_its_d1_readings():
    both = balancing.latest_metered(D1, D5[D5["unit"] == "GU_A"])
    b = both[(both["unit"] == "GU_B") & both["timestamp_utc"].isin(D10)]
    assert set(b["meter_source"]) == {"D1"}


def test_without_d5_everything_is_d1():
    for later in (None, D5.iloc[:0]):
        both = balancing.latest_metered(D1, later)
        assert set(both["meter_source"]) == {"D1"}
        assert len(both) == len(D1)


# --- flagging what can't be corrected ---


def test_all_day_zeros_still_from_d1_are_listed():
    zeros = dispatch_down.suspect_zero_days(farms_from(balancing.latest_metered(D1, D5)))
    # GU_B on the 10th is a zero in D5 too (off, though it declared availability), so it
    # is no longer a D1 zero; only the 11th is uncorrectable.
    assert zeros.to_dict("records") == [{"unit": "GU_B", "day": "2026-11-11"}]


def test_without_d5_every_zero_day_is_listed():
    zeros = dispatch_down.suspect_zero_days(farms_from(balancing.latest_metered(D1, None)))
    assert zeros.to_dict("records") == [
        {"unit": "GU_A", "day": "2026-11-10"},
        {"unit": "GU_B", "day": "2026-11-10"},
        {"unit": "GU_B", "day": "2026-11-11"},
    ]


def test_a_farm_with_no_availability_is_not_a_suspect_zero():
    off = availability().assign(availability_mw=0.0)
    farms = dispatch_down.farm_half_hours(
        off, balancing.latest_metered(D1, None), INSTRUCTIONS, UNITS
    )
    assert dispatch_down.suspect_zero_days(farms).empty


def test_a_part_day_of_zeros_is_not_a_zero_day():
    metered = balancing.latest_metered(D1, None)
    metered.loc[metered["timestamp_utc"] == D11[20], "metered_mwh"] = 3.0
    zeros = dispatch_down.suspect_zero_days(farms_from(metered))
    assert {"unit": "GU_B", "day": "2026-11-11"} not in zeros.to_dict("records")


def test_tables_without_a_source_column_work_as_before():
    farms = farms_from(D1)
    assert list(farms.columns) == dispatch_down.COLUMNS
    assert dispatch_down.suspect_zero_days(farms).empty


# --- what the site gets ---


def test_meta_says_which_days_use_d5_and_lists_uncorrected_zeros():
    farms = tracker.with_local_dates(farms_from(balancing.latest_metered(D1, D5)))
    info = tracker.meta(farms)["meter_source"]
    assert info["d5_first_day"] == info["d5_last_day"] == "2026-11-10"
    assert info["d1_only_days"] == ["2026-11-11"]
    assert info["uncorrected_zero_days"] == [{"unit": "GU_B", "day": "2026-11-11"}]


def test_meta_has_no_meter_source_details_without_the_column():
    assert tracker.meta(tracker.with_local_dates(farms_from(D1)))["meter_source"] == {}


def test_farm_daily_marks_the_source_and_the_uncorrected_zero():
    farms = tracker.with_local_dates(farms_from(balancing.latest_metered(D1, D5)))
    table = tracker.farm_daily(farms).set_index(["unit", "day"])
    assert table.loc[("GU_A", "2026-11-10"), "meter_source"] == "D5"
    assert table.loc[("GU_A", "2026-11-11"), "meter_source"] == "D1"
    assert table["uncorrected_zero"].to_dict() == {
        ("GU_A", "2026-11-10"): False,
        ("GU_A", "2026-11-11"): False,
        ("GU_B", "2026-11-10"): False,
        ("GU_B", "2026-11-11"): True,
    }


def test_build_puts_the_flags_in_files_and_farm_pages():
    files = tracker.build(
        availability(),
        balancing.latest_metered(D1, D5),
        INSTRUCTIONS,
        UNITS,
        prices=pd.DataFrame(columns=["timestamp_utc", "region", "series", "value"]),
    )
    assert files["meta.json"]["meter_source"]["uncorrected_zero_days"] == [
        {"unit": "GU_B", "day": "2026-11-11"}
    ]
    assert "uncorrected_zero" in files["farm_daily.csv"]
    pages = {n: p for n, p in files.items() if n.startswith("farms/")}
    assert pages["farms/gu-b.json"]["uncorrected_zero_days"] == ["2026-11-11"]
    assert pages["farms/gu-a.json"]["uncorrected_zero_days"] == []


# --- the checks ---


def test_a_zero_day_after_d5_started_and_a_week_old_warns():
    zeros = farms_from(balancing.latest_metered(D1, D5))
    result = checks.meter_zeros(zeros, date(2026, 11, 30))
    assert result.status == "warn"
    assert result.details["missed_d5"] == [{"unit": "GU_B", "day": "2026-11-11"}]
    # ...but not yet: D5 for the 11th isn't due until about the 16th
    assert checks.meter_zeros(zeros, date(2026, 11, 14)).status == "pass"


def test_zero_days_before_d5_started_are_counted_not_warned():
    # D5 starts on the 11th; GU_B really was off that day, so D5 shows zero too
    d5_later = pd.concat([readings(D11, "GU_A", 4.0), readings(D11, "GU_B", 0.0)])
    farms = farms_from(balancing.latest_metered(D1, d5_later))
    result = checks.meter_zeros(farms, date(2026, 12, 30))
    assert result.status == "pass"
    assert result.details["uncorrected_farm_days"] == 2  # both on the 10th, before D5 started
    assert result.details["first_d5_day"] == "2026-11-11"


def test_without_any_d5_the_check_passes_and_counts():
    result = checks.meter_zeros(farms_from(balancing.latest_metered(D1, None)), date(2026, 12, 1))
    assert result.status == "pass"
    assert result.details["uncorrected_farm_days"] == 3


def test_a_missing_d5_day_only_warns():
    days = {"metered_d5": {"2026-11-09", "2026-11-12"}}
    result = checks.missing_days(days, pd.DataFrame(columns=["dataset", "day", "note"]))
    assert result.status == "warn"
    assert result.details["missing_d4_only"] == {"metered_d5": ["2026-11-10", "2026-11-11"]}


def test_d5_has_a_freshness_lag():
    assert checks.EXPECTED_LAG_DAYS["metered_d5"] == 6


# --- the back-fill ---

XML = """<?xml version = '1.0'?>
<OutboundData DatasetName="PUB_DailyMeterDataD5" Date="2026-10-17" PublishTime="{pub}">
  <PUB_DailyMeterDataD5 ROW="1" TradeDate="2026-10-17" ParticipantName="PT_1"
    ResourceName="GU_1" ResourceType="WIND" StartTime="2026-10-16T23:00:00"
    EndTime="2026-10-16T23:29:59" Jurisdiction="ROI" MeteredMW="{mwh}"/>
</OutboundData>
"""


def test_backfill_reads_saved_files_and_keeps_the_newest_copy(tmp_path, monkeypatch, capsys):
    folder, data = tmp_path / "saved", tmp_path / "data"
    folder.mkdir()
    (folder / "PUB_DailyMeterDataD5_202610221244.xml").write_text(XML.format(pub="a", mwh="1.5"))
    (folder / "PUB_DailyMeterDataD5_202610231414.xml").write_text(XML.format(pub="b", mwh="2.5"))
    args = ["backfill", "--folder", str(folder), "--data-dir", str(data)]

    monkeypatch.setattr("sys.argv", [*args, "--dry-run"])
    backfill_meter_d5.main()
    assert not (data / "metered_d5.parquet").exists()

    for _ in range(2):  # running it twice changes nothing
        monkeypatch.setattr("sys.argv", args)
        backfill_meter_d5.main()
    saved = storage.load("metered_d5", data)
    assert saved["metered_mwh"].tolist() == [2.5]
    assert list(saved.columns) == list(balancing.REPORTS["metered_d5"]["columns"].values())
    assert "saved ->" in capsys.readouterr().out
