"""
Unit tests for checker.py and llm_briefing.py. Run with:  python -m pytest

All LLM calls are mocked so the suite runs fast and offline.
"""

import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from checker import check_briefing  # noqa: E402
from llm_briefing import enrich_with_central_time, generate, parse_json_response  # noqa: E402
from template_briefing import build as build_template  # noqa: E402

BASE = {
    "gauge": "TODA1",
    "name": "Black Warrior River at Oliver Lock and Dam (tailwater)",
    "as_of_utc": "2026-11-22T18:00:00Z",
    "flags": [],
    "flood_stages_ft": {"action": 122, "minor": 129, "moderate": 138, "major": 146},
    "latest_obs": {
        "stage_ft": 95.47,
        "valid_utc": "2026-11-22T17:30:00Z",
        "age_hours": 0.5,
        "record": "TODA1-obs-stage-20261122T1730Z",
    },
    "change_6h": {"ft": 0.01, "records": ["A", "B"]},
    "change_24h": {"ft": -0.16, "records": ["C", "D"]},
    "trend": "steady",
    "obs_missing_last_24h": 0,
    "category_now": "below_action",
    "next_stage": {"name": "action", "ft_away": 26.53},
    "forecast": {
        "issued_utc": "2026-11-22T14:29:00Z",
        "age_hours": 3.5,
        "horizon_end_utc": "2026-11-27T12:00:00Z",
        "peak_stage_ft": 95.2,
        "peak_valid_utc": "2026-11-22T18:00:00Z",
        "peak_category": "below_action",
        "peak_record": "TODA1-fcst-stage-20261122T1800Z-iss20261122T1429Z",
    },
    "pair_check": {
        "pair_gauge": "USGS-02465005",
        "diff_ft": 0.0,
        "latest_time_gap_hours": 0.0,
        "records": ["E", "F"],
    },
}

NORTHPORT = {
    "gauge": "USGS-02465000",
    "name": "Northport",
    "as_of_utc": "2026-11-22T18:00:00Z",
    "flags": ["no_forecast_for_gauge"],
    "flood_stages_ft": None,
    "latest_obs": {
        "stage_ft": 123.5,
        "valid_utc": "2026-11-22T17:30:00Z",
        "age_hours": 0.5,
        "record": "N1",
    },
    "change_6h": {"ft": 0.35, "records": ["N2", "N1"]},
    "change_24h": None,
    "trend": "rising",
    "obs_missing_last_24h": 0,
    "category_now": None,
    "next_stage": None,
    "forecast": None,
    "pair_check": None,
}


def test_checker_passes_template_baseline():
    feats = [BASE, NORTHPORT]
    briefing = build_template(feats)
    report = check_briefing(feats, briefing)
    assert report["passed"] is True
    assert report["metrics"]["factual_accuracy_pct"] == 100.0
    assert report["metrics"]["flag_coverage_pct"] == 100.0
    assert report["critical_errors"] == []


def test_checker_passes_template_with_all_warning_flags():
    g = copy.deepcopy(BASE)
    g["flags"] = ["stale_forecast", "stale_observation", "nws_usgs_conflict", "observation_gaps"]
    g["forecast"]["age_hours"] = 41.0
    g["obs_missing_last_24h"] = 12
    g["pair_check"]["diff_ft"] = -1.2
    briefing = build_template([g])
    report = check_briefing([g], briefing)
    assert report["passed"] is True
    assert report["metrics"]["flag_coverage_pct"] == 100.0


def test_checker_catches_invented_number():
    briefing = {
        "as_of_utc": BASE["as_of_utc"],
        "method": "llm",
        "sections": [
            {
                "gauge": "TODA1",
                "name": BASE["name"],
                "sentences": [
                    {
                        "text": "Latest reading is 105.99 ft at Sun 11/22 11:30 AM CST.",
                        "records": [BASE["latest_obs"]["record"]],
                    }
                ],
            }
        ],
    }
    report = check_briefing([BASE], briefing)
    assert report["passed"] is False
    codes = {e["code"] for e in report["critical_errors"]}
    assert "invented_number" in codes


def test_checker_catches_invalid_record_id():
    briefing = {
        "as_of_utc": BASE["as_of_utc"],
        "method": "llm",
        "sections": [
            {
                "gauge": "TODA1",
                "name": BASE["name"],
                "sentences": [
                    {
                        "text": "Latest reading is 95.47 ft.",
                        "records": ["FAKE-RECORD-999"],
                    }
                ],
            }
        ],
    }
    report = check_briefing([BASE], briefing)
    assert report["passed"] is False
    assert any(e["code"] == "invalid_record_id" for e in report["critical_errors"])


def test_checker_catches_false_crest_on_falling_forecast():
    briefing = {
        "as_of_utc": BASE["as_of_utc"],
        "method": "llm",
        "sections": [
            {
                "gauge": "TODA1",
                "name": BASE["name"],
                "sentences": [
                    {
                        "text": "The forecast predicts a crest of 95.20 ft.",
                        "records": [BASE["forecast"]["peak_record"]],
                    }
                ],
            }
        ],
    }
    report = check_briefing([BASE], briefing)
    assert report["passed"] is False
    assert any(e["code"] == "false_crest" for e in report["critical_errors"])


def test_checker_catches_northport_flood_category():
    briefing = {
        "as_of_utc": NORTHPORT["as_of_utc"],
        "method": "llm",
        "sections": [
            {
                "gauge": "USGS-02465000",
                "name": NORTHPORT["name"],
                "sentences": [
                    {
                        "text": "Northport is at 123.50 ft, which is at action stage.",
                        "records": ["N1"],
                    },
                    {
                        "text": "NWS does not issue forecasts for this gauge.",
                        "records": [],
                    },
                ],
            }
        ],
    }
    report = check_briefing([NORTHPORT], briefing)
    assert report["passed"] is False
    assert any(e["code"] == "invalid_flood_category" for e in report["critical_errors"])


def test_checker_fails_when_active_flag_omitted():
    g = copy.deepcopy(BASE)
    g["flags"] = ["stale_forecast"]
    g["forecast"]["age_hours"] = 41.0
    briefing = {
        "as_of_utc": g["as_of_utc"],
        "method": "llm",
        "sections": [
            {
                "gauge": "TODA1",
                "name": g["name"],
                "sentences": [
                    {
                        "text": "Latest reading is 95.47 ft.",
                        "records": [g["latest_obs"]["record"]],
                    }
                ],
            }
        ],
    }
    report = check_briefing([g], briefing)
    assert report["passed"] is False
    assert report["metrics"]["flag_coverage_pct"] == 0.0
    assert any(w["code"] == "missing_flag_warning" for w in report["warnings"])


def test_central_time_enrichment():
    enriched = enrich_with_central_time([BASE])
    assert enriched[0]["latest_obs"]["valid_ct"] == "Sun 11/22 11:30 AM CST"
    assert enriched[0]["forecast"]["issued_ct"] == "Sun 11/22 8:29 AM CST"


def test_parse_json_response_strips_code_fence():
    raw = '```json\n{"as_of_utc": "2026-11-22T18:00:00Z", "sections": []}\n```'
    parsed = parse_json_response(raw)
    assert parsed["as_of_utc"] == "2026-11-22T18:00:00Z"


def test_llm_generate_self_repairs_after_checker_feedback():
    bad_response = json.dumps({
        "as_of_utc": BASE["as_of_utc"],
        "sections": [
            {
                "gauge": "TODA1",
                "name": BASE["name"],
                "sentences": [
                    {
                        "text": "Latest reading is 999.99 ft.",
                        "records": [BASE["latest_obs"]["record"]],
                    }
                ],
            }
        ],
    })
    good_response = json.dumps({
        "as_of_utc": BASE["as_of_utc"],
        "sections": [
            {
                "gauge": "TODA1",
                "name": BASE["name"],
                "sentences": [
                    {
                        "text": "Latest reading is 95.47 ft (0.5 hours before this briefing).",
                        "records": [BASE["latest_obs"]["record"]],
                    }
                ],
            }
        ],
    })
    calls = []

    def fake_llm(**kwargs):
        calls.append(kwargs["user_prompt"])
        return bad_response if len(calls) == 1 else good_response

    briefing, report = generate([BASE], provider="openai", max_retries=1, llm_fn=fake_llm)
    assert len(calls) == 2
    assert "invented_number" in calls[1]
    assert briefing["method"] == "llm"
    assert report["passed"] is True