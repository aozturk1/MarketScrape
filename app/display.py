"""Plain-language text for the pages: names, times and limits."""
import re
from datetime import datetime

from app.models import Search


def nice_name(name: str) -> str:
    """"gr-corolla" -> "GR Corolla". A name typed with capitals is shown as typed."""
    if name != name.lower():
        return name

    def word(w: str) -> str:
        m = re.fullmatch(r"(\d+)([a-z]{4,})", w)             # 4runner -> 4Runner
        if m:
            return m.group(1) + m.group(2).capitalize()
        return w.upper() if len(w) <= 3 or re.search(r"\d", w) else w.capitalize()
    return " ".join(word(w) for w in re.split(r"[-\s]+", name) if w)


def clock(hour: int) -> str:
    """0-24 -> "8 AM"."""
    if hour % 24 == 0:
        return "midnight"
    return "noon" if hour == 12 else f"{hour % 12 or 12} {'AM' if hour < 12 else 'PM'}"


def when(t: datetime | str | None, now: datetime | None = None) -> str:
    """"Today at 5:11 PM", "Yesterday at ...", "Dec 18 at ..."."""
    if not t:
        return ""
    t = datetime.fromisoformat(t) if isinstance(t, str) else t
    days = (t.date() - (now or datetime.now()).date()).days
    day = {0: "Today", -1: "Yesterday", 1: "Tomorrow"}.get(days, f"{t:%b} {t.day}")
    return f"{day} at {t.hour % 12 or 12}:{t:%M %p}"


def limits(s: Search) -> str:
    """"$5,000 to $45,000, up to 79,000 miles, 2023 or newer"."""
    lo, hi = s.min_price, s.max_price
    parts = []
    if hi is not None:
        parts.append(f"${lo:,} to ${hi:,}" if lo else f"Up to ${hi:,}")
    else:
        parts.append(f"${lo:,} and up" if lo else "Any price")
    parts.append(f"up to {s.max_mileage:,} miles" if s.max_mileage else "any miles")
    if s.min_year and s.max_year:
        parts.append(str(s.min_year) if s.min_year == s.max_year else f"{s.min_year} to {s.max_year}")
    elif s.min_year:
        parts.append(f"{s.min_year} or newer")
    elif s.max_year:
        parts.append(f"{s.max_year} or older")
    if s.colorful_only:
        parts.append("no black, white, gray or silver")
    return ", ".join(parts)
