"""Tests for saving and loading. `tmp_path` is a fresh empty folder pytest gives each test."""

from datetime import datetime, timezone

import pandas as pd
import pytest

from isem_data import storage


def table(values, series="wind_actual_mw"):
    """A small tidy table with one row per value, 15 minutes apart."""
    return pd.DataFrame(
        {
            "timestamp_utc": pd.date_range(
                "2026-11-01", periods=len(values), freq="15min", tz="UTC"
            ),
            "region": "ALL",
            "series": series,
            "value": values,
        }
    )


def test_save_then_load_gives_the_same_table(tmp_path):
    df = table([1.0, 2.0, 3.0])
    storage.save(df, "wind", data_dir=tmp_path)
    pd.testing.assert_frame_equal(storage.load("wind", data_dir=tmp_path), df)


def test_saving_twice_does_not_duplicate_rows(tmp_path):
    storage.save(table([1.0, 2.0]), "wind", data_dir=tmp_path)
    storage.save(table([1.0, 2.0]), "wind", data_dir=tmp_path)
    assert len(storage.load("wind", data_dir=tmp_path)) == 2


def test_newer_values_replace_older_ones(tmp_path):
    storage.save(table([1.0, 2.0]), "wind", data_dir=tmp_path)
    storage.save(table([9.0]), "wind", data_dir=tmp_path)  # a revised first value
    assert storage.load("wind", data_dir=tmp_path)["value"].tolist() == [9.0, 2.0]


def test_different_series_are_kept_apart(tmp_path):
    storage.save(table([1.0]), "wind", data_dir=tmp_path)
    storage.save(table([5.0], series="wind_forecast_mw"), "wind", data_dir=tmp_path)
    assert len(storage.load("wind", data_dir=tmp_path)) == 2


def test_default_data_dir_does_not_depend_on_the_current_folder():
    assert storage.DATA_DIR.is_absolute()
    assert (storage.DATA_DIR.parent / "pyproject.toml").exists()


def test_saving_different_columns_into_an_old_file_stops_with_a_clear_error(tmp_path):
    old = table([1.0]).rename(columns={"value": "value_mw"})  # the old column name
    storage.save(old, "wind", data_dir=tmp_path)

    with pytest.raises(ValueError, match="Delete .* and download again"):
        storage.save(table([2.0]), "wind", data_dir=tmp_path)


def test_days_failing_counts_in_a_row_and_resets_after_a_good_download(tmp_path):
    def at(day, hour=6):
        return datetime(2026, 12, day, hour, tzinfo=timezone.utc)

    storage.record_status("wind", tmp_path, result="ok", now=at(15))
    storage.record_status("wind", tmp_path, error="NoData: x", now=at(16))
    assert storage.read_status(tmp_path)["wind"]["days_failing"] == 1
    storage.record_status("wind", tmp_path, error="NoData: x", now=at(16, 20))  # same day
    assert storage.read_status(tmp_path)["wind"]["days_failing"] == 1
    storage.record_status("wind", tmp_path, error="NoData: x", now=at(18))
    entry = storage.read_status(tmp_path)["wind"]
    assert (entry["days_failing"], entry["failing_since"]) == (3, "2026-12-16")
    assert entry["last_success_utc"] == "2026-12-15T06:00:00Z"  # the last good one is kept
    storage.record_status("wind", tmp_path, result="ok", now=at(19))
    entry = storage.read_status(tmp_path)["wind"]
    assert "days_failing" not in entry and "failing_since" not in entry
    storage.record_status("wind", tmp_path, error="NoData: x", now=at(20))
    assert storage.read_status(tmp_path)["wind"]["days_failing"] == 1
