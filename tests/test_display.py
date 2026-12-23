import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.display import clock, limits, nice_name, when  # noqa: E402
from app.models import Search  # noqa: E402


@pytest.mark.parametrize("raw,shown", [("gr-corolla", "GR Corolla"), ("4runner", "4Runner"), ("rav4", "RAV4"),
                                       ("civic-type-r", "Civic Type R"), ("bmw-m2", "BMW M2"), ("Twins", "Twins"),
                                       ("My-Search", "My-Search")])
def test_nice_name(raw, shown):
    assert nice_name(raw) == shown


def test_when():
    now = datetime(2026, 12, 22, 17, 30)
    assert when("2026-12-22T17:11:24", now) == "Today at 5:11 PM"
    assert when("2026-12-21T00:05:00", now) == "Yesterday at 12:05 AM"
    assert when(datetime(2026, 12, 23, 8), now) == "Tomorrow at 8:00 AM"
    assert when("2026-12-02T12:00:00", now) == "Dec 2 at 12:00 PM"
    assert when(None) == ""


def test_clock():
    assert [clock(h) for h in (0, 8, 12, 22, 24)] == ["midnight", "8 AM", "noon", "10 PM", "midnight"]


@pytest.mark.parametrize("kw,text", [
    ({"min_price": 5000, "max_price": 45000, "max_mileage": 79000, "min_year": 2023},
     "$5,000 to $45,000, up to 79,000 miles, 2023 or newer"),
    ({}, "Any price, any miles"),
    ({"max_price": 900, "min_year": 2005, "max_year": 2012}, "Up to $900, any miles, 2005 to 2012")])
def test_limits(kw, text):
    assert limits(Search(name="x", group="g", phrasings=["x"], include=["x"], **kw)) == text
