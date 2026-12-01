"""
Runs both briefing methods on every scenario in data/scenarios/, checks them,
and writes the results.

    python evaluate.py --provider dryrun                  # test the pipeline, no API key
    python evaluate.py --provider gemini --model <name>   # real run, all 30 scenarios
    python evaluate.py --provider gemini --model <name> --split dev
    python evaluate.py --provider gemini --model <name> --retries 0

Outputs (data/eval/):
  results.csv          one row per scenario x method, all checker metrics
  summary.csv          the numbers for the report's results table
  scoring_sheet.csv    every sentence from the test scenarios, method hidden, for the two human scorers
  scoring_key.csv      which method each sentence came from (don't open while scoring)
LLM briefings are saved next to each scenario as llm_r<retries>.json, so a run
that gets cut off (free-tier daily limit) picks up where it left off.

--retries matters: llm_briefing.py can send the checker's complaints back to the
LLM and let it try again. That means the checker helped write the answer, so we
report both --retries 0 (first draft only) and --retries 1.
"""

import argparse
import csv
import json
import random
import time
from pathlib import Path

import requests

from checker import check_briefing
from template_briefing import build as build_template

SCEN = Path("data/scenarios")
OUT = Path("data/eval")


# ---------------------------------------------------------------- LLM calls

def make_caller(provider, sleep_s, counter):
    """Wraps llm_briefing.call_llm with pacing, a retry on rate limits, and a call counter."""
    from llm_briefing import call_llm

    def caller(**kw):
        for attempt in range(4):
            try:
                counter["calls"] += 1
                out = call_llm(**kw)
                time.sleep(sleep_s)  # stay under free-tier requests-per-minute
                return out
            except requests.HTTPError as e:
                code = e.response.status_code if e.response is not None else None
                if code in (429, 500, 503) and attempt < 3:
                    wait = 30 * (attempt + 1)
                    print(f"    got {code}, waiting {wait}s and retrying")
                    time.sleep(wait)
                    continue
                raise
    return caller


def dryrun_caller(**kw):
    """Fake LLM for testing the pipeline: returns the template's own briefing as
    JSON, so the LLM column should come out identical to the template."""
    payload = kw["user_prompt"].split("NOW GENERATE THE BRIEFING JSON FOR THIS INPUT:")[1]
    payload = payload.split("YOUR PREVIOUS DRAFT FAILED")[0]
    feats = json.loads(payload)
    return json.dumps(build_template(feats))


def run_llm(feats, provider, model, retries, sleep_s):
    from llm_briefing import generate
    counter = {"calls": 0}
    if provider == "dryrun":
        def caller(**kw):
            counter["calls"] += 1
            return dryrun_caller(**kw)
        prov = "openai"  # anything, the caller ignores it
    else:
        caller = make_caller(provider, sleep_s, counter)
        prov = provider
    briefing, _ = generate(feats, provider=prov, model=model, max_retries=retries, llm_fn=caller)
    briefing["provider"] = provider
    briefing["attempts"] = counter["calls"]
    return briefing


# ---------------------------------------------------------------- scoring

def flag_handled(report, flag):
    """Did the briefing tell the reader about the planted problem?"""
    if not flag:
        return None
    return not any(w["code"] == "missing_flag_warning" and f"'{flag}'" in w["message"]
                   for w in report["warnings"])


def result_row(meta, method, briefing, report):
    m = report["metrics"]
    return {
        "scenario": meta["id"], "split": meta["split"], "event": meta["event"],
        "problem": meta["problem"] or "", "method": method,
        "passed": report["passed"],
        "critical_errors": m["critical_error_count"],
        "error_codes": " ".join(sorted({e["code"] for e in report["critical_errors"]})),
        "numbers_checked": m["total_numbers_checked"], "numbers_supported": m["supported_numbers"],
        "factual_accuracy_pct": m["factual_accuracy_pct"],
        "times_checked": m["total_times_checked"], "times_supported": m["supported_times"],
        "time_accuracy_pct": m["time_accuracy_pct"],
        "citation_coverage_pct": m["citation_coverage_pct"],
        "flags_expected": m["flags_expected"], "flags_reported": m["flags_reported"],
        "flag_coverage_pct": m["flag_coverage_pct"],
        "planted_problem_flagged": flag_handled(report, meta.get("expected_flag")),
        "sentences": m["total_sentences"],
        "attempts": briefing.get("attempts", ""),
    }


def summarize(rows):
    """Pooled numbers per split and method (pooled = total supported / total checked,
    so a briefing with 20 numbers counts more than one with 5)."""
    out = []
    keys = sorted({(r["split"], r["method"]) for r in rows})
    for split, method in keys:
        rs = [r for r in rows if r["split"] == split and r["method"] == method]
        planted = [r for r in rs if r["planted_problem_flagged"] is not None]
        nums = sum(r["numbers_checked"] for r in rs)
        times = sum(r["times_checked"] for r in rs)
        fl = sum(r["flags_expected"] for r in rs)
        out.append({
            "split": split, "method": method, "briefings": len(rs),
            "factual_accuracy_pct": round(100 * sum(r["numbers_supported"] for r in rs) / nums, 1) if nums else "",
            "time_accuracy_pct": round(100 * sum(r["times_supported"] for r in rs) / times, 1) if times else "",
            "briefings_with_critical_error": sum(r["critical_errors"] > 0 for r in rs),
            "flag_coverage_pct": round(100 * sum(r["flags_reported"] for r in rs) / fl, 1) if fl else "",
            "planted_problems_flagged": f"{sum(bool(r['planted_problem_flagged']) for r in planted)}/{len(planted)}",
            "checker_pass_rate": f"{sum(r['passed'] for r in rs)}/{len(rs)}",
            "mean_attempts": (round(sum(r["attempts"] for r in rs if r["attempts"] != "") / len(rs), 2)
                              if all(r["attempts"] != "" for r in rs) else ""),
        })
    return out


def write_csv(path, rows):
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def scoring_sheet(briefings):
    """One row per sentence. Methods shuffled and hidden behind A/B so the
    scorers can't tell which is the LLM."""
    rng = random.Random(451)  # fixed so the sheet is the same every run
    sheet, key = [], []
    for sid, pair in sorted(briefings.items()):
        methods = list(pair.keys())
        rng.shuffle(methods)
        for label, method in zip("AB", methods):
            b = pair[method]
            for sec in b["sections"]:
                for i, s in enumerate(sec["sentences"], 1):
                    sent_id = f"{sid}-{label}-{sec['gauge']}-{i}"
                    sheet.append({
                        "sentence_id": sent_id, "scenario": sid, "version": label,
                        "gauge": sec["gauge"], "text": s["text"],
                        "cited_records": " ".join(s["records"]),
                        "features_file": f"data/scenarios/{sid}/features.json",
                        "scorer1_supported (Y/N)": "", "scorer2_supported (Y/N)": "",
                        "critical_error (type or blank)": "", "notes": "",
                    })
                    key.append({"sentence_id": sent_id, "method": method})
    return sheet, key


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", required=True,
                    choices=["dryrun", "gemini", "openai", "anthropic", "ollama"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--retries", type=int, default=1, help="checker-guided retries (0 or 1)")
    ap.add_argument("--split", choices=["dev", "test", "all"], default="all")
    ap.add_argument("--sleep", type=float, default=6.0, help="seconds between LLM calls")
    ap.add_argument("--redo", action="store_true", help="regenerate LLM briefings that already exist")
    args = ap.parse_args()

    metas = [json.loads(p.read_text()) for p in sorted(SCEN.glob("*/meta.json"))]
    if args.split != "all":
        metas = [m for m in metas if m["split"] == args.split]
    if not metas:
        raise SystemExit("no scenarios found, run scenarios.py first")

    OUT.mkdir(parents=True, exist_ok=True)
    tag = f"r{args.retries}" + ("_dryrun" if args.provider == "dryrun" else "")
    rows, briefings = [], {}

    for meta in metas:
        sid = meta["id"]
        d = SCEN / sid
        feats = json.loads((d / "features.json").read_text())

        tb = build_template(feats)
        (d / "template.json").write_text(json.dumps(tb, indent=2))
        rows.append(result_row(meta, "template", tb, check_briefing(feats, tb)))

        llm_path = d / f"llm_{tag}.json"
        if llm_path.exists() and not args.redo:
            lb = json.loads(llm_path.read_text())
            note = "cached"
        else:
            try:
                lb = run_llm(feats, args.provider, args.model, args.retries, args.sleep)
            except Exception as e:  # keep going, one bad scenario shouldn't kill the run
                print(f"{sid}: LLM failed: {e}")
                continue
            llm_path.write_text(json.dumps(lb, indent=2))
            note = f"{lb['attempts']} call(s)"
        lr = check_briefing(feats, lb)
        rows.append(result_row(meta, "llm", lb, lr))
        briefings[sid] = {"template": tb, "llm": lb}
        print(f"{sid:7} template {'PASS' if rows[-2]['passed'] else 'FAIL'}   "
              f"llm {'PASS' if lr['passed'] else 'FAIL'} ({note})"
              + (f"  errors: {rows[-1]['error_codes']}" if rows[-1]['error_codes'] else ""))

    write_csv(OUT / f"results_{tag}.csv", rows)
    summary = summarize(rows)
    write_csv(OUT / f"summary_{tag}.csv", summary)
    # humans only score the held-out test scenarios (dev was used for tuning)
    test_ids = {m["id"] for m in metas if m["split"] == "test"}
    sheet, key = scoring_sheet({k: v for k, v in briefings.items() if k in test_ids})
    write_csv(OUT / f"scoring_sheet_{tag}.csv", sheet)
    write_csv(OUT / f"scoring_key_{tag}.csv", key)

    print(f"\n{'split':5} {'method':8} {'n':>3} {'fact%':>6} {'time%':>6} {'crit':>5} "
          f"{'flag%':>6} {'planted':>8} {'pass':>6} {'tries':>5}")
    for s in summary:
        print(f"{s['split']:5} {s['method']:8} {s['briefings']:>3} {s['factual_accuracy_pct']:>6} "
              f"{s['time_accuracy_pct']:>6} {s['briefings_with_critical_error']:>5} "
              f"{s['flag_coverage_pct']:>6} {s['planted_problems_flagged']:>8} "
              f"{s['checker_pass_rate']:>6} {s['mean_attempts']:>5}")
    print(f"\nsaved to {OUT}/ (*_{tag}.csv)")
    if sheet:
        print(f"scoring sheet: {len(sheet)} sentences from {len(test_ids & set(briefings))} test scenarios")


if __name__ == "__main__":
    main()