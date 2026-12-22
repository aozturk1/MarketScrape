import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.models import Search, from_engine, parse_form, to_engine, validate  # noqa: E402

GRC = {"name": "gr-corolla", "group": "4-door", "query": "toyota gr corolla",
       "queries": ["toyota gr corolla", "gr corolla", "corolla gr"], "fetch_mileage": True, "max_scrolls": 25,
       "url_params": {"minPrice": 5000, "maxPrice": 45000},
       "filters": {"min_price": 5000, "max_price": 45000, "max_mileage": 79000, "include_any": ["gr corolla"]}}


def test_round_trip_engine_dict():
    s = from_engine(GRC)
    assert s.phrasings == ["toyota gr corolla", "gr corolla", "corolla gr"]
    assert (s.min_price, s.max_price, s.max_mileage, s.include) == (5000, 45000, 79000, ["gr corolla"])
    e = to_engine(s)
    assert e["query"] == "toyota gr corolla" and e["queries"] == GRC["queries"]
    assert e["url_params"] == {"minPrice": 5000, "maxPrice": 45000}
    assert e["filters"]["max_mileage"] == 79000 and e["filters"]["include_any"] == ["gr corolla"]


def test_single_query_search_round_trip():
    s = from_engine({"name": "m3", "group": "4-door", "query": "bmw m3", "url_params": {"minPrice": 5000},
                     "filters": {"include_any": ["m3"], "min_year": 2014, "exclude_any": ["m340"]}})
    assert s.phrasings == ["bmw m3"] and s.max_price is None and s.exclude == ["m340"]
    assert "maxPrice" not in to_engine(s)["url_params"]


def test_validate_rules():
    ok = Search(name="x", group="4-door", phrasings=["a"], include=["a"])
    assert validate(ok) == []
    bad = Search(name="", group="", phrasings=[], include=[], min_price=500, max_price=100,
                 min_year=2020, max_year=2010, max_mileage=-1)
    errs = validate(bad)
    for msg in ("Name is required", "Group is required", "Add at least one search wording",
                "Add at least one model word", "Max price must be above min price",
                "Year from must not be after year to", "Max miles can't be negative"):
        assert msg in errs, msg


def test_parse_form_handles_junk_without_raising():
    s, errs = parse_form({"name": "t", "group": "4-door", "phrasings": "a\n\n b \n", "include": "a, b",
                          "min_price": "abc", "max_price": "", "max_mileage": "79,000", "min_year": "",
                          "max_year": "", "exclude": "", "sources": "facebook"})
    assert s.phrasings == ["a", "b"] and s.include == ["a", "b"] and s.max_mileage == 79000
    assert "Min price must be a whole number" in errs


def test_parse_form_unicode_digits_do_not_raise():
    s, errs = parse_form({"name": "t", "group": "g", "phrasings": "a", "include": "a", "min_price": "²"})
    assert s.min_price is None and "Min price must be a whole number" in errs
