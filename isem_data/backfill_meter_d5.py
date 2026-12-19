"""Load D+5 meter files already saved on disk into the archive's metered_d5 dataset.

SEMO only keeps its D+5 meter files (PUB_DailyMeterDataD5) online for about 3 months,
so days that have dropped off can only be added from copies saved earlier. The files
saved on 16 Dec 2026 (17 Oct to 10 Dec 2026) are in ~/Developer/semo-meter-corrections/.

python -m isem_data.backfill_meter_d5 --data-dir /path/to/archive/data
python -m isem_data.backfill_meter_d5 --data-dir /path/to/archive/data --dry-run
python -m isem_data.backfill_meter_d5 --folder ~/some/other/folder --data-dir ...

Files are read oldest first by name (the name ends with the publish time), so if SEMO
re-issued a day, the newest copy is the one kept. Running it twice changes nothing.
"""

import argparse
from pathlib import Path

import pandas as pd

from . import balancing, storage

DATASET = "metered_d5"
DEFAULT_FOLDER = Path("~/Developer/semo-meter-corrections")
PATTERN = "PUB_DailyMeterDataD5_*.xml"


def read_folder(folder: Path) -> pd.DataFrame:
    """Every D5 file in `folder` as one table, oldest file first."""
    files = sorted(folder.glob(PATTERN))
    if not files:
        raise SystemExit(f"No {PATTERN} files in {folder}")
    frames = [balancing.parse(path.read_text(), DATASET) for path in files]
    return pd.concat(frames, ignore_index=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Back-fill metered_d5 from saved SEMO files.")
    parser.add_argument("--folder", type=Path, default=DEFAULT_FOLDER, help="where the files are")
    parser.add_argument("--data-dir", type=Path, required=True, help="the archive to add to")
    parser.add_argument("--dry-run", action="store_true", help="read the files, save nothing")
    args = parser.parse_args()

    df = read_folder(args.folder.expanduser())
    days = df["timestamp_utc"].dt.tz_convert("Europe/Dublin").dt.strftime("%Y-%m-%d")
    unique = len(df.drop_duplicates(subset=balancing.REPORTS[DATASET]["key"]))
    print(f"{len(df)} rows ({unique} after re-issued copies), {days.min()} to {days.max()}")
    if args.dry_run:
        print("dry run: nothing saved")
        return
    path = storage.save(
        df, DATASET, data_dir=args.data_dir.expanduser(), key=balancing.REPORTS[DATASET]["key"]
    )
    print(f"saved -> {path}")


if __name__ == "__main__":
    main()
