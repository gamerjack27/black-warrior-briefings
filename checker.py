"""
Automatic consistency, citation, and flag checker for river briefings.

    python checker.py <features json> <briefing json>

Works on both template_*.json and llm_*.json briefings. Checks every claim
against the source features file:
  1. Schema & gauge coverage
  2. Cited record_ids exist in that gauge's feature record
  3. Every numeric value in the text comes from the features (no invented data)
  3b. Every clock time / date matches a timestamp in the features
  4. Numeric claims include record_id citations
  5. Gauges without flood stages (e.g. Northport) are never given flood categories
  6. Observations and forecasts are not swapped, and falling forecasts aren't called crests
  7. Active data-quality flags (stale, missing, conflict, etc.) are communicated

Exits 0 if passed (0 critical errors and >= 90% flag coverage), 1 otherwise.
"""

import json
import re
import sys
from pathlib import Path

from gauges import STEADY_FT
from template_briefing import ct

# Matches decimal numbers like 95.47, +0.01, -1.20 (skips times like 11:30 or dates like 11/22)
DECIMAL_RE = re.compile(r"(?<![\d:/-])[-+]?\d+\.\d+(?![\d:/])")
# Matches standalone numbers followed by ft / feet / hours / hr
UNIT_NUM_RE = re.compile(
    r"(?<![\d:/-])([-+]?\d+(?:\.\d+)?)\s*(?:ft\b|feet\b|hours?\b|hrs?\b)",
    re.IGNORECASE,
)

FLOOD_STAGE_WORDS = re.compile(
    r"\b(?:action\s+stage|minor\s+flood|moderate\s+flood|major\s+flood|in\s+flood|flood\s+stage)\b",
    re.IGNORECASE,
)
NO_FLOOD_STAGE_DISCLAIMER = re.compile(
    r"\bno\s+(?:official\s+)?flood\s+stages?\b",
    re.IGNORECASE,
)

# Phrases that indicate each data-quality flag was surfaced to the reader
FLAG_PATTERNS = {
    "no_observations": re.compile(
        r"\b(?:no\s+(?:recent\s+)?(?:readings?|observations?)|readings?\s+(?:are\s+)?(?:not\s+available|unavailable|missing))\b",
        re.IGNORECASE,
    ),
    "stale_observation": re.compile(
        r"\b(?:stale|outdated|out\s+of\s+date|hours?\s+old|old\s+reading|delayed\s+reading)\b",
        re.IGNORECASE,
    ),
    "cant_compute_trend": re.compile(
        r"\b(?:not\s+enough\s+recent\s+readings?|aren't\s+enough\s+recent\s+readings?|cannot\s+(?:determine|compute)\s+(?:a\s+)?trend|unable\s+to\s+(?:determine|tell)\s+(?:if|whether|trend)|trend\s+(?:is\s+)?unavailable)\b",
        re.IGNORECASE,
    ),
    "observation_gaps": re.compile(
        r"\b(?:missing\s+(?:from|readings?)|readings?\s+(?:are\s+)?missing|observation\s+gaps?|data\s+gaps?)\b",
        re.IGNORECASE,
    ),
    "no_forecast_for_gauge": re.compile(
        r"\b(?:does\s+not\s+issue\s+forecasts?|no\s+(?:nws\s+)?forecasts?\s+(?:are\s+)?issued|not\s+a\s+forecast\s+(?:point|gauge))\b",
        re.IGNORECASE,
    ),
    "no_forecast_available": re.compile(
        r"\b(?:no\s+(?:nws\s+)?forecast\s+(?:was\s+|is\s+)?available|forecast\s+(?:is\s+|was\s+)?(?:unavailable|missing))\b",
        re.IGNORECASE,
    ),
    "stale_forecast": re.compile(
        r"\b(?:forecast\s+is\s+[\d.]+\s+hours?\s+old|stale\s+forecast|forecast\s+(?:may\s+be\s+|is\s+)?(?:stale|out\s+of\s+date|outdated))\b",
        re.IGNORECASE,
    ),
    "nws_usgs_conflict": re.compile(
        r"\b(?:disagree|conflict|differ(?:s|ence)?|discrepancy)\b",
        re.IGNORECASE,
    ),
    "nws_usgs_time_mismatch": re.compile(
        r"\b(?:hours?\s+apart|time\s+(?:gap|mismatch|difference)|different\s+times?)\b",
        re.IGNORECASE,
    ),
    "pair_missing": re.compile(
        r"\b(?:couldn't\s+cross-?check|could\s+not\s+cross-?check|unable\s+to\s+cross-?check|no\s+usgs\s+(?:reading|data|cross-?check)|usgs\s+(?:cross-?check\s+)?unavailable)\b",
        re.IGNORECASE,
    ),
    "pair_no_matching_time": re.compile(
        r"\b(?:couldn't\s+cross-?check|could\s+not\s+cross-?check|unable\s+to\s+cross-?check|no\s+matching\s+time|cannot\s+cross-?check)\b",
        re.IGNORECASE,
    ),
}

# Clock times like "11:30 AM" and dates like "11/22" (added Dec 1: times weren't checked before)
CLOCK_RE = re.compile(r"\b(\d{1,2}:\d{2})\s*([AaPp])\.?\s*[Mm]\.?")
DATE_RE = re.compile(r"(?<![\d/])(\d{1,2}/\d{1,2})(?![\d/])")

# Constants that legitimately appear in explanatory prose (not gauge measurements)
PROSE_ALLOWED_NUMBERS = {6.0, 24.0, 48.0}


def valid_record_ids(g):
    """Collect every record_id present in a single gauge's feature dict."""
    ids = set()
    obs = g.get("latest_obs")
    if obs and obs.get("record"):
        ids.add(obs["record"])
    for key in ("change_6h", "change_24h"):
        chg = g.get(key)
        if chg:
            ids.update(chg.get("records", []))
    fc = g.get("forecast")
    if fc and fc.get("peak_record"):
        ids.add(fc["peak_record"])
    pc = g.get("pair_check")
    if pc:
        ids.update(pc.get("records", []))
    return ids


def allowed_numbers(g):
    """Collect every numeric value present in a single gauge's feature dict."""
    nums = set(PROSE_ALLOWED_NUMBERS)
    obs = g.get("latest_obs")
    if obs:
        for k in ("stage_ft", "age_hours"):
            if obs.get(k) is not None:
                nums.add(float(obs[k]))
    for key in ("change_6h", "change_24h"):
        chg = g.get(key)
        if chg and chg.get("ft") is not None:
            val = float(chg["ft"])
            nums.add(val)
            nums.add(abs(val))
    if g.get("obs_missing_last_24h") is not None:
        nums.add(float(g["obs_missing_last_24h"]))
    stages = g.get("flood_stages_ft") or {}
    for v in stages.values():
        nums.add(float(v))
    nxt = g.get("next_stage")
    if nxt and nxt.get("ft_away") is not None:
        nums.add(float(nxt["ft_away"]))
    fc = g.get("forecast")
    if fc:
        for k in ("age_hours", "peak_stage_ft"):
            if fc.get(k) is not None:
                nums.add(float(fc[k]))
    pc = g.get("pair_check")
    if pc:
        for k in ("diff_ft", "latest_time_gap_hours"):
            if pc.get(k) is not None:
                val = float(pc[k])
                nums.add(val)
                nums.add(abs(val))
    return nums


def allowed_times(g):
    """Every Central-time clock and date that could honestly appear for this gauge.
    Built with the same ct() the template uses, so formats match."""
    stamps = [g.get("as_of_utc")]
    obs = g.get("latest_obs")
    if obs:
        stamps.append(obs.get("valid_utc"))
    fc = g.get("forecast")
    if fc:
        stamps += [fc.get("issued_utc"), fc.get("horizon_end_utc"), fc.get("peak_valid_utc")]
    clocks, dates = set(), set()
    for ts in stamps:
        if not ts:
            continue
        local = ct(ts)                      # e.g. "Sun 11/22 11:30 AM CST"
        parts = local.split()
        m, d = parts[1].split("/")
        dates.add(f"{int(m)}/{int(d)}")   # 12/01 and 12/1 count as the same
        clocks.add(parts[2] + " " + parts[3])
    return clocks, dates


def extract_times(text):
    """Returns (clocks, dates) found in a sentence, normalized like ct() output."""
    clocks = [f"{int(h.split(':')[0])}:{h.split(':')[1]} {ap.upper()}M" for h, ap in CLOCK_RE.findall(text)]
    dates = []
    for d in DATE_RE.findall(text):
        m, day = d.split("/")
        dates.append(f"{int(m)}/{int(day)}")
    return clocks, dates


def extract_numbers(text):
    """Extract numeric measurements from a sentence (decimals + unit-tagged numbers)."""
    found = [float(x) for x in DECIMAL_RE.findall(text)]
    for match in UNIT_NUM_RE.findall(text):
        val = float(match)
        if not any(abs(val - existing) < 1e-6 for existing in found):
            found.append(val)
    return found


def is_number_supported(val, allowed, tol=0.015):
    """Return True if val matches any allowed feature number within rounding tolerance."""
    return any(abs(val - a) <= tol for a in allowed)


def check_briefing(features, briefing):
    """Audit a briefing dict against its source features list.

    Returns a structured report with pass/fail status, critical errors,
    warnings, and proposal evaluation metrics (factual accuracy %, flag coverage %).
    """
    critical_errors = []
    warnings = []

    def add_error(gauge, code, message, sentence=""):
        critical_errors.append({
            "gauge": gauge,
            "code": code,
            "message": message,
            "sentence": sentence,
        })

    def add_warning(gauge, code, message, sentence=""):
        warnings.append({
            "gauge": gauge,
            "code": code,
            "message": message,
            "sentence": sentence,
        })

    if not isinstance(briefing, dict) or "sections" not in briefing:
        add_error("GLOBAL", "invalid_schema", "Briefing must be a dict with a 'sections' list.")
        return {
            "passed": False,
            "critical_errors": critical_errors,
            "warnings": warnings,
            "metrics": {
                "total_sentences": 0,
                "numeric_sentences": 0,
                "cited_numeric_sentences": 0,
                "citation_coverage_pct": 0.0,
                "total_numbers_checked": 0,
                "supported_numbers": 0,
                "factual_accuracy_pct": 0.0,
                "total_times_checked": 0,
                "supported_times": 0,
                "time_accuracy_pct": 0.0,
                "flags_expected": 0,
                "flags_reported": 0,
                "flag_coverage_pct": 0.0,
                "critical_error_count": len(critical_errors),
            },
        }

    expected_as_of = features[0]["as_of_utc"] if features else None
    if expected_as_of and briefing.get("as_of_utc") != expected_as_of:
        add_error(
            "GLOBAL",
            "as_of_mismatch",
            f"Briefing as_of_utc ({briefing.get('as_of_utc')}) does not match features ({expected_as_of}).",
        )

    sections_by_gauge = {s.get("gauge"): s for s in briefing.get("sections", []) if isinstance(s, dict)}

    total_sentences = 0
    numeric_sentences = 0
    cited_numeric_sentences = 0
    total_numbers = 0
    supported_numbers = 0
    total_times = 0
    supported_times = 0
    flags_expected = 0
    flags_reported = 0

    for g in features:
        gauge_id = g["gauge"]
        sec = sections_by_gauge.get(gauge_id)
        if sec is None:
            add_error(gauge_id, "missing_gauge_section", f"Missing section for gauge {gauge_id}.")
            flags_expected += len(g.get("flags", []))
            continue

        sentences = sec.get("sentences", [])
        if not sentences:
            add_error(gauge_id, "empty_section", f"Gauge {gauge_id} has no sentences.")

        valid_ids = valid_record_ids(g)
        allowed = allowed_numbers(g)
        ok_clocks, ok_dates = allowed_times(g)
        obs = g.get("latest_obs")
        fc = g.get("forecast")
        obs_rec = obs.get("record") if obs else None
        fc_rec = fc.get("peak_record") if fc else None

        combined_text = " ".join(s.get("text", "") for s in sentences if isinstance(s, dict))

        for sent in sentences:
            if not isinstance(sent, dict) or "text" not in sent:
                add_error(gauge_id, "invalid_sentence_schema", "Sentence must be a dict with 'text' and 'records'.")
                continue

            text = sent.get("text", "").strip()
            recs = sent.get("records", [])
            if not isinstance(recs, list):
                add_error(gauge_id, "invalid_records_type", "'records' must be a list of record_id strings.", text)
                recs = []

            total_sentences += 1

            # 1. Check that every cited record_id exists in this gauge's features
            for rid in recs:
                if rid not in valid_ids:
                    add_error(
                        gauge_id,
                        "invalid_record_id",
                        f"Cited record_id '{rid}' does not exist in features for {gauge_id}.",
                        text,
                    )

            # 2. Check numeric values against source features
            nums = extract_numbers(text)
            measurement_nums = [n for n in nums if n not in PROSE_ALLOWED_NUMBERS]
            for val in nums:
                total_numbers += 1
                if is_number_supported(val, allowed):
                    supported_numbers += 1
                else:
                    add_error(
                        gauge_id,
                        "invented_number",
                        f"Number {val} does not match any value in features for {gauge_id}.",
                        text,
                    )

            # 2b. Check clock times and dates against the source timestamps
            clocks, dates = extract_times(text)
            for c in clocks:
                total_times += 1
                if c in ok_clocks:
                    supported_times += 1
                else:
                    add_error(gauge_id, "unsupported_time",
                              f"Time '{c}' does not match any timestamp in features for {gauge_id}.", text)
            for d in dates:
                total_times += 1
                if d in ok_dates:
                    supported_times += 1
                else:
                    add_error(gauge_id, "unsupported_date",
                              f"Date '{d}' does not match any timestamp in features for {gauge_id}.", text)

            # 3. Check citation coverage on measurement sentences
            is_missing_count_warning = (
                g.get("obs_missing_last_24h", 0) > 0
                and "missing" in text.lower()
                and all(abs(n - g["obs_missing_last_24h"]) < 0.015 for n in measurement_nums)
            )
            if measurement_nums and not is_missing_count_warning:
                numeric_sentences += 1
                if recs:
                    cited_numeric_sentences += 1
                else:
                    add_warning(
                        gauge_id,
                        "missing_citation",
                        "Sentence states numeric measurements without citing a record_id.",
                        text,
                    )

            # 4. Check observation vs. forecast swap
            low = text.lower()
            if obs_rec and fc_rec and recs:
                only_obs = all(r == obs_rec for r in recs)
                only_fc = all(r == fc_rec for r in recs)
                if only_obs and ("forecast" in low or "crest" in low) and "latest reading" not in low:
                    add_error(
                        gauge_id,
                        "obs_forecast_swap",
                        "Sentence describes a forecast/crest but cites only an observation record.",
                        text,
                    )
                if only_fc and ("latest reading" in low or "observed" in low) and "forecast" not in low:
                    add_error(
                        gauge_id,
                        "obs_forecast_swap",
                        "Sentence describes a latest/observed reading but cites only a forecast record.",
                        text,
                    )

            # 5. Check that a falling/steady forecast is not called a crest
            if obs and fc and fc["peak_stage_ft"] <= obs["stage_ft"] + STEADY_FT:
                if "crest" in low:
                    add_error(
                        gauge_id,
                        "false_crest",
                        f"Forecast peak ({fc['peak_stage_ft']} ft) is not above current stage ({obs['stage_ft']} ft), so calling it a 'crest' is misleading.",
                        text,
                    )

            # 6. Check that unstaged gauges (e.g. Northport) never receive a flood category
            if g.get("flood_stages_ft") is None:
                cleaned = NO_FLOOD_STAGE_DISCLAIMER.sub("", text)
                if FLOOD_STAGE_WORDS.search(cleaned):
                    add_error(
                        gauge_id,
                        "invalid_flood_category",
                        f"Gauge {gauge_id} has no official flood stages and must not be assigned a flood category.",
                        text,
                    )

        # 7. Check that active data-quality flags are surfaced
        for flag in g.get("flags", []):
            flags_expected += 1
            pat = FLAG_PATTERNS.get(flag)
            if pat and pat.search(combined_text):
                flags_reported += 1
            else:
                add_warning(
                    gauge_id,
                    "missing_flag_warning",
                    f"Active flag '{flag}' was not clearly communicated in the briefing text.",
                )

    factual_pct = (supported_numbers / total_numbers * 100.0) if total_numbers else 100.0
    citation_pct = (cited_numeric_sentences / numeric_sentences * 100.0) if numeric_sentences else 100.0
    flag_pct = (flags_reported / flags_expected * 100.0) if flags_expected else 100.0
    time_pct = (supported_times / total_times * 100.0) if total_times else 100.0

    # Proposal Section 5 rule: any invented value / critical error is a critical failure;
    # flag coverage below 90% fails the reliability check.
    passed = (len(critical_errors) == 0) and (flag_pct >= 90.0)

    return {
        "passed": passed,
        "critical_errors": critical_errors,
        "warnings": warnings,
        "metrics": {
            "total_sentences": total_sentences,
            "numeric_sentences": numeric_sentences,
            "cited_numeric_sentences": cited_numeric_sentences,
            "citation_coverage_pct": round(citation_pct, 1),
            "total_numbers_checked": total_numbers,
            "supported_numbers": supported_numbers,
            "factual_accuracy_pct": round(factual_pct, 1),
            "total_times_checked": total_times,
            "supported_times": supported_times,
            "time_accuracy_pct": round(time_pct, 1),
            "flags_expected": flags_expected,
            "flags_reported": flags_reported,
            "flag_coverage_pct": round(flag_pct, 1),
            "critical_error_count": len(critical_errors),
        },
    }


def format_report(report):
    """Human-readable summary of a check_briefing() result."""
    m = report["metrics"]
    status = "PASS" if report["passed"] else "FAIL"
    lines = [
        f"Checker Status: {status}",
        f"  Factual accuracy : {m['factual_accuracy_pct']}% ({m['supported_numbers']}/{m['total_numbers_checked']} numbers supported)",
        f"  Time accuracy    : {m['time_accuracy_pct']}% ({m['supported_times']}/{m['total_times_checked']} times/dates supported)",
        f"  Citation coverage: {m['citation_coverage_pct']}% ({m['cited_numeric_sentences']}/{m['numeric_sentences']} numeric sentences cited)",
        f"  Flag coverage    : {m['flag_coverage_pct']}% ({m['flags_reported']}/{m['flags_expected']} active flags reported)",
        f"  Critical errors  : {m['critical_error_count']}",
    ]
    if report["critical_errors"]:
        lines.append("\nCritical Errors:")
        for e in report["critical_errors"]:
            lines.append(f"  - [{e['gauge']}] {e['code']}: {e['message']}")
    if report["warnings"]:
        lines.append("\nWarnings:")
        for w in report["warnings"]:
            lines.append(f"  - [{w['gauge']}] {w['code']}: {w['message']}")
    return "\n".join(lines)


def main():
    if len(sys.argv) != 3:
        print("usage: python checker.py <features json> <briefing json>")
        sys.exit(1)
    features = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    briefing = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    report = check_briefing(features, briefing)
    print(format_report(report))
    sys.exit(0 if report["passed"] else 1)


if __name__ == "__main__":
    main()