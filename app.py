"""
Streamlit prototype: dual-view comparison dashboard for Black Warrior River briefings.

    streamlit run app.py

Displays the fixed-template baseline alongside the LLM-assisted briefing,
automated checker results, source records, timestamps, and data-quality flags.
"""

import json
from pathlib import Path

import streamlit as st

from checker import check_briefing
from llm_briefing import DEFAULT_MODELS, generate as generate_llm, save_briefing
from template_briefing import build as build_template, ct, to_markdown

FEATURES_DIR = Path("data/features")
BRIEFINGS_DIR = Path("data/briefings")


def list_feature_files(features_dir=FEATURES_DIR):
    if not features_dir.exists():
        return []
    return sorted(features_dir.glob("features_*.json"), reverse=True)


def find_saved_llm_briefing(as_of_utc, briefings_dir=BRIEFINGS_DIR):
    stem = "llm_" + as_of_utc.replace(":", "-")
    path = briefings_dir / f"{stem}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def render_briefing_column(title, briefing, report):
    st.subheader(title)
    if briefing is None:
        st.info("No LLM briefing found for this timestamp yet. Use the sidebar to generate one.")
        return

    m = report["metrics"]
    if report["passed"]:
        st.success(
            f"Checker: PASS | Factual accuracy: {m['factual_accuracy_pct']}% | "
            f"Flag coverage: {m['flag_coverage_pct']}% | Critical errors: {m['critical_error_count']}"
        )
    else:
        st.error(
            f"Checker: FAIL | Factual accuracy: {m['factual_accuracy_pct']}% | "
            f"Flag coverage: {m['flag_coverage_pct']}% | Critical errors: {m['critical_error_count']}"
        )

    st.markdown(to_markdown(briefing))

    with st.expander("Checker details & citation metrics"):
        c1, c2, c3 = st.columns(3)
        c1.metric("Factual Accuracy", f"{m['factual_accuracy_pct']}%")
        c2.metric("Citation Coverage", f"{m['citation_coverage_pct']}%")
        c3.metric("Flag Coverage", f"{m['flag_coverage_pct']}%")

        if report["critical_errors"]:
            st.markdown("**Critical errors**")
            for err in report["critical_errors"]:
                st.error(f"[{err['gauge']}] `{err['code']}`: {err['message']}")
        if report["warnings"]:
            st.markdown("**Warnings**")
            for warn in report["warnings"]:
                st.warning(f"[{warn['gauge']}] `{warn['code']}`: {warn['message']}")
        if not report["critical_errors"] and not report["warnings"]:
            st.write("No errors or warnings detected.")


def render_source_inspector(features):
    st.subheader("Source Records, Timestamps & Data-Quality Flags")
    tabs = st.tabs([f"{g['gauge']} — {g['name']}" for g in features])
    for tab, g in zip(tabs, features):
        with tab:
            flags = g.get("flags", [])
            if flags:
                st.warning("Active flags: " + ", ".join(f"`{f}`" for f in flags))
            else:
                st.success("Active flags: none")

            c1, c2, c3 = st.columns(3)
            obs = g.get("latest_obs")
            if obs:
                c1.metric("Latest Stage", f"{obs['stage_ft']:.2f} ft", help=f"Record: {obs['record']}")
                c1.caption(f"Valid: {ct(obs['valid_utc'])} ({obs['age_hours']}h old)")
            else:
                c1.metric("Latest Stage", "Unavailable")

            c2.metric("Trend (6h)", g.get("trend") or "Unavailable")
            if g.get("change_6h"):
                c2.caption(f"6h change: {g['change_6h']['ft']:+.2f} ft")

            fc = g.get("forecast")
            if fc:
                c3.metric("Forecast Peak", f"{fc['peak_stage_ft']:.2f} ft", help=f"Record: {fc['peak_record']}")
                c3.caption(f"Issued: {ct(fc['issued_utc'])} ({fc['age_hours']}h old)")
            else:
                c3.metric("Forecast Peak", "None")

            with st.expander("Raw feature JSON & record IDs"):
                st.json(g)


def main():
    st.set_page_config(page_title="Black Warrior River Briefings", layout="wide")
    st.title("Black Warrior River Briefings — Dual-View Prototype")
    st.warning(
        "**Classroom Evaluation System (CS451) — Not an Official Flood Warning.** "
        "For official river conditions and flood warnings, visit https://www.weather.gov/bmx."
    )

    with st.sidebar:
        st.header("1. Choose Scenario")
        feature_files = list_feature_files()
        uploaded = st.file_uploader("Upload a features_*.json file", type=["json"])

        features = None
        selected_label = None
        if uploaded is not None:
            features = json.loads(uploaded.read().decode("utf-8"))
            selected_label = uploaded.name
        elif feature_files:
            selected_path = st.selectbox(
                "Or pick a saved feature snapshot",
                feature_files,
                format_func=lambda p: p.name,
            )
            features = json.loads(selected_path.read_text(encoding="utf-8"))
            selected_label = selected_path.name
        else:
            st.error("No feature files found in data/features/. Run features.py first or upload a JSON file.")
            return

        st.header("2. LLM Briefing Settings")
        provider = st.selectbox("Provider", list(DEFAULT_MODELS.keys()))
        model = st.text_input("Model", value=DEFAULT_MODELS[provider])
        api_key = ""
        if provider != "ollama":
            api_key = st.text_input("API Key (leave blank to use env var)", type="password")
        max_retries = st.number_input("Checker-guided repair retries", min_value=0, max_value=2, value=1)
        run_llm = st.button("Generate LLM Briefing", type="primary")

    as_of_utc = features[0]["as_of_utc"]
    st.caption(f"Scenario: `{selected_label}` | As of: **{ct(as_of_utc)}** (`{as_of_utc}`)")

    template_briefing = build_template(features)
    template_report = check_briefing(features, template_briefing)

    session_key = f"llm_{as_of_utc}"
    llm_briefing = st.session_state.get(session_key) or find_saved_llm_briefing(as_of_utc)

    if run_llm:
        with st.spinner(f"Generating briefing via {provider} ({model})..."):
            try:
                llm_briefing, _ = generate_llm(
                    features,
                    provider=provider,
                    model=model,
                    api_key=api_key or None,
                    max_retries=int(max_retries),
                )
                save_briefing(llm_briefing)
                st.session_state[session_key] = llm_briefing
                st.toast("LLM briefing generated and saved to data/briefings/.")
            except Exception as exc:
                st.error(f"LLM generation failed: {exc}")

    llm_report = check_briefing(features, llm_briefing) if llm_briefing else None

    left, right = st.columns(2)
    with left:
        render_briefing_column("Baseline: Fixed Template", template_briefing, template_report)
    with right:
        label = "Proposed: LLM-Assisted"
        if llm_briefing and llm_briefing.get("model"):
            label += f" ({llm_briefing['model']})"
        render_briefing_column(label, llm_briefing, llm_report)

    st.divider()
    render_source_inspector(features)


if __name__ == "__main__":
    main()