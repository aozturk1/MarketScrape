"""Price labels: real Facebook cars from January 1, 2027 and what the Carfax prices said about them."""
import pytest

from app.market import judge
from fbm_scraper import Listing


def label(title, price, miles, color=None, year=None):
    j = judge(Listing("1", "u", title=title, price=price, mileage=miles, color=color,
                      year=year or int(title[:4])))
    return j and j.label


@pytest.mark.parametrize("title,price,miles,color,want", [
    ("2024 Honda civic type r Hatchback Sedan 4D", 44700, 28100, "blue", "Fair price"),
    ("2023 Honda civic type r fwd", 47588, 16048, "blue", "Overpriced"),
    ("2025 Honda civic type-r", 41000, 20000, "red", "Good deal"),
    ("2025 Acura integra type s", 42200, 9844, None, "Good deal"),
    ("2025 Toyota gr corolla Premium Hatchback 4D", 42995, 17000, "red", "Overpriced"),
    ("2025 Toyota GR Corolla Premium Plus AWD", 39999, 23581, None, "Fair price"),
])
def test_price_is_compared_with_cars_of_the_same_year_trim_and_miles(title, price, miles, color, want):
    assert label(title, price, miles, color) == want


def test_cheap_car_with_a_carfax_accident_record_is_a_warning_not_a_good_deal():
    title = "2025 Honda civic type r hatchback sedan 4d"
    assert label(title, 39794, 32710, "blue") == "Check history"
    assert label(title, 39794, 32710, None) == "Check history"       # color unknown: still the same car
    assert label(title, 39794, 32710, "red") == "Good deal"          # another color is another car


def test_price_too_low_to_be_true_is_a_warning():
    assert label("2024 Toyota gr corolla", 24000, 27000, "black") == "Check history"


def test_unknown_trim_is_only_called_out_when_every_trim_agrees():
    assert label("2024 Toyota gr corolla", 37900, 15968) == "Fair price"      # high for a Core, not a Circuit
    assert label("2024 Toyota gr corolla", 46000, 15968) == "Overpriced"
    assert judge(Listing("1", "u", title="2024 Toyota gr corolla", price=37900, year=2024, mileage=15968)).typical[0] \
        < judge(Listing("1", "u", title="2024 Toyota gr corolla", price=37900, year=2024, mileage=15968)).typical[1]


@pytest.mark.parametrize("title,price,miles", [
    ("2025 Honda civic type r", None, 100), ("2025 Honda civic type r", 45000, None),
    ("2019 Honda civic type r", 35000, 30000), ("2023 Toyota GR Corolla Morizo Edition", 50000, 500),
    ("2024 Toyota corolla LE", 18000, 30000), ("2001 Acura integra type s", 20000, 90000),
])
def test_no_label_without_matching_prices(title, price, miles):
    assert label(title, price, miles) is None
