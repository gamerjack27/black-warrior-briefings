"""
Proposed method: constrained, source-grounded LLM briefing generator.

    python llm_briefing.py data/features/features_2026-11-22T18-00-00Z.json --provider openai

Uses the exact same features JSON as template_briefing.py so only the writer
changes. Outputs match template_briefing.py's schema and write to data/briefings/:
  - llm_<as_of>.json  structured sentences + cited record_ids (for checker.py)
  - llm_<as_of>.md    readable Markdown briefing in Central time

Supported providers (no extra SDKs needed — uses requests):
  - openai    (env: OPENAI_API_KEY,    default model: gpt-4o-mini)
  - anthropic (env: ANTHROPIC_API_KEY, default model: claude-sonnet-4-20250514)
  - gemini    (env: GEMINI_API_KEY,    default model: gemini-3.5-flash-lite)
  - ollama    (local http://localhost:11434, default model: llama3.2)
"""

import argparse
import copy
import json
import os
import re
import sys
from pathlib import Path

import requests

from checker import check_briefing, format_report
from template_briefing import OUT_DIR, ct, to_markdown

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
    "gemini": "gemini-3.5-flash-lite",
    "ollama": "llama3.2",
}

SYSTEM_PROMPT = """You are a careful hydrologic briefing writer for a University of Alabama CS451 classroom project covering the Black Warrior River near Tuscaloosa, AL.
Your job is to turn structured river gauge feature JSON into a clear, plain-English briefing for non-expert community coordinators while preserving 100% factual accuracy.

STRICT RULES (never violate any of these):
1. USE ONLY PROVIDED DATA: Every number, river stage, trend, distance to flood stage, age in hours, and timestamp MUST come verbatim from the provided JSON. Never invent, extrapolate, or calculate new numbers.
2. CENTRAL TIME DISPLAY: Use the pre-converted *_ct Central time strings provided in the payload when mentioning times. Never convert UTC in your head.
3. CITE EXACT RECORD IDs: Every sentence that states a numeric measurement, stage, trend, forecast value, or cross-check difference MUST list the exact supporting record_id(s) from the input JSON in its "records" array. Never invent record IDs.
4. KEEP OBSERVATIONS AND FORECASTS SEPARATE: Never mix observed readings with forecast values in the same claim.
5. NO FALSE CRESTS: If a gauge's forecast peak_stage_ft is less than or equal to latest_obs.stage_ft + 0.1, do NOT use the word "crest" — state that the forecast does not expect the river to rise above its current level through horizon_end_ct.
6. NO FLOOD STAGES FOR UNSTAGED GAUGES: If flood_stages_ft is null (such as Northport / USGS-02465000), explicitly state that the gauge has no official flood stages and NEVER assign it an action, minor, moderate, or major flood category.
7. SURFACE EVERY ACTIVE FLAG: For every string in a gauge's "flags" list, include a clear plain-language warning or note:
   - no_observations: state no recent readings are available.
   - stale_observation: warn that the latest reading is <age_hours> hours old.
   - cant_compute_trend: state there are not enough recent readings to determine a trend.
   - observation_gaps: warn that <obs_missing_last_24h> readings are missing from the last 24 hours.
   - no_forecast_for_gauge: state NWS does not issue forecasts for this gauge.
   - no_forecast_available: state no NWS forecast was available at this time.
   - stale_forecast: warn that the forecast is <age_hours> hours old and may be out of date.
   - nws_usgs_conflict: warn that NWS and USGS readings disagree by <abs(diff_ft)> ft.
   - nws_usgs_time_mismatch: warn that the newest NWS and USGS readings are <abs(latest_time_gap_hours)> hours apart.
   - pair_missing / pair_no_matching_time: note that the reading could not be cross-checked against USGS.
8. NWS RAIN HORIZON: When a forecast is present, include one sentence noting that NWS forecasts here only account for rain expected about 48 hours past the time they were issued (with "records": []).
9. OUTPUT FORMAT: Return ONLY a valid JSON object matching this exact schema (no markdown fences, no extra text):
{
  "as_of_utc": "<exact as_of_utc from input>",
  "sections": [
    {
      "gauge": "<exact gauge id>",
      "name": "<exact gauge name>",
      "sentences": [
        {"text": "<clear plain-English sentence>", "records": ["<exact record_id>"]}
      ]
    }
  ]
}"""

FEW_SHOT_EXAMPLE = """EXAMPLE INPUT (1 gauge):
[
  {
    "gauge": "TODA1",
    "name": "Black Warrior River at Oliver Lock and Dam (tailwater)",
    "as_of_utc": "2026-11-22T18:00:00Z",
    "as_of_ct": "Sun 11/22 12:00 PM CST",
    "flags": ["stale_forecast"],
    "flood_stages_ft": {"action": 122, "minor": 129, "moderate": 138, "major": 146},
    "latest_obs": {"stage_ft": 95.47, "valid_utc": "2026-11-22T17:30:00Z", "valid_ct": "Sun 11/22 11:30 AM CST", "age_hours": 0.5, "record": "TODA1-obs-stage-20261122T1730Z"},
    "change_6h": {"ft": 0.01, "records": ["R1", "R2"]},
    "change_24h": null,
    "trend": "steady",
    "obs_missing_last_24h": 0,
    "category_now": "below_action",
    "next_stage": {"name": "action", "ft_away": 26.53},
    "forecast": {"issued_utc": "2026-11-21T02:00:00Z", "issued_ct": "Sat 11/21 8:00 PM CST", "age_hours": 40.0, "horizon_end_utc": "2026-11-26T00:00:00Z", "horizon_end_ct": "Wed 11/25 6:00 PM CST", "peak_stage_ft": 95.2, "peak_valid_utc": "2026-11-22T18:00:00Z", "peak_valid_ct": "Sun 11/22 12:00 PM CST", "peak_category": "below_action", "peak_record": "TODA1-fcst-1"},
    "pair_check": {"pair_gauge": "USGS-02465005", "diff_ft": 0.0, "latest_time_gap_hours": 0.0, "records": ["R2", "U2"]}
  }
]

EXAMPLE OUTPUT:
{
  "as_of_utc": "2026-11-22T18:00:00Z",
  "sections": [
    {
      "gauge": "TODA1",
      "name": "Black Warrior River at Oliver Lock and Dam (tailwater)",
      "sentences": [
        {"text": "As of Sun 11/22 11:30 AM CST (0.5 hours before this briefing), the river stood at 95.47 ft, which is below action stage with no flooding (26.53 ft below the 122 ft action stage).", "records": ["TODA1-obs-stage-20261122T1730Z"]},
        {"text": "River levels have been steady, changing by +0.01 ft over the past 6 hours.", "records": ["R1", "R2"]},
        {"text": "The NWS forecast issued Sat 11/21 8:00 PM CST does not expect the river to rise above its current level through Wed 11/25 6:00 PM CST.", "records": ["TODA1-fcst-1"]},
        {"text": "NWS forecasts here only account for rain expected about 48 hours past the time they were issued.", "records": []},
        {"text": "Warning: this forecast is 40.0 hours old and may be out of date.", "records": ["TODA1-fcst-1"]}
      ]
    }
  ]
}"""


def enrich_with_central_time(features):
    """Attach pre-converted Central time strings so the LLM never does timezone math."""
    enriched = copy.deepcopy(features)
    for g in enriched:
        if g.get("as_of_utc"):
            g["as_of_ct"] = ct(g["as_of_utc"])
        obs = g.get("latest_obs")
        if obs and obs.get("valid_utc"):
            obs["valid_ct"] = ct(obs["valid_utc"])
        fc = g.get("forecast")
        if fc:
            for utc_key, ct_key in (
                ("issued_utc", "issued_ct"),
                ("horizon_end_utc", "horizon_end_ct"),
                ("peak_valid_utc", "peak_valid_ct"),
            ):
                if fc.get(utc_key):
                    fc[ct_key] = ct(fc[utc_key])
    return enriched


def build_user_prompt(features, feedback=None):
    """Construct the user message containing the few-shot example and target features."""
    payload = json.dumps(enrich_with_central_time(features), indent=2)
    parts = [
        FEW_SHOT_EXAMPLE,
        "\nNOW GENERATE THE BRIEFING JSON FOR THIS INPUT:\n" + payload,
    ]
    if feedback:
        parts.append(
            "\nYOUR PREVIOUS DRAFT FAILED THESE AUTOMATED CHECKS — FIX EVERY ISSUE WITHOUT INVENTING DATA:\n"
            + feedback
        )
    return "\n".join(parts)


def parse_json_response(raw_text):
    """Extract and parse a JSON object from an LLM text response."""
    text = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    return json.loads(text)


def call_llm(provider, model, system_prompt, user_prompt, api_key=None, base_url=None, timeout=90):
    """Call the chosen LLM backend via HTTP and return the raw text response."""
    provider = provider.lower()

    if provider == "openai":
        key = api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise RuntimeError("Missing OPENAI_API_KEY environment variable (or pass --api-key).")
        url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]

    if provider == "anthropic":
        key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("Missing ANTHROPIC_API_KEY environment variable (or pass --api-key).")
        url = (base_url or "https://api.anthropic.com/v1").rstrip("/") + "/messages"
        resp = requests.post(
            url,
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "max_tokens": 2048,
                "temperature": 0.1,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["content"][0]["text"]

    if provider == "gemini":
        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("Missing GEMINI_API_KEY environment variable (or pass --api-key).")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = requests.post(
            url,
            headers={"Content-Type": "application/json", "x-goog-api-key": key},
            json={
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["candidates"][0]["content"]["parts"][0]["text"]

    if provider == "ollama":
        url = (base_url or os.environ.get("OLLAMA_HOST", "http://localhost:11434")).rstrip("/") + "/api/chat"
        resp = requests.post(
            url,
            json={
                "model": model,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.1},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"]

    raise ValueError(f"Unsupported provider '{provider}'. Choose openai, anthropic, gemini, or ollama.")


def normalize_briefing(parsed, features, provider, model):
    """Ensure the parsed LLM JSON strictly conforms to template_briefing.py's schema."""
    if not isinstance(parsed, dict) or not isinstance(parsed.get("sections"), list):
        raise ValueError("LLM output must be a JSON object with a 'sections' list.")

    as_of = features[0]["as_of_utc"]
    sections = []
    for sec in parsed["sections"]:
        if not isinstance(sec, dict) or "gauge" not in sec or "sentences" not in sec:
            raise ValueError(f"Malformed section in LLM output: {sec}")
        clean_sents = []
        for s in sec["sentences"]:
            if not isinstance(s, dict) or "text" not in s:
                raise ValueError(f"Malformed sentence in LLM output: {s}")
            recs = s.get("records", [])
            if not isinstance(recs, list):
                recs = [str(recs)]
            clean_sents.append({"text": str(s["text"]).strip(), "records": [str(r) for r in recs]})
        sections.append({
            "gauge": str(sec["gauge"]),
            "name": str(sec.get("name", sec["gauge"])),
            "sentences": clean_sents,
        })

    return {
        "as_of_utc": as_of,
        "method": "llm",
        "provider": provider,
        "model": model,
        "sections": sections,
    }


def generate(
    features,
    provider="openai",
    model=None,
    api_key=None,
    base_url=None,
    max_retries=1,
    llm_fn=None,
):
    """Generate a source-grounded LLM briefing with optional checker-guided retry.

    Returns (briefing_dict, checker_report_dict).
    """
    model = model or DEFAULT_MODELS.get(provider.lower(), "gpt-4o-mini")
    caller = llm_fn or call_llm
    feedback = None
    briefing = None
    report = None

    for attempt in range(max_retries + 1):
        user_prompt = build_user_prompt(features, feedback=feedback)
        raw = caller(
            provider=provider,
            model=model,
            system_prompt=SYSTEM_PROMPT,
            user_prompt=user_prompt,
            api_key=api_key,
            base_url=base_url,
        )
        parsed = parse_json_response(raw)
        briefing = normalize_briefing(parsed, features, provider, model)
        report = check_briefing(features, briefing)
        if report["passed"] or attempt == max_retries:
            break
        issues = [f"- [{e['gauge']}] {e['code']}: {e['message']}" for e in report["critical_errors"]]
        issues += [f"- [{w['gauge']}] {w['code']}: {w['message']}" for w in report["warnings"]]
        feedback = "\n".join(issues)

    return briefing, report


def save_briefing(briefing, out_dir=OUT_DIR):
    """Write llm_<as_of>.json and llm_<as_of>.md to out_dir and return both paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = "llm_" + briefing["as_of_utc"].replace(":", "-")
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.write_text(json.dumps(briefing, indent=2), encoding="utf-8")
    md_path.write_text(to_markdown(briefing), encoding="utf-8")
    return json_path, md_path


def main():
    parser = argparse.ArgumentParser(description="Generate a source-grounded LLM river briefing.")
    parser.add_argument("features_json", help="Path to data/features/features_<as_of>.json")
    parser.add_argument("--provider", default="openai", choices=list(DEFAULT_MODELS.keys()))
    parser.add_argument("--model", default=None, help="Override default model for the chosen provider")
    parser.add_argument("--api-key", default=None, help="API key (defaults to provider env var)")
    parser.add_argument("--base-url", default=None, help="Optional custom API base URL")
    parser.add_argument("--max-retries", type=int, default=1, help="Checker-guided repair retries")
    parser.add_argument("--out-dir", default=str(OUT_DIR), help="Output directory (default: data/briefings)")
    args = parser.parse_args()

    features = json.loads(Path(args.features_json).read_text(encoding="utf-8"))
    briefing, report = generate(
        features,
        provider=args.provider,
        model=args.model,
        api_key=args.api_key,
        base_url=args.base_url,
        max_retries=args.max_retries,
    )
    json_path, md_path = save_briefing(briefing, out_dir=args.out_dir)
    print(to_markdown(briefing))
    print("\n" + "=" * 60)
    print(format_report(report))
    print(f"\nSaved: {json_path} and {md_path}")


if __name__ == "__main__":
    main()
