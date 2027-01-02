"""Is a car's price good? Compares it with Carfax asking prices (market_prices.json, collected by hand)."""
import json
import re
from dataclasses import dataclass
from pathlib import Path

PRICES = json.loads((Path(__file__).resolve().parent / "market_prices.json").read_text(encoding="utf-8"))
AS_OF = PRICES["as_of"]
GOOD, HIGH, TOO_LOW = 0.90, 1.05, 0.75      # share of the typical price; auctions sell about 10% under asking

BAD_TITLE = re.compile(r"(?<!no )(?<!not )\b(rebuilt|salvage|restored salvage|r/s) title|\btitle:? (rebuilt|salvage)\b", re.I)


@dataclass
class Judgement:
    label: str
    kind: str                   # css class: good / fair / high / check
    typical: tuple[int, int]    # lowest and highest typical price (the same when the trim is known)
    why: str = ""


def judge(l) -> Judgement | None:
    title = l.title.lower()
    car = next((c for c in PRICES["cars"] if str(l.year) in c["years"] and re.search(c["match"], title)), None)
    if not car or not l.price or l.mileage is None or re.search(car.get("skip", "$^"), title):
        return None
    trims = car["trims"]
    trim = next((t for t in trims if t in title), None)      # "premium plus" is listed before "premium"
    bases = [trims[trim]] if trim is not None else trims.values()
    extra = car.get("manual", 0) if l.transmission == "manual" else 0
    extra += sum(v for c, v in car.get("colors", {}).items() if c in (l.color or "").lower())
    typical = [b + extra + car["years"][str(l.year)] + car["per_mile"] * l.mileage for b in bases]
    low, high = min(typical), max(typical)
    shown = (round(low, -2), round(high, -2))
    shown = (int(shown[0]), int(shown[1]))
    if _damaged(car, l):
        return Judgement("Check history", "check", shown, "Carfax shows accident or damage on a car with this year and miles")
    if BAD_TITLE.search(f"{l.title}\n{l.description}"):
        return Judgement("Check history", "check", shown, "The post mentions a rebuilt or salvage title")
    if l.price < low * TOO_LOW:
        return Judgement("Check history", "check", shown, "Far below the usual price")
    if l.price <= low * GOOD:
        return Judgement("Good deal", "good", shown)
    if l.price > high * car.get("high", HIGH):
        return Judgement("Overpriced", "high", shown)
    return Judgement("Fair price", "fair", shown)


def overpriced(l) -> bool:
    j = judge(l)
    return j is not None and j.kind == "high"


def _damaged(car: dict, l) -> bool:
    """Same year, miles and (when both are known) color as a car with a reported accident or damage."""
    color = (l.color or "").lower().replace("grey", "gray")
    return any(l.year == year and abs(l.mileage - miles) <= 3
               and (color in ("", "?") or paint == "unspecified" or paint in color)
               for year, miles, paint in car["damaged"])
