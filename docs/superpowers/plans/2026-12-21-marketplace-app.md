# Marketplace Watcher App Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A phone-first local web app (FastAPI) that edits searches, runs and schedules the existing logged-out Facebook Marketplace scraper, shows results and run history, and sends new-post notifications, reachable from anywhere over Tailscale.

**Architecture:** The scraper engine (`fbm_scraper.py`) gets one extracted entry point, `run_pipeline()`, plus a progress hook. A new `app/` package adds a SQLite-backed store (searches, groups, settings, runs, notified listings) that turns its contents into the same config dict the engine already understands, a runner (one run at a time, run records, notification de-duplication), a scheduler (pure slot math + a background thread), and the web app. A launcher starts everything at login.

**Tech Stack:** Python 3.11, Playwright (existing), FastAPI, Uvicorn, Jinja2, python-multipart, httpx (test client), pytest, SQLite, ntfy.sh + winotify (existing).

**Spec:** `docs/superpowers/specs/2026-12-21-marketplace-app-design.md`

## Global Constraints

- Scraping stays **logged out**; no Facebook credentials are stored anywhere.
- Port **8787**; only `127.0.0.1`, `::1` and Tailscale addresses (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`) may use the app; everything else gets HTTP 403.
- **One run at a time**; minimum gap between runs default **45 minutes** (Run now asks to confirm inside the gap; the scheduler never runs inside it).
- Schedule defaults: every **3** hours, **8am-10pm**, groups **["4-door"]**.
- Run status values exactly: `running`, `ok`, `limited`, `failed`. A run is `limited` when more than half its search pages are cut short (`< THIN_PAGE` cards).
- New = first seen this run **and** listed within `new_days` (default 7). Each listing is notified at most once per channel.
- `config.toml` is imported **once** into the database on first start and is not read again by the app; the CLI (`python fbm_scraper.py`) keeps working unchanged from `config.toml`.
- All existing offline tests keep passing: `python -m pytest tests -q`.
- New dependencies only: `fastapi`, `uvicorn`, `jinja2`, `python-multipart`, `httpx`.

## Review Focus

1. **Run now tapped twice / while a scheduled run is going** — second request must not start a second browser session; the page says a run is in progress (Task 4 test `test_second_start_is_refused_while_running`).
2. **PC asleep for several scheduled slots** — on wake exactly one catch-up run, not a backlog (Task 5 test `test_wake_after_missed_slots_runs_once`).
3. **Search form with junk input** (empty phrasings, letters in price, max < min, year from > to) — form re-renders with messages, nothing saved (Task 3 + Task 6 test `test_invalid_search_form_shows_errors_and_saves_nothing`).
4. **Engine crash mid-run** (Facebook layout change, browser killed) — run marked `failed` with the error, lock released, next run allowed (Task 4 test `test_crash_marks_run_failed_and_releases_lock`).
5. **Request from outside Tailscale** (LAN neighbor / internet) — 403 on every route, including POSTs (Task 6 test `test_non_tailscale_client_is_refused`).

---

## File Structure

| Path | Responsibility |
|---|---|
| `fbm_scraper.py` (modify) | Add `RunOutcome`, `run_pipeline()`, `saved_results()`, progress hook `PROGRESS`/`report()`. `main()` becomes a thin CLI over `run_pipeline()`. |
| `app/__init__.py` | Package marker. |
| `app/models.py` | `Search` dataclass, `validate()`, `to_engine()` / `from_engine()` conversion. |
| `app/store.py` | SQLite tables `app_*`, settings with defaults, search/group CRUD, run records, notified set, `import_config_once()`, `engine_config()`. |
| `app/runner.py` | `Runner`: lock, too-soon check, background start, run records, notifications with de-dup, progress. |
| `app/scheduler.py` | Pure `slots()`, `latest_slot()`, `next_run()`, `due()`; `Scheduler` thread. |
| `app/web.py` | FastAPI app factory `create_app()`: access guard, CSRF, all routes. |
| `app/templates/*.html` | Jinja2 pages (base, home, results, searches, search_form, settings, runs, run_detail). |
| `app/static/app.css`, `app/static/manifest.webmanifest`, `app/static/icon.svg` | Styling and installable-app metadata. |
| `run_app.pyw` | Launcher: import config once, start scheduler, serve on 8787, log to `logs/app.log`. |
| `install_app.ps1` | Replace the old scheduled task with an at-logon task for the app; firewall rule for Tailscale. |
| `tests/test_pipeline.py`, `tests/test_models.py`, `tests/test_store.py`, `tests/test_runner.py`, `tests/test_scheduler.py`, `tests/test_web.py` | Offline tests. |

---

### Task 0: Git, dependencies, package skeleton

**Files:**
- Create: `.gitignore`, `app/__init__.py`
- Modify: `requirements.txt`

**Interfaces:**
- Produces: importable package `app`; git repository for per-task commits.

- [ ] **Step 1: Initialise git and ignore runtime data**

Create `.gitignore`:
```
__pycache__/
fb_profile/
seen.db
output/
logs/
tests/reports/
*.pyc
```
Run:
```bash
git init
git add -A
git commit -m "chore: snapshot scraper before app work"
```
Expected: a first commit containing `fbm_scraper.py`, `config.toml`, `tests/`, `docs/`.

- [ ] **Step 2: Add dependencies**

Replace `requirements.txt` with:
```
playwright>=1.45
winotify>=1.1
fastapi>=0.110
uvicorn>=0.29
jinja2>=3.1
python-multipart>=0.0.9
httpx>=0.27
pytest>=8
```
Run: `python -m pip install --user -r requirements.txt`
Expected: installs without errors; `python -c "import fastapi, uvicorn, jinja2, multipart, httpx"` prints nothing.

- [ ] **Step 3: Create the package**

Create `app/__init__.py` containing exactly:
```python
"""Marketplace Watcher app: store, runner, scheduler and web UI around fbm_scraper."""
```

- [ ] **Step 4: Verify existing tests still pass and commit**

Run: `python -m pytest tests -q`
Expected: all existing tests pass (80 passed, 3 skipped at the time of writing).
```bash
git add .gitignore requirements.txt app/__init__.py
git commit -m "chore: app package and dependencies"
```

---

### Task 1: Engine entry point `run_pipeline()`, `saved_results()`, progress hook

**Files:**
- Modify: `fbm_scraper.py` (top constants; `scrape_searches`; `fill_details`; `search_all`; `main`)
- Test: `tests/test_pipeline.py`

**Interfaces:**
- Produces:
  - `PROGRESS: Callable[[str, int, int], None] | None` module variable; `report(stage: str, done: int, total: int) -> None`
  - `@dataclass RunOutcome(results: list[Listing], new: list[Listing], pages: int, pages_cut_short: int, seconds: dict[str, float])`
  - `run_pipeline(cfg: dict, searches: list[dict], *, show: bool = False, new_only: bool = False, show_rejects: bool = False, verbose: bool = False) -> RunOutcome`
  - `saved_results(con, cfg: dict, searches: list[dict]) -> list[Listing]` — current matches from the database only (no network), deduped, newest-flagged first then cheapest.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_pipeline.py`:
```python
"""run_pipeline / saved_results / progress hook, with the browser and Facebook faked."""
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402


def mem_db():
    con = sqlite3.connect(":memory:")
    con.execute("""CREATE TABLE seen (id TEXT PRIMARY KEY, first_seen TEXT, last_price INTEGER, title TEXT,
                   mileage INTEGER, last_seen TEXT, data TEXT, listed_at TEXT, transmission TEXT, description TEXT)""")
    con.execute("CREATE TABLE unsorted_jobs (job TEXT PRIMARY KEY)")
    return con


CFG = {"locations": ["phoenix"], "filters": {"min_price": 1000}, "keep_days": 14, "new_days": 7,
       "search": [{"name": "gr-corolla", "group": "4-door", "query": "gr corolla",
                   "url_params": {"minPrice": 5000, "maxPrice": 45000},
                   "filters": {"include_any": ["gr corolla"], "max_price": 45000}}]}


class FakeCtx:
    def clear_cookies(self): pass
    def route(self, *a): pass
    pages = []
    def close(self): pass


class FakePW:
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_run_pipeline_returns_outcome(monkeypatch):
    con = mem_db()
    cards = {"gr-corolla": [{"id": "11", "text": "$30,000\n2024 Toyota gr corolla\nPhoenix, AZ", "img": ""},
                            {"id": "12", "text": "$9,000\n2012 Honda civic\nMesa, AZ", "img": ""}]}
    found = {"gr-corolla@phoenix": [{"id": "11"}] * 40}
    filters = {"gr-corolla": f.merge_filters(CFG["filters"], CFG["search"][0]["filters"])}
    monkeypatch.setattr(f, "db", lambda: con)
    monkeypatch.setattr(f, "open_browser", lambda p, headless: FakeCtx())
    monkeypatch.setattr(f, "search_all", lambda ctx, cfg, searches, con, verbose=False: (cards, found, filters))
    monkeypatch.setattr(f, "fill_details", lambda ctx, con, listings: None)
    monkeypatch.setattr(f, "save_thumbs", lambda ctx, listings: None)
    import playwright.sync_api
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: FakePW())
    out = f.run_pipeline(CFG, CFG["search"])
    assert [l.id for l in out.results] == ["11"]
    assert [l.id for l in out.new] == ["11"]
    assert out.pages == 1 and out.pages_cut_short == 0
    assert set(out.seconds) == {"searching", "reading", "photos"}


def test_saved_results_reads_db_only():
    con = mem_db()
    now = datetime.now()
    data = {"id": "21", "url": "u", "title": "2024 Toyota gr corolla", "price": 30000, "original_price": None,
            "year": 2024, "location": "Phoenix, AZ", "image": "", "search": "gr-corolla"}
    con.execute("INSERT INTO seen (id, first_seen, last_seen, data, listed_at, mileage, description) VALUES (?,?,?,?,?,?,?)",
                ("21", now.isoformat(), now.isoformat(), json.dumps(data), (now - timedelta(days=2)).date().isoformat(), 12000, ""))
    res = f.saved_results(con, CFG, CFG["search"])
    assert [l.id for l in res] == ["21"] and res[0].mileage == 12000 and res[0].listed_days == 2


def test_report_calls_progress_hook_and_ignores_errors(monkeypatch):
    seen = []
    monkeypatch.setattr(f, "PROGRESS", lambda stage, done, total: seen.append((stage, done, total)))
    f.report("searching", 3, 40)
    monkeypatch.setattr(f, "PROGRESS", lambda *a: 1 / 0)
    f.report("searching", 4, 40)               # must not raise
    assert seen == [("searching", 3, 40)]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_pipeline.py -q`
Expected: FAIL — `AttributeError: module 'fbm_scraper' has no attribute 'run_pipeline'` (and `saved_results`, `report`).

- [ ] **Step 3: Add the progress hook**

In `fbm_scraper.py`, directly after the line `THUMB_DIR = OUT_DIR / "thumbs"         # one saved photo per kept listing`, add:
```python
# Optional progress callback (stage, done, total) set by the app; the CLI leaves it None.
PROGRESS = None


def report(stage: str, done: int, total: int) -> None:
    if PROGRESS is None:
        return
    try:
        PROGRESS(stage, done, total)
    except Exception:
        pass                                 # progress display must never break a run
```
In `scrape_searches`, inside the `while live:` loop, directly after the line that prints `"  scrolling: "`, add:
```python
        report("searching", len(out), len(pages))
```
In `fill_details`, directly after the line that prints `"  reading listings "`, add:
```python
        report("reading posts", start + len(batch), len(todo))
```

- [ ] **Step 4: Extract `RunOutcome` and `run_pipeline`**

In `fbm_scraper.py`, add `from typing import Callable` is not needed (PROGRESS untyped). Directly above `def main():` add:
```python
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
            row = con.execute("SELECT listed_at, description, mileage, first_seen FROM seen WHERE id=?",
                              (l.id,)).fetchone()
            listed_at, desc, miles, first_seen = row if row else (None, "", None, None)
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
```
In `search_all`, directly before the line `    found = scrape_in_batches(ctx, urls, scrolls,` add:
```python
    report("searching", 0, len(urls))
```

- [ ] **Step 5: Make `main()` use `run_pipeline`**

In `main()`, replace everything from the line `    OUT_DIR.mkdir(exist_ok=True)` down to and including the line `    results.sort(key=lambda l: (not l.is_new, l.price if l.price is not None else 10**9))` with:
```python
    outcome = run_pipeline(cfg, searches, show=args.show, new_only=args.new_only,
                           show_rejects=args.show_rejects, verbose=args.verbose)
    results = outcome.results
    t = outcome.seconds
```
Then, in the `print(f"{len(results)} listings ...` call further down, replace
`f"[time: searching {t1 - t0:.0f}s, reading posts {t2 - t1:.0f}s, photos {t3 - t2:.0f}s]"`
with
`f"[time: searching {t['searching']:.0f}s, reading posts {t['reading']:.0f}s, photos {t['photos']:.0f}s]"`
and replace `new = [l for l in results if l.is_new]` with `new = outcome.new`.

- [ ] **Step 6: Run the tests**

Run: `python -m pytest tests -q`
Expected: all pass, including the 3 new tests in `tests/test_pipeline.py`.
Run: `python -m pyflakes fbm_scraper.py`
Expected: no output.

- [ ] **Step 7: Commit**

```bash
git add fbm_scraper.py tests/test_pipeline.py
git commit -m "refactor: run_pipeline, saved_results and progress hook in the engine"
```

---

### Task 2: Search model and validation

**Files:**
- Create: `app/models.py`
- Test: `tests/test_models.py`

**Interfaces:**
- Produces:
  - `@dataclass Search(name: str, group: str, phrasings: list[str], include: list[str], min_price: int | None = None, max_price: int | None = None, max_mileage: int | None = None, min_year: int | None = None, max_year: int | None = None, exclude: list[str] = [], sources: list[str] = ["facebook"], enabled: bool = True, id: int | None = None)`
  - `validate(s: Search) -> list[str]` (empty = valid)
  - `to_engine(s: Search) -> dict` (a `[[search]]` dict as in `config.toml`)
  - `from_engine(d: dict) -> Search`
  - `parse_form(form: dict[str, str]) -> tuple[Search, list[str]]` (form fields → Search + errors; never raises)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_models.py`:
```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_models.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.models'`.

- [ ] **Step 3: Implement `app/models.py`**

```python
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
            errs.append(f"{label} can't be negative" if attr != "max_mileage" else "Max miles can't be negative")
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
    for attr, key in (("min_price", "min_price"), ("max_price", "max_price"), ("max_mileage", "max_mileage"),
                      ("min_year", "min_year"), ("max_year", "max_year")):
        if getattr(s, attr) is not None:
            flt[key] = getattr(s, attr)
    if s.exclude:
        flt["exclude_any"] = list(s.exclude)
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
                  exclude=list(f.get("exclude_any", [])))


def _lines(text: str) -> list[str]:
    return [p.strip() for p in text.replace(",", "\n").split("\n") if p.strip()]


def parse_form(form: dict) -> tuple[Search, list[str]]:
    errs, nums = [], {}
    for attr, label in NUMBER_FIELDS:
        raw = str(form.get(attr, "")).replace(",", "").replace("$", "").strip()
        if raw == "":
            nums[attr] = None
        elif raw.lstrip("-").isdigit():
            nums[attr] = int(raw)
        else:
            nums[attr] = None
            errs.append(f"{label} must be a whole number")
    phr = [p.strip() for p in str(form.get("phrasings", "")).split("\n") if p.strip()]
    sources = form.get("sources", "facebook")
    sources = [sources] if isinstance(sources, str) else list(sources)
    s = Search(name=str(form.get("name", "")).strip(), group=str(form.get("group", "")).strip(), phrasings=phr,
               include=_lines(str(form.get("include", ""))), exclude=_lines(str(form.get("exclude", ""))),
               sources=[x for x in sources if x], enabled=str(form.get("enabled", "on")) == "on", **nums)
    return s, errs + validate(s)
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_models.py -q`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add app/models.py tests/test_models.py
git commit -m "feat(app): search model, validation and engine conversion"
```

---

### Task 3: Store (SQLite) with config import and engine config

**Files:**
- Create: `app/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `Search`, `to_engine`, `from_engine` (Task 2).
- Produces: `class Store(path: str | Path)` with:
  - `settings() -> dict`, `set_setting(key: str, value) -> None`
  - `searches(group: str | None = None) -> list[Search]`, `get_search(id: int) -> Search | None`, `save_search(s: Search) -> int`, `delete_search(id: int) -> None`, `set_search_enabled(id: int, on: bool) -> None`
  - `groups() -> list[dict]` (`{"name","enabled","on_schedule"}`), `set_group(name: str, *, enabled: bool | None = None, on_schedule: bool | None = None) -> None`
  - `import_config_once(path: str | Path) -> bool`
  - `engine_config(groups: list[str] | None = None) -> dict` (same shape as `config.toml`, enabled searches only)
  - `start_run(trigger: str, groups: list[str]) -> int`, `finish_run(run_id: int, *, status: str, pages: int = 0, cut_short: int = 0, new: int = 0, seconds: dict | None = None, error: str = "") -> None`, `runs(limit: int = 50) -> list[dict]`, `get_run(run_id: int) -> dict | None`, `last_run(trigger: str | None = None) -> dict | None`
  - `was_notified(listing_id: str) -> bool`, `mark_notified(listing_ids: list[str]) -> None`
  - Module constants `DEFAULTS: dict`, `AREA_NAMES: dict[str, str]`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_store.py`:
```python
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.models import Search  # noqa: E402
from app.store import DEFAULTS, Store  # noqa: E402

CONFIG = """
locations = ["phoenix", "107818412580173"]
keep_days = 14
max_tabs = 64
default_groups = ["4-door"]
[filters]
require_mileage = true
min_price = 1500
exclude_any = []
[notify]
enabled = true
ntfy_topic = "fbm-test"
[[search]]
name = "gr-corolla"
group = "4-door"
query = "toyota gr corolla"
queries = ["toyota gr corolla", "gr corolla"]
url_params = { minPrice = 5000, maxPrice = 45000 }
  [search.filters]
  max_price = 45000
  max_mileage = 79000
  include_any = ["gr corolla"]
[[search]]
name = "camry"
group = "Toyota daily"
query = "toyota camry"
url_params = { minPrice = 10000, maxPrice = 20000 }
  [search.filters]
  max_price = 20000
  include_any = ["camry"]
"""


def make(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(CONFIG)
    st = Store(tmp_path / "t.db")
    return st, cfg


def test_import_once_and_engine_config(tmp_path):
    st, cfg = make(tmp_path)
    assert st.import_config_once(cfg) is True
    assert st.import_config_once(cfg) is False                 # second start: no re-import
    assert [s.name for s in st.searches()] == ["gr-corolla", "camry"]
    e = st.engine_config(["4-door"])
    assert [s["name"] for s in e["search"]] == ["gr-corolla"]
    assert e["locations"] == ["phoenix", "107818412580173"]
    assert e["filters"]["require_mileage"] is True and e["notify"]["ntfy_topic"] == "fbm-test"
    assert e["default_groups"] == ["4-door"]
    assert {g["name"] for g in st.groups()} == {"4-door", "Toyota daily"}


def test_engine_config_matches_toml_for_existing_searches(tmp_path):
    st, cfg = make(tmp_path)
    st.import_config_once(cfg)
    toml = tomllib.loads(CONFIG)
    e = st.engine_config(None)
    assert e["search"][0]["queries"] == toml["search"][0]["queries"]
    assert e["search"][0]["filters"]["max_mileage"] == 79000


def test_disabled_search_and_group_are_left_out(tmp_path):
    st, cfg = make(tmp_path)
    st.import_config_once(cfg)
    gid = st.searches("4-door")[0].id
    st.set_search_enabled(gid, False)
    assert st.engine_config(["4-door"])["search"] == []
    st.set_search_enabled(gid, True)
    st.set_group("4-door", enabled=False)
    assert st.engine_config(["4-door"])["search"] == []


def test_save_edit_delete_search(tmp_path):
    st, _ = make(tmp_path)
    sid = st.save_search(Search(name="z", group="4-door", phrasings=["nissan z"], include=["nissan z"]))
    s = st.get_search(sid)
    s.max_price = 40000
    st.save_search(s)
    assert st.get_search(sid).max_price == 40000
    st.delete_search(sid)
    assert st.get_search(sid) is None


def test_settings_defaults_and_overrides(tmp_path):
    st, _ = make(tmp_path)
    assert st.settings()["schedule"] == DEFAULTS["schedule"]
    st.set_setting("schedule", {**DEFAULTS["schedule"], "every_hours": 2})
    assert st.settings()["schedule"]["every_hours"] == 2


def test_runs_and_notified(tmp_path):
    st, _ = make(tmp_path)
    rid = st.start_run("manual", ["4-door"])
    assert st.get_run(rid)["status"] == "running"
    st.finish_run(rid, status="ok", pages=40, cut_short=1, new=2, seconds={"searching": 40.0})
    r = st.last_run()
    assert (r["status"], r["pages"], r["cut_short"], r["new"], r["groups"]) == ("ok", 40, 1, 2, ["4-door"])
    assert not st.was_notified("11")
    st.mark_notified(["11", "11"])
    assert st.was_notified("11")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_store.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.store'`.

- [ ] **Step 3: Implement `app/store.py`**

```python
"""SQLite store for the app: searches, groups, settings, runs and notified listings.
Lives in the same database file as the engine's `seen` table (seen.db)."""
import copy
import json
import sqlite3
import threading
import tomllib
from datetime import datetime
from pathlib import Path

from app.models import Search, from_engine, to_engine

AREA_NAMES = {"phoenix": "Phoenix", "tucson": "Tucson", "107818412580173": "Flagstaff",
              "103148576392251": "Prescott", "109509592401089": "Yuma",
              "1439029283091162": "Lake Havasu City", "105765189456236": "Sierra Vista",
              "107964532558835": "Kingman"}

DEFAULTS = {
    "locations": ["phoenix", "tucson"],
    "filters": {"require_mileage": True, "max_age_days": 84, "min_price": 1500,
                "exclude_sold_pending": True, "allowed_states": ["AZ"], "exclude_any": []},
    "engine": {"max_scrolls": 25, "keep_days": 14, "new_days": 7, "max_tabs": 64, "batch_pause": 30,
               "passes": 1, "pass_gap": 60},
    "notify": {"enabled": True, "phone": True, "windows": True, "ntfy_topic": "", "max_per_run": 5},
    "schedule": {"enabled": True, "every_hours": 3, "start_hour": 8, "end_hour": 22, "groups": ["4-door"]},
    "min_gap_minutes": 45,
    "default_groups": ["4-door"],
    "imported": False,
}
ENGINE_KEYS = ("max_scrolls", "keep_days", "new_days", "max_tabs", "batch_pause", "passes", "pass_gap")


class Store:
    def __init__(self, path):
        self.con = sqlite3.connect(str(path), check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.con.executescript("""
            CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS app_groups (name TEXT PRIMARY KEY, enabled INTEGER DEFAULT 1,
                                                   on_schedule INTEGER DEFAULT 0, pos INTEGER);
            CREATE TABLE IF NOT EXISTS app_searches (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE,
                                                     grp TEXT, enabled INTEGER DEFAULT 1, data TEXT);
            CREATE TABLE IF NOT EXISTS app_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, trigger TEXT,
                groups TEXT, started TEXT, finished TEXT, status TEXT, pages INTEGER DEFAULT 0,
                cut_short INTEGER DEFAULT 0, new INTEGER DEFAULT 0, seconds TEXT, error TEXT DEFAULT '');
            CREATE TABLE IF NOT EXISTS app_notified (listing_id TEXT PRIMARY KEY, sent_at TEXT);
            """)
            self.con.commit()

    # ---- settings
    def settings(self) -> dict:
        out = copy.deepcopy(DEFAULTS)
        with self.lock:
            for row in self.con.execute("SELECT key, value FROM app_settings"):
                out[row["key"]] = json.loads(row["value"])
        return out

    def set_setting(self, key: str, value) -> None:
        with self.lock:
            self.con.execute("INSERT INTO app_settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (key, json.dumps(value)))
            self.con.commit()

    # ---- groups
    def groups(self) -> list[dict]:
        with self.lock:
            rows = self.con.execute("SELECT name, enabled, on_schedule FROM app_groups ORDER BY pos, name").fetchall()
        return [{"name": r["name"], "enabled": bool(r["enabled"]), "on_schedule": bool(r["on_schedule"])} for r in rows]

    def set_group(self, name: str, *, enabled: bool | None = None, on_schedule: bool | None = None) -> None:
        with self.lock:
            pos = self.con.execute("SELECT COUNT(*) FROM app_groups").fetchone()[0]
            self.con.execute("INSERT OR IGNORE INTO app_groups (name, pos) VALUES (?, ?)", (name, pos))
            if enabled is not None:
                self.con.execute("UPDATE app_groups SET enabled=? WHERE name=?", (int(enabled), name))
            if on_schedule is not None:
                self.con.execute("UPDATE app_groups SET on_schedule=? WHERE name=?", (int(on_schedule), name))
            self.con.commit()

    # ---- searches
    def _row_to_search(self, r) -> Search:
        d = json.loads(r["data"])
        return Search(id=r["id"], name=r["name"], group=r["grp"], enabled=bool(r["enabled"]), **d)

    def searches(self, group: str | None = None) -> list[Search]:
        with self.lock:
            q = "SELECT * FROM app_searches" + (" WHERE grp=?" if group else "") + " ORDER BY id"
            rows = self.con.execute(q, (group,) if group else ()).fetchall()
        return [self._row_to_search(r) for r in rows]

    def get_search(self, sid: int) -> Search | None:
        with self.lock:
            r = self.con.execute("SELECT * FROM app_searches WHERE id=?", (sid,)).fetchone()
        return self._row_to_search(r) if r else None

    def save_search(self, s: Search) -> int:
        data = {k: getattr(s, k) for k in ("phrasings", "include", "min_price", "max_price", "max_mileage",
                                           "min_year", "max_year", "exclude", "sources")}
        self.set_group(s.group)
        with self.lock:
            if s.id is None:
                cur = self.con.execute("INSERT INTO app_searches (name, grp, enabled, data) VALUES (?,?,?,?)",
                                       (s.name, s.group, int(s.enabled), json.dumps(data)))
                s.id = cur.lastrowid
            else:
                self.con.execute("UPDATE app_searches SET name=?, grp=?, enabled=?, data=? WHERE id=?",
                                 (s.name, s.group, int(s.enabled), json.dumps(data), s.id))
            self.con.commit()
        return s.id

    def delete_search(self, sid: int) -> None:
        with self.lock:
            self.con.execute("DELETE FROM app_searches WHERE id=?", (sid,))
            self.con.commit()

    def set_search_enabled(self, sid: int, on: bool) -> None:
        with self.lock:
            self.con.execute("UPDATE app_searches SET enabled=? WHERE id=?", (int(on), sid))
            self.con.commit()

    # ---- config import / engine config
    def import_config_once(self, path) -> bool:
        if self.settings()["imported"]:
            return False
        cfg = tomllib.loads(Path(path).read_text())
        if "locations" in cfg:
            self.set_setting("locations", cfg["locations"])
        self.set_setting("filters", {**DEFAULTS["filters"], **cfg.get("filters", {})})
        self.set_setting("engine", {**DEFAULTS["engine"], **{k: cfg[k] for k in ENGINE_KEYS if k in cfg}})
        self.set_setting("notify", {**DEFAULTS["notify"], **cfg.get("notify", {})})
        default_groups = cfg.get("default_groups", DEFAULTS["default_groups"])
        self.set_setting("default_groups", default_groups)
        self.set_setting("schedule", {**DEFAULTS["schedule"], "groups": default_groups})
        for d in cfg.get("search", []):
            self.save_search(from_engine(d))
        for g in default_groups:
            self.set_group(g, on_schedule=True)
        self.set_setting("imported", True)
        return True

    def engine_config(self, groups: list[str] | None = None) -> dict:
        st = self.settings()
        on = {g["name"] for g in self.groups() if g["enabled"]}
        wanted = {g.lower() for g in groups} if groups else None
        searches = [to_engine(s) for s in self.searches()
                    if s.enabled and s.group in on and (wanted is None or s.group.lower() in wanted)
                    and "facebook" in s.sources]
        return {"locations": st["locations"], "filters": st["filters"], **st["engine"],
                "notify": st["notify"], "default_groups": st["default_groups"], "search": searches}

    # ---- runs
    def start_run(self, trigger: str, groups: list[str]) -> int:
        with self.lock:
            cur = self.con.execute("INSERT INTO app_runs (trigger, groups, started, status) VALUES (?,?,?,?)",
                                   (trigger, json.dumps(groups), datetime.now().isoformat(timespec="seconds"),
                                    "running"))
            self.con.commit()
            return cur.lastrowid

    def finish_run(self, run_id: int, *, status: str, pages: int = 0, cut_short: int = 0, new: int = 0,
                   seconds: dict | None = None, error: str = "") -> None:
        with self.lock:
            self.con.execute("""UPDATE app_runs SET finished=?, status=?, pages=?, cut_short=?, new=?,
                                seconds=?, error=? WHERE id=?""",
                             (datetime.now().isoformat(timespec="seconds"), status, pages, cut_short, new,
                              json.dumps(seconds or {}), error, run_id))
            self.con.commit()

    def _run_dict(self, r) -> dict:
        d = dict(r)
        d["groups"] = json.loads(d["groups"] or "[]")
        d["seconds"] = json.loads(d["seconds"] or "{}")
        return d

    def runs(self, limit: int = 50) -> list[dict]:
        with self.lock:
            rows = self.con.execute("SELECT * FROM app_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._run_dict(r) for r in rows]

    def get_run(self, run_id: int) -> dict | None:
        with self.lock:
            r = self.con.execute("SELECT * FROM app_runs WHERE id=?", (run_id,)).fetchone()
        return self._run_dict(r) if r else None

    def last_run(self, trigger: str | None = None) -> dict | None:
        with self.lock:
            q = "SELECT * FROM app_runs" + (" WHERE trigger=?" if trigger else "") + " ORDER BY id DESC LIMIT 1"
            r = self.con.execute(q, (trigger,) if trigger else ()).fetchone()
        return self._run_dict(r) if r else None

    # ---- notifications
    def was_notified(self, listing_id: str) -> bool:
        with self.lock:
            return self.con.execute("SELECT 1 FROM app_notified WHERE listing_id=?", (listing_id,)).fetchone() is not None

    def mark_notified(self, listing_ids: list[str]) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.lock:
            self.con.executemany("INSERT OR IGNORE INTO app_notified VALUES (?, ?)", [(i, now) for i in listing_ids])
            self.con.commit()
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_store.py -q`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add app/store.py tests/test_store.py
git commit -m "feat(app): SQLite store, config import and engine config"
```

---

### Task 4: Runner (one run at a time, run records, notifications)

**Files:**
- Create: `app/runner.py`
- Test: `tests/test_runner.py`

**Interfaces:**
- Consumes: `Store` (Task 3); `fbm_scraper.run_pipeline`, `RunOutcome`, `send_notifications`, `PROGRESS` (Task 1).
- Produces: `class Runner(store: Store, pipeline=fbm_scraper.run_pipeline, notifier=fbm_scraper.send_notifications, clock=datetime.now)` with:
  - `running -> bool` (property), `progress -> dict` (`{"stage": str, "done": int, "total": int, "run_id": int | None}`)
  - `too_soon(now: datetime | None = None) -> bool`
  - `run(groups: list[str], trigger: str) -> int | None` (synchronous; `None` if a run is already in progress)
  - `start(groups: list[str], trigger: str) -> bool` (background thread; `False` if already running)

- [ ] **Step 1: Write the failing tests**

Create `tests/test_runner.py`:
```python
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402
from app.models import Search  # noqa: E402
from app.runner import Runner  # noqa: E402
from app.store import Store  # noqa: E402


def store(tmp_path):
    st = Store(tmp_path / "t.db")
    st.save_search(Search(name="gr-corolla", group="4-door", phrasings=["gr corolla"], include=["gr corolla"]))
    st.set_setting("notify", {"enabled": True, "phone": True, "windows": False, "ntfy_topic": "x", "max_per_run": 5})
    return st


def listing(i, new=True):
    l = f.Listing(id=i, url=f"https://www.facebook.com/marketplace/item/{i}/", title="2024 Toyota gr corolla",
                  price=30000, mileage=10000, location="Phoenix, AZ", search="gr-corolla")
    l.is_new = new
    return l


def outcome(new_ids, pages=40, cut=0):
    res = [listing(i) for i in new_ids]
    return f.RunOutcome(results=res, new=res, pages=pages, pages_cut_short=cut,
                        seconds={"searching": 1.0, "reading": 0.0, "photos": 0.0})


def test_ok_run_records_and_notifies_once(tmp_path):
    st = store(tmp_path)
    sent = []
    r = Runner(st, pipeline=lambda cfg, s: outcome(["1", "2"]), notifier=lambda cfg, new, page: sent.append([l.id for l in new]))
    rid = r.run(["4-door"], "manual")
    run = st.get_run(rid)
    assert (run["status"], run["new"], run["pages"]) == ("ok", 2, 40)
    assert sent == [["1", "2"]]
    r.pipeline = lambda cfg, s: outcome(["2", "3"])
    r.run(["4-door"], "manual")
    assert sent[-1] == ["3"]                     # "2" was already notified


def test_limited_when_most_pages_cut_short(tmp_path):
    st = store(tmp_path)
    r = Runner(st, pipeline=lambda cfg, s: outcome([], pages=40, cut=30), notifier=lambda *a: None)
    assert st.get_run(r.run(["4-door"], "schedule"))["status"] == "limited"


def test_crash_marks_run_failed_and_releases_lock(tmp_path):
    st = store(tmp_path)
    def boom(cfg, s):
        raise RuntimeError("browser died")
    r = Runner(st, pipeline=boom, notifier=lambda *a: None)
    run = st.get_run(r.run(["4-door"], "manual"))
    assert run["status"] == "failed" and "browser died" in run["error"]
    assert not r.running
    r.pipeline = lambda cfg, s: outcome([])
    assert st.get_run(r.run(["4-door"], "manual"))["status"] == "ok"


def test_second_start_is_refused_while_running(tmp_path):
    st = store(tmp_path)
    gate = threading.Event()
    def slow(cfg, s):
        gate.wait(5)
        return outcome([])
    r = Runner(st, pipeline=slow, notifier=lambda *a: None)
    assert r.start(["4-door"], "manual") is True
    assert r.start(["4-door"], "manual") is False
    assert r.run(["4-door"], "schedule") is None
    gate.set()
    r._thread.join(5)
    assert len(st.runs()) == 1


def test_too_soon_uses_min_gap(tmp_path):
    st = store(tmp_path)
    r = Runner(st, pipeline=lambda cfg, s: outcome([]), notifier=lambda *a: None)
    assert r.too_soon() is False
    r.run(["4-door"], "manual")
    assert r.too_soon() is True
    assert r.too_soon(datetime.now() + timedelta(minutes=46)) is False


def test_notifications_off_sends_nothing(tmp_path):
    st = store(tmp_path)
    st.set_setting("notify", {"enabled": False, "phone": True, "windows": False, "ntfy_topic": "x", "max_per_run": 5})
    sent = []
    Runner(st, pipeline=lambda cfg, s: outcome(["9"]), notifier=lambda *a: sent.append(1)).run(["4-door"], "manual")
    assert sent == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_runner.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.runner'`.

- [ ] **Step 3: Implement `app/runner.py`**

```python
"""Runs the engine one run at a time, records each run, sends de-duplicated notifications."""
import threading
import traceback
from datetime import datetime, timedelta

import fbm_scraper

from app.store import Store


class Runner:
    def __init__(self, store: Store, pipeline=None, notifier=None, clock=datetime.now):
        self.store = store
        self.pipeline = pipeline or fbm_scraper.run_pipeline
        self.notifier = notifier or fbm_scraper.send_notifications
        self.clock = clock
        self._lock = threading.Lock()
        self._thread = None
        self._progress = {"stage": "idle", "done": 0, "total": 0, "run_id": None}

    @property
    def running(self) -> bool:
        return self._lock.locked()

    @property
    def progress(self) -> dict:
        return dict(self._progress)

    def too_soon(self, now: datetime | None = None) -> bool:
        last = self.store.last_run()
        if not last:
            return False
        gap = timedelta(minutes=self.store.settings()["min_gap_minutes"])
        return (now or self.clock()) - datetime.fromisoformat(last["started"]) < gap

    def start(self, groups: list[str], trigger: str) -> bool:
        if self.running:
            return False
        started = threading.Event()

        def work():
            self.run(groups, trigger, _started=started)
        self._thread = threading.Thread(target=work, name="marketplace-run", daemon=True)
        self._thread.start()
        started.wait(5)                          # lock is taken before start() returns
        return True

    def _on_progress(self, stage: str, done: int, total: int):
        self._progress.update(stage=stage, done=done, total=total)

    def run(self, groups: list[str], trigger: str, _started: threading.Event | None = None) -> int | None:
        if not self._lock.acquire(blocking=False):
            if _started:
                _started.set()
            return None
        try:
            run_id = self.store.start_run(trigger, groups)
            self._progress = {"stage": "starting", "done": 0, "total": 0, "run_id": run_id}
            if _started:
                _started.set()
            try:
                cfg = self.store.engine_config(groups)
                fbm_scraper.PROGRESS = self._on_progress
                out = self.pipeline(cfg, cfg["search"])
                limited = out.pages > 0 and out.pages_cut_short > out.pages / 2
                fresh = [l for l in out.new if not self.store.was_notified(l.id)]
                if fresh and cfg["notify"].get("enabled", False):
                    self.notifier(cfg, fresh, fbm_scraper.OUT_DIR / "latest.html")
                    self.store.mark_notified([l.id for l in fresh])
                self.store.finish_run(run_id, status="limited" if limited else "ok", pages=out.pages,
                                      cut_short=out.pages_cut_short, new=len(out.new), seconds=out.seconds)
            except Exception as e:
                self.store.finish_run(run_id, status="failed",
                                      error=f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=5)}")
            return run_id
        finally:
            fbm_scraper.PROGRESS = None
            self._progress = {"stage": "idle", "done": 0, "total": 0, "run_id": None}
            self._lock.release()
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_runner.py -q`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add app/runner.py tests/test_runner.py
git commit -m "feat(app): runner with run records, lock and notification de-dup"
```

---

### Task 5: Scheduler

**Files:**
- Create: `app/scheduler.py`
- Test: `tests/test_scheduler.py`

**Interfaces:**
- Consumes: `Runner.start`, `Runner.too_soon` (Task 4), `Store.settings`, `Store.last_run` (Task 3).
- Produces:
  - `slots(day: date, every_hours: int, start_hour: int, end_hour: int) -> list[datetime]`
  - `latest_slot(now: datetime, sched: dict) -> datetime | None`
  - `next_run(now: datetime, sched: dict) -> datetime | None`
  - `due(now: datetime, sched: dict, last_scheduled: datetime | None, last_any: datetime | None, min_gap: timedelta) -> bool`
  - `class Scheduler(store, runner, tick_seconds=30)` with `start()`, `stop()`, `tick(now=None) -> bool`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_scheduler.py`:
```python
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.scheduler import Scheduler, due, latest_slot, next_run, slots  # noqa: E402

SCHED = {"enabled": True, "every_hours": 3, "start_hour": 8, "end_hour": 22, "groups": ["4-door"]}
GAP = timedelta(minutes=45)


def at(h, m=0, d=21):
    return datetime(2026, 12, d, h, m)


def test_slots_every_3h_8_to_22():
    assert [s.hour for s in slots(date(2026, 12, 21), 3, 8, 22)] == [8, 11, 14, 17, 20]


def test_next_run_same_day_and_next_day():
    assert next_run(at(9), SCHED) == at(11)
    assert next_run(at(21), SCHED) == at(8, d=22)
    assert next_run(at(9), {**SCHED, "enabled": False}) is None


def test_latest_slot_crosses_midnight():
    assert latest_slot(at(2), SCHED) == at(20, d=20)


def test_due_at_slot_once():
    assert due(at(11, 1), SCHED, last_scheduled=at(8), last_any=at(8), min_gap=GAP) is True
    assert due(at(11, 5), SCHED, last_scheduled=at(11, 1), last_any=at(11, 1), min_gap=GAP) is False


def test_wake_after_missed_slots_runs_once():
    # asleep from 9am to 3:10pm: missed 11am and 2pm
    assert due(at(15, 10), SCHED, last_scheduled=at(8), last_any=at(8), min_gap=GAP) is True
    assert due(at(15, 12), SCHED, last_scheduled=at(15, 10), last_any=at(15, 10), min_gap=GAP) is False
    assert due(at(17, 1), SCHED, last_scheduled=at(15, 10), last_any=at(15, 10), min_gap=GAP) is True


def test_not_due_inside_min_gap_of_manual_run():
    assert due(at(11, 5), SCHED, last_scheduled=at(8), last_any=at(10, 40), min_gap=GAP) is False
    assert due(at(11, 30), SCHED, last_scheduled=at(8), last_any=at(10, 40), min_gap=GAP) is True


def test_disabled_never_due():
    assert due(at(11, 1), {**SCHED, "enabled": False}, None, None, GAP) is False


class FakeStore:
    def __init__(self, last=None):
        self.last = last
    def settings(self):
        return {"schedule": SCHED, "min_gap_minutes": 45}
    def last_run(self, trigger=None):
        return {"started": self.last.isoformat()} if self.last else None


class FakeRunner:
    def __init__(self):
        self.started = []
    def start(self, groups, trigger):
        self.started.append((groups, trigger))
        return True


def test_tick_starts_scheduled_run():
    r = FakeRunner()
    assert Scheduler(FakeStore(at(8)), r).tick(at(11, 1)) is True
    assert r.started == [(["4-door"], "schedule")]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_scheduler.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.scheduler'`.

- [ ] **Step 3: Implement `app/scheduler.py`**

```python
"""When to run: fixed daily slots (every N hours within active hours), one catch-up after sleep,
never inside the minimum gap after any run."""
import threading
from datetime import date, datetime, timedelta


def slots(day: date, every_hours: int, start_hour: int, end_hour: int) -> list[datetime]:
    out, h = [], start_hour
    while h < end_hour:
        out.append(datetime(day.year, day.month, day.day, h))
        h += max(1, every_hours)
    return out


def _sl(day: date, sched: dict) -> list[datetime]:
    return slots(day, sched["every_hours"], sched["start_hour"], sched["end_hour"])


def latest_slot(now: datetime, sched: dict) -> datetime | None:
    for back in range(0, 8):
        day = (now - timedelta(days=back)).date()
        past = [s for s in _sl(day, sched) if s <= now]
        if past:
            return past[-1]
    return None


def next_run(now: datetime, sched: dict) -> datetime | None:
    if not sched.get("enabled", True):
        return None
    for ahead in range(0, 8):
        day = (now + timedelta(days=ahead)).date()
        future = [s for s in _sl(day, sched) if s > now]
        if future:
            return future[0]
    return None


def due(now: datetime, sched: dict, last_scheduled: datetime | None, last_any: datetime | None,
        min_gap: timedelta) -> bool:
    if not sched.get("enabled", True):
        return False
    slot = latest_slot(now, sched)
    if slot is None:
        return False
    if last_scheduled is not None and last_scheduled >= slot:
        return False                             # this slot (or a later catch-up) already ran
    if last_any is not None and now - last_any < min_gap:
        return False                             # too soon after any run; try again next tick
    return True


class Scheduler:
    def __init__(self, store, runner, tick_seconds: int = 30):
        self.store, self.runner, self.tick_seconds = store, runner, tick_seconds
        self._stop = threading.Event()
        self._thread = None

    def tick(self, now: datetime | None = None) -> bool:
        now = now or datetime.now()
        st = self.store.settings()
        last_s = self.store.last_run("schedule")
        last_a = self.store.last_run()
        if due(now, st["schedule"],
               datetime.fromisoformat(last_s["started"]) if last_s else None,
               datetime.fromisoformat(last_a["started"]) if last_a else None,
               timedelta(minutes=st["min_gap_minutes"])):
            return self.runner.start(st["schedule"]["groups"], "schedule")
        return False

    def _loop(self):
        while not self._stop.wait(self.tick_seconds):
            try:
                self.tick()
            except Exception as e:               # keep scheduling even if one tick fails
                print(f"scheduler tick failed: {e}")

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="marketplace-scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_scheduler.py -q`
Expected: 8 passed.

- [ ] **Step 5: Commit**

```bash
git add app/scheduler.py tests/test_scheduler.py
git commit -m "feat(app): scheduler with slots, catch-up and minimum gap"
```

---

### Task 6: Web app (routes, access guard, CSRF, templates)

**Files:**
- Create: `app/web.py`, `app/templates/base.html`, `app/templates/home.html`, `app/templates/results.html`, `app/templates/searches.html`, `app/templates/search_form.html`, `app/templates/settings.html`, `app/templates/runs.html`, `app/templates/run_detail.html`, `app/static/app.css`, `app/static/manifest.webmanifest`, `app/static/icon.svg`
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `Store` (Task 3), `Runner` (Task 4), `next_run` (Task 5), `parse_form`/`Search` (Task 2), `fbm_scraper.saved_results`, `fbm_scraper.age_text`, `fbm_scraper.db` (Task 1).
- Produces: `create_app(store: Store, runner: Runner, allow_any_client: bool = False) -> FastAPI`; routes:
  `GET /`, `GET /status.json`, `POST /run`, `POST /toggle/schedule`, `POST /toggle/notify`,
  `GET /results`, `GET /searches`, `GET /searches/new`, `GET /searches/{id}`, `POST /searches/new`, `POST /searches/{id}`,
  `POST /searches/{id}/delete`, `POST /searches/{id}/toggle`, `POST /groups/{name}/toggle`,
  `GET /settings`, `POST /settings`, `GET /runs`, `GET /runs/{id}`, static `/static/*`, `GET /manifest.webmanifest`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_web.py`:
```python
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402
from app.models import Search  # noqa: E402
from app.runner import Runner  # noqa: E402
from app.store import Store  # noqa: E402
from app.web import create_app  # noqa: E402


class FakeRunner:
    def __init__(self, store, soon=False):
        self.store, self.soon, self.started, self.running = store, soon, [], False
        self.progress = {"stage": "idle", "done": 0, "total": 0, "run_id": None}
    def too_soon(self, now=None):
        return self.soon
    def start(self, groups, trigger):
        self.started.append((groups, trigger))
        return True


@pytest.fixture
def env(tmp_path, monkeypatch):
    st = Store(tmp_path / "t.db")
    st.save_search(Search(name="gr-corolla", group="4-door", phrasings=["gr corolla"], include=["gr corolla"]))
    monkeypatch.setattr(f, "db", lambda: st.con)
    monkeypatch.setattr(f, "saved_results", lambda con, cfg, searches: [])
    runner = FakeRunner(st)
    client = TestClient(create_app(st, runner, allow_any_client=True))
    return st, runner, client


def token(client, path="/"):
    html = client.get(path).text
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@pytest.mark.parametrize("path", ["/", "/results", "/searches", "/searches/new", "/settings", "/runs",
                                  "/status.json", "/manifest.webmanifest", "/static/app.css"])
def test_pages_render(env, path):
    _, _, client = env
    assert client.get(path).status_code == 200


def test_run_now_starts_run(env):
    _, runner, client = env
    r = client.post("/run", data={"csrf": token(client), "groups": "4-door"}, follow_redirects=False)
    assert r.status_code == 303 and runner.started == [(["4-door"], "manual")]


def test_run_now_too_soon_asks_to_confirm(env):
    _, runner, client = env
    runner.soon = True
    r = client.post("/run", data={"csrf": token(client), "groups": "4-door"})
    assert "Facebook may cut this short" in r.text and runner.started == []
    client.post("/run", data={"csrf": token(client), "groups": "4-door", "confirm": "1"})
    assert runner.started == [(["4-door"], "manual")]


def test_post_without_csrf_is_rejected(env):
    _, runner, client = env
    client.get("/")
    assert client.post("/run", data={"groups": "4-door"}).status_code == 403
    assert runner.started == []


def test_invalid_search_form_shows_errors_and_saves_nothing(env):
    st, _, client = env
    r = client.post("/searches/new", data={"csrf": token(client, "/searches/new"), "name": "", "group": "4-door",
                                           "phrasings": "", "include": "", "min_price": "abc", "max_price": "10",
                                           "max_mileage": "", "min_year": "2020", "max_year": "2010",
                                           "exclude": "", "sources": "facebook"})
    assert r.status_code == 400
    for msg in ("Name is required", "Add at least one search wording", "Min price must be a whole number",
                "Year from must not be after year to"):
        assert msg in r.text
    assert len(st.searches()) == 1


def test_create_edit_toggle_delete_search(env):
    st, _, client = env
    r = client.post("/searches/new", data={"csrf": token(client, "/searches/new"), "name": "type-r",
                                           "group": "4-door", "phrasings": "honda civic type r",
                                           "include": "type r", "min_price": "5000", "max_price": "45000",
                                           "max_mileage": "79000", "min_year": "2023", "max_year": "",
                                           "exclude": "", "sources": "facebook"}, follow_redirects=False)
    assert r.status_code == 303
    s = [x for x in st.searches() if x.name == "type-r"][0]
    client.post(f"/searches/{s.id}/toggle", data={"csrf": token(client, "/searches")})
    assert st.get_search(s.id).enabled is False
    client.post(f"/searches/{s.id}/delete", data={"csrf": token(client, "/searches")})
    assert st.get_search(s.id) is None


def test_settings_save_schedule(env):
    st, _, client = env
    client.post("/settings", data={"csrf": token(client, "/settings"), "every_hours": "2", "start_hour": "9",
                                   "end_hour": "21", "sched_groups": "4-door", "schedule_enabled": "on",
                                   "notify_enabled": "on", "phone": "on", "ntfy_topic": "fbm-x",
                                   "max_per_run": "5", "areas": ["phoenix", "tucson"], "min_gap_minutes": "45"})
    s = st.settings()
    assert (s["schedule"]["every_hours"], s["schedule"]["start_hour"], s["schedule"]["end_hour"]) == (2, 9, 21)
    assert s["notify"]["windows"] is False and s["notify"]["ntfy_topic"] == "fbm-x"
    assert s["locations"] == ["phoenix", "tucson"]


def test_non_tailscale_client_is_refused(tmp_path):
    st = Store(tmp_path / "t.db")
    client = TestClient(create_app(st, FakeRunner(st)))          # TestClient host is not allowed
    assert client.get("/").status_code == 403
    assert client.post("/run", data={}).status_code == 403


def test_run_history_detail(env):
    st, _, client = env
    rid = st.start_run("manual", ["4-door"])
    st.finish_run(rid, status="failed", error="RuntimeError: boom")
    assert "boom" in client.get(f"/runs/{rid}").text
    assert client.get("/runs/999").status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest tests/test_web.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.web'`.

- [ ] **Step 3: Implement `app/web.py`**

```python
"""Phone-first web UI. Only localhost and Tailscale clients are served; every form needs the CSRF token."""
import ipaddress
import secrets
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import fbm_scraper
from app.models import Search, parse_form
from app.scheduler import next_run
from app.store import AREA_NAMES, Store

HERE = Path(__file__).resolve().parent
ALLOWED_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]


def client_allowed(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return any(ip in net for net in ALLOWED_NETS)


def create_app(store: Store, runner, allow_any_client: bool = False) -> FastAPI:
    app = FastAPI(title="Marketplace Watcher", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals.update(age_text=fbm_scraper.age_text, area_names=AREA_NAMES)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not allow_any_client and not client_allowed(request.client.host if request.client else None):
            return HTMLResponse("Not available on this network", status_code=403)
        token = request.cookies.get("csrf") or secrets.token_urlsafe(24)
        request.state.csrf = token
        if request.method == "POST":
            form = await request.form()
            if not request.cookies.get("csrf") or form.get("csrf") != request.cookies.get("csrf"):
                return HTMLResponse("Form expired - go back and try again", status_code=403)
        response = await call_next(request)
        if "csrf" not in request.cookies:
            response.set_cookie("csrf", token, httponly=True, samesite="strict")
        return response

    def page(request: Request, name: str, status_code: int = 200, **ctx):
        ctx.update(request=request, csrf=request.state.csrf, tab=name.split(".")[0])
        return templates.TemplateResponse(request, name, ctx, status_code=status_code)

    def group_names() -> list[str]:
        return [g["name"] for g in store.groups()]

    # ---------------- Home
    def home_ctx():
        st = store.settings()
        new = []
        try:
            cfg = store.engine_config(st["default_groups"])
            new = [l for l in fbm_scraper.saved_results(fbm_scraper.db(), cfg, cfg["search"]) if l.is_new][:10]
        except Exception:
            pass
        return {"last": store.last_run(), "next": next_run(datetime.now(), st["schedule"]), "settings": st,
                "running": runner.running, "progress": runner.progress, "groups": group_names(), "new": new}

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return page(request, "home.html", **home_ctx())

    @app.get("/status.json")
    def status():
        last = store.last_run()
        return JSONResponse({"running": runner.running, "progress": runner.progress,
                             "last": {k: last[k] for k in ("id", "status", "started", "new")} if last else None})

    @app.post("/run")
    async def run_now(request: Request):
        form = await request.form()
        groups = form.getlist("groups") or store.settings()["default_groups"]
        if runner.running:
            return page(request, "home.html", message="A run is already in progress.", **home_ctx())
        if runner.too_soon() and not form.get("confirm"):
            return page(request, "home.html", confirm_groups=groups,
                        message="The last run was less than 45 minutes ago. Facebook may cut this short.",
                        **home_ctx())
        runner.start(groups, "manual")
        return RedirectResponse("/", status_code=303)

    @app.post("/toggle/schedule")
    def toggle_schedule():
        s = store.settings()["schedule"]
        store.set_setting("schedule", {**s, "enabled": not s.get("enabled", True)})
        return RedirectResponse("/", status_code=303)

    @app.post("/toggle/notify")
    def toggle_notify():
        n = store.settings()["notify"]
        store.set_setting("notify", {**n, "enabled": not n.get("enabled", True)})
        return RedirectResponse("/", status_code=303)

    # ---------------- Results
    @app.get("/results", response_class=HTMLResponse)
    def results(request: Request, group: str | None = None, sort: str = "new"):
        groups = group_names()
        group = group if group in groups else (store.settings()["default_groups"] or groups or [None])[0]
        cfg = store.engine_config([group] if group else None)
        items = fbm_scraper.saved_results(fbm_scraper.db(), cfg, cfg["search"])
        keys = {"price": lambda l: (l.price or 10**9), "miles": lambda l: (l.mileage if l.mileage is not None else 10**9),
                "year": lambda l: -(l.year or 0), "new": lambda l: (not l.is_new, l.listed_days if l.listed_days is not None else 10**6)}
        items.sort(key=keys.get(sort, keys["new"]))
        return page(request, "results.html", items=items, groups=groups, group=group, sort=sort)

    # ---------------- Searches
    @app.get("/searches", response_class=HTMLResponse)
    def searches(request: Request):
        by_group = {g["name"]: {"group": g, "searches": store.searches(g["name"])} for g in store.groups()}
        return page(request, "searches.html", by_group=by_group)

    def form_page(request, s: Search, errors=(), status_code=200):
        return page(request, "search_form.html", s=s, errors=list(errors), groups=group_names(),
                    status_code=status_code)

    @app.get("/searches/new", response_class=HTMLResponse)
    def new_search(request: Request):
        return form_page(request, Search(name="", group=(group_names() or ["4-door"])[0], phrasings=[], include=[]))

    @app.get("/searches/{sid}", response_class=HTMLResponse)
    def edit_search(request: Request, sid: int):
        s = store.get_search(sid)
        if not s:
            return HTMLResponse("No such search", status_code=404)
        return form_page(request, s)

    async def save(request: Request, sid: int | None):
        form = await request.form()
        data = {k: form.get(k, "") for k in ("name", "group", "phrasings", "include", "exclude", "min_price",
                                              "max_price", "max_mileage", "min_year", "max_year")}
        data["sources"] = form.getlist("sources") or ["facebook"]
        s, errors = parse_form(data)
        s.id = sid
        if sid is not None and store.get_search(sid):
            s.enabled = store.get_search(sid).enabled
        if errors:
            return form_page(request, s, errors, status_code=400)
        store.save_search(s)
        return RedirectResponse("/searches", status_code=303)

    @app.post("/searches/new")
    async def create_search(request: Request):
        return await save(request, None)

    @app.post("/searches/{sid}")
    async def update_search(request: Request, sid: int):
        return await save(request, sid)

    @app.post("/searches/{sid}/delete")
    def delete_search(sid: int):
        store.delete_search(sid)
        return RedirectResponse("/searches", status_code=303)

    @app.post("/searches/{sid}/toggle")
    def toggle_search(sid: int):
        s = store.get_search(sid)
        if s:
            store.set_search_enabled(sid, not s.enabled)
        return RedirectResponse("/searches", status_code=303)

    @app.post("/groups/{name}/toggle")
    def toggle_group(name: str):
        g = next((g for g in store.groups() if g["name"] == name), None)
        if g:
            store.set_group(name, enabled=not g["enabled"])
        return RedirectResponse("/searches", status_code=303)

    # ---------------- Settings
    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request):
        return page(request, "settings.html", settings=store.settings(), groups=group_names(),
                    all_areas=list(AREA_NAMES))

    @app.post("/settings")
    async def save_settings(request: Request):
        form = await request.form()

        def num(key, default, lo, hi):
            try:
                return min(hi, max(lo, int(str(form.get(key, default)))))
            except ValueError:
                return default
        st = store.settings()
        store.set_setting("schedule", {"enabled": form.get("schedule_enabled") == "on",
                                       "every_hours": num("every_hours", 3, 1, 24),
                                       "start_hour": num("start_hour", 8, 0, 23),
                                       "end_hour": num("end_hour", 22, 1, 24),
                                       "groups": form.getlist("sched_groups") or st["schedule"]["groups"]})
        store.set_setting("notify", {**st["notify"], "enabled": form.get("notify_enabled") == "on",
                                     "phone": form.get("phone") == "on", "windows": form.get("windows") == "on",
                                     "ntfy_topic": str(form.get("ntfy_topic", "")).strip(),
                                     "max_per_run": num("max_per_run", 5, 1, 50)})
        areas = [a for a in form.getlist("areas") if a in AREA_NAMES]
        if areas:
            store.set_setting("locations", areas)
        store.set_setting("min_gap_minutes", num("min_gap_minutes", 45, 0, 600))
        return RedirectResponse("/settings", status_code=303)

    # ---------------- Runs
    @app.get("/runs", response_class=HTMLResponse)
    def runs(request: Request):
        return page(request, "runs.html", runs=store.runs())

    @app.get("/runs/{rid}", response_class=HTMLResponse)
    def run_detail(request: Request, rid: int):
        r = store.get_run(rid)
        if not r:
            return HTMLResponse("No such run", status_code=404)
        return page(request, "run_detail.html", run=r)

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(HERE / "static" / "manifest.webmanifest", media_type="application/manifest+json")

    return app
```

- [ ] **Step 4: Create the templates and static files**

`app/templates/base.html`:
```html
<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#111111">
<link rel="manifest" href="/manifest.webmanifest"><link rel="icon" href="/static/icon.svg">
<link rel="apple-touch-icon" href="/static/icon.svg">
<link rel="stylesheet" href="/static/app.css">
<title>Marketplace Watcher</title>
</head><body>
<main>
{% if message %}<p class="msg">{{ message }}</p>{% endif %}
{% block content %}{% endblock %}
</main>
<nav class="tabs">
  <a href="/" class="{{ 'on' if tab == 'home' }}">Home</a>
  <a href="/results" class="{{ 'on' if tab == 'results' }}">Results</a>
  <a href="/searches" class="{{ 'on' if tab in ('searches', 'search_form') }}">Searches</a>
  <a href="/settings" class="{{ 'on' if tab == 'settings' }}">Settings</a>
  <a href="/runs" class="{{ 'on' if tab in ('runs', 'run_detail') }}">Runs</a>
</nav>
</body></html>
```

`app/templates/home.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>Marketplace Watcher</h1>
<section class="card">
  {% if running %}
    <p><b>Running:</b> <span id="stage">{{ progress.stage }}</span> <span id="count">{{ progress.done }}/{{ progress.total }}</span></p>
    <script>setInterval(async()=>{const s=await (await fetch('/status.json')).json();
      if(!s.running){location.reload();return}
      document.getElementById('stage').textContent=s.progress.stage;
      document.getElementById('count').textContent=s.progress.done+'/'+s.progress.total},3000)</script>
  {% elif last %}
    <p><b>Last run:</b> {{ last.started[:16].replace('T', ' ') }} &middot; {{ last.status }}
      {% if last.status == 'limited' %}<span class="warn">Facebook limited this run</span>{% endif %}
      &middot; {{ last.new }} new</p>
  {% else %}<p>No runs yet.</p>{% endif %}
  <p><b>Next scheduled run:</b> {{ next.strftime('%a %I:%M %p') if next else 'schedule off' }}</p>
  {% if confirm_groups %}
  <form method="post" action="/run"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="confirm" value="1">
    {% for g in confirm_groups %}<input type="hidden" name="groups" value="{{ g }}">{% endfor %}
    <button class="big">Run anyway</button></form>
  {% else %}
  <form method="post" action="/run"><input type="hidden" name="csrf" value="{{ csrf }}">
    <div class="chips">{% for g in groups %}<label><input type="checkbox" name="groups" value="{{ g }}" {{ 'checked' if g in settings.default_groups }}> {{ g }}</label>{% endfor %}</div>
    <button class="big" {{ 'disabled' if running }}>Run now</button></form>
  {% endif %}
  <div class="row">
    <form method="post" action="/toggle/schedule"><input type="hidden" name="csrf" value="{{ csrf }}">
      <button>Schedule: {{ 'on' if settings.schedule.enabled else 'off' }}</button></form>
    <form method="post" action="/toggle/notify"><input type="hidden" name="csrf" value="{{ csrf }}">
      <button>Alerts: {{ 'on' if settings.notify.enabled else 'off' }}</button></form>
  </div>
</section>
<h2>Newest finds</h2>
{% for l in new %}
  <a class="item" href="{{ l.url }}" target="_blank" rel="noopener"><b>${{ '{:,}'.format(l.price) }}</b> {{ l.title }}
  <small>{{ '{:,} mi'.format(l.mileage) if l.mileage is not none else '' }} &middot; {{ l.location }} &middot; {{ age_text(l.listed_days) }}</small></a>
{% else %}<p class="muted">Nothing new right now.</p>{% endfor %}
{% endblock %}
```

`app/templates/results.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>Results</h1>
<div class="chips">{% for g in groups %}<a class="chip {{ 'on' if g == group }}" href="/results?group={{ g|urlencode }}&sort={{ sort }}">{{ g }}</a>{% endfor %}</div>
<div class="chips">{% for k, label in [('new','Newest'),('price','Price'),('miles','Miles'),('year','Year')] %}
  <a class="chip {{ 'on' if sort == k }}" href="/results?group={{ group|urlencode }}&sort={{ k }}">{{ label }}</a>{% endfor %}</div>
<p class="muted">{{ items|length }} listings</p>
<div class="grid">
{% for l in items %}
  <a class="listing" href="{{ l.url }}" target="_blank" rel="noopener">
    {% if l.image %}<img src="{{ l.image }}" loading="lazy" referrerpolicy="no-referrer" alt="">{% endif %}
    <div><b>${{ '{:,}'.format(l.price) }}</b>{% if l.is_new %} <span class="new">NEW</span>{% endif %}
    <div>{{ l.title }}</div>
    <small>{{ '{:,} mi'.format(l.mileage) if l.mileage is not none else 'miles ?' }} &middot; {{ l.location }} &middot; {{ age_text(l.listed_days) }}</small></div>
  </a>
{% else %}<p class="muted">No listings for this group yet - run it from Home.</p>{% endfor %}
</div>
{% endblock %}
```

`app/templates/searches.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>Searches</h1>
<p><a class="button" href="/searches/new">+ Add search</a></p>
{% for name, g in by_group.items() %}
<section class="card">
  <div class="row"><h2>{{ name }}</h2>
    <form method="post" action="/groups/{{ name|urlencode }}/toggle"><input type="hidden" name="csrf" value="{{ csrf }}">
      <button>{{ 'On' if g.group.enabled else 'Off' }}</button></form></div>
  {% for s in g.searches %}
  <div class="row">
    <a href="/searches/{{ s.id }}">{{ s.name }}</a>
    <small>{{ '$' ~ '{:,}'.format(s.max_price) if s.max_price else 'no cap' }} &middot; {{ '{:,}'.format(s.max_mileage) ~ ' mi' if s.max_mileage else 'any miles' }}</small>
    <form method="post" action="/searches/{{ s.id }}/toggle"><input type="hidden" name="csrf" value="{{ csrf }}">
      <button>{{ 'On' if s.enabled else 'Off' }}</button></form>
  </div>
  {% endfor %}
</section>
{% endfor %}
{% endblock %}
```

`app/templates/search_form.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>{{ 'Edit ' ~ s.name if s.id else 'New search' }}</h1>
{% if errors %}<ul class="errors">{% for e in errors %}<li>{{ e }}</li>{% endfor %}</ul>{% endif %}
<form method="post" action="/searches/{{ s.id if s.id else 'new' }}" class="form">
  <input type="hidden" name="csrf" value="{{ csrf }}">
  <label>Name <input name="name" value="{{ s.name }}"></label>
  <label>Group <input name="group" value="{{ s.group }}" list="groups"></label>
  <datalist id="groups">{% for g in groups %}<option value="{{ g }}">{% endfor %}</datalist>
  <label>Search wordings (one per line) <textarea name="phrasings" rows="3">{{ s.phrasings|join('\n') }}</textarea></label>
  <label>Must include (model words, comma separated) <input name="include" value="{{ s.include|join(', ') }}"></label>
  <label>Exclude words <input name="exclude" value="{{ s.exclude|join(', ') }}"></label>
  <div class="row">
    <label>Min price <input name="min_price" inputmode="numeric" value="{{ s.min_price if s.min_price is not none }}"></label>
    <label>Max price <input name="max_price" inputmode="numeric" value="{{ s.max_price if s.max_price is not none }}"></label>
  </div>
  <label>Max miles <input name="max_mileage" inputmode="numeric" value="{{ s.max_mileage if s.max_mileage is not none }}"></label>
  <div class="row">
    <label>Year from <input name="min_year" inputmode="numeric" value="{{ s.min_year if s.min_year is not none }}"></label>
    <label>Year to <input name="max_year" inputmode="numeric" value="{{ s.max_year if s.max_year is not none }}"></label>
  </div>
  <fieldset><legend>Sources</legend>
    <label><input type="checkbox" name="sources" value="facebook" {{ 'checked' if 'facebook' in s.sources }}> Facebook Marketplace</label>
  </fieldset>
  <button class="big">Save</button>
</form>
{% if s.id %}
<form method="post" action="/searches/{{ s.id }}/delete" onsubmit="return confirm('Delete {{ s.name }}?')">
  <input type="hidden" name="csrf" value="{{ csrf }}"><button class="danger">Delete search</button></form>
{% endif %}
{% endblock %}
```

`app/templates/settings.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>Schedule & settings</h1>
<form method="post" action="/settings" class="form">
  <input type="hidden" name="csrf" value="{{ csrf }}">
  <h2>Schedule</h2>
  <label><input type="checkbox" name="schedule_enabled" {{ 'checked' if settings.schedule.enabled }}> Run on a schedule</label>
  <div class="row">
    <label>Every (hours) <input name="every_hours" inputmode="numeric" value="{{ settings.schedule.every_hours }}"></label>
    <label>From (hour) <input name="start_hour" inputmode="numeric" value="{{ settings.schedule.start_hour }}"></label>
    <label>Until (hour) <input name="end_hour" inputmode="numeric" value="{{ settings.schedule.end_hour }}"></label>
  </div>
  <fieldset><legend>Groups on the schedule</legend>
    {% for g in groups %}<label><input type="checkbox" name="sched_groups" value="{{ g }}" {{ 'checked' if g in settings.schedule.groups }}> {{ g }}</label>{% endfor %}
  </fieldset>
  <label>Minimum minutes between runs <input name="min_gap_minutes" inputmode="numeric" value="{{ settings.min_gap_minutes }}"></label>
  <h2>Notifications</h2>
  <label><input type="checkbox" name="notify_enabled" {{ 'checked' if settings.notify.enabled }}> Alerts on</label>
  <label><input type="checkbox" name="phone" {{ 'checked' if settings.notify.phone }}> Phone (ntfy)</label>
  <label><input type="checkbox" name="windows" {{ 'checked' if settings.notify.windows }}> PC pop-ups</label>
  <label>ntfy topic <input name="ntfy_topic" value="{{ settings.notify.ntfy_topic }}"></label>
  <label>Max alerts per run <input name="max_per_run" inputmode="numeric" value="{{ settings.notify.max_per_run }}"></label>
  <h2>Areas</h2>
  {% for a in all_areas %}<label><input type="checkbox" name="areas" value="{{ a }}" {{ 'checked' if a in settings.locations }}> {{ area_names[a] }}</label>{% endfor %}
  <button class="big">Save settings</button>
</form>
{% endblock %}
```

`app/templates/runs.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>Run history</h1>
{% for r in runs %}
  <a class="item" href="/runs/{{ r.id }}"><b>{{ r.started[:16].replace('T', ' ') }}</b> {{ r.trigger }} &middot;
    <span class="{{ 'warn' if r.status in ('limited', 'failed') }}">{{ r.status }}</span>
    <small>{{ r.pages }} pages, {{ r.cut_short }} cut short, {{ r.new }} new</small></a>
{% else %}<p class="muted">No runs yet.</p>{% endfor %}
{% endblock %}
```

`app/templates/run_detail.html`:
```html
{% extends "base.html" %}{% block content %}
<h1>Run {{ run.id }}</h1>
<section class="card">
  <p>Started {{ run.started }} &middot; finished {{ run.finished or '-' }}</p>
  <p>Trigger: {{ run.trigger }} &middot; groups: {{ run.groups|join(', ') }}</p>
  <p>Status: <b>{{ run.status }}</b> &middot; {{ run.pages }} pages &middot; {{ run.cut_short }} cut short &middot; {{ run.new }} new</p>
  {% if run.seconds %}<p>Time: searching {{ '%.0f'|format(run.seconds.searching or 0) }}s, reading posts {{ '%.0f'|format(run.seconds.reading or 0) }}s</p>{% endif %}
  {% if run.error %}<pre class="error">{{ run.error }}</pre>{% endif %}
</section>
{% endblock %}
```

`app/static/app.css`:
```css
:root{--bg:#111;--fg:#eee;--card:#1d1d1d;--muted:#999;--accent:#4a8cff;--warn:#e0a030;--bad:#e05050}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px system-ui,sans-serif}
main{padding:16px 16px 84px;max-width:900px;margin:auto}h1{font-size:22px}h2{font-size:18px;margin:16px 0 8px}
a{color:var(--accent)}.muted{color:var(--muted)}small{color:var(--muted);display:block}
.card{background:var(--card);border-radius:12px;padding:12px 14px;margin:12px 0}
.row{display:flex;gap:8px;align-items:center;justify-content:space-between;flex-wrap:wrap}
button,.button{background:#262626;color:var(--fg);border:1px solid #444;border-radius:8px;padding:10px 14px;font-size:15px;text-decoration:none}
button.big{width:100%;background:var(--accent);border:0;font-weight:600;margin:8px 0}button.danger{border-color:var(--bad);color:var(--bad)}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}.chip{padding:6px 10px;border:1px solid #444;border-radius:16px;text-decoration:none;color:var(--fg)}
.chip.on{border-color:var(--accent)}.warn{color:var(--warn)}.msg{background:#2a2410;border:1px solid var(--warn);padding:10px;border-radius:8px}
.item{display:block;background:var(--card);border-radius:10px;padding:10px 12px;margin:8px 0;color:var(--fg);text-decoration:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}
.listing{background:var(--card);border-radius:10px;overflow:hidden;color:var(--fg);text-decoration:none}
.listing img{width:100%;aspect-ratio:4/3;object-fit:cover;background:#333;display:block}.listing>div{padding:10px}
.new{background:#2e7d32;font-size:11px;padding:2px 6px;border-radius:4px}
.form label{display:block;margin:10px 0}.form input:not([type=checkbox]),.form textarea{width:100%;padding:10px;border-radius:8px;border:1px solid #444;background:#1a1a1a;color:var(--fg);font-size:16px}
.errors{background:#2a1414;border:1px solid var(--bad);border-radius:8px;padding:10px 10px 10px 28px}pre.error{white-space:pre-wrap;color:var(--bad)}
fieldset{border:1px solid #333;border-radius:8px}
.tabs{position:fixed;bottom:0;left:0;right:0;display:flex;background:#181818;border-top:1px solid #333;padding-bottom:env(safe-area-inset-bottom)}
.tabs a{flex:1;text-align:center;padding:14px 0;color:var(--muted);text-decoration:none;font-size:14px}.tabs a.on{color:var(--fg);font-weight:600}
```

`app/static/manifest.webmanifest`:
```json
{"name": "Marketplace Watcher", "short_name": "Watcher", "start_url": "/", "display": "standalone",
 "background_color": "#111111", "theme_color": "#111111",
 "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml"}]}
```

`app/static/icon.svg`:
```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100" rx="20" fill="#4a8cff"/><path d="M18 62l8-18c2-5 6-8 12-8h24c6 0 10 3 12 8l8 18v12h-8v-6H34v6h-8V62z" fill="#fff"/><circle cx="34" cy="62" r="5" fill="#4a8cff"/><circle cx="66" cy="62" r="5" fill="#4a8cff"/></svg>
```

- [ ] **Step 5: Run tests**

Run: `python -m pytest tests/test_web.py -q`
Expected: all pass (9 page renders + 8 behaviour tests).
Run: `python -m pytest tests -q`
Expected: everything passes.

- [ ] **Step 6: Commit**

```bash
git add app/web.py app/templates app/static tests/test_web.py
git commit -m "feat(app): phone-first web UI with access guard and CSRF"
```

---

### Task 7: Launcher, install, switch-over and docs

**Files:**
- Create: `run_app.pyw`, `install_app.ps1`, `APP.md`
- Test: manual smoke checks (below) + existing live check

**Interfaces:**
- Consumes: `Store`, `Runner`, `Scheduler`, `create_app` (Tasks 3-6); `fbm_scraper.DB_PATH`, `ROOT`.
- Produces: the app served on `0.0.0.0:8787` (access limited by the guard), started at logon by task "Marketplace app"; old task "Marketplace 4-door alerts" removed.

- [ ] **Step 1: Create `run_app.pyw`**

```python
"""Start the Marketplace Watcher app: import config once, start the scheduler, serve on :8787.
Run hidden at logon (install_app.ps1) or by hand: pythonw run_app.pyw   (logs: logs/app.log)"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
(ROOT / "logs").mkdir(exist_ok=True)
log = open(ROOT / "logs" / "app.log", "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log                    # pythonw has no console

import uvicorn  # noqa: E402

import fbm_scraper  # noqa: E402
from app.runner import Runner  # noqa: E402
from app.scheduler import Scheduler  # noqa: E402
from app.store import Store  # noqa: E402
from app.web import create_app  # noqa: E402

store = Store(fbm_scraper.DB_PATH)
if store.import_config_once(ROOT / "config.toml"):
    print("imported config.toml into the app database")
runner = Runner(store)
Scheduler(store, runner).start()
uvicorn.run(create_app(store, runner), host="0.0.0.0", port=8787, log_config=None, access_log=False)
```

- [ ] **Step 2: Create `install_app.ps1`**

```powershell
# Install the Marketplace Watcher app: start at logon, replace the old scheduled task, allow Tailscale.
# Run in PowerShell from the scraper folder. The firewall rule needs an elevated (admin) PowerShell.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = (Get-Command pythonw.exe).Source

Unregister-ScheduledTask -TaskName "Marketplace 4-door alerts" -Confirm:$false -ErrorAction SilentlyContinue

$action  = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$dir\run_app.pyw`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0 -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "Marketplace app" -Description "Marketplace Watcher web app on port 8787 (Tailscale)" `
  -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Marketplace app"

try {
  New-NetFirewallRule -DisplayName "Marketplace app (Tailscale)" -Direction Inbound -Protocol TCP -LocalPort 8787 `
    -RemoteAddress 100.64.0.0/10 -Action Allow -ErrorAction Stop | Out-Null
  "Firewall rule added."
} catch { "Firewall rule not added (run this script as administrator to add it): $($_.Exception.Message)" }
"Installed. Open http://localhost:8787 on this PC, or http://<pc-name>:8787 on your phone over Tailscale."
```

- [ ] **Step 3: Create `APP.md`**

```markdown
# Marketplace Watcher app

## Install (once)
1. `python -m pip install --user -r requirements.txt`
2. Install Tailscale on this PC and your phone, same account.
3. In an **administrator** PowerShell in this folder: `.\install_app.ps1`
4. On this PC open http://localhost:8787. On the phone open `http://<this PC's name>:8787` (Tailscale app shows the
   name), then Share -> **Add to Home Screen**.

## Use
- **Home**: Run now, last/next run, schedule and alert switches, newest finds.
- **Results**: listings per group, sort by newest/price/miles/year.
- **Searches**: add/edit/delete searches, switch searches or whole groups on/off.
- **Settings**: schedule (every N hours, active hours, groups), alerts (phone/PC, ntfy topic), areas.
- **Runs**: history with status ok / limited / failed and errors.

Your searches now live in the app's database (seen.db); `config.toml` was imported on first start and is only
used by the command-line tool (`python fbm_scraper.py`).

## Stop / uninstall
`Stop-ScheduledTask -TaskName "Marketplace app"`; `Unregister-ScheduledTask -TaskName "Marketplace app"`.
```

- [ ] **Step 4: Smoke test by hand**

Run: `python -c "import runpy; runpy.run_path('run_app.pyw')"` in one terminal (or `pythonw run_app.pyw`).
Then in another terminal:
Run: `python -c "import httpx; r=httpx.get('http://127.0.0.1:8787/'); print(r.status_code, 'Marketplace Watcher' in r.text)"`
Expected: `200 True`.
Run: `python -c "import httpx; print(httpx.get('http://127.0.0.1:8787/searches').text.count('href=\"/searches/'))"`
Expected: a number equal to the searches imported from `config.toml` + 1 (the "Add search" link).
Open http://localhost:8787 in a browser, tap **Run now** (4-door), wait for the progress line, then check **Runs**
shows the run `ok` and **Results** shows the 4-door listings. Stop the server (Ctrl+C / end the pythonw process).

- [ ] **Step 5: Install and verify the switch-over**

Run (admin PowerShell): `.\install_app.ps1`
Expected: `Installed.` and `Firewall rule added.`
Run: `Get-ScheduledTask -TaskName "Marketplace 4-door alerts" -ErrorAction SilentlyContinue`
Expected: no output (old task removed).
Run: `(Get-ScheduledTask -TaskName "Marketplace app").State`
Expected: `Running`.

- [ ] **Step 6: Regression check of the engine**

Run: `python -m pytest tests -q`
Expected: all pass.
Run (first Facebook session of the day): `python tests/live_check.py --runs 1`
Expected: 0 pages cut short; GR Corolla / Type R / Integra counts in line with `tests/README.md`.

- [ ] **Step 7: Commit**

```bash
git add run_app.pyw install_app.ps1 APP.md
git commit -m "feat(app): launcher, installer and docs; app replaces the scheduled task"
```
