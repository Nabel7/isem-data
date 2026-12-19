"""Work out dispatch-down per wind farm and half-hour from SEMO's per-unit reports.

Dispatch-down is output a wind or solar farm could have produced but was told
not to by the grid operator (EirGrid): a *constraint* when the local grid can't
carry the power, a *curtailment* when there is too much wind for the whole island.

For each farm and half-hour:

    output (MW)    = 2 * metered energy (metered is MWh per half-hour)
    available (MW) = the farm's declared availability, checked against what it
                     really makes (see below)
    gap (MW)       = available - output
    lost (MWh)     = gap * 0.5 h, counted only while an instruction is in force
                     and never below zero

Checking availability. Some farms keep declaring their full availability while
they make far less, even with no instruction in force: most likely turbines out of
service whose availability wasn't lowered. Counting availability minus output would
then treat the missing turbines as wind turned down. So each farm's output is
compared with its declared availability over the past 7 days, in the half-hours
with no instruction in force. If it made under 80% of what it declared, its
availability is scaled down by that ratio until it recovers. A farm needs at least
48 such half-hours (a day) in the window to be judged; otherwise its declared
availability stands.

In October 2026 this took the island's figure from 18.1% to 16.3%, against
EirGrid's 15.8% on the same days; September went from 22.8% to 21.6% (EirGrid
21.8%). Scaling every farm by its ratio, not only the ones under 80%, overcorrects
(19.7% and 14.7%): a farm making 90% of its availability is mostly just the wind
varying within the half-hour.

Constraint and curtailment are two separate switches, because a farm can be
under both at once:

    LOCL  constraint on      LCLO  constraint off
    CURL  curtailment on     CRLO  curtailment off

A switch's position in a half-hour is its last change before the middle of the
half-hour. When both are on, the lost energy counts as a constraint (the local
limit is the one that binds).

A switch only turns off when the data shows an "off" instruction, so a day with no
instructions at all (SEMO published nothing for it) would leave switches stuck on.
Every switch is therefore turned off at the start of such a day: after it, a farm
counts as held down only once a new instruction says so. See missing_days.

For the same reason a switch also ends SWITCH_LIMIT (4 days) after its unit's last
instruction for it. From Sep to Nov 2026 a constraint never went more than 79 hours
without a fresh instruction, so 4 days only catches an "off" that never came: one
"constraint on" for GU_408180 on 17 Oct 2026 with nothing after it had kept that unit
held down for five weeks. switches_left_on() lists the cases, for the daily checks.

For the whole island, with all wind generation as the base (see tracker.py), this is
within about half a percentage point of EirGrid's official figures for the same days
in September and October 2026. The split between constraint and curtailment is less
sure.

    from isem_data import dispatch_down, storage

    farms = dispatch_down.farm_half_hours(
        storage.load("availability"),
        storage.load("metered"),
        storage.load("dispatch_instructions"),
        storage.load("units"),
    )
    dispatch_down.totals(farms)
"""

import numpy as np
import pandas as pd

# Each switch: its name, and the combination codes that turn it on and off.
SWITCHES = {
    "constrained": ("LOCL", "LCLO"),
    "curtailed": ("CURL", "CRLO"),
}

COLUMNS = [
    "timestamp_utc",
    "unit",
    "region",
    "availability_mw",
    "available_mw",
    "output_mw",
    "constrained",
    "curtailed",
    "reason",
    "produced_mwh",
    "lost_mwh",
]

# Added by balancing.latest_metered: "D5" or "D1" for each half-hour.
METER_SOURCE = ["meter_source"]
# A farm-day with at least this many half-hours (a short, clock-change day has 46)
# all reading zero counts as a zero day.
ZERO_DAY_HALF_HOURS = 46

HALF_HOUR = pd.Timedelta(minutes=30)
# A switch with no new instruction for this long is taken to be off (see the top).
SWITCH_LIMIT = pd.Timedelta(days=4)
LOCAL_TIME = "Europe/Dublin"

# Checking declared availability against output (see the top).
CHECK_WINDOW = "7D"
CHECK_BELOW = 0.8
CHECK_MIN_FREE = 48


def wind_units(units: pd.DataFrame) -> set[str]:
    """The units SEMO lists with fuel type WIND (solar farms appear to be listed as WIND too)."""
    return set(units.loc[units["fuel_type"] == "WIND", "unit"])


def missing_days(instructions: pd.DataFrame) -> list[pd.Timestamp]:
    """The Irish days, between the first and last instruction, that have no instructions
    of any kind for any unit: days SEMO published no file for. Returned as the UTC time
    each day starts. (A real day always has hundreds of instructions across all units.)"""
    local = instructions["timestamp_utc"].dt.tz_convert(LOCAL_TIME).dt.normalize()
    days = pd.DatetimeIndex(local.unique()).sort_values()
    if len(days) < 2:
        return []
    every_day = pd.date_range(days[0].tz_localize(None), days[-1].tz_localize(None), freq="D")
    every_day = every_day.tz_localize(LOCAL_TIME)
    return [day.tz_convert("UTC") for day in every_day.difference(days)]


def availability_factor(farms: pd.DataFrame) -> pd.Series:
    """For each row of `farms`, what to multiply declared availability by: 1, or the
    farm's ratio of output to declared availability over the past 7 days when it was
    under 80%. Only half-hours with no instruction in force count (`reason` "none"), and
    a farm needs at least 48 of them in the window. Looks back only, so a day's figures
    don't change when later days arrive.

    `farms` needs timestamp_utc, unit, availability_mw, output_mw and reason."""
    free = farms["reason"] == "none"
    parts = pd.DataFrame(
        {
            "timestamp_utc": farms["timestamp_utc"],
            "unit": farms["unit"],
            "output": farms["output_mw"].where(free, 0.0).clip(lower=0),
            "declared": farms["availability_mw"].where(free, 0.0).clip(lower=0),
            "free": free.astype(float),
        }
    ).sort_values(["unit", "timestamp_utc"])
    # The rolling sums come back in the same order as `parts` (by unit, then time),
    # indexed by unit and time, so they're put back on parts' rows by position.
    sums = (
        parts.groupby("unit", sort=True)
        .rolling(CHECK_WINDOW, on="timestamp_utc")[["output", "declared", "free"]]
        .sum()
    )
    sums.index = parts.index
    ratio = (sums["output"] / sums["declared"].where(sums["declared"] > 0)).clip(upper=1)
    judged = (sums["free"] >= CHECK_MIN_FREE) & (ratio < CHECK_BELOW)
    factor = ratio.where(judged, 1.0).fillna(1.0)
    return factor.reindex(farms.index)


def farm_half_hours(
    availability: pd.DataFrame,
    metered: pd.DataFrame,
    instructions: pd.DataFrame,
    units: pd.DataFrame,
    start: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """One row per wind farm and half-hour: what it could make, what it made, and what it lost.

    The inputs are the isem-data datasets of the same names. Half-hours before
    `start` are left out; by default `start` is the first whole day of
    instructions, because before that we can't tell which switches were on.
    Half-hours missing from either availability or metered output are left out.
    """
    if start is None:
        start = instructions["timestamp_utc"].min().ceil("D")

    # Which version of the meter data each half-hour came from, if the table says.
    extra = [c for c in METER_SOURCE if c in metered]
    farms = availability[availability["unit"].isin(wind_units(units))].merge(
        metered[["timestamp_utc", "unit", "metered_mwh", "region", *extra]],
        on=["timestamp_utc", "unit"],
    )
    farms = farms[farms["timestamp_utc"] >= start]
    farms = farms.assign(output_mw=farms["metered_mwh"] * 2)

    # Judge each half-hour by the switches' positions at its middle.
    farms["middle"] = farms["timestamp_utc"] + HALF_HOUR / 2
    farms = farms.sort_values("middle")
    wind_instructions = instructions[instructions["instruction_code"] == "WIND"]
    # On a day with no instructions at all, every switch is turned off (see the top).
    gaps = missing_days(instructions)
    units_seen = farms["unit"].unique()
    for switch, (on, off) in SWITCHES.items():
        changes = wind_instructions[wind_instructions["combination_code"].isin([on, off])]
        changes = changes.assign(**{switch: changes["combination_code"] == on})
        changes = changes.rename(columns={"timestamp_utc": "changed_utc"})
        changes = changes[["changed_utc", "unit", switch]]
        if gaps:
            resets = pd.DataFrame(
                {
                    "changed_utc": np.repeat(pd.DatetimeIndex(gaps), len(units_seen)),
                    "unit": np.tile(units_seen, len(gaps)),
                    switch: False,
                }
            ).astype(changes.dtypes.to_dict())
            changes = pd.concat([changes, resets], ignore_index=True)
        farms = pd.merge_asof(
            farms,
            changes[["changed_utc", "unit", switch]].sort_values("changed_utc"),
            left_on="middle",
            right_on="changed_utc",
            by="unit",
        )
        # No change yet for this farm means the switch is off, and so does no fresh
        # instruction for SWITCH_LIMIT (an "off" that never came).
        fresh = (farms["middle"] - farms["changed_utc"]) <= SWITCH_LIMIT
        farms[switch] = farms[switch].astype("boolean").fillna(False).astype(bool) & fresh
        farms = farms.drop(columns="changed_utc")

    farms["reason"] = np.select(
        [farms["constrained"], farms["curtailed"]], ["constraint", "curtailment"], "none"
    )
    farms["available_mw"] = farms["availability_mw"] * availability_factor(farms)
    gap_mw = (farms["available_mw"] - farms["output_mw"]).clip(lower=0)
    farms["produced_mwh"] = farms["metered_mwh"]
    farms["lost_mwh"] = gap_mw.where(farms["reason"] != "none", 0.0) * 0.5

    farms = farms.sort_values(["timestamp_utc", "unit"]).reset_index(drop=True)
    return farms[[*COLUMNS, *extra]]


def suspect_zero_days(farms: pd.DataFrame) -> pd.DataFrame:
    """Farm-days that read zero all day although the farm declared availability: unit, day.

    SEMO's next-day (D+1) meter data has false all-day zeros; the five-days-later (D+5)
    file fills them in (see balancing.latest_metered). Only days still taken from D+1
    are returned: they can't be corrected, so the figures shouldn't be quoted for them.
    A farm that really was off all day also declares no availability, so isn't listed.

    `farms` is farm_half_hours's output (with `meter_source`); without that column
    nothing is known to be from D+1 and the table is empty."""
    empty = pd.DataFrame({"unit": pd.Series(dtype=str), "day": pd.Series(dtype=str)})
    if "meter_source" not in farms or farms.empty:
        return empty
    local = farms["timestamp_utc"].dt.tz_convert(LOCAL_TIME)
    days = farms.assign(day=local.dt.strftime("%Y-%m-%d"))
    days = days[days["meter_source"] == "D1"]
    per = days.groupby(["unit", "day"]).agg(
        n=("output_mw", "size"),
        metered=("output_mw", "sum"),
        availability=("availability_mw", "sum"),
    )
    found = per[
        (per["n"] >= ZERO_DAY_HALF_HOURS) & (per["metered"] == 0) & (per["availability"] > 0)
    ]
    return found.reset_index()[["unit", "day"]].sort_values(["day", "unit"]).reset_index(drop=True)


def switches_left_on(instructions: pd.DataFrame, until: pd.Timestamp | None = None) -> pd.DataFrame:
    """Each "on" instruction with no further instruction for its unit and switch within
    SWITCH_LIMIT, ended by the limit in farm_half_hours: unit, switch, on_utc, and the
    next instruction (NaT if none yet). An "on" less than SWITCH_LIMIT before `until`
    (default: the newest instruction) can't be judged yet and is left out."""
    wind = instructions[instructions["instruction_code"] == "WIND"]
    until = until if until is not None else wind["timestamp_utc"].max()
    found = []
    for switch, (on, off) in SWITCHES.items():
        changes = wind[wind["combination_code"].isin([on, off])].sort_values("timestamp_utc")
        changes = changes.assign(next_utc=changes.groupby("unit")["timestamp_utc"].shift(-1))
        ons = changes[changes["combination_code"] == on]
        gap = ons["next_utc"].fillna(until) - ons["timestamp_utc"]
        left = ons[(gap > SWITCH_LIMIT)]
        found.append(
            left.assign(switch=switch, on_utc=left["timestamp_utc"])[
                ["unit", "switch", "on_utc", "next_utc"]
            ]
        )
    return pd.concat(found, ignore_index=True).sort_values("on_utc").reset_index(drop=True)


def add_market_value(farms: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Add what the lost energy would have sold for at the day-ahead price.

    lost_value_eur = lost_mwh * the day-ahead price for the farm's zone (ROI or
    NI) in that half-hour. This is the market value of the energy, not what the
    owner lost: some dispatch-down is compensated, and how much is disputed.
    It can be negative when the price is. Half-hours without a price get NaN.

    `prices` is the isem-data prices dataset.
    """
    price = prices[prices["series"] == "dam_price_eur_mwh"]
    price = price[["timestamp_utc", "region", "value"]].rename(columns={"value": "price_eur_mwh"})
    farms = farms.drop(columns=["price_eur_mwh", "lost_value_eur"], errors="ignore")
    farms = farms.merge(price, on=["timestamp_utc", "region"], how="left")
    farms["lost_value_eur"] = farms["lost_mwh"] * farms["price_eur_mwh"]
    return farms


def totals(farms: pd.DataFrame) -> pd.Series:
    """Add up farm half-hours: GWh produced and lost (by reason), and the dispatch-down %.

    Dispatch-down % is lost / (produced + lost): the share of the energy the
    wind allowed that was not produced. Use it with groupby to split by month,
    region or farm, e.g. farms.groupby("region").apply(totals).

    If add_market_value has been applied, the total value of the lost energy is
    included too (half-hours without a price count as zero).
    """
    lost = farms.groupby("reason")["lost_mwh"].sum()
    produced = farms["produced_mwh"].sum()
    available = produced + lost.sum()
    result = {
        "produced_gwh": produced / 1000,
        "constraint_gwh": lost.get("constraint", 0.0) / 1000,
        "curtailment_gwh": lost.get("curtailment", 0.0) / 1000,
        "dispatch_down_pct": 100 * lost.sum() / available if available else float("nan"),
    }
    if "lost_value_eur" in farms:
        result["lost_value_eur"] = farms["lost_value_eur"].sum()
    return pd.Series(result)
