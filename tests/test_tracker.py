"""Tests for the tracker summaries and market value, on small made-up tables."""

import json

import pandas as pd
import pytest

from isem_data import dispatch_down, tracker


def half_hour(text):
    return pd.Timestamp(text, tz="UTC")


def make_farms(rows):
    """Farm half-hours in dispatch_down.farm_half_hours's shape, from a few fields per row."""
    defaults = {"availability_mw": 0.0, "output_mw": 0.0, "constrained": False, "curtailed": False}
    farms = pd.DataFrame([{**defaults, **row} for row in rows])
    farms["timestamp_utc"] = farms["timestamp_utc"].map(half_hour)
    return farms


# Two farms, one in each region, on 10 and 11 November 2026 (winter: Irish time = UTC).
FARMS = make_farms(
    [
        {"timestamp_utc": "2026-11-10 12:00", "unit": "GU_A", "region": "ROI",
         "reason": "constraint", "produced_mwh": 4.0, "lost_mwh": 6.0},
        {"timestamp_utc": "2026-11-10 12:30", "unit": "GU_A", "region": "ROI",
         "reason": "curtailment", "produced_mwh": 4.0, "lost_mwh": 2.0},
        {"timestamp_utc": "2026-11-10 12:00", "unit": "GU_B", "region": "NI",
         "reason": "none", "produced_mwh": 10.0, "lost_mwh": 0.0},
        {"timestamp_utc": "2026-11-11 12:00", "unit": "GU_B", "region": "NI",
         "reason": "constraint", "produced_mwh": 2.0, "lost_mwh": 8.0},
    ]
)  # fmt: skip


def local(farms=FARMS):
    return tracker.with_local_dates(farms)


def test_sums_match_dispatch_down_totals():
    table = tracker.sums(local(), ["region"]).set_index("region")
    for region, rows in FARMS.groupby("region"):
        expected = dispatch_down.totals(rows)
        got = table.loc[region]
        assert got["produced_mwh"] == pytest.approx(expected["produced_gwh"] * 1000)
        assert got["constraint_mwh"] == pytest.approx(expected["constraint_gwh"] * 1000)
        assert got["curtailment_mwh"] == pytest.approx(expected["curtailment_gwh"] * 1000)
        assert got["dispatch_down_pct"] == pytest.approx(expected["dispatch_down_pct"])


def test_whole_island_is_the_sum_of_the_regions():
    table = tracker.daily(local()).set_index(["day", "region"])
    day = "2026-11-10"
    for column in ["produced_mwh", "lost_mwh", "half_hours", "held_down_half_hours"]:
        assert table.loc[(day, "ALL"), column] == (
            table.loc[(day, "ROI"), column] + table.loc[(day, "NI"), column]
        )


def test_counts_and_percentage():
    row = tracker.sums(local(), ["unit"]).set_index("unit").loc["GU_A"]
    assert row["lost_mwh"] == 8.0  # 6 constraint + 2 curtailment
    assert row["dispatch_down_pct"] == pytest.approx(100 * 8 / 16)
    assert row["half_hours"] == 2
    assert row["held_down_half_hours"] == 2


def test_days_and_months_are_irish_clock_time():
    summer = make_farms(
        [
            # 23:30 UTC on 10 Sep is 00:30 on 11 Sep in Irish summer time.
            {"timestamp_utc": "2026-09-10 23:30", "unit": "GU_A", "region": "ROI",
             "reason": "none", "produced_mwh": 1.0, "lost_mwh": 0.0},
            # 23:30 UTC on 30 Sep is already October in Ireland.
            {"timestamp_utc": "2026-09-30 23:30", "unit": "GU_A", "region": "ROI",
             "reason": "none", "produced_mwh": 1.0, "lost_mwh": 0.0},
        ]
    )  # fmt: skip
    dated = tracker.with_local_dates(summer)
    assert dated["day"].tolist() == ["2026-09-11", "2026-10-01"]
    assert dated["month"].tolist() == ["2026-09", "2026-10"]
    # In winter Irish time is UTC.
    assert local()["day"].iloc[0] == "2026-11-10"


def test_monthly_says_how_much_of_the_month_has_data():
    table = tracker.monthly(local())
    row = table[table["region"] == "ALL"].iloc[0]
    assert row["month"] == "2026-11"
    assert row["days_with_data"] == 2
    assert row["days_in_month"] == 30


def test_farm_list_is_worst_first_with_company():
    units = pd.DataFrame({"unit": ["GU_A", "GU_B"], "company": ["Alpha Wind", "Beta Wind"]})
    table = tracker.farm_list(local(), units)
    assert table["unit"].tolist() == ["GU_A", "GU_B"]  # both lost 8 MWh: ties go by unit code
    assert table.set_index("unit").loc["GU_B", "company"] == "Beta Wind"
    assert table.set_index("unit").loc["GU_B", "first_day"] == "2026-11-10"
    assert table.set_index("unit").loc["GU_B", "last_day"] == "2026-11-11"


def test_missing_days_are_listed():
    gap = make_farms(
        [
            {"timestamp_utc": "2026-11-10 12:00", "unit": "GU_A", "region": "ROI",
             "reason": "none", "produced_mwh": 1.0, "lost_mwh": 0.0},
            {"timestamp_utc": "2026-11-13 12:00", "unit": "GU_A", "region": "ROI",
             "reason": "none", "produced_mwh": 1.0, "lost_mwh": 0.0},
        ]
    )  # fmt: skip
    assert tracker.missing_days(tracker.with_local_dates(gap)) == ["2026-11-11", "2026-11-12"]


def make_prices():
    rows = [
        ("2026-11-10 12:00", "ROI", 100.0),
        ("2026-11-10 12:00", "NI", 90.0),  # different, to check each farm gets its own zone
        ("2026-11-10 12:30", "ROI", -5.0),  # negative prices happen
        # no price at all for 11 Nov
    ]
    return pd.DataFrame(
        [
            {"timestamp_utc": half_hour(t), "region": r, "series": "dam_price_eur_mwh", "value": v}
            for t, r, v in rows
        ]
        + [
            {"timestamp_utc": half_hour("2026-11-10 12:00"), "region": "ROI",
             "series": "dam_volume_mw", "value": 4000.0},
        ]
    )  # fmt: skip


def test_market_value_uses_each_farms_zone_price():
    valued = dispatch_down.add_market_value(FARMS, make_prices())
    assert len(valued) == len(FARMS)  # the volume series doesn't add rows
    value = valued.set_index(["unit", "timestamp_utc"])["lost_value_eur"]
    assert value[("GU_A", half_hour("2026-11-10 12:00"))] == 600.0  # 6 MWh x 100
    assert value[("GU_A", half_hour("2026-11-10 12:30"))] == -10.0  # 2 MWh x -5
    assert value[("GU_B", half_hour("2026-11-10 12:00"))] == 0.0  # nothing lost, at 90
    assert pd.isna(value[("GU_B", half_hour("2026-11-11 12:00"))])  # no price


def test_market_value_can_be_added_twice():
    once = dispatch_down.add_market_value(FARMS, make_prices())
    twice = dispatch_down.add_market_value(once, make_prices())
    assert list(twice.columns) == list(once.columns)


def test_totals_include_value_when_present():
    valued = dispatch_down.add_market_value(FARMS, make_prices())
    assert dispatch_down.totals(valued)["lost_value_eur"] == 590.0  # missing price counts as 0
    assert "lost_value_eur" not in dispatch_down.totals(FARMS)


def test_build_and_write(tmp_path):
    t = half_hour("2026-11-10 12:00")
    files = tracker.build(
        availability=pd.DataFrame(
            {"timestamp_utc": [t], "unit": ["GU_A"], "availability_mw": [20.0]}
        ),
        metered=pd.DataFrame(
            {"timestamp_utc": [t], "unit": ["GU_A"], "metered_mwh": [5.0], "region": ["ROI"]}
        ),
        instructions=pd.DataFrame(
            {
                "timestamp_utc": [half_hour("2026-11-09 23:00")],
                "unit": ["GU_A"],
                "instruction_code": ["WIND"],
                "combination_code": ["CURL"],
            }
        ),
        units=pd.DataFrame({"unit": ["GU_A"], "fuel_type": ["WIND"], "company": ["Alpha Wind"]}),
        prices=make_prices(),
    )
    paths = tracker.write(files, tmp_path)

    assert {p.name for p in paths} == {
        "monthly.csv",
        "daily.csv",
        "farms.csv",
        "farm_monthly.csv",
        "farm_daily.csv",
        "meta.json",
        "gu-a.json",  # the farm's page, named after its unit code as it has no name
    }
    daily = pd.read_csv(tmp_path / "daily.csv")
    row = daily[daily["region"] == "ALL"].iloc[0]
    # 20 MW available, 10 MW produced, curtailed: 5 MWh lost, worth 5 x 100.
    assert row["curtailment_mwh"] == 5.0
    assert row["lost_value_eur"] == 500.0
    assert row["dispatch_down_pct"] == 50.0

    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["credit"] == "Supported by EirGrid Group Data"
    assert meta["first_day"] == meta["last_day"] == "2026-11-10"
    assert meta["missing_days"] == []


def test_farm_list_adds_semo_names_and_spots_solar():
    units = pd.DataFrame({"unit": ["GU_A", "GU_B"], "company": ["Alpha", "Beta"]})
    names = pd.DataFrame({"unit": ["GU_A", "GU_B"], "semo_name": ["Alpha Windfarm", "Beta Solar"]})
    table = tracker.farm_list(local(), units, names).set_index("unit")
    assert table.loc["GU_A", "semo_name"] == "Alpha Windfarm"
    assert table.loc["GU_A", "technology"] == "wind"
    assert table.loc["GU_B", "technology"] == "solar"


def test_farm_locations_are_written_with_names_and_osm(tmp_path):
    t = half_hour("2026-11-10 12:00")
    files = tracker.build(
        availability=pd.DataFrame(
            {"timestamp_utc": [t], "unit": ["GU_A"], "availability_mw": [20.0]}
        ),
        metered=pd.DataFrame(
            {"timestamp_utc": [t], "unit": ["GU_A"], "metered_mwh": [5.0], "region": ["ROI"]}
        ),
        instructions=pd.DataFrame(
            {
                "timestamp_utc": [half_hour("2026-11-09 23:00")],
                "unit": ["GU_A"],
                "instruction_code": ["WIND"],
                "combination_code": ["CURL"],
            }
        ),
        units=pd.DataFrame({"unit": ["GU_A"], "fuel_type": ["WIND"], "company": ["Alpha"]}),
        prices=make_prices(),
        names=pd.DataFrame({"unit": ["GU_A"], "semo_name": ["Cloncreen Windfarm"]}),
        osm=pd.DataFrame(
            {
                "osm_id": ["way/2"],
                "osm_name": ["Cloncreen Wind Farm"],
                "lat": [53.28],
                "lon": [-7.55],
                "capacity_mw": [105.0],
            }
        ),
    )
    tracker.write(files, tmp_path)
    placed = pd.read_csv(tmp_path / "farm_locations.csv").iloc[0]
    assert placed["farm_name"] == "Cloncreen Wind Farm"
    assert placed["located_by"] == "name"
    assert (placed["lat"], placed["lon"]) == (53.28, -7.55)
    assert "OpenStreetMap" in files["meta.json"]["map_credit"]


def test_slug_makes_a_web_address_safe_id():
    assert tracker.slug("Oweninny Wind Farm") == "oweninny-wind-farm"
    assert tracker.slug("Mín na Leice (Phase 2)") == "min-na-leice-phase-2"
    assert tracker.slug("GU_405140") == "gu-405140"


def test_phases_matched_to_one_farm_share_a_page():
    table = pd.DataFrame(
        {
            "unit": ["GU_1", "GU_2", "GU_3", "GU_4"],
            "semo_name": ["Oweninney Windfarm 1", "Oweninney Windfarm 2", "Lonely Windfarm", ""],
        }
    )
    places = pd.DataFrame(
        {
            "unit": ["GU_1", "GU_2", "GU_3", "GU_4"],
            "farm_name": ["Oweninny Wind Farm", "Oweninny Wind Farm", "", ""],
            "located_by": ["name", "name", "", ""],
        }
    )
    groups = tracker.farm_groups(table, places).set_index("unit")
    assert groups.loc["GU_1", "farm_id"] == groups.loc["GU_2", "farm_id"] == "oweninny-wind-farm"
    assert groups.loc["GU_3", "farm_name"] == "Lonely Windfarm"  # not placed: SEMO's name
    assert groups.loc["GU_4", "farm_id"] == "gu-4"  # no name at all: the unit code


def test_different_names_with_the_same_id_are_numbered():
    table = pd.DataFrame({"unit": ["GU_1", "GU_2"], "semo_name": ["Bog Hill", "Bog-Hill"]})
    ids = set(tracker.farm_groups(table)["farm_id"])
    assert ids == {"bog-hill", "bog-hill-2"}


def test_farm_page_adds_up_its_units_and_keeps_recent_half_hours():
    farms = make_farms(
        [
            {"timestamp_utc": "2026-11-10 12:00", "unit": "GU_1", "region": "ROI",
             "availability_mw": 10.0, "output_mw": 4.0,
             "reason": "constraint", "produced_mwh": 2.0, "lost_mwh": 3.0},
            {"timestamp_utc": "2026-11-10 12:00", "unit": "GU_2", "region": "ROI",
             "availability_mw": 6.0, "output_mw": 6.0,
             "reason": "none", "produced_mwh": 3.0, "lost_mwh": 0.0},
            {"timestamp_utc": "2026-11-10 13:00", "unit": "GU_1", "region": "ROI",
             "availability_mw": 8.0, "output_mw": 8.0,
             "reason": "curtailment", "produced_mwh": 4.0, "lost_mwh": 0.0},
        ]
    )  # fmt: skip
    farms = tracker.with_local_dates(farms)
    units = pd.DataFrame({"unit": ["GU_1", "GU_2"], "company": ["Mayo Wind", "Mayo Wind"]})
    table = tracker.farm_list(farms, units)
    table = tracker.farm_groups(table).assign(farm_id="mayo", farm_name="Mayo").merge(table)

    page = tracker.farm_pages(farms, table)["farms/mayo.json"]

    assert page["name"] == "Mayo"
    assert [u["unit"] for u in page["units"]] == ["GU_1", "GU_2"]  # most lost first
    assert page["companies"] == ["Mayo Wind"]
    assert page["daily"] == [
        {"day": "2026-11-10", "produced_mwh": 9.0, "constraint_mwh": 3.0,
         "curtailment_mwh": 0.0, "lost_mwh": 3.0, "dispatch_down_pct": 25.0,
         "lost_value_eur": 0.0, "half_hours": 3, "held_down_half_hours": 2}
    ]  # fmt: skip
    assert {row["hour"] for row in page["hours"]} == {12, 13}  # Irish time = UTC in November

    recent = page["recent"]
    assert recent["start"] == "2026-10-28T00:00Z"  # 14 days, ending on the last day
    i = 13 * 48 + 24  # 10 Nov 12:00
    assert recent["available_mw"][i : i + 3] == [16.0, None, 8.0]  # 12:30 has no data
    assert recent["output_mw"][i] == 10.0
    assert recent["reason"][i : i + 3] == "C?U"
    assert set(recent["reason"][:i]) == {"?"}


def nights(days, rows_for_hour):
    """Farm rows for every half-hour of `days` days from 1 Nov 2026: rows_for_hour(hour)
    gives (unit, MWh produced) pairs for that hour."""
    rows = []
    for day in range(days):
        for hour in range(24):
            for minute in ("00", "30"):
                time = f"2026-11-{day + 1:02d} {hour:02d}:{minute}"
                for unit, mwh in rows_for_hour(hour):
                    rows.append({"timestamp_utc": time, "unit": unit, "produced_mwh": mwh})
    return make_farms(rows)


def test_a_unit_that_never_produces_after_dark_or_is_named_solar_counts_as_solar():
    def output(hour):
        sun = 5.0 if 9 <= hour <= 15 else 0.0
        # A solar farm that declares a little availability at night (the old test missed these)
        # still makes nothing; a wind farm makes power day and night.
        return [("GU_WIND", 8.0), ("GU_SUN", sun), ("GU_NAMED", 8.0), ("GU_OFF", 0.0)]

    farms = nights(14, output)
    names = pd.DataFrame({"unit": ["GU_NAMED"], "semo_name": ["Named Solar Park"]})
    assert tracker.solar_units(farms) == {"GU_SUN"}
    assert tracker.solar_units(farms, names) == {"GU_SUN", "GU_NAMED"}


def test_too_few_nights_too_little_output_or_some_output_after_dark_is_not_solar():
    def output(hour):
        day = 9 <= hour <= 15
        # GU_TRICKLE makes 1% of its output after dark: more than solar ever does.
        # GU_NEW has hardly run: 14 nights' output adds up to under 10 MWh.
        return [("GU_CALM", 6.0 if day else 0.0), ("GU_TRICKLE", 5.0 if day else 0.07),
                ("GU_NEW", 0.001 if day else 0.0)]  # fmt: skip

    assert tracker.solar_units(nights(13, output)) == set()  # 13 nights: too few to judge
    assert tracker.solar_units(nights(14, output)) == {"GU_CALM"}


def make_wind(rows):
    """EirGrid wind readings: (time, region, MW)."""
    return pd.DataFrame(
        [
            {"timestamp_utc": half_hour(t), "region": r, "series": "wind_actual_mw", "value": mw}
            for t, r, mw in rows
        ]
    )


def test_generation_uses_only_the_half_hours_and_days_the_farms_cover():
    farms = local(
        make_farms(
            [
                {"timestamp_utc": "2026-11-10 12:00", "unit": "GU_A", "region": "ROI",
                 "reason": "none", "produced_mwh": 1.0, "lost_mwh": 0.0},
                {"timestamp_utc": "2026-11-12 12:00", "unit": "GU_A", "region": "ROI",
                 "reason": "none", "produced_mwh": 1.0, "lost_mwh": 0.0},
            ]
        )
    )  # fmt: skip
    wind = make_wind(
        [
            ("2026-11-10 11:45", "ROI", 400.0),  # before the farm data starts
            ("2026-11-10 12:15", "ROI", 400.0),  # counted: 400 MW x 15 min = 100 MWh
            ("2026-11-11 12:00", "ROI", 400.0),  # a day the farm data doesn't have
            ("2026-11-12 12:15", "ROI", 800.0),  # counted: 200 MWh
            ("2026-11-12 12:30", "ROI", 800.0),  # after the farm data ends
        ]
    )
    table = tracker.wind_generation(wind, farms).set_index("day")
    assert table["generation_mwh"].to_dict() == {"2026-11-10": 100.0, "2026-11-12": 200.0}


def test_percentages_use_all_wind_generation_when_given():
    generation = tracker.wind_generation(
        make_wind(
            [
                ("2026-11-10 12:00", "ALL", 400.0),  # 100 MWh on the whole island...
                ("2026-11-10 12:00", "ROI", 200.0),  # ...50 in Ireland...
            ]
        ),
        local(),
    )
    table = tracker.daily(local(), generation).set_index(["day", "region"])
    island = table.loc[("2026-11-10", "ALL")]
    assert island["produced_mwh"] == 100.0
    assert island["units_produced_mwh"] == 18.0  # what the units themselves made
    assert island["lost_mwh"] == 8.0
    assert island["dispatch_down_pct"] == pytest.approx(100 * 8 / 108)
    assert table.loc[("2026-11-10", "ROI"), "produced_mwh"] == 50.0
    # No EirGrid reading for this region: falls back to the units' own output.
    assert table.loc[("2026-11-10", "NI"), "produced_mwh"] == 10.0


def test_solar_farms_stay_out_of_the_island_figures_but_keep_a_farm_page(tmp_path):
    # 14 days, every half-hour: GU_W makes 5 MWh day and night, GU_S only in daylight.
    times = list(pd.date_range("2026-11-01", periods=14 * 48, freq="30min", tz="UTC"))
    sun = [9 <= t.hour <= 15 for t in times]
    availability = pd.DataFrame(
        {"timestamp_utc": times * 2, "unit": ["GU_W"] * len(times) + ["GU_S"] * len(times),
         "availability_mw": [20.0] * len(times) + [20.0 if s else 0.1 for s in sun]}
    )  # fmt: skip
    metered = pd.DataFrame(
        {"timestamp_utc": times * 2, "unit": ["GU_W"] * len(times) + ["GU_S"] * len(times),
         "metered_mwh": [5.0] * len(times) + [5.0 if s else 0.0 for s in sun],
         "region": ["ROI"] * 2 * len(times)}
    )  # fmt: skip
    files = tracker.build(
        availability=availability,
        metered=metered,
        instructions=pd.DataFrame(
            {
                "timestamp_utc": [half_hour("2026-10-31 23:00")] * 2,
                "unit": ["GU_W", "GU_S"],
                "instruction_code": ["WIND", "WIND"],
                "combination_code": ["CURL", "CURL"],
            }
        ),
        units=pd.DataFrame(
            {"unit": ["GU_W", "GU_S"], "fuel_type": ["WIND"] * 2, "company": ["W", "S"]}
        ),
        prices=make_prices(),
    )
    island = files["monthly.csv"].set_index("region").loc["ALL"]
    assert island["produced_mwh"] == 5.0 * len(times)  # GU_W only
    assert files["meta.json"]["solar_units"] == 1
    farms = files["farms.csv"].set_index("unit")
    assert farms.loc["GU_S", "technology"] == "solar"
    assert "farms/gu-s.json" in files


# --- re-registered units and partial days ---


def test_a_re_registered_unit_is_counted_under_its_old_code():
    farms = make_farms(
        [
            {"timestamp_utc": "2026-11-17 22:30", "unit": "GU_OLD", "region": "ROI",
             "reason": "none", "produced_mwh": 5.0, "lost_mwh": 0.0},
            {"timestamp_utc": "2026-11-17 23:00", "unit": "GU_NEW", "region": "ROI",
             "reason": "none", "produced_mwh": 6.0, "lost_mwh": 0.0},
        ]
    )  # fmt: skip
    merged = tracker.merge_aliases(farms, {"GU_NEW": "GU_OLD"})
    assert set(merged["unit"]) == {"GU_OLD"} and merged["produced_mwh"].sum() == 11.0


def test_the_aliases_file_has_ardderroo():
    assert tracker.read_aliases()["GU_408230"] == "GU_405210"


def test_a_day_with_far_fewer_units_than_usual_is_partial():
    """Ten units a day for ten days, then a day with seven: partial. A day with nine (90%)
    is not."""
    rows = []
    for d in range(12):
        day = pd.Timestamp("2026-11-01") + pd.Timedelta(days=d)
        n = {10: 7, 11: 9}.get(d, 10)
        rows += [{"day": day.strftime("%Y-%m-%d"), "unit": f"GU_{u}"} for u in range(n)]
    assert tracker.partial_days(pd.DataFrame(rows)) == ["2026-11-11"]


def test_meta_lists_partial_days_with_the_missing_ones_once():
    farms = local(FARMS)
    info = tracker.meta(farms, partial=["2026-11-11"])
    assert info["partial_days"] == ["2026-11-11"]
    assert info["missing_days"].count("2026-11-11") == 1
