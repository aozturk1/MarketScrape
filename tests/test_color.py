"""Skipping black, white, gray and silver cars: the post's own color first, then the first photo."""
import struct
import sys
import zlib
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
    ("black", "boring color"), ("white", "boring color"), ("grey", "boring color"), ("gray", "boring color"),
    ("silver", "boring color"), ("off white", "boring color"), ("charcoal", "boring color"),
    ("blue", None), ("red", None), ("orange", None), (None, None)])       # unknown color: keep it
def test_boring_colors_are_dropped_only_when_asked(color, why):
    lst = f.Listing(id="1", url="", title="2018 BMW M3", price=30000, color=color)
    assert f.check(lst, {"colorful_only": True}) == why
    assert f.check(lst, {}) is None


def png(rgb) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes(rgb) * 20) * 20
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 20, 20, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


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


def test_a_photo_decides_when_the_post_has_no_color(con):
    sync_api = pytest.importorskip("playwright.sync_api")
    f.THUMB_DIR.mkdir()
    photos = {"white": (240, 240, 242), "gray": (110, 112, 115), "black": (20, 20, 22),
              "blue": (30, 110, 230), "red": (200, 20, 30)}
    for name, rgb in photos.items():
        (f.THUMB_DIR / f"{name}.jpg").write_bytes(png(rgb))
    cars = [f.Listing(id=n, url="", mileage=5000, image="x", need_color=True) for n in photos]
    cars.append(f.Listing(id="no-photo", url="", mileage=5000, need_color=True))
    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        real = browser.new_context()

        class Ctx:
            made = 0

            def new_page(self):
                Ctx.made += 1
                return FakePost("Listed 2 days ago in Mesa, AZ\n") if Ctx.made <= 4 else real.new_page()
        f.fill_details(Ctx(), con, cars)
        browser.close()
    for c in cars:
        c.price = 1
    dropped = {c.id for c in cars if f.check(c, {"colorful_only": True}) == "boring color"}
    assert dropped == {"white", "gray", "black"}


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
    on, errs = parse_form({**form, "colorful_only": "on"})
    off, _ = parse_form(form)
    assert not errs and on.colorful_only and not off.colorful_only
    assert to_engine(on)["filters"]["colorful_only"] is True and "colorful_only" not in to_engine(off)["filters"]
    assert from_engine(to_engine(on)).colorful_only
    assert limits(Search(name="x", group="g", phrasings=["x"], include=["x"], colorful_only=True)) \
        == "Any price, any miles, no black, white, gray or silver"
