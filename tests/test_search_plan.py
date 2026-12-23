"""Offline tests for how a run plans and merges its search pages (fake Facebook, no network)."""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402


def fake_con():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE seen (id TEXT PRIMARY KEY, data TEXT)")
    con.execute("CREATE TABLE unsorted_jobs (job TEXT PRIMARY KEY)")
    return con


def card(i, title):
    return {"id": str(i), "text": f"$30,000\n{title}\nPhoenix, AZ", "img": ""}


CFG = {"locations": ["phoenix", "tucson"], "filters": {}, "max_tabs": 64, "batch_pause": 0,
       "search": []}
GRC = {"name": "gr-corolla", "group": "4-door", "query": "toyota gr corolla",
       "queries": ["toyota gr corolla", "gr corolla"], "url_params": {"minPrice": 5000, "maxPrice": 45000},
       "filters": {"include_any": ["gr corolla"]}}


def test_merge_pages_adds_without_duplicates():
    found = {"a": [card(1, "x"), card(2, "y")]}
    f.merge_pages(found, {"a": [card(2, "y"), card(3, "z")], "b": [card(4, "w")]})
    assert [c["id"] for c in found["a"]] == ["1", "2", "3"] and [c["id"] for c in found["b"]] == ["4"]


def test_every_phrasing_and_city_gets_a_page_and_results_merge(monkeypatch):
    seen_urls = {}

    def fake_scrape(ctx, urls, scrolls, max_tabs, words, pause):
        seen_urls.update(urls)
        # each phrasing finds a different GR Corolla, plus one both find
        return {j: [card(100, "2024 Toyota gr corolla"),
                    card(200 if "%23" not in u and "query=gr+corolla" in u else 300, "2025 Toyota gr corolla")]
                + [card(900 + n, "2019 Honda civic") for n in range(40)]          # full page, not "cut short"
                for j, u in urls.items()}

    monkeypatch.setattr(f, "scrape_in_batches", fake_scrape)
    cards, found, filters = f.search_all(None, CFG, [GRC], fake_con())
    assert sorted(found) == ["gr-corolla#1@phoenix", "gr-corolla#1@tucson", "gr-corolla@phoenix", "gr-corolla@tucson"]
    assert any("query=gr+corolla" in u for u in seen_urls.values())
    assert any("query=toyota+gr+corolla" in u for u in seen_urls.values())
    ids = {c["id"] for c in cards["gr-corolla"]}
    assert {"100", "200", "300"} <= ids                       # merged across phrasings, no duplicates
    assert len(cards["gr-corolla"]) == len(ids)


def test_second_pass_merges_new_cards(monkeypatch):
    calls = []

    def fake_scrape(ctx, urls, scrolls, max_tabs, words, pause):
        calls.append(1)
        extra = [card(500, "2024 Toyota gr corolla")] if len(calls) == 2 else []   # only pass 2 sees it
        return {j: [card(100, "2024 Toyota gr corolla")] + extra + [card(900 + n, "x") for n in range(40)]
                for j in urls}

    monkeypatch.setattr(f, "scrape_in_batches", fake_scrape)
    monkeypatch.setattr(f, "reset_fb_session", lambda ctx: None)
    monkeypatch.setattr(f.time, "sleep", lambda s: None)
    cards, _, _ = f.search_all(None, {**CFG, "passes": 2, "pass_gap": 0}, [{**GRC, "queries": None}], fake_con())
    assert len(calls) == 2 and "500" in {c["id"] for c in cards["gr-corolla"]}


def test_config_runs_in_at_most_two_batches():
    import tomllib
    cfg = tomllib.loads((ROOT / "config.example.toml").read_text())
    pages = sum(len(s.get("queries") or [s["query"]]) for s in cfg["search"]
                if s.get("group") in cfg["default_groups"]) * len(cfg["locations"])
    assert 2 * cfg["max_tabs"] >= pages, f"{pages} pages would need more than two batches"
