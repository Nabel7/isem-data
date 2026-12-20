"""Save and load datasets as Parquet files in the project's data folder.

Parquet is a compressed column format: much smaller and faster than CSV, and it
keeps the column types (like timezone-aware timestamps) when you read it back.
"""

import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

# The data/ folder at the top of the project, wherever the command is run from.
# (A plain Path("data") would mean "data/ inside the current folder", so running the
# command from somewhere else would quietly start a second, separate data folder.)
DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# A row is identified by its key columns: two rows with the same key are the same data
# point. This is the key for the tidy datasets (wind, demand, prices); other datasets,
# like the company orders, pass their own.
KEY = ["timestamp_utc", "region", "series"]


def save(df: pd.DataFrame, dataset: str, data_dir: Path = DATA_DIR, key: list[str] = KEY) -> Path:
    """Add rows to the dataset's file. Re-downloaded rows replace the old copies.

    Running the same download twice leaves the file unchanged, so it is always
    safe to re-run. Newer rows win, which matters because forecasts get revised.
    """
    path = data_dir / f"{dataset}.parquet"
    if path.exists():
        existing = pd.read_parquet(path)
        # Stacking tables with different columns would quietly fill the gaps with NaN,
        # e.g. after a column is renamed. Stop and say what to do instead.
        if list(existing.columns) != list(df.columns):
            raise ValueError(
                f"{path} has columns {list(existing.columns)} but the new data has "
                f"{list(df.columns)}. Delete {path} and download again."
            )
        df = pd.concat([existing, df], ignore_index=True)

    df = df.drop_duplicates(subset=key, keep="last").sort_values(key).reset_index(drop=True)
    path.parent.mkdir(parents=True, exist_ok=True)  # a dataset can be a file in a subfolder
    # Write beside the real file, then swap it in. If the write is interrupted (a crash,
    # a full disk), the old file is untouched instead of being left half-written.
    unfinished = path.with_name(path.name + ".tmp")
    df.to_parquet(unfinished, index=False)
    os.replace(unfinished, path)
    return path


STATUS_FILE = "status.json"


def read_status(data_dir: Path = DATA_DIR) -> dict:
    """What happened the last time each dataset was downloaded (see record_status)."""
    path = data_dir / STATUS_FILE
    return json.loads(path.read_text()) if path.exists() else {}


def record_status(
    dataset: str,
    data_dir: Path = DATA_DIR,
    error: str | None = None,
    now: datetime | None = None,
    **details,
):
    """Note a dataset's latest download in status.json: when it last worked (with any
    `details`, such as the dates covered), or when and why it last failed. A failure
    keeps the record of the last success, so the file shows how stale a dataset is.

    A failure also counts the days the dataset has been failing in a row
    (`failing_since`, `days_failing`: the first day counts as 1). A good download
    clears both, so a one-day blip is easy to tell from a real outage."""
    status = read_status(data_dir)
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = status.get(dataset, {})
    if error is None:
        entry = {"last_success_utc": stamp, **details}
    else:
        since = date.fromisoformat(entry.get("failing_since") or stamp[:10])
        entry = {
            **entry,
            "last_failure_utc": stamp,
            "last_error": error,
            "failing_since": since.isoformat(),
            "days_failing": (now.date() - since).days + 1,
        }
    status[dataset] = entry
    data_dir.mkdir(parents=True, exist_ok=True)
    unfinished = data_dir / (STATUS_FILE + ".tmp")
    unfinished.write_text(json.dumps(status, indent=2) + "\n")
    os.replace(unfinished, data_dir / STATUS_FILE)


def load(dataset: str, data_dir: Path = DATA_DIR) -> pd.DataFrame:
    """Read a dataset back as a DataFrame."""
    return pd.read_parquet(data_dir / f"{dataset}.parquet")
