# AI use log

Our proposal said we'd keep track of what AI generated, how we checked it, and what got fixed. This is that list. Tools used: Claude (data pipeline and baseline) and Gemini (proposed LLM generator, checker, and Streamlit prototype).

"AI's own tests" means tests the AI ran on sample data before handing code over. "Our check" means what we ran or looked at ourselves on real data.

## archiver.py + .github/workflows/archive.yml (Nov 21)
- **What it made:** script that saves each new NWS forecast for TODA1 and TCLA1, and an hourly GitHub Actions workflow that runs it.
- **AI's own tests:** fake API returning our saved TODA1 response. Checked new forecast saved, repeat skipped, one gauge failing doesn't stop the other, saved file is byte-identical to the response.
- **Our check:** ran it locally twice, then ran the workflow by hand on GitHub (passed). By Nov 24 it had saved forecasts for Nov 22, 23 and 24 on its own.
- **Corrections:** first version saved a TCLA1 file named `0001-01-01T00-00-00Z`. NWS sends that year-1 date when a gauge has no forecast, and the code treated it as a real issue time. Fixed to skip it. We found this on our first local run.

## fetch_usgs.py + normalize.py (Nov 24)
- **What it made:** USGS fetcher (last N days or a date range) and the script that turns all raw NWS/USGS files into one table, `data/clean/records.csv`.
- **AI's own tests:** our real TODA1 file plus an edited second snapshot and a made-up USGS sample (the USGS API wasn't reachable from Claude's sandbox). Checked IDs are unique, kcfs converts to cfs, -9999 becomes empty, repeated observations are kept once.
- **Our check:** ran on real data (15,100 records). Compared stage at one time across sources: TODA1 (NWS) and USGS-02465005 both read 95.72 ft, which confirms they're the same gauge.
- **Corrections:** the AI's tests caught empty placeholder rows keeping the raw `kcfs` / `ft^3/s` unit instead of `cfs`. Fixed before we got it.

## features.py + gauges.py (Nov 24)
- **What it made:** builds the facts for a briefing at any "as of" time (latest reading, trend, flood category, forecast, NWS/USGS cross-check, flags). Flood stages and thresholds live in gauges.py.
- **AI's own tests:** replayed five times from our TODA1 data, including an injected 1.2 ft NWS/USGS disagreement. Each case raised the expected flags.
- **Our check:** replayed Nov 22 18:00Z and confirmed it used the forecast issued that morning (14:29Z), not a later one.
- **Corrections:**
  - AI's own tests caught normal ~1 hr publishing delay being counted as missing readings.
  - Looking at our Nov 22 replay, the latest reading was 18:00Z with age 0, but NWS didn't publish it until ~18:54Z, so the replay was using data nobody had yet. Fixed to only use readings once published. This changed that replay's trend from "rising" to "steady". After the fix, a Nov 21 19:45Z replay picked 95.62 ft at 18:30Z, which matches what the live NWS gauge page showed us at that time.

## template_briefing.py + tests/test_template.py (Nov 24)
- **What it made:** the template baseline (fixed sentences filled from a features file) and 7 unit tests.
- **AI's own tests:** the 7 tests (numbers only come from the features, falling forecast isn't called a "crest", flags show as warnings, Northport never gets a flood category, numeric sentences have record IDs, Central time is right).
- **Our check:** `py -m pytest` (7 passed) and read through the Nov 22 briefing against its features file.
- **Corrections:** reworded two clumsy sentences ("That is below action stage, no flooding, 26.38 ft below action stage") and removed a wrong reason given for why Northport can't be compared to other gauges.

## llm_briefing.py + checker.py + app.py + tests/test_proposed_method.py (Dec 1)
- **Tool:** Gemini
- **What it made:** constrained LLM briefing generator (`llm_briefing.py`, supporting OpenAI, Anthropic, Gemini, and local Ollama via `requests`), automatic consistency/citation/flag checker (`checker.py`), Streamlit dual-view comparison prototype (`app.py`), 10 offline unit tests (`tests/test_proposed_method.py`), and `streamlit` added to `requirements.txt`.
- **AI's own tests:** syntax-checked all 4 Python files and ran all 10 unit tests (checker passing on the template baseline and warning flags, catching invented numbers, invalid record IDs, false crests, Northport flood categories, and omitted flags, plus mocked LLM self-repair retry). Also ran `checker.py` on the real Nov 22 `features_2026-11-22T18-00-00Z.json` and `template_2026-11-22T18-00-00Z.json` (PASS: 15/15 numbers supported, 5/5 numeric sentences cited, 1/1 active flags reported, 0 critical errors) and verified an end-to-end mocked LLM save + checker pass.
- **Our check:** uploaded all files to `main` on GitHub and verified repo placement. [Add your local `pytest`, live-API `llm_briefing.py`, and `streamlit run app.py` check results here once run.]
- **Corrections:** [Record any prompt, checker, or UI edits you make after running live LLM tests.]

## scenarios.py (Dec 1)

- **Tool:** Claude
- **What it made:** builds the 30 evaluation scenarios (10 dev, 20 held-out test) in `data/scenarios/`: real replays from our archived forecasts (Nov 22-30), replays of the Feb 2019 and Dec 2018 floods from USGS history, and broken versions with one planted problem each (stale forecast, NWS/USGS conflict, missing readings, delayed USGS readings, no forecast, reading gaps). Flood forecasts are constructed from what the river actually did next (no 2018-19 NWS forecasts were archived), and each scenario's `meta.json` says so.
- **AI's own tests:** ran on our real archived data plus made-up flood curves; all 30 built and every planted problem raised its expected flag. Template briefing on a flood scenario passed the checker.
- **Our check:** ran on real data including USGS history for both floods. All 30 built, every planted problem raised its flag. Checked data completeness around each flood: 961/960 expected readings, longest gap 15 min.
- **Corrections:**
  - First version centered flood scenarios on the crest times from the NWS gauge info. Our real USGS data showed those times are off, so "6 hours after crest" landed while the river was still rising (108 ft). Changed to center on the peak in the actual readings. NWS lists 131.54 ft at 09:30Z for Feb 2019, but USGS hits exactly 131.54 at 15:30Z, which is 6 hours later and looks like a local time labeled as UTC. For Dec 2018, NWS lists 138.78 ft on Dec 28 but USGS peaks at 135.7 ft on Dec 29.
  - Old USGS readings have no real publish time, so the first version treated them as 0 hours old. Changed to assume the ~54 min delay measured on live data.
  - Not an AI error, but logged here: `fetch_usgs.py` on GitHub was accidentally a copy of `normalize.py` from Nov 24 to Dec 1 (a file mix-up on our side). Fixed Dec 1.

## evaluate.py + checker time check + tests/test_checker_times.py (Dec 1)

- **Tool:** Claude
- **What it made:** `evaluate.py`, which runs the template and the LLM on all 30 scenarios, checks both, and writes the results table, a per-scenario results file, and a blinded scoring sheet for the two human scorers (methods hidden as A/B). Also a clock-time/date check in `checker.py` and 6 tests for it in `tests/test_checker_times.py`.
- **AI's own tests:** dry run (fake LLM that returns the template's text) on all 30 real scenarios. A fake LLM with a planted wrong time was caught at `--retries 0` and fixed on the second call at `--retries 1`, with 2 attempts recorded. All 23 tests passed.
- **Our check:** `py -m pytest` (23 passed) and `py evaluate.py --provider dryrun` on all 30 scenarios: every output file written, 378 sentences in the scoring sheet, both methods identical as expected for a dry run. Deleted the dry-run outputs afterward so nobody scores fake briefings.
- **Corrections:**
  - Code review found the checker passed briefings with wrong times, ...
  - The new time check failed 8 of the template's own briefings ...
  - On our machine, a new test caught that `template_briefing.py` hadn't actually been replaced ...
  - First real run: the attempt counter counted network retries (Google 503/429 errors) as LLM attempts, so a single-try briefing showed "2 calls". Found on our dev test run and fixed.
  - Model: gemini-3.8-flash returned 503 (overloaded), gemini-2.5-flash returned 404 (not available), and gemini-3.7-flash returned 503 (overloaded) on the free tier, so we use gemini-3.5-flash-lite.

## Human scoring and manual review (Dec 2-3)

- **Northport caveat review (Jackson, with Claude):** read the Northport section of all 40 LLM test briefings. The LLM never kept the full "can't be compared" warning (0/40) and dropped the whole caveat in 6/20 and 9/20 runs. Details in `data/eval/northport_caveat.md`.
- **Sentence scoring (Alex and Nolan):** both scored all 355 test sentences blind (without the method key). Agreed on 353/355 (99.4%, Cohen's kappa 0.66). Both caught two LLM errors the automatic checker missed (test03, test04: said the forecast didn't expect a rise when it did). Disagreed on test16/test17 (LLM added "receding"/"remaining within this range", which isn't in the data); resolved by discussion as [N].
- **Model change:** gemini-3.7-flash returned constant 503 errors on Dec 2, so final runs use gemini-3.5-flash-lite.