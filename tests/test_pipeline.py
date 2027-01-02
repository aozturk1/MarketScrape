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
                   mileage INTEGER, last_seen TEXT, data TEXT, listed_at TEXT, transmission TEXT, description TEXT, color TEXT)""")
    con.execute("CREATE TABLE unsorted_jobs (job TEXT PRIMARY KEY)")
    return con


CFG = {"locations": ["phoenix"], "filters": {"min_price": 1000}, "keep_days": 14, "new_days": 7,
       "search": [{"name": "gr-corolla", "group": "4-door", "query": "gr corolla",
                   "url_params": {"minPrice": 5000, "maxPrice": 45000},
                   "filters": {"include_any": ["gr corolla"], "max_price": 45000}}]}


class FakeCtx:
    pages = []

    def clear_cookies(self):
        pass

    def route(self, *a):
        pass

    def close(self):
        pass


class FakePW:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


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
    con.execute("INSERT INTO seen (id, first_seen, last_seen, data, listed_at, mileage, description, transmission) VALUES (?,?,?,?,?,?,?,?)",
                ("21", now.isoformat(), now.isoformat(), json.dumps(data),
                 (now - timedelta(days=2)).date().isoformat(), 12000, "", "manual"))
    res = f.saved_results(con, CFG, CFG["search"])
    assert [l.id for l in res] == ["21"] and res[0].mileage == 12000 and res[0].listed_days == 2
    assert res[0].transmission == "manual"


def test_report_calls_progress_hook_and_ignores_errors(monkeypatch):
    seen = []
    monkeypatch.setattr(f, "PROGRESS", lambda stage, done, total: seen.append((stage, done, total)))
    f.report("searching", 3, 40)
    monkeypatch.setattr(f, "PROGRESS", lambda *a: 1 / 0)
    f.report("searching", 4, 40)               # must not raise
    assert seen == [("searching", 3, 40)]


def test_engine_db_uses_wal_and_busy_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(f, "DB_PATH", tmp_path / "seen.db")
    con = f.db()
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000
