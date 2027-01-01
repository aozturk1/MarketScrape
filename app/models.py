"""A search as the app edits it, and conversion to/from the engine's config dict."""
from dataclasses import dataclass, field

NUMBER_FIELDS = (("min_price", "Min price"), ("max_price", "Max price"), ("max_mileage", "Max miles"),
                 ("min_year", "Year from"), ("max_year", "Year to"))


@dataclass
class Search:
    name: str
    group: str
    phrasings: list[str]
    include: list[str]
    min_price: int | None = None
    max_price: int | None = None
    max_mileage: int | None = None
    min_year: int | None = None
    max_year: int | None = None
    exclude: list[str] = field(default_factory=list)
    colorful_only: bool = False          # skip black, white, gray and silver cars
    sources: list[str] = field(default_factory=lambda: ["facebook"])
    enabled: bool = True
    id: int | None = None


def validate(s: Search) -> list[str]:
    errs = []
    if not s.name.strip():
        errs.append("Name is required")
    if not s.group.strip():
        errs.append("Group is required")
    if not s.phrasings:
        errs.append("Add at least one search wording")
    if not s.include:
        errs.append("Add at least one model word")
    for attr, label in NUMBER_FIELDS:
        v = getattr(s, attr)
        if v is not None and v < 0:
            errs.append(f"{label} can't be negative")
    if s.min_price is not None and s.max_price is not None and s.max_price <= s.min_price:
        errs.append("Max price must be above min price")
    if s.min_year is not None and s.max_year is not None and s.min_year > s.max_year:
        errs.append("Year from must not be after year to")
    if not s.sources:
        errs.append("Pick at least one source")
    return errs


def to_engine(s: Search) -> dict:
    url = {"minPrice": s.min_price if s.min_price is not None else 1500}
    if s.max_price is not None:
        url["maxPrice"] = s.max_price
    flt = {"include_any": list(s.include)}
    for attr in ("min_price", "max_price", "max_mileage", "min_year", "max_year"):
        if getattr(s, attr) is not None:
            flt[attr] = getattr(s, attr)
    if s.exclude:
        flt["exclude_any"] = list(s.exclude)
    if s.colorful_only:
        flt["colorful_only"] = True
    d = {"name": s.name, "group": s.group, "query": s.phrasings[0], "fetch_mileage": True,
         "max_scrolls": 25, "url_params": url, "filters": flt}
    if len(s.phrasings) > 1:
        d["queries"] = list(s.phrasings)
    return d


def from_engine(d: dict) -> Search:
    f = d.get("filters", {})
    return Search(name=d["name"], group=d.get("group", ""),
                  phrasings=list(d.get("queries") or [d["query"]]), include=list(f.get("include_any", [])),
                  min_price=f.get("min_price", d.get("url_params", {}).get("minPrice")),
                  max_price=f.get("max_price"), max_mileage=f.get("max_mileage"),
                  min_year=f.get("min_year"), max_year=f.get("max_year"),
                  exclude=list(f.get("exclude_any", [])), colorful_only=bool(f.get("colorful_only")))


def _words(text: str) -> list[str]:
    return [p.strip() for p in text.replace(",", "\n").split("\n") if p.strip()]


def parse_form(form: dict) -> tuple[Search, list[str]]:
    """Form fields -> Search plus every error message; never raises on bad input."""
    errs, nums = [], {}
    for attr, label in NUMBER_FIELDS:
        raw = str(form.get(attr, "")).replace(",", "").replace("$", "").strip()
        if raw == "":
            nums[attr] = None
        elif raw.lstrip("-").isascii() and raw.lstrip("-").isdigit():
            nums[attr] = int(raw)
        else:
            nums[attr] = None
            errs.append(f"{label} must be a whole number")
    phr = [p.strip() for p in str(form.get("phrasings", "")).split("\n") if p.strip()]
    sources = form.get("sources", "facebook")
    sources = [sources] if isinstance(sources, str) else list(sources)
    s = Search(name=str(form.get("name", "")).strip(), group=str(form.get("group", "")).strip(), phrasings=phr,
               include=_words(str(form.get("include", ""))), exclude=_words(str(form.get("exclude", ""))),
               colorful_only=form.get("colorful_only") == "on", sources=[x for x in sources if x], enabled=str(form.get("enabled", "on")) == "on", **nums)
    return s, errs + validate(s)
