"""
Tests for the clock-time / date check added to checker.py on Dec 1.
Before this, a briefing could say any time it wanted and still pass.
"""

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from checker import check_briefing  # noqa: E402
from template_briefing import build, ct  # noqa: E402
from test_proposed_method import BASE  # noqa: E402


def first_sentence_briefing(text):
    b = build([BASE])
    b = copy.deepcopy(b)
    b["sections"][0]["sentences"][0]["text"] = text
    return b


def codes(report):
    return [e["code"] for e in report["critical_errors"]]


def test_template_times_pass():
    assert check_briefing([BASE], build([BASE]))["passed"]


def test_wrong_clock_time_caught():
    b = first_sentence_briefing("Latest reading: 95.47 ft at Sun 11/22 3:30 PM CST.")
    assert "unsupported_time" in codes(check_briefing([BASE], b))


def test_wrong_date_caught():
    b = first_sentence_briefing("Latest reading: 95.47 ft at Mon 11/23 11:30 AM CST.")
    assert "unsupported_date" in codes(check_briefing([BASE], b))


def test_other_formats_of_right_time_pass():
    # an LLM won't always copy the exact format
    for text in ("As of 11:30 a.m. on 11/22 the river was at 95.47 ft.",
                 "At 11:30AM CST (11/22) the river stood at 95.47 ft."):
        b = first_sentence_briefing(text)
        assert not [c for c in codes(check_briefing([BASE], b)) if "unsupported" in c], text


def test_utc_time_written_as_central_caught():
    # 17:30Z is 11:30 AM CST. Writing the UTC clock as if local is a classic mistake
    b = first_sentence_briefing("Latest reading: 95.47 ft at 5:30 PM CST on 11/22.")
    assert "unsupported_time" in codes(check_briefing([BASE], b))


def test_ct_has_no_leading_zeros():
    assert ct("2026-12-01T12:00:00Z") == "Tue 12/1 6:00 AM CST"
    assert ct("2019-01-03T06:00:00Z") == "Thu 1/3 12:00 AM CST"