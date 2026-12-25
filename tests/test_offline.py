"""Offline tests: parsing, filtering and de-duplication. No Facebook access, runs in ~1s.

    python -m pytest tests -q

Most cases are real titles/descriptions from Arizona listings, and several pin bugs that
were found and fixed (noted inline) so they can't come back unnoticed.
"""
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402


def card(text, **kw):
    lst = f.parse_card("1", "https://www.facebook.com/marketplace/item/1/", text)
    for k, v in kw.items():
        setattr(lst, k, v)
    return lst


# ------------------------------------------------------------ card parsing ----

def test_card_basic_fields():
    l = card("$25,000\n2019 BMW 3 series 330i Sedan 4D\nMesa, AZ\n40K miles")
    assert (l.price, l.title, l.location, l.year, l.mileage) == (
        25000, "2019 BMW 3 series 330i Sedan 4D", "Mesa, AZ", 2019, 40000)


def test_card_price_drop_glued_prices():
    # FB renders a price drop as "$17,000$20,000" on one line
    l = card("$17,000$20,000\n2019 BMW 3 series 330i Sedan 4D\nTucson, AZ")
    assert (l.price, l.original_price) == (17000, 20000)


def test_card_flags_just_listed_and_sold():
    l = card("Just listed\n$12,500\n2015 Toyota corolla LE Sedan 4D\nPhoenix, AZ")
    assert l.price == 12500 and "just listed" in l.flags
    assert "sold" in card("Sold\n$9,000\n2016 Honda civic\nMesa, AZ").flags


@pytest.mark.parametrize("title,miles", [
    ("2020 Toyota corolla se 🤘 69070 miles", 69070),
    ("2023 Toyota Corolla SE | 83K Miles | Clean", 83000),
    ("2017 BMW m2 *only 52k miles*", 52000),
    ("2024 Toyota gr corolla premium awd - 4k mile", 4000),   # singular "mile" (was missed)
    ("2025 Nissan z nismo 🤘 57 miles", 57),                    # small numbers (were dropped)
    ("2021 Toyota Camry XSE Sedan 4D – Leather", None),
])
def test_mileage_from_title(title, miles):
    assert card(f"$10,000\n{title}\nPhoenix, AZ").mileage == miles


# ----------------------------------------------- mileage from description ----

@pytest.mark.parametrize("desc,miles", [
    # the user's own examples
    ("Runs great, 118k miles, clean interior", 118000),
    ("Selling my 2007 Lexus IS 250 AWD with a clean title and 200,704 miles.", 200704),
    ("2009 Lexus IS 250 V6 with a clean title and 203,966 miles. This car ha", 203966),
    ("2011 BMW 328i E92 LCI – 6-Speed Manual Selling my Clean Title, 150k mi", 150000),
    ("only 99k miles!!", 99000),
    ("2018 BMW 330i Mileage - 132,xxx clean title majority are highway miles", 132000),
    ("Miles: 87,500", 87500),
    ("Odometer: 98k", 98000),
    # odometer reading after a service note in the same sentence block
    ("New tires 5k miles ago, 140k miles total", 140000),
    # "new" AFTER the number must not cancel it (was a bug)
    ("99k miles Brand new brakes and rotors", 99000),
    # "ago" inside another word must not cancel it (word-boundary bug)
    ("85k miles Chicago car", 85000),
    # not the car's total
    ("oil changed every 5,000 miles", None),
    ("transmission replaced at 100k miles", None),
    ("tires have 10k miles left", None),
    ("10k miles left on warranty", None),
    ("great car no issues", None),
    ("", None),
])
def test_mileage_from_description(desc, miles):
    assert f.mileage_from_description(desc) == miles


# ------------------------------------------------------------- post age ----

@pytest.mark.parametrize("text,days", [
    ("Listed 45 weeks ago in Somerton, AZ", 315),
    ("Listed about an hour ago in Phoenix, AZ", 0),
    ("Listed 3 days ago in Mesa", 3),
    ("Listed yesterday in Tempe", 1),
    ("Listed a week ago in Gilbert", 7),
    ("Listed over a year ago in X", 365),
    ("Listed 2 months ago in Y", 60),
    ("no date here", None),
])
def test_listed_days(text, days):
    assert f.parse_listed_days(text) == days


# ---------------------------------------------------------- model matching ----

@pytest.mark.parametrize("title,word,hit", [
    ("2018 bmw m2", "m2", True),
    ("2021 bmw 2 series m235i xdrive", "m2", False),      # M235i was shown as an M2 (bug)
    ("2018 bmw 2 series m240i coupe", "m2", False),
    ("2020 bmw 3 series m340i", "m3", False),
    ("2021 bmw 3 series m340i", "340i", False),
    ("2017 bmw 3 series 340i", "340i", True),
    ("2023 toyota gr corolla core", "gr corolla", True),
    ("2023 toyota corolla cross le", "corolla", True),
    ("85k miles chicago car", "ago", False),
])
def test_whole_word_matching(title, word, hit):
    assert f.has_word(title, word) is hit


# ------------------------------------------------------------- filtering ----

BASE = {"min_price": 5000, "max_price": 45000, "max_mileage": 79000, "require_mileage": True,
        "max_age_days": 84, "include_any": ["gr corolla"], "exclude_any": []}


@pytest.mark.parametrize("kw,reason", [
    ({}, None),
    ({"price": 46000}, "price too high"),
    ({"price": 4000}, "price too low"),
    ({"mileage": 80000}, "too many miles"),
    ({"mileage": None}, "no mileage"),
    ({"listed_days": 85}, "post too old"),
    ({"listed_days": None}, None),           # unknown post age is kept
])
def test_check_rules(kw, reason):
    l = card("$30,000\n2024 Toyota gr corolla premium\nPhoenix, AZ", mileage=20000, listed_days=10)
    for k, v in kw.items():
        setattr(l, k, v)
    assert f.check(l, BASE) == reason


def test_first_pass_does_not_require_mileage():
    # mileage is usually only known after opening the post; requiring it on the first pass
    # dropped nearly every car (bug)
    l = card("$30,000\n2024 Toyota gr corolla premium\nPhoenix, AZ")
    assert f.check(l, {**BASE, "require_mileage": False}) is None


def test_exclude_words_also_checked_in_description():
    l = card("$30,000\n2024 Toyota gr corolla\nPhoenix, AZ", mileage=20000, listed_days=5,
             description="Restored salvage title, minor damage")
    assert f.check(l, {**BASE, "exclude_any": ["salvage"]}) == "excluded: salvage"


def test_general_and_search_excludes_combine():
    # a search's own exclude list used to replace the general one (bug)
    merged = f.merge_filters({"exclude_any": ["for parts"]}, {"exclude_any": ["330e"]})
    assert merged["exclude_any"] == ["for parts", "330e"]


def test_year_window():
    f330 = {"min_year": 2016, "max_year": 2018, "include_any": ["330i"]}
    assert f.check(card("$15,000\n2017 BMW 3 series 330i\nMesa, AZ"), f330) is None
    assert f.check(card("$15,000\n2020 BMW 3 series 330i\nMesa, AZ"), f330) == "too new"
    assert f.check(card("$15,000\n2012 BMW 3 series 330i\nMesa, AZ"), f330) == "too old"


def test_out_of_state_dropped():
    l = card("$30,000\n2024 Toyota gr corolla\nLas Vegas, NV", mileage=1, listed_days=1)
    assert f.check(l, {**BASE, "allowed_states": ["AZ"]}) == "out of state"


def test_allowed_cities():
    flt = {"allowed_cities": ["Phoenix", "Mesa"]}
    assert f.check(card("$30\nSnow jacket\nMesa, AZ"), flt) is None
    assert f.check(card("$30\nSnow jacket\nFlagstaff, AZ"), flt) == "too far"
    assert f.check(card("$30\nSnow jacket"), flt) == "no location"


@pytest.mark.parametrize("title,desc,sizes", [
    ("Ski/Snowboard jacket Triple Nickle 555 Y2K vintage size medium (fits large)", "", {"M", "L"}),
    ("Mens Arctix Winter Coat Size L New with Tags", "", {"L"}),
    ("Men's quilted reversible jacket. Size M/L", "", {"M", "L"}),
    ("Salomon red ski jacket Medium", "", {"M"}),
    ("Burton jacket L", "", {"L"}),
    ("North Face x-large", "", {"XL"}),             # XL never also counts as L
    ("Burton L/XL", "", {"L", "XL"}),
    ("Snow pants", "Color White size small", {"S"}),
    ("Burton Snowboarding Jacket", "Only worn a few times.", set()),
    ("Medicine Hat parka", "", set()),               # "med" inside a word isn't a size
])
def test_find_sizes(title, desc, sizes):
    assert f.find_sizes(title, desc) == sizes


def test_allowed_sizes():
    flt = {"allowed_sizes": ["M", "L"]}
    assert f.check(card("$30\nSnow jacket size L\nMesa, AZ"), flt) is None
    assert f.check(card("$30\nSnow jacket XL\nMesa, AZ"), flt) == "wrong size"
    assert f.check(card("$30\nSnow jacket\nMesa, AZ"), flt) == "no size"
    # before the post is opened, a missing size isn't a reason to drop it yet
    assert f.check(card("$30\nSnow jacket\nMesa, AZ"), {**flt, "require_size": False}) is None
    assert f.check(card("$30\nSnow jacket\nMesa, AZ", description="Men's Regular Size M"), flt) is None


# ------------------------------------------------------------ duplicates ----

def L(i, title, price, miles, **kw):
    return f.Listing(id=i, url="u", title=title, price=price, mileage=miles, year=2024,
                     search="gr-corolla", image="x", **kw)


def test_dedupe_same_title_and_miles_keeps_cheapest():
    out = f.dedupe([L("1", "2024 Toyota corolla hybrid SE", 18999, 39000),
                    L("2", "2024 Toyota corolla hybrid SE", 17999, 39000)])
    assert len(out) == 1 and out[0].price == 17999 and "posted 2×" in out[0].flags


def test_dedupe_reworded_title_same_miles_and_price():
    out = f.dedupe([L("1", "2024 Toyota corolla LE Sedan 4D", 19995, 52000),
                    L("2", "2024 Toyota corolla 4 cilindros", 19995, 52000)])
    assert len(out) == 1


def test_dedupe_counts_across_passes():
    out = f.dedupe([L("1", "2024 Toyota corolla LE Sedan 4D", 19995, 52000),
                    L("2", "2024 Toyota corolla 4 cilindros", 19995, 52000),
                    L("3", "2024 Toyota corolla LE Sedan 4D", 20995, 52000)])
    assert len(out) == 1 and out[0].flags.count("posted 3×") == 1


def test_dedupe_keeps_different_cars():
    assert len(f.dedupe([L("1", "2024 Toyota corolla", 19995, 52000),
                         L("2", "2024 Toyota corolla", 19995, 50000)])) == 2


# ----------------------------------------------------------- search URLs ----

def test_build_url_sorted_and_unsorted():
    s = {"query": "toyota gr corolla", "url_params": {"minPrice": 5000, "maxPrice": 45000}}
    assert "sortBy=creation_time_descend" in f.build_url(s, "phoenix")
    assert "sortBy" not in f.build_url(s, "tucson", newest_first=False)
    assert "/marketplace/107818412580173/search?" in f.build_url(s, "107818412580173")


# ---------------------------------------------------- config invariants ----

CFG = tomllib.loads((ROOT / "config.example.toml").read_text())


def test_every_search_has_a_model_filter_and_caps():
    for s in CFG["search"]:
        fl = s["filters"]
        assert fl.get("include_any"), s["name"]
        if s.get("group") in ("Van", "Overland"):                   # their own rules: <149k mi, <=$15k
            assert fl.get("max_mileage") == 149000 and fl.get("max_price") == 15000
            continue
        assert fl.get("max_mileage") == 79000, s["name"]            # "do all cars 79k max miles"
        if s.get("group") == "4-door":                              # "starting price 10k and 50k max"
            assert (fl.get("min_price"), fl.get("max_price")) == (10000, 50000), s["name"]
            continue
        if s.get("group") == "2-door":                              # "price for 2 doors up to 59k"
            assert fl.get("max_price") == 59000, s["name"]
            continue
        assert fl.get("max_price", 0) <= 45000, s["name"]           # "max cap everything at 45k"


def test_4_door_words_pick_the_right_cars():
    own = {s["name"]: s["filters"] for s in CFG["search"] if s.get("group") == "4-door"}

    def ok(search, title):
        lst = f.parse_card("1", "", f"$30,000\n{title}\nPhoenix, AZ", "")
        lst.mileage = 50000
        return f.check(lst, own[search]) is None

    assert ok("golf-r", "2018 Volkswagen golf r 4Motion") and not ok("golf-r", "2018 Volkswagen golf R-Line")
    assert not ok("golf-r", "2018 Volkswagen golf GTI")
    assert ok("focus-rs", "2017 Ford focus RS") and not ok("focus-rs", "2017 Ford focus ST")
    assert ok("bmw-m3", "2018 BMW m3 Sedan 4D") and not ok("bmw-m3", "2011 BMW m3 Coupe 2D")
    assert not ok("bmw-m3", "2018 BMW m340i")
    assert ok("BMW 340i", "2018 BMW 3 series 340i Sedan 4D") and not ok("BMW 340i", "2018 BMW 330i")


def test_url_price_matches_filter_price():
    # FB only returns cars under the URL's maxPrice, so it must agree with the filter
    for s in CFG["search"]:
        assert s["url_params"].get("maxPrice") == s["filters"].get("max_price"), s["name"]


def test_default_group_is_4_door():
    assert CFG["default_groups"] == ["4-door"]


def test_no_general_word_filters():
    # user: "only filter by money, miles and make/model"
    assert CFG["filters"]["exclude_any"] == []


def test_dedupe_exact_miles_is_the_same_car():
    def car(i, year, title, price, miles):
        l = L(i, f"{year} {title}", price, miles)
        l.year = year
        return l

    golf = [car("1", 2024, "Volkswagen golf R Hatchback 4D", 41596, 27314),
            car("2", 2024, "523665818157652 volkswagen golf r Hatchback Sedan 4D", 40399, 27314),
            car("3", 2024, "Volkswagen golf r 2.0t 4motion hatchback", 40484, 27314),
            car("4", 2024, "Volkswagen golf r 2.0T", 40997, 27314)]
    golf[1].is_new = True
    out = f.dedupe(golf)
    assert len(out) == 1 and out[0].price == 40399 and "posted 4×" in out[0].flags
    assert not out[0].is_new                                     # a repost is not a new car
    # one seller typed the wrong year
    assert len(f.dedupe([car("1", 2024, "BMW 330i Sedan 4D", 32900, 30161), car("2", 2023, "BMW 330i", 32900, 30161)])) == 1
    # round miles are guesses, and new cars all have a few hundred: not enough on their own
    assert len(f.dedupe([car("1", 2018, "BMW M3", 36900, 55000), car("2", 2018, "BMW m3 executive", 47988, 55000)])) == 2
    assert len(f.dedupe([car("1", 2026, "Honda civic type r", 49145, 312), car("2", 2026, "Honda civic type r Sedan", 52000, 312)])) == 2
    # same miles by chance: another year and another price
    assert len(f.dedupe([car("1", 2016, "BMW M3", 36900, 55123), car("2", 2018, "BMW M3 Sedan", 47988, 55123)])) == 2


def test_dedupe_equal_prices_keep_the_most_recent_post():
    out = f.dedupe([L("old", "2024 Volkswagen golf r", 40399, 27314, listed_days=8),
                    L("recent", "2024 Volkswagen golf R 4D", 40399, 27314, listed_days=1),
                    L("dearer", "2024 Volkswagen golf r 2.0T", 41000, 27314, listed_days=0)])
    assert [l.id for l in out] == ["recent"]
