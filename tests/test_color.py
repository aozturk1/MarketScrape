"""Skipping black cars, by the color on the post."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402
from app.display import limits  # noqa: E402
from app.models import Search, from_engine, parse_form, to_engine  # noqa: E402


@pytest.mark.parametrize("body,color", [
    ("Driven 300 miles\nExterior color: Blue · Interior color: Red\n2 owners", "blue"),
    ("Exterior color: Silver · Interior color:\n", "silver"),
    ("Exterior color: Off_white · Interior color: Red", "off white"),
    ("Exterior color: · Interior color: Black", None),
    ("Driven 300 miles\nAutomatic transmission", None)])
def test_color_on_the_post(body, color):
    assert f.parse_color(body) == color


@pytest.mark.parametrize("color,why", [
    ("black", "black car"), ("white", None), ("grey", None), ("gray", None),
    ("silver", None), ("off white", None), ("charcoal", None),
    ("blue", None), ("red", None), ("orange", None), (None, None)])       # unknown color: keep it
def test_only_black_is_dropped_and_only_when_asked(color, why):
    lst = f.Listing(id="1", url="", title="2018 BMW M3", price=30000, color=color)
    assert f.check(lst, {"skip_black": True}) == why
    assert f.check(lst, {}) is None


class FakePost:
    """A post page whose text is `body`; '' = the post didn't load."""
    def __init__(self, body):
        self.body = body

    def goto(self, *a, **k):
        pass

    def wait_for_selector(self, *a, **k):
        if not self.body:
            raise TimeoutError

    def inner_text(self, sel):
        return self.body

    def close(self):
        pass


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(f, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(f, "THUMB_DIR", tmp_path / "thumbs")
    monkeypatch.setattr(f, "human_pause", lambda *a: None)
    return f.db()


def test_a_post_with_no_color_is_kept(con):
    class Ctx:
        def new_page(self):
            return FakePost("Listed 2 days ago in Mesa, AZ\n")
    car = f.Listing(id="1", url="", price=1, mileage=5000, need_color=True)
    f.fill_details(Ctx(), con, [car])
    assert f.check(car, {"skip_black": True}) is None
    assert con.execute("SELECT color FROM seen").fetchone() == ("?",)     # not opened again next time


def test_color_is_read_once_and_keeps_what_was_saved(con):
    opened = []

    class Ctx:
        def new_page(self):
            opened.append(1)
            return FakePost("Listed 9 weeks ago\nExterior color: Red · Interior color: Black\n")
    con.execute("INSERT INTO seen (id, mileage, listed_at, transmission, description) "
                "VALUES ('1', 5000, '2026-12-20', 'manual', 'one owner')")       # read before colors existed

    def car(need):
        return f.Listing(id="1", url="", need_color=need)
    f.fill_details(Ctx(), con, [car(False)])
    assert not opened                                    # other searches don't reopen old posts
    first, again = car(True), car(True)
    f.fill_details(Ctx(), con, [first])
    f.fill_details(Ctx(), con, [again])
    assert len(opened) == 1 and first.color == again.color == "red"
    assert con.execute("SELECT listed_at, transmission, description FROM seen").fetchone() \
        == ("2026-12-20", "manual", "one owner")


def test_search_keeps_the_color_choice():
    form = {"name": "m3", "group": "4-door", "phrasings": "bmw m3", "include": "m3"}
    on, errs = parse_form({**form, "skip_black": "on"})
    off, _ = parse_form(form)
    assert not errs and on.skip_black and not off.skip_black
    assert to_engine(on)["filters"]["skip_black"] is True and "skip_black" not in to_engine(off)["filters"]
    assert from_engine(to_engine(on)).skip_black
    assert limits(Search(name="x", group="g", phrasings=["x"], include=["x"], skip_black=True)) \
        == "Any price, any miles, no black cars"
