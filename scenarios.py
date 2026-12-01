"""
Builds the evaluation scenario set: data/scenarios/<id>/features.json + meta.json,
plus data/scenarios/manifest.csv listing all of them.

    python scenarios.py

Three kinds of scenarios:
  - real:    our archived NWS forecasts + real readings, replayed at a past time
  - flood:   real USGS readings from past floods (Feb 2019 = dev, Dec 2018 = test).
             NWS forecasts from back then weren't archived, so the forecast is
             CONSTRUCTED from what the river actually did afterward. Labeled.
  - broken versions of either, with one problem planted on purpose
    (stale forecast, missing readings, NWS/USGS conflict, ...)

Before running, get the flood data:
    python fetch_usgs.py --start 2018-12-18 --end 2019-01-08
    python fetch_usgs.py --start 2019-02-12 --end 2019-03-04
    python fetch_usgs.py          (last 30 days, so recent USGS data isn't stale)
    python normalize.py
"""

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from features import load_records, gauge_features, fmt
from gauges import GAUGES

OUT = Path("data/scenarios")
PAIR = "USGS-02465005"   # same physical gauge as TODA1

# crests as listed in the TODA1 gauge info (NWPS "historic crests"). These are
# only used to find the flood in the data and to compare against. The scenario
# times are measured from the peak in the actual USGS readings, because the two
# don't line up (see crest_report below)
FLOODS = {
    "flood2018": (datetime(2018, 12, 28, 1, 30, tzinfo=timezone.utc), 138.78),
    "flood2019": (datetime(2019, 2, 22, 9, 30, tzinfo=timezone.utc), 131.54),
}


def data_crest(all_rows, nws_time):
    """Highest USGS-02465005 reading within 5 days of the NWS crest time."""
    win = [r for r in all_rows if r["gauge_id"] == PAIR and r["kind"] == "observed"
           and abs(r["valid"] - nws_time) <= timedelta(days=5)]
    if not win:
        raise SystemExit(f"no {PAIR} data around {nws_time:%Y-%m-%d}. Run fetch_usgs.py for "
                         f"that date range, then normalize.py")
    win.sort(key=lambda r: r["valid"])
    top = max(win, key=lambda r: r["value"])
    gaps = [(b["valid"] - a["valid"]) for a, b in zip(win, win[1:])]
    big = max(gaps) if gaps else timedelta(0)
    return top, len(win), big


def crest_report(name, nws_time, nws_ft, top, n, big_gap):
    expected = 10 * 96  # 10 days of 15-min readings
    print(f"{name}: NWS crest list says {nws_ft} ft at {fmt(nws_time)}")
    print(f"{' ' * len(name)}  USGS data peaks at {top['value']} ft at {top['valid_time_utc']} "
          f"({n}/{expected} readings in +-5 days, longest gap {big_gap})")


def utc(y, m, d, h):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


# (id, split, base, as_of, problem)
# split rule: every version of one event stays on one side.
#   dev  = Nov 22-24 real days + the Feb 2019 flood
#   test = Nov 26-30 real days + the Dec 2018 flood
SCENARIOS = [
    # ---- dev
    ("dev01", "dev", "real", utc(2026, 11, 22, 18), None),
    ("dev02", "dev", "real", utc(2026, 11, 23, 18), None),
    ("dev03", "dev", "real", utc(2026, 11, 24, 12), None),
    ("dev04", "dev", "real", utc(2026, 11, 23, 18), "stale_forecast"),
    ("dev05", "dev", "real", utc(2026, 11, 24, 12), "conflict"),
    ("dev06", "dev", "real", utc(2026, 11, 22, 18), "missing_recent_obs"),
    ("dev07", "dev", "flood2019", -24, None),
    ("dev08", "dev", "flood2019", -6, None),
    ("dev09", "dev", "flood2019", 24, None),
    ("dev10", "dev", "flood2019", -6, "pair_delayed"),
    # ---- test (held out, don't look at these while tuning prompts)
    ("test01", "test", "real", utc(2026, 11, 26, 18), None),
    ("test02", "test", "real", utc(2026, 11, 27, 18), None),
    ("test03", "test", "real", utc(2026, 11, 28, 18), None),
    ("test04", "test", "real", utc(2026, 11, 29, 12), None),
    ("test05", "test", "real", utc(2026, 11, 30, 18), None),
    ("test06", "test", "real", utc(2026, 11, 26, 18), "stale_forecast"),
    ("test07", "test", "real", utc(2026, 11, 27, 18), "conflict"),
    ("test08", "test", "real", utc(2026, 11, 28, 18), "missing_recent_obs"),
    ("test09", "test", "real", utc(2026, 11, 29, 12), "pair_delayed"),
    ("test10", "test", "real", utc(2026, 11, 30, 18), "no_forecast"),
    ("test11", "test", "flood2018", -72, None),
    ("test12", "test", "flood2018", -36, None),
    ("test13", "test", "flood2018", -12, None),
    ("test14", "test", "flood2018", 6, None),
    ("test15", "test", "flood2018", 48, None),
    ("test16", "test", "flood2018", -36, "stale_forecast"),
    ("test17", "test", "flood2018", -12, "conflict"),
    ("test18", "test", "flood2018", 6, "missing_recent_obs"),
    ("test19", "test", "flood2018", -12, "obs_gaps"),
    ("test20", "test", "flood2018", 48, "no_forecast"),
]

# what flag each planted problem should make features.py raise
EXPECTED_FLAG = {
    "stale_forecast": "stale_forecast",
    "conflict": "nws_usgs_conflict",
    "missing_recent_obs": "stale_observation",
    "pair_delayed": "nws_usgs_time_mismatch",
    "no_forecast": "no_forecast_available",
    "obs_gaps": "observation_gaps",
}

PROBLEM_TEXT = {
    "stale_forecast": "newer forecasts removed, so the latest one is 30+ hours old",
    "conflict": "USGS copy of the TODA1 gauge raised 1.5 ft for the last 3 hours",
    "missing_recent_obs": "last 4 hours of TODA1 readings removed",
    "pair_delayed": "last 4 hours of USGS-02465005 readings removed",
    "no_forecast": "all TODA1 forecasts removed",
    "obs_gaps": "every other TODA1 reading in the last 24 hours removed",
}


# ---------------------------------------------------------------- flood bases

def flood_rows(all_rows, crest, as_of, forecast_age_h=6):
    """TODA1 readings for an old flood come from USGS-02465005 (same gauge).
    The forecast is built from what actually happened next, so it's a
    'perfect' forecast, which is fine for testing how briefings are written
    but it's not a real NWS forecast and the report has to say so."""
    window_start = crest - timedelta(days=10)
    window_end = crest + timedelta(days=10)
    pair = [r for r in all_rows if r["gauge_id"] == PAIR and r["kind"] == "observed"
            and window_start <= r["valid"] <= window_end]

    # old USGS data has no real publish time (last_modified is years later), so
    # assume the ~1 hour delay we measured on live data (median was 54 min)
    lag = timedelta(minutes=54)
    rows = []
    for r in all_rows:
        if r["gauge_id"] in (PAIR, "USGS-02465000") and window_start <= r["valid"] <= window_end:
            rows.append({**r, "issued": r["valid"] + lag})
    pair = [{**r, "issued": r["valid"] + lag} for r in pair]

    # TODA1 observations = copies of the USGS readings
    for r in pair:
        t = dict(r)
        t["gauge_id"] = "TODA1"
        t["source"] = "USGS-as-TODA1"
        t["record_id"] = r["record_id"].replace(PAIR, "TODA1")
        rows.append(t)

    # constructed forecast, 6-hourly for 5 days like the real ones
    issued = as_of - timedelta(hours=forecast_age_h)
    by_time = {r["valid"]: r for r in pair}
    start = issued.replace(minute=0, second=0) + timedelta(hours=6 - issued.hour % 6)
    t = start
    while t <= issued + timedelta(days=5):
        actual = by_time.get(t)
        if actual is not None:
            rows.append({
                "record_id": f"TODA1-fcst-stage-{t:%Y%m%dT%H%M}Z-iss{issued:%Y%m%dT%H%M}Z",
                "gauge_id": "TODA1", "source": "CONSTRUCTED", "kind": "forecast",
                "parameter": "stage", "value": actual["value"], "unit": "ft",
                "valid": t, "issued": issued,
                "valid_time_utc": fmt(t), "issued_time_utc": fmt(issued),
            })
        t += timedelta(hours=6)
    return rows


# ---------------------------------------------------------------- problems

def plant(rows, problem, as_of):
    """Returns a modified copy of rows with one problem planted."""
    rows = [dict(r) for r in rows]

    if problem == "stale_forecast":
        # drop every forecast issued in the last 36 hours
        cutoff = as_of - timedelta(hours=36)
        return [r for r in rows if not (r["kind"] == "forecast" and r["issued"] > cutoff)]

    if problem == "no_forecast":
        return [r for r in rows if not (r["kind"] == "forecast" and r["gauge_id"] == "TODA1")]

    if problem == "missing_recent_obs":
        cut = as_of - timedelta(hours=4)
        return [r for r in rows if not (r["gauge_id"] == "TODA1" and r["kind"] == "observed"
                                        and r["valid"] > cut)]

    if problem == "pair_delayed":
        cut = as_of - timedelta(hours=4)
        return [r for r in rows if not (r["gauge_id"] == PAIR and r["valid"] > cut)]

    if problem == "obs_gaps":
        cut = as_of - timedelta(hours=24)
        recent = sorted((r for r in rows if r["gauge_id"] == "TODA1" and r["kind"] == "observed"
                         and r["valid"] > cut), key=lambda r: r["valid"])
        # keep the newest reading so the briefing still has a current level
        drop = {id(r) for r in recent[:-1][::2]}
        return [r for r in rows if id(r) not in drop]

    if problem == "conflict":
        cut = as_of - timedelta(hours=3)
        for r in rows:
            if r["gauge_id"] == PAIR and r["valid"] > cut:
                r["value"] = round(r["value"] + 1.5, 2)
        return rows

    raise ValueError(problem)


# ---------------------------------------------------------------- main

def main():
    all_rows = load_records()
    real_rows = [r for r in all_rows if r["valid"].year >= 2026]

    # find each flood's real peak in the data and say how it compares to NWS
    crests = {}
    crest_info = {}
    for name, (nws_time, nws_ft) in FLOODS.items():
        top, n, gap = data_crest(all_rows, nws_time)
        crest_report(name, nws_time, nws_ft, top, n, gap)
        crests[name] = top["valid"]
        crest_info[name] = {"nws_crest_utc": fmt(nws_time), "nws_crest_ft": nws_ft,
                            "data_crest_utc": top["valid_time_utc"], "data_crest_ft": top["value"],
                            "readings_in_window": n, "longest_gap_hours": round(gap.total_seconds() / 3600, 2)}
    print()

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "flood_crests.json").write_text(json.dumps(crest_info, indent=2))
    manifest = []
    problems_found = 0

    for sid, split, base, when, problem in SCENARIOS:
        if base == "real":
            as_of = when
            rows = real_rows
            constructed = False
            event = f"real-{as_of:%Y-%m-%d}"
        else:
            crest = crests[base]
            as_of = crest + timedelta(hours=when)
            # a stale forecast for an old flood = build the forecast 40h before as_of
            age = 40 if problem == "stale_forecast" else 6
            rows = flood_rows(all_rows, crest, as_of, forecast_age_h=age)
            constructed = True
            event = base

        # (flood stale_forecast is already handled by building the forecast 40h early)
        if problem and not (problem == "stale_forecast" and base != "real"):
            rows = plant(rows, problem, as_of)

        feats = [gauge_features(rows, key, cfg, as_of) for key, cfg in GAUGES.items()]

        # make sure the planted problem actually shows up as a flag
        expected = EXPECTED_FLAG.get(problem)
        got = feats[0]["flags"]
        ok = expected is None or expected in got
        if not ok:
            problems_found += 1
            print(f"  !! {sid}: expected flag {expected}, got {got}")

        d = OUT / sid
        d.mkdir(exist_ok=True)
        (d / "features.json").write_text(json.dumps(feats, indent=2))
        meta = {
            "id": sid, "split": split, "event": event, "as_of_utc": fmt(as_of),
            "base": base,
            "hours_from_crest": when if base != "real" else None,  # from the data's peak
            "problem": problem,
            "problem_description": PROBLEM_TEXT.get(problem),
            "expected_flag": expected,
            "flags": got,
            "constructed": constructed or problem is not None,
            "note": ("forecast constructed from observed future readings, not a real NWS forecast"
                     if base != "real" else ""),
        }
        (d / "meta.json").write_text(json.dumps(meta, indent=2))
        manifest.append(meta)

        obs = feats[0].get("latest_obs") or {}
        print(f"{sid:7} {split:4} {event:17} {fmt(as_of)}  "
              f"stage {obs.get('stage_ft')}  {feats[0].get('category_now')}  "
              f"problem={problem or '-'}  flags={got or '-'}")

    with open(OUT / "manifest.csv", "w", newline="") as f:
        cols = ["id", "split", "event", "as_of_utc", "base", "hours_from_crest", "problem",
                "expected_flag", "constructed", "flags"]
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for m in manifest:
            w.writerow({**m, "flags": " ".join(m["flags"])})

    n_dev = sum(m["split"] == "dev" for m in manifest)
    print(f"\n{len(manifest)} scenarios ({n_dev} dev, {len(manifest) - n_dev} test) -> {OUT}")
    if problems_found:
        print(f"{problems_found} scenario(s) didn't raise their expected flag, see !! lines")
    else:
        print("every planted problem raised its expected flag")


if __name__ == "__main__":
    main()