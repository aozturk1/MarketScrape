#!/usr/bin/env python3
"""
Facebook Marketplace scraper with local filtering.

FB's own filters (mileage, year, price, radius) are unreliable, so this pulls
the raw search results in a logged-out browser and filters them here.

Usage:
    python fbm_scraper.py                  # run the default groups in config.toml
    python fbm_scraper.py --search camry   # run just one search by name
    python fbm_scraper.py --new-only       # report only listings not seen on a previous run
    python fbm_scraper.py --show           # watch the browser (runs hidden by default)
"""
from __future__ import annotations

import argparse
import base64
import csv
import html
import json
import random
import re
import sqlite3
import sys
import time
import tomllib
from collections import Counter
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent
PROFILE_DIR = ROOT / "fb_profile"      # persistent browser profile (keeps you logged in)
DB_PATH = ROOT / "seen.db"
OUT_DIR = ROOT / "output"
THUMB_DIR = OUT_DIR / "thumbs"         # one saved photo per kept listing

# Optional progress callback (stage, done, total) set by the app; the CLI leaves it None.
PROGRESS = None


def config_path() -> Path:
    """Your own config.toml, or the example that ships with the project until you make one."""
    own = ROOT / "config.toml"
    return own if own.exists() else ROOT / "config.example.toml"


def report(stage: str, done: int, total: int) -> None:
    if PROGRESS is None:
        return
    try:
        PROGRESS(stage, done, total)
    except Exception:
        pass                                 # progress display must never break a run

# ---------------------------------------------------------------- parsing ----

PRICE_RE = re.compile(r"^(?:US)?\$\s?([\d,]+)$|^Free$", re.I)
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")
MILES_RE = re.compile(r"([\d.,]+)\s*(k)?\s*(miles|mile|mi|km)\b", re.I)
LOCATION_RE = re.compile(r"^[A-Za-z .'\-]+,\s*[A-Z]{2}$")
ITEM_ID_RE = re.compile(r"/marketplace/item/(\d+)")
MAKES = ("BMW", "Toyota", "Nissan", "Lexus", "Honda", "Chevrolet")   # results-page filter buttons
LISTED_RE = re.compile(
    r"Listed\s+(?:(yesterday|today|just now)|(?:about\s+|over\s+)?(a|an|\d+)\s+"
    r"(minute|hour|day|week|month|year)s?\s+ago)", re.I)
UNIT_DAYS = {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}
# mileage written in a seller's description
NUM = r"(\d{1,3}(?:,\d{3}|,x{3})+|\d+(?:\.\d+)?x*)"          # 203,966 / 132,xxx / 118 / 118.5
LABELED_MILES_RE = re.compile(r"\b(?:mileage|miles|odometer|odo)\s*(?:is|of|at|:|-|–|—)?\s*" + NUM +
                              r"\s*(k\b)?", re.I)             # "Mileage - 132,xxx", "Odometer: 98k"
DESC_MILES_RE = re.compile(NUM + r"\s*(k)?\s*(?:miles|mile|mi)\b", re.I)   # "118k miles", "200,704 miles"
NOT_ODOMETER = re.compile(r"\b(ago|every|since|left|per|range|warranty|interval|replaced|rebuilt|new|"
                          r"fresh|done|service|oil|tires?|engine|trans\w*|swap)\b", re.I)
NOT_AFTER = re.compile(r"\b(ago|left|interval|warranty|since)\b", re.I)
DRIVEN_RE = re.compile(r"Driven\s+([\d,.]+\s*k?)\s*(miles|mi|km)\b", re.I)


@dataclass
class Listing:
    id: str
    url: str
    title: str = ""
    price: int | None = None
    original_price: int | None = None
    year: int | None = None
    mileage: int | None = None
    location: str = ""
    image: str = ""
    search: str = ""
    raw: str = ""
    is_new: bool = False
    listed_days: int | None = None       # how long ago the seller posted it
    transmission: str | None = None      # "manual" / "automatic" from the post's vehicle details
    description: str = ""                # seller's description (exclude words are checked here too)
    color: str | None = None             # exterior color from the post, or "gray" if its photo has no color
    need_color: bool = False             # its search skips boring colors, so look the color up
    flags: list[str] = field(default_factory=list)


def parse_price(s: str) -> int | None:
    m = PRICE_RE.match(s.strip())
    if not m:
        return None
    return 0 if m.group(1) is None else int(m.group(1).replace(",", ""))


def parse_mileage(s: str) -> int | None:
    m = MILES_RE.search(s)
    if not m:
        return None
    num = float(m.group(1).replace(",", ""))
    if m.group(2):                       # "152K miles"
        num *= 1000
    if m.group(3).lower() == "km":
        num *= 0.621371
    return int(round(num))


def parse_card(item_id: str, url: str, text: str, image: str = "") -> Listing:
    """Card text is newline-separated: price(s), title, location, [mileage]."""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    lst = Listing(id=item_id, url=url, image=image, raw=" | ".join(lines))

    prices = []
    rest = []
    for line in lines:
        if line.lower() in ("sold", "pending", "just listed", "partner listing"):
            lst.flags.append(line.lower())
            continue
        # FB sometimes glues "$5,000$4,500" together on price drops
        parts = re.findall(r"\$[\d,]+", line) if re.fullmatch(r"(\$[\d,]+)+", line) else [line]
        p = [parse_price(x) for x in parts]
        if all(v is not None for v in p) and not rest:
            prices.extend(p)
        else:
            rest.append(line)

    if prices:
        lst.price = prices[0]
        if len(prices) > 1:
            lst.original_price = prices[1]

    for line in rest:
        low = line.lower()
        if low in ("sold", "pending", "just listed", "partner listing"):
            lst.flags.append(low)
            continue
        if lst.mileage is None and MILES_RE.search(line) and len(line) < 25:
            lst.mileage = parse_mileage(line)
            continue
        if not lst.location and LOCATION_RE.match(line):
            lst.location = line
            continue
        if not lst.title:
            lst.title = line

    m = YEAR_RE.search(lst.title)
    if m:
        lst.year = int(m.group(1))
    if lst.mileage is None:                  # "2020 Corolla SE 69070 miles" saves a page load
        miles = parse_mileage(lst.title)
        if miles is not None and miles > 0:
            lst.mileage = miles
    return lst


# ---------------------------------------------------------------- filters ----

def has_word(text: str, keyword: str) -> bool:
    """Whole-word match, so "m2" matches "BMW M2 Coupe" but not "M235i" or "M240i"."""
    return re.search(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", text) is not None


# clothing sizes: bigger sizes first so "XL" / "x-large" never count as plain "L" / "large"
SIZE_PATTERNS = [
    ("XXL", r"\b(?:xxx?l|[23]xl|xx-?large|2x|3x)\b"),
    ("XL", r"\b(?:xl|x-?large|extra[- ]large)\b"),
    ("XS", r"\b(?:xs|x-?small|extra[- ]small)\b"),
    ("L", r"\blarge\b|\b(?:size|sz|mens|men's|men)[:\s]+l\b|\b[sm]/l\b|\bl/(?:xl|m)\b"),
    ("M", r"\bmedium\b|\bmed\b|\b(?:size|sz|mens|men's|men)[:\s]+m\b|\b[sm]/m\b|\bm/(?:l|s)\b|\bs/m\b"),
    ("S", r"\bsmall\b|\b(?:size|sz|mens|men's|men)[:\s]+s\b|\bs/m\b"),
]
# a lone capital letter at the end of a title, e.g. "Burton Cargo Pants L"
TITLE_SIZE_RE = re.compile(r"(?:^|\s)(XXL|XL|XS|S|M|L)\s*$")


def find_sizes(title: str, description: str = "") -> set[str]:
    """Sizes the post mentions ("M", "L", "XL", ...) in its title or description."""
    text = f"{title} {description}".lower()
    found = {"L"} if re.search(r"\bl/xl\b", text) else set()   # "L/XL" fits a large
    for size, pat in SIZE_PATTERNS:
        if re.search(pat, text):
            found.add(size)
            if size.startswith("X"):     # so "xl" / "x-large" can't also read as L
                text = re.sub(pat, " ", text)
    m = TITLE_SIZE_RE.search(title.strip())
    if m:
        found.add(m.group(1))
    return found


def merge_filters(general: dict, own: dict) -> dict:
    """A search's filters override the general ones, except exclude_any, which adds to them
    (so "for parts", "salvage" etc. apply everywhere)."""
    merged = {**general, **own}
    merged["exclude_any"] = list(dict.fromkeys(general.get("exclude_any", []) + own.get("exclude_any", [])))
    return merged


BORING = {"black", "white", "gray", "grey", "silver", "charcoal"}


def check(lst: Listing, f: dict) -> str | None:
    """Return a rejection reason, or None if the listing passes."""
    title = lst.title.lower()
    blob = (lst.title + " " + lst.raw + " " + lst.description).lower()

    if f.get("exclude_sold_pending", True) and {"sold", "pending"} & set(lst.flags):
        return "sold/pending"
    if lst.price is None:
        return "no price"
    if lst.price < f.get("min_price", 0):
        return "price too low"
    if "max_price" in f and lst.price > f["max_price"]:
        return "price too high"

    if "min_year" in f or "max_year" in f:
        if lst.year is None:
            if f.get("require_year", True):
                return "no year"
        else:
            if lst.year < f.get("min_year", 0):
                return "too old"
            if lst.year > f.get("max_year", 9999):
                return "too new"

    if "max_mileage" in f or "min_mileage" in f:
        if lst.mileage is None:
            if f.get("require_mileage", False):
                return "no mileage"
        else:
            if lst.mileage > f.get("max_mileage", 10**9):
                return "too many miles"
            if lst.mileage < f.get("min_mileage", 0):
                return "too few miles"

    if f.get("colorful_only") and lst.color and BORING & set(lst.color.split()):
        return "boring color"

    if "max_age_days" in f and lst.listed_days is not None and lst.listed_days > f["max_age_days"]:
        return "post too old"

    inc = [k.lower() for k in f.get("include_any", [])]
    if inc and not any(has_word(title, k) for k in inc):
        return "no include keyword"
    for k in f.get("exclude_any", []):
        if k.lower() in blob:
            return f"excluded: {k}"

    states = [s.upper() for s in f.get("allowed_states", [])]
    if states and lst.location:
        if lst.location.rsplit(",", 1)[-1].strip().upper() not in states:
            return "out of state"
    cities = {c.lower() for c in f.get("allowed_cities", [])}
    if cities:                               # e.g. Phoenix metro only; unknown location = drop
        if not lst.location:
            return "no location"
        if lst.location.split(",")[0].strip().lower() not in cities:
            return "too far"
    wanted = {x.upper() for x in f.get("allowed_sizes", [])}
    if wanted:                               # e.g. ["M", "L"]: drop posts with no/other sizes
        sizes = find_sizes(lst.title, lst.description)
        if not sizes:
            if f.get("require_size", True):  # off until the post's description has been read
                return "no size"
        elif not sizes & wanted:
            return "wrong size"
    return None


# ---------------------------------------------------------------- browser ----

CARD_JS = """
() => {
  const out = {};
  for (const a of document.querySelectorAll('a[href*="/marketplace/item/"]')) {
    const m = a.href.match(/\\/marketplace\\/item\\/(\\d+)/);
    if (!m || out[m[1]]) continue;
    const img = a.querySelector('img');
    out[m[1]] = { id: m[1], text: a.innerText || '', img: img ? img.src : '' };
  }
  return Object.values(out);
}
"""


def build_url(s: dict, location: str, newest_first: bool = True) -> str:
    loc = s.get("location", location)
    if s.get("category") == "vehicles":
        base = f"https://www.facebook.com/marketplace/{loc}/vehicles"
    else:
        base = f"https://www.facebook.com/marketplace/{loc}/search"
    params = {"sortBy": "creation_time_descend"} if newest_first else {}
    params["exact"] = "false"
    if s.get("query"):
        params["query"] = s["query"]
    params.update({k: v for k, v in s.get("url_params", {}).items()})
    return f"{base}?{urlencode(params)}"


def on_topic_share(cards: list[dict], filters: dict) -> float:
    """Share of cards whose text has one of the search's include keywords."""
    inc = [k.lower() for k in filters.get("include_any", [])]
    if not inc or not cards:
        return 1.0
    return sum(any(has_word(c["text"].lower(), k) for k in inc) for c in cards) / len(cards)


def human_pause(lo=1.2, hi=2.8):
    time.sleep(random.uniform(lo, hi))


CARD_SEL = 'a[href*="/marketplace/item/"]'


THIN_PAGE = 30        # a full search page scrolls to ~45-55 cards; a page FB limits never gets
                      # past its first screen (~15-24 cards)


PAGINATION = "CometMarketplaceSearchContentPagination"     # the request FB's page makes when scrolled


LIMIT_WAIT = 60       # quiet seconds after "Rate limit exceeded" before the one retry; the limit
                      # often lifts within a minute or so


def is_limited(ctx) -> bool:
    """True once Facebook has answered "Rate limit exceeded" (cleared for the one retry)."""
    return getattr(ctx, "_fb_limited", False)


def watch_rate_limit(ctx):
    """Notice FB's "Rate limit exceeded" and stop asking. FB's own page retries a refused scroll
    request nonstop (~80 in 10s per tab), so without this every open tab keeps hammering it.
    The limit isn't tied to cookies: a brand-new profile gets it too, so only waiting helps."""
    if hasattr(ctx, "_fb_limited"):
        return
    ctx._fb_limited = False

    def is_scroll(request):
        return "/api/graphql" in request.url and PAGINATION in request.headers.get("x-fb-friendly-name", "")

    def on_response(response):
        if ctx._fb_limited or not is_scroll(response.request):
            return
        try:
            if "Rate limit exceeded" in response.text()[:1000]:
                ctx._fb_limited = True
                print("  Facebook says: rate limit exceeded - stopped scrolling")
        except Exception:
            pass                             # tab closed before the answer was read

    def on_request(route):
        if ctx._fb_limited and is_scroll(route.request):
            route.abort()
        else:
            route.fallback()

    ctx.on("response", on_response)
    ctx.route("**/api/graphql/**", on_request)


def reset_fb_session(ctx):
    """Fresh logged-out visitor: FB tracks heavy use by cookie and by site storage."""
    ctx.clear_cookies()
    tmp = ctx.new_page()
    try:
        ctx.new_cdp_session(tmp).send("Storage.clearDataForOrigin",
                                      {"origin": "https://www.facebook.com", "storageTypes": "all"})
    except Exception:
        pass
    tmp.close()


def scrape_in_batches(ctx, jobs: dict[str, str], max_scrolls: dict[str, int], max_tabs: int = 10,
                      keywords: dict[str, list[str]] | None = None, pause: float = 15):
    """Run scrape_searches over `jobs` a batch at a time, so FB never sees dozens of tabs.
    Pages that come back cut short are redone once at the end. If FB said we're over its rate
    limit, we stop at once, wait quietly first, and stop for good if it refuses again."""
    watch_rate_limit(ctx)
    out, names = {}, list(jobs)
    for i in range(0, len(names), max_tabs):
        if i:
            # a batch that starts right after a heavy one comes back limited, so cool down
            time.sleep(random.uniform(pause, pause * 1.3))
            reset_fb_session(ctx)
        out.update(scrape_searches(ctx, {n: jobs[n] for n in names[i:i + max_tabs]}, max_scrolls, keywords))

    thin = [n for n in names if len(out.get(n, [])) < THIN_PAGE]
    if thin:
        print(f"  redoing {len(thin)} of {len(names)} search pages Facebook cut short: "
              + ", ".join(f"{n.split('@')[0]}={len(out.get(n, []))}" for n in thin[:6]) + (" ..." if len(thin) > 6 else ""))
        if is_limited(ctx):
            time.sleep(random.uniform(LIMIT_WAIT, LIMIT_WAIT * 1.25))
            ctx._fb_limited = False
        else:
            time.sleep(random.uniform(pause * 1.5, pause * 2))
        reset_fb_session(ctx)
        for i in range(0, len(thin), max_tabs):
            if i:
                time.sleep(random.uniform(pause, pause * 1.3))
                reset_fb_session(ctx)
                if is_limited(ctx):
                    break
            again = scrape_searches(ctx, {n: jobs[n] for n in thin[i:i + max_tabs]}, max_scrolls, keywords)
            for n, cards in again.items():          # keep whichever attempt got more
                if len(cards) > len(out.get(n, [])):
                    out[n] = cards
    return out


def scrape_searches(ctx, jobs: dict[str, str], max_scrolls: dict[str, int],
                    keywords: dict[str, list[str]] | None = None) -> dict[str, list[dict]]:
    """Load every search in its own tab at once and scroll them in turns, so the
    waits overlap instead of adding up. Returns the cards found per search."""
    pages = {}
    for name, url in jobs.items():
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="commit")
        except Exception:
            pass
        pages[name] = page

    out, live, counts, stale = {}, {}, {}, {}
    for name, page in pages.items():
        try:
            page.wait_for_selector(CARD_SEL, timeout=20000)
            live[name], counts[name], stale[name] = page, 0, 0
        except Exception:
            print(f"  ! [{name}] no listings appeared (logged out, captcha, or empty search)")
            out[name] = []
            page.close()

    # FB opens a dialog over the results; until it's closed, scrolling loads nothing new
    # The dialog shows up a moment after the cards, so wait for it (tabs load in parallel, so
    # only the first wait is long). Try the fallback selector only if the first one failed:
    # trying both made every tab sit out a 1.5s timeout on the already-closed dialog.
    for page in live.values():
        for sel in ['div[aria-label="Close"]', 'div[role="dialog"] [aria-label="Close"]']:
            try:
                page.locator(sel).first.click(timeout=2500)
                break
            except Exception:
                pass

    def finish(name):
        out[name] = live[name].evaluate(CARD_JS)
        live.pop(name).close()

    # once FB runs out of matches it pads the feed with unrelated cars; stop scrolling a
    # search after two scrolls in a row that brought in nothing matching its models
    seen_ids = {name: {c["id"] for c in page.evaluate(CARD_JS)} for name, page in live.items()}
    off_topic = dict.fromkeys(live, 0)

    i = 0
    while live:
        if is_limited(ctx):                  # scrolling would only be refused: keep the first screens
            for name in list(live):
                finish(name)
            report("searching", len(out), len(pages))
            break
        for page in live.values():
            page.mouse.wheel(0, random.randint(2500, 4000))
        time.sleep(random.uniform(1.0, 1.8))   # one pause covers every tab
        i += 1
        for name in list(live):
            n = live[name].locator(CARD_SEL).count()
            stale[name] = stale[name] + 1 if n == counts[name] else 0
            grew = n != counts[name]
            counts[name] = n
            words = (keywords or {}).get(name)
            if grew and words:
                cards = live[name].evaluate(CARD_JS)
                fresh = [c for c in cards if c["id"] not in seen_ids[name]]
                seen_ids[name].update(c["id"] for c in fresh)
                if fresh:
                    # unsorted feeds sprinkle a few matches into the padding, so judge by share
                    hits = sum(any(has_word(c["text"].lower(), w) for w in words) for c in fresh)
                    off_topic[name] = 0 if hits / len(fresh) >= 0.1 else off_topic[name] + 1
            if stale[name] >= 3 or off_topic[name] >= 2 or i >= max_scrolls[name]:
                finish(name)
        print("  scrolling: " + ", ".join(f"{k} {v}" for k, v in counts.items()), end="\r")
        report("searching", len(out), len(pages))
    print()
    return out


def parse_listed_days(text: str) -> int | None:
    """'Listed 45 weeks ago in Somerton, AZ' -> 315"""
    m = LISTED_RE.search(text)
    if not m:
        return None
    if m.group(1):
        return 1 if m.group(1).lower() == "yesterday" else 0
    n = 1 if m.group(2).lower() in ("a", "an") else int(m.group(2))
    return n * UNIT_DAYS[m.group(3).lower()]


TRANS_RE = re.compile(r"^(manual|automatic) transmission$", re.I | re.M)
DESC_END = ("See more", "See less", "Seller information", "Seller details", "Location is approximate")


def desc_number(num: str, k: str | None) -> int | None:
    n = float(num.replace(",", "").lower().replace("x", "0"))
    if k:
        n *= 1000
    return int(n)


def mileage_from_description(desc: str) -> int | None:
    """The car's mileage from free text: 'Mileage - 132,xxx', '118k miles', '200,704 miles'.
    Skips numbers about parts/service ('new tires 5k miles ago', 'oil every 5,000 miles')."""
    if not desc:
        return None
    m = LABELED_MILES_RE.search(desc)
    if m:
        n = desc_number(m.group(1), m.group(2))
        if 1000 <= n <= 500000:
            return n
    for m in DESC_MILES_RE.finditer(desc):
        n = desc_number(m.group(1), m.group(2))
        # only look at the same phrase: "tires 5k miles ago, 140k miles total" -> 140k
        before = re.split(r"[.,;!?\n]", desc[max(0, m.start() - 30):m.start()])[-1]
        after = re.split(r"[.,;!?\n]", desc[m.end():m.end() + 12])[0]
        # part/service words count before the number ("new tires 5k miles"); after it, only
        # "ago"/"left"-style words do ("99k miles Brand new brakes" is still the odometer)
        if 1000 <= n <= 500000 and not NOT_ODOMETER.search(before) and not NOT_AFTER.search(after):
            return n
    return None


COLOR_RE = re.compile(r"^Exterior color:[ \t]*([a-z][a-z_ ]*)", re.I | re.M)


def parse_color(body: str) -> str | None:
    """'Exterior color: Off_white · Interior color: Red' -> 'off white'; None if left blank."""
    m = COLOR_RE.search(body)
    return m.group(1).replace("_", " ").strip().lower() if m else None


# From real photos: sky reflections give most black and white cars up to 0.31; bright red and blue start at 0.37.
PHOTO_COLORFUL = 0.35
# share of clearly colored pixels in the middle of the photo, where the car is (skips most sky and ground)
PHOTO_COLOR_JS = """async src => {
  const img = new Image(); img.src = src; await img.decode();
  const c = document.createElement("canvas"); c.width = c.height = 100;
  const x = c.getContext("2d"); x.drawImage(img, 0, 0, 100, 100);
  const d = x.getImageData(20, 40, 60, 40).data; let n = 0;
  for (let i = 0; i < d.length; i += 4) {
    const hi = Math.max(d[i], d[i+1], d[i+2]), lo = Math.min(d[i], d[i+1], d[i+2]);
    if (hi >= 70 && (hi - lo) / hi >= 0.5) n++;
  }
  return n / (d.length / 4);
}"""


def colors_from_photos(ctx, listings: list[Listing]):
    """For posts with no color: a first photo with little color in it is a black, white, gray or
    silver car ("gray"). Any other photo leaves it unknown, so the car is kept."""
    save_thumbs(ctx, listings)
    page = ctx.new_page()
    for l in listings:
        try:
            data = base64.b64encode((THUMB_DIR / f"{l.id}.jpg").read_bytes()).decode()
            if page.evaluate(PHOTO_COLOR_JS, "data:image/jpeg;base64," + data) < PHOTO_COLORFUL:
                l.color = "gray"
        except Exception:
            pass                             # no photo, or it couldn't be read
    page.close()


def read_details(page) -> tuple[int | None, int | None, str | None, str, str | None]:
    """(mileage, days since listed, transmission, seller's description, color) from a listing
    page that is already loading."""
    try:
        page.wait_for_selector("text=/Listed/i", timeout=6000)
        body = page.inner_text("body")
    except Exception:
        return None, None, None, "", None    # removed listing or page didn't load
    m = DRIVEN_RE.search(body)
    miles = parse_mileage(f"{m.group(1)} {m.group(2)}") if m else None
    t = TRANS_RE.search(body)                # the "About this vehicle" line, before the description
    # vehicle posts: text under "Seller's description"; general item posts: the lines after
    # "Details / Condition / Used - Good" (some sellers list cars that way)
    desc, start = "", None
    if "Seller's description" in body:
        start = body.split("Seller's description", 1)[1]
    elif "\nDetails\n" in body:
        start = body.split("\nDetails\n", 1)[1]
        if start.startswith("Condition\n"):
            start = start.split("\n", 2)[2] if start.count("\n") >= 2 else ""
    if start is not None:
        lines = []
        for line in start.split("\n"):
            if line.strip() in DESC_END or "Location is approximate" in line:
                break
            lines.append(line.strip())
        desc = " ".join(l for l in lines if l)[:2000]
    return miles, parse_listed_days(body), t.group(1).lower() if t else None, desc, parse_color(body)


NO_MILEAGE = -1                              # cached "looked, wasn't there" so we don't retry
NO_DATE = "?"


def fill_details(ctx, con, listings: list[Listing], tabs: int = 4):
    """Fill in mileage (when the card lacks it) and listing age, using seen.db as a cache.
    Opens `tabs` listing pages at a time; each listing is opened at most once."""
    today = datetime.now().date()
    todo, known = [], set()                  # known = read before, only the color is missing
    for l in listings:
        row = con.execute("SELECT mileage, listed_at, transmission, description, color FROM seen WHERE id=?",
                          (l.id,)).fetchone()
        miles, listed_at, trans, desc, color = row if row else (None, None, None, None, None)
        l.color = None if color == "?" else color
        if l.mileage is None and miles is not None:
            l.mileage = None if miles == NO_MILEAGE else miles
        if listed_at and listed_at != NO_DATE:
            l.listed_days = (today - datetime.fromisoformat(listed_at).date()).days
        if trans is not None:                # "?" = looked, the post didn't say
            l.transmission = None if trans == "?" else trans
            l.description = desc or ""
            if l.mileage is None:
                l.mileage = mileage_from_description(l.description)
        if (l.mileage is None and miles is None) or listed_at is None or trans is None:
            todo.append(l)
        elif l.need_color and color is None:
            todo.append(l)
            known.add(l.id)
    if not todo:
        return

    pages = [ctx.new_page() for _ in range(min(tabs, len(todo)))]
    for start in range(0, len(todo), len(pages)):
        batch = list(zip(pages, todo[start:start + len(pages)]))
        print(f"  reading listings {start + len(batch)}/{len(todo)}", end="\r")
        report("reading posts", start + len(batch), len(todo))
        for page, l in batch:                # start every load, then collect
            try:
                page.goto(l.url, wait_until="commit")
            except Exception:
                pass
        for page, l in batch:
            miles, days, trans, desc, l.color = read_details(page)
            if l.id in known:
                continue
            if l.mileage is None:
                l.mileage = miles
            l.listed_days = days
            l.transmission, l.description = trans, desc
            if l.mileage is None:            # no card/title/"Driven" mileage: try the description
                l.mileage = mileage_from_description(desc)
            listed_at = (today - timedelta(days=days)).isoformat() if days is not None else NO_DATE
            con.execute("INSERT INTO seen (id, mileage, listed_at, transmission, description) "
                        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET mileage=excluded.mileage, "
                        "listed_at=excluded.listed_at, transmission=excluded.transmission, "
                        "description=excluded.description",
                        (l.id, NO_MILEAGE if l.mileage is None else l.mileage, listed_at,
                         trans or "?", desc))
        con.commit()
        human_pause(0.5, 1.5)
    print()
    for page in pages:
        page.close()
    blank = [l for l in todo if l.need_color and not l.color]
    if blank:
        colors_from_photos(ctx, blank)
    for l in todo:
        if l.color or l.need_color:          # "?" = looked, couldn't tell
            con.execute("UPDATE seen SET color=? WHERE id=?", (l.color or "?", l.id))
    con.commit()


def age_text(days: int | None) -> str:
    if days is None:
        return ""
    if days < 1:
        return "listed today"
    if days < 14:
        return f"listed {days}d ago"
    if days < 60:
        return f"listed {days // 7}w ago"
    return f"listed {days // 30}mo ago"


BLOCKED = {"image", "media", "font"}     # never load photos/videos/fonts while scraping


def block_heavy(route):
    if route.request.resource_type in BLOCKED:
        route.abort()
    else:
        route.continue_()


def save_thumbs(ctx, listings: list[Listing]):
    """Download just the card photo for each listing, once, for the results page."""
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    todo = [l for l in listings if l.image and not (THUMB_DIR / f"{l.id}.jpg").exists()]
    for i, l in enumerate(todo, 1):
        print(f"  saving thumbnails {i}/{len(todo)}", end="\r")
        try:
            r = ctx.request.get(l.image, timeout=10000)
            if r.ok:
                (THUMB_DIR / f"{l.id}.jpg").write_bytes(r.body())
        except Exception:
            pass                             # page falls back to the FB link
    if todo:
        print()


def open_browser(p, headless: bool, user_agent: str | None = None):
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE_DIR),
        headless=headless,
        viewport={"width": 1400, "height": 1000},
        locale="en-US",
        user_agent=user_agent,
        args=["--disable-blink-features=AutomationControlled"],
    )
    if headless and user_agent is None:
        # headless Chrome announces itself as "HeadlessChrome"; FB treats that as a bot
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        ua = page.evaluate("navigator.userAgent")
        if "HeadlessChrome" in ua:
            ctx.close()
            return open_browser(p, headless, ua.replace("HeadlessChrome", "Chrome"))
    return ctx


# ---------------------------------------------------------------- storage ----

def db():
    # WAL + a long busy timeout: the app writes settings/runs while a run holds a write
    # transaction in fill_details (rollback journal made those writes fail after 5 s)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS seen (
        id TEXT PRIMARY KEY, first_seen TEXT, last_price INTEGER, title TEXT)""")
    cols = [r[1] for r in con.execute("PRAGMA table_info(seen)")]
    for col, typ in (("mileage", "INTEGER"), ("last_seen", "TEXT"), ("data", "TEXT"), ("listed_at", "TEXT"),
                     ("transmission", "TEXT"), ("description", "TEXT"), ("color", "TEXT")):
        if col not in cols:
            con.execute(f"ALTER TABLE seen ADD COLUMN {col} {typ}")
    # search pages ("camry@tucson") where newest-first sort returned junk; skip it next time
    con.execute("CREATE TABLE IF NOT EXISTS unsorted_jobs (job TEXT PRIMARY KEY)")
    return con


SAVED_FIELDS = ("id", "url", "title", "price", "original_price", "year", "location", "image", "search")


def save_listings(con, listings: list[Listing]):
    """Remember each listing's card so later runs can keep showing it."""
    now = datetime.now().isoformat(timespec="seconds")
    for l in listings:
        con.execute("UPDATE seen SET last_seen=?, data=? WHERE id=?",
                    (now, json.dumps({k: getattr(l, k) for k in SAVED_FIELDS}), l.id))
    con.commit()


def load_earlier(con, search: str, filters: dict, keep_days: int, skip: set[str]) -> list[Listing]:
    """Listings this search matched on earlier runs (within keep_days) that didn't load this time."""
    cutoff = (datetime.now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
    out = []
    for lid, data, mileage, last_seen in con.execute(
            "SELECT id, data, mileage, last_seen FROM seen WHERE data IS NOT NULL AND last_seen >= ?",
            (cutoff,)):
        d = json.loads(data)
        if d.get("search") != search or lid in skip:
            continue
        l = Listing(**d, raw=d.get("title", ""))
        l.mileage = None if mileage in (None, NO_MILEAGE) else mileage
        if check(l, filters) is None:        # re-apply today's config
            seen_at = datetime.fromisoformat(last_seen)
            when = f"{seen_at:%I:%M %p}".lstrip("0") if seen_at.date() == datetime.now().date() \
                else f"{seen_at:%b %d}"
            l.flags.append(f"last seen {when}")
            out.append(l)
    return out


def mark_seen(con, listings: list[Listing]):
    now = datetime.now().isoformat(timespec="seconds")
    for l in listings:
        row = con.execute("SELECT last_price, first_seen FROM seen WHERE id=?", (l.id,)).fetchone()
        if row is None or row[1] is None:
            l.is_new = True
            con.execute("INSERT INTO seen (id, first_seen, last_price, title) VALUES (?,?,?,?) "
                        "ON CONFLICT(id) DO UPDATE SET first_seen=excluded.first_seen, "
                        "last_price=excluded.last_price, title=excluded.title",
                        (l.id, now, l.price, l.title))
        else:
            if row[0] is not None and l.price is not None and l.price < row[0]:
                l.flags.append(f"price drop from ${row[0]:,}")
            con.execute("UPDATE seen SET last_price=? WHERE id=?", (l.price, l.id))
    con.commit()


# ----------------------------------------------------------------- output ----

def dedupe(listings: list[Listing]) -> list[Listing]:
    """Collapse the same car posted several times (dealers repost with new IDs/prices).
    Same year + exact mileage (27,314) = same car, whatever the title or price. Round mileage
    (55,000) is often a guess, so it also needs the same title or price; without mileage, same
    title + price.
    Keeps the cheapest copy; on a tie, one seen on this run, then the most recent post."""
    def by_title(l):
        title = re.sub(r"\W+", " ", l.title.lower()).strip()
        return (l.search, l.year, title, l.mileage) if l.mileage is not None \
            else (l.search, l.year, title, "price", l.price)

    def by_miles_and_price(l):           # same car reposted under a reworded title
        if l.mileage is None:
            return id(l)
        return (l.search, None if exact(l) else l.year, l.mileage, l.price)

    def exact(l):                        # nearly new cars often share a mileage, so they don't count
        return l.mileage is not None and l.mileage >= 1000 and l.mileage % 100 != 0

    def by_exact_miles(l):
        return (l.search, l.year, l.mileage) if exact(l) else id(l)

    for key in (by_title, by_miles_and_price, by_exact_miles):
        listings = _collapse(listings, key)
    return listings


def _collapse(listings: list[Listing], key) -> list[Listing]:
    groups: dict[tuple, list[Listing]] = {}
    for l in listings:
        groups.setdefault(key(l), []).append(l)
    out = []
    for dupes in groups.values():
        best = min(dupes, key=lambda l: (
            l.price if l.price is not None else 10**9,
            any(f.startswith("last seen") for f in l.flags),
            l.listed_days if l.listed_days is not None else 10**6,
            not l.image))
        if len(dupes) > 1:
            def copies(l):               # a listing may already stand for several posts
                return next((int(f[7:-1]) for f in l.flags if f.startswith("posted ")), 1)
            total = sum(copies(d) for d in dupes)
            best.flags = [f for f in best.flags if not f.startswith("posted ")]
            best.flags.append(f"posted {total}×")
            best.is_new = all(d.is_new for d in dupes)
        out.append(best)
    return out


def describe(l: Listing) -> tuple[str, str]:
    """(title, body) for a notification about one listing."""
    miles = f"{l.mileage:,} mi" if l.mileage is not None else "miles ?"
    where = l.location.split(",")[0] or "AZ"
    return (f"${l.price:,} - {l.title[:60]}",
            f"{miles} | {where} | {age_text(l.listed_days) or 'just found'}")


def notify_ntfy(topic: str, title: str, body: str, click: str, tags: str = "car"):
    """Phone push through ntfy.sh (subscribe to the same topic in the ntfy app)."""
    import urllib.request
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data=body.encode("utf-8"), method="POST",
        headers={"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Click": click, "Tags": tags})
    urllib.request.urlopen(req, timeout=15).read()


def notify_windows(title: str, body: str, click: str):
    """Windows pop-up; clicking it opens the listing."""
    from winotify import Notification
    n = Notification(app_id="Marketplace scraper", title=title, msg=body, launch=click)
    n.show()


def send_notifications(cfg: dict, new: list[Listing], page_file: Path):
    """One notification per new listing (or one summary if a run finds a lot)."""
    nc = cfg.get("notify") or {}
    if not new or not nc.get("enabled", False):
        return
    limit = nc.get("max_per_run", 5)
    if len(new) <= limit:
        msgs = [(*describe(l), l.url) for l in sorted(new, key=lambda l: l.price or 0)]
    else:
        cheapest = min(new, key=lambda l: l.price or 10**9)
        msgs = [(f"{len(new)} new listings", f"cheapest: {describe(cheapest)[0]}", page_file.resolve().as_uri())]
    for title, body, click in msgs:
        for name, send in (("phone", lambda: notify_ntfy(nc["ntfy_topic"], title, body, click)),
                           ("windows", lambda: notify_windows(title, body, click))):
            if not nc.get(name, True) or (name == "phone" and not nc.get("ntfy_topic")):
                continue
            try:
                send()
            except Exception as e:           # a failed notification shouldn't fail the run
                print(f"  ! {name} notification failed: {e}")


def write_csv(path: Path, listings: list[Listing]):
    cols = ["is_new", "listed_days", "search", "price", "original_price", "year", "mileage",
            "title", "location", "flags", "url"]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for l in listings:
            d = asdict(l)
            d["flags"] = "; ".join(l.flags)
            w.writerow(d)


def write_html(path: Path, listings: list[Listing], groups: dict[str, str] | None = None):
    def fmt(n, pre="", suf=""):
        return f"{pre}{n:,}{suf}" if n is not None else "—"

    def make_of(l):
        t = l.title.lower()
        return next((m for m in MAKES if m.lower() in t), "Other")

    def thumb(l):
        local = THUMB_DIR / f"{l.id}.jpg"
        return f"{THUMB_DIR.name}/{l.id}.jpg" if local.exists() else l.image

    def category(l):                         # "Coupes", "4-door", ... from config.toml
        return (groups or {}).get(l.search) or make_of(l)

    order = list(dict.fromkeys((groups or {}).values()))
    makes = sorted({category(l) for l in listings},
                   key=lambda m: (m not in order, order.index(m) if m in order else 0, m == "Other", m))
    rows = []
    for i, l in enumerate(listings):
        badges = ('<span class="new">NEW</span>' if l.is_new else "") + "".join(
            f'<span class="flag">{html.escape(f)}</span>' for f in l.flags)
        sizes = find_sizes(l.title, l.description) & {"M", "L"}
        badges += "".join(f'<span class="size">{n}</span>' for k, n in
                          (("M", "MEDIUM"), ("L", "LARGE")) if k in sizes)
        was = f' <s>{fmt(l.original_price, "$")}</s>' if l.original_price else ""
        rows.append(f"""
        <a class="card" href="{html.escape(l.url)}" target="_blank" rel="noopener"
           data-price="{l.price if l.price is not None else ''}" data-miles="{l.mileage if l.mileage is not None else ''}"
           data-year="{l.year or ''}" data-age="{l.listed_days if l.listed_days is not None else ''}" data-order="{i}" data-make="{html.escape(category(l))}">
          <div class="thumb"><img src="{html.escape(thumb(l))}" loading="lazy" referrerpolicy="no-referrer">
            {f'<span class="miles">{l.mileage:,} mi</span>' if l.mileage is not None else ""}</div>
          <div class="body">
            <div class="price">{fmt(l.price, "$")}{was} {badges}</div>
            <div class="title">{html.escape(l.title)}</div>
            <div class="meta">{fmt(l.mileage, suf=" mi")} · {html.escape(l.location or "—")}{" · " + age_text(l.listed_days) if l.listed_days is not None else ""}
              · <em>{html.escape(l.search)}</em></div>
          </div>
        </a>""")

    path.write_text(f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Marketplace results</title><style>
body{{font:14px system-ui,sans-serif;background:#111;color:#eee;margin:20px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}}
.card{{background:#1d1d1d;border-radius:10px;overflow:hidden;color:inherit;text-decoration:none}}
.card:hover{{outline:2px solid #4a8cff}}
.thumb{{position:relative}}
.card img{{width:100%;aspect-ratio:4/3;object-fit:cover;background:#333;display:block}}
.miles{{position:absolute;left:8px;bottom:8px;background:rgba(0,0,0,.75);font-weight:700;
font-size:15px;padding:4px 8px;border-radius:6px}}
.body{{padding:10px}} .price{{font-size:18px;font-weight:700}} s{{color:#888;font-weight:400}}
.title{{margin:4px 0}} .meta{{color:#aaa;font-size:12px}}
.new{{background:#2e7d32;font-size:11px;padding:2px 6px;border-radius:4px;margin-left:6px}}
.size{{background:#1565c0;font-size:11px;font-weight:700;padding:2px 6px;border-radius:4px;margin-left:6px}}
.flag{{background:#8d5a00;font-size:11px;padding:2px 6px;border-radius:4px;margin-left:6px}}
.sort{{margin:0 0 10px}} .sort button{{background:#262626;color:#eee;border:1px solid #444;
border-radius:6px;padding:6px 10px;margin-right:6px;cursor:pointer}} .sort button.on{{border-color:#4a8cff}}
</style></head><body>
<h2>{len(listings)} listings · {datetime.now():%Y-%m-%d %H:%M}</h2>
<div class="sort">Sort:
  <button data-k="order" class="on">New first</button>
  <button data-k="price" data-d="1">Price ↑</button>
  <button data-k="price" data-d="-1">Price ↓</button>
  <button data-k="miles" data-d="1">Miles ↑</button>
  <button data-k="year" data-d="-1">Year ↓</button>
  <button data-k="age" data-d="1">Recently listed</button>
</div>
<div class="sort make">Show:
  <button data-m="" class="on">All</button>
  {''.join(f'<button data-m="{html.escape(m)}">{html.escape(m)}</button>' for m in makes)}
  <span id="count"></span>
</div>
<div class="grid">{''.join(rows)}</div>
<script>
document.querySelectorAll('.make button').forEach(b => b.onclick = () => {{
  let n = 0;
  document.querySelectorAll('.card').forEach(c => {{
    const show = !b.dataset.m || c.dataset.make === b.dataset.m;
    c.style.display = show ? '' : 'none'; n += show;
  }});
  document.getElementById('count').textContent = `${{n}} shown`;
  document.querySelectorAll('.make button').forEach(o => o.classList.toggle('on', o === b));
}});
document.querySelectorAll('.sort:not(.make) button').forEach(b => b.onclick = () => {{
  const k = b.dataset.k, d = +(b.dataset.d || 1), g = document.querySelector('.grid');
  const v = c => c.dataset[k] === '' ? null : +c.dataset[k];
  [...g.children].sort((a, c) => {{
    const x = v(a), y = v(c);
    if (x === null) return y === null ? 0 : 1;   // missing values always last
    if (y === null) return -1;
    return (x - y) * d;
  }}).forEach(c => g.appendChild(c));
  document.querySelectorAll('.sort:not(.make) button').forEach(o => o.classList.toggle('on', o === b));
}});
</script></body></html>""", encoding="utf-8")


# ------------------------------------------------------------------- main ----

def merge_pages(found: dict[str, list[dict]], more: dict[str, list[dict]]):
    """Add cards from another pass to each search page, without duplicates."""
    for page, cards in more.items():
        have = {c["id"] for c in found.get(page, [])}
        found.setdefault(page, []).extend(c for c in cards if c["id"] not in have)


def search_all(ctx, cfg: dict, searches: list[dict], con, verbose: bool = False):
    """Run every search page (model x phrasing x city) and merge the cards per model.
    Returns (cards per model, cards per search page, filters per model). Shared by the
    normal run and the live coverage/consistency checks in tests/."""
    locations = cfg.get("locations") or [cfg.get("location", "phoenix")]
    max_scrolls = cfg.get("max_scrolls", 15)
    filters = {s["name"]: merge_filters(cfg.get("filters", {}), s.get("filters", {})) for s in searches}
    # one tab per search per city, e.g. "camry@tucson"
    # rotate which models load first (one step per day): later batches have come back
    # thinner, so this spreads that out instead of always hitting the same models
    k = datetime.now().toordinal() % len(searches)
    order = searches[k:] + searches[:k]
    # A search can list extra phrasings in `queries`: FB's keyword search misses some posts
    # depending on wording ("gr corolla" found GR Corollas "toyota gr corolla" didn't).
    # Each phrasing is its own page per city ("gr-corolla#1@tucson"); results are merged.
    jobs = {}
    for s in order:
        for qi, q in enumerate(s.get("queries") or [s.get("query")]):
            for loc in locations:
                jobs[f"{s['name']}{'#' + str(qi) if qi else ''}@{loc}"] = ({**s, "query": q}, loc)
    scrolls = {j: s.get("max_scrolls", max_scrolls) for j, (s, _) in jobs.items()}
    unsorted = {r[0] for r in con.execute("SELECT job FROM unsorted_jobs")}
    # the sort breaks per model, not per city: if it failed for a model anywhere, skip it
    # everywhere; a model we've never run starts unsorted too, since that's what usually works
    failed_models = {j.split("@")[0].split("#")[0] for j in unsorted}
    known_models = failed_models | {r[0] for r in con.execute(
        "SELECT DISTINCT search FROM (SELECT json_extract(data, '$.search') AS search FROM seen WHERE data IS NOT NULL)")}
    unsorted |= {j for j, (s, _) in jobs.items()
                 if s["name"] in failed_models or s["name"] not in known_models}
    urls = {j: build_url(s, loc, newest_first=j not in unsorted) for j, (s, loc) in jobs.items()}
    if verbose:
        for j, url in urls.items():
            print(f"[{j}] {url}")
    words = {j: [k.lower() for k in filters[s["name"]].get("include_any", [])] for j, (s, _) in jobs.items()}
    report("searching", 0, len(urls))
    found = scrape_in_batches(ctx, urls, scrolls, cfg.get("max_tabs", 10), words, cfg.get("batch_pause", 15))
    # Each logged-out page caps at ~73 cards and FB shuffles which matches land under the cap,
    # so a second pass (fresh visitor, after a gap) catches the few a single pass misses.
    for _ in range(cfg.get("passes", 1) - 1):
        if is_limited(ctx):
            break
        time.sleep(cfg.get("pass_gap", 60))
        reset_fb_session(ctx)
        merge_pages(found, scrape_in_batches(ctx, urls, scrolls, cfg.get("max_tabs", 10), words,
                                             cfg.get("batch_pause", 15)))

    # FB's newest-first sort sometimes drops the keywords and serves a generic
    # feed; if almost nothing matches, retry with its default (relevance) sort
    # and remember that page so later runs go straight to the unsorted search.
    retry = {j: build_url(s, loc, newest_first=False) for j, (s, loc) in jobs.items()
             if j not in unsorted and s.get("query")
             and on_topic_share(found[j], filters[s["name"]]) < 0.2}
    if retry and not is_limited(ctx):        # a limited page is short, not badly sorted
        print(f"retrying unsorted (remembered for next time): {', '.join(retry)}")
        con.executemany("INSERT OR IGNORE INTO unsorted_jobs VALUES (?)", [(j,) for j in retry])
        con.commit()
        human_pause(1, 2)
        found.update(scrape_in_batches(ctx, retry, scrolls, cfg.get("max_tabs", 10), words, cfg.get("batch_pause", 15)))

    # A full search page gives ~35-50 cards; when FB limits us it stops at ~5-14.
    thin = [j for j, c in found.items() if len(c) < THIN_PAGE]
    if len(thin) > len(found) / 2:
        print(f"WARNING: Facebook limited this run ({len(thin)}/{len(found)} search pages came back "
              "short) - results may be incomplete; try again in a few hours or tomorrow.")

    cards = {s["name"]: {} for s in searches}   # merge cities; the same listing shows up in several
    for j, (s, _) in jobs.items():
        for c in found[j]:
            cards[s["name"]].setdefault(c["id"], c)
    cards = {name: list(by_id.values()) for name, by_id in cards.items()}
    return cards, found, filters


@dataclass
class RunOutcome:
    results: list[Listing]          # matches this run + still-listed matches from earlier runs, deduped
    new: list[Listing]              # first seen this run and listed within new_days
    pages: int                      # search pages loaded (model x phrasing x city)
    pages_cut_short: int            # pages Facebook limited (< THIN_PAGE cards after redo)
    seconds: dict[str, float]       # {"searching", "reading", "photos"}


def run_pipeline(cfg: dict, searches: list[dict], *, show: bool = False, new_only: bool = False,
                 show_rejects: bool = False, verbose: bool = False) -> RunOutcome:
    """One logged-out run of `searches`: search, filter, read posts, save. No files, no alerts."""
    from playwright.sync_api import sync_playwright

    OUT_DIR.mkdir(exist_ok=True)
    con = db()
    kept: dict[str, Listing] = {}
    older: dict[str, Listing] = {}
    keep_days = cfg.get("keep_days", 14)

    with sync_playwright() as p:
        ctx = open_browser(p, headless=not show)
        ctx.clear_cookies()
        ctx.route("**/*", block_heavy)
        for pg in ctx.pages:
            pg.close()

        t0 = time.monotonic()
        cards, found, filters = search_all(ctx, cfg, searches, con, verbose)

        per_search, need_miles = [], []
        for s in searches:
            name, flt = s["name"], filters[s["name"]]
            pre = {**flt, "require_mileage": False, "require_size": False}
            reasons = Counter()
            passed = []
            for c in cards[name]:
                lst = parse_card(c["id"], f"https://www.facebook.com/marketplace/item/{c['id']}/",
                                 c["text"], c["img"])
                lst.search = name
                why = check(lst, pre)
                if why:
                    reasons[why] += 1
                    if show_rejects:
                        print(f"  - {why:20} {lst.raw[:90]}")
                else:
                    passed.append(lst)
            earlier = [] if new_only else load_earlier(con, name, pre, keep_days, {l.id for l in passed})
            for l in passed + earlier:
                l.need_color = bool(flt.get("colorful_only"))
            if s.get("fetch_mileage", cfg.get("fetch_mileage", False)):
                need_miles += passed + earlier
            per_search.append((s, passed, earlier, reasons))

        t1 = time.monotonic()
        fill_details(ctx, con, need_miles)
        t2 = time.monotonic()

        for s, passed, earlier, reasons in per_search:
            name, flt = s["name"], filters[s["name"]]
            earlier = [l for l in earlier if check(l, flt) is None]
            still = []
            for l in passed:
                why = check(l, flt)
                if why:
                    reasons[why] += 1
                else:
                    still.append(l)
            top = ", ".join(f"{n} {why}" for why, n in reasons.most_common(3))
            print(f"{name}: {len(cards[name])} scraped, {len(still)} kept"
                  + (f", +{len(earlier)} earlier" if earlier else "") + (f" (dropped: {top})" if top else ""))
            for l in still:
                kept.setdefault(l.id, l)
            for l in earlier:
                older.setdefault(l.id, l)

        save_thumbs(ctx, list(kept.values()) + list(older.values()))
        t3 = time.monotonic()
        ctx.close()

    results = list(kept.values())
    mark_seen(con, results)
    new_days = cfg.get("new_days", 7)
    for l in results:
        if l.is_new and l.listed_days is not None and l.listed_days > new_days:
            l.is_new = False
    save_listings(con, results)
    if new_only:
        results = [l for l in results if l.is_new]
    else:
        results += [l for lid, l in older.items() if lid not in kept]
    results = dedupe(results)
    results.sort(key=lambda l: (not l.is_new, l.price if l.price is not None else 10**9))
    return RunOutcome(results=results, new=[l for l in results if l.is_new], pages=len(found),
                      pages_cut_short=sum(len(c) < THIN_PAGE for c in found.values()),
                      seconds={"searching": t1 - t0, "reading": t2 - t1, "photos": t3 - t2})


def saved_results(con, cfg: dict, searches: list[dict]) -> list[Listing]:
    """What `searches` currently match, built from the database only (no Facebook)."""
    today = datetime.now().date()
    keep_days, new_days = cfg.get("keep_days", 14), cfg.get("new_days", 7)
    recent = (datetime.now() - timedelta(days=1)).isoformat(timespec="seconds")
    out = []
    for s in searches:
        flt = merge_filters(cfg.get("filters", {}), s.get("filters", {}))
        loose = {**flt, "require_mileage": False, "require_size": False, "max_age_days": 10**6}
        for l in load_earlier(con, s["name"], loose, keep_days, set()):
            row = con.execute("SELECT listed_at, description, mileage, first_seen, color, transmission "
                              "FROM seen WHERE id=?",
                              (l.id,)).fetchone()
            listed_at, desc, miles, first_seen, l.color, l.transmission = row or (None, "", None, None, None, None)
            if listed_at and listed_at != NO_DATE:
                l.listed_days = (today - datetime.fromisoformat(listed_at).date()).days
            l.description = desc or ""
            if l.mileage is None and miles not in (None, NO_MILEAGE):
                l.mileage = miles
            if l.mileage is None:
                l.mileage = mileage_from_description(l.description)
            if check(l, flt) is not None:
                continue
            l.is_new = bool(first_seen and first_seen >= recent
                            and l.listed_days is not None and l.listed_days <= new_days)
            out.append(l)
    out = dedupe(out)
    out.sort(key=lambda l: (not l.is_new, l.price if l.price is not None else 10**9))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(config_path()))
    ap.add_argument("--login", action="store_true", help="open FB so you can log in once")
    ap.add_argument("--search", help="run only these searches (comma-separated names)")
    ap.add_argument("--group", help='run only these groups, e.g. "toyota daily", 4-door, coupes')
    ap.add_argument("--new-only", action="store_true", help="only report never-seen listings")
    ap.add_argument("--show", action="store_true", help="show the browser window while scraping")
    ap.add_argument("--show-rejects", action="store_true", help="print why each listing was dropped")
    ap.add_argument("--verbose", action="store_true", help="print each search URL")
    ap.add_argument("--test-notify", action="store_true", help="send a test notification and exit")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    if args.login:
        with sync_playwright() as p:
            ctx = open_browser(p, headless=False)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://www.facebook.com/marketplace/")
            print("Log in to Facebook in the browser window, then close the window.")
            ctx.wait_for_event("close", timeout=0)
        print("Saved. You're logged in for future runs.")
        return

    cfg = tomllib.loads(Path(args.config).read_text())
    if args.test_notify:
        demo = Listing(id="0", url="https://www.facebook.com/marketplace/", title="Test: notifications work",
                       price=12345, mileage=42000, location="Phoenix, AZ", listed_days=0)
        send_notifications({**cfg, "notify": {**cfg.get("notify", {}), "enabled": True}}, [demo],
                           OUT_DIR / "latest.html")
        print("test notification sent")
        return
    searches = cfg["search"]
    if args.search:
        searches = [s for s in searches if s["name"] in args.search.split(",")]
        if not searches:
            sys.exit(f"No search named {args.search!r} in config")
    if not args.search and not args.group and cfg.get("default_groups"):
        args.group = ",".join(cfg["default_groups"])   # plain run = the groups you're watching
    if args.group:                           # e.g. --group "toyota daily" or --group coupes
        wanted = {g.strip().lower() for g in args.group.split(",")}
        searches = [s for s in searches if s.get("group", "").lower() in wanted]
        if not searches:
            sys.exit(f"No group {args.group!r} in config")

    outcome = run_pipeline(cfg, searches, show=args.show, new_only=args.new_only,
                           show_rejects=args.show_rejects, verbose=args.verbose)
    results = outcome.results
    t = outcome.seconds

    # one page for everything; its group buttons (Toyota daily / 4-door / 2-door) filter it
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    write_csv(OUT_DIR / f"results-{stamp}.csv", results)
    # your usual groups go to latest.html; any other run (e.g. --group van) gets its own page
    run_groups = {s.get("group", "") for s in searches}
    page = "latest" if run_groups <= set(cfg.get("default_groups", [])) else         re.sub(r"[^a-z0-9]+", "-", "-".join(sorted(run_groups)).lower()).strip("-")
    write_html(OUT_DIR / f"{page}.html", results, {s["name"]: s.get("group", "") for s in cfg["search"]})
    new = outcome.new
    print(f"{len(results)} listings ({len(new)} new) -> output/{page}.html  "
          f"[time: searching {t['searching']:.0f}s, reading posts {t['reading']:.0f}s, photos {t['photos']:.0f}s]")
    for l in sorted(new, key=lambda l: (l.search, l.price or 0)):
        miles = f"{l.mileage:,}mi" if l.mileage is not None else "?mi"
        extra = "; ".join(f for f in l.flags if f.startswith("posted"))
        print(f"NEW {l.search} | {l.year or '?'} | ${l.price:,} | {miles} | {l.title[:40]} | "
              f"{l.location.split(',')[0]} | {age_text(l.listed_days) or 'age ?'}"
              + (f" | {extra}" if extra else ""))
    send_notifications(cfg, new, OUT_DIR / f"{page}.html")


if __name__ == "__main__":
    main()
