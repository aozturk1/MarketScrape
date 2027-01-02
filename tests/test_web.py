import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402
from app.models import Search  # noqa: E402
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
    client = TestClient(create_app(st, runner, allow_any_client=True), base_url="http://localhost")
    return st, runner, client


def token(client, path="/settings"):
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


# ---------------- final-review fixes

def test_duplicate_search_name_shows_error_not_500(env):
    st, _, client = env
    form = {"group": "4-door", "phrasings": "gr corolla", "include": "gr corolla", "min_price": "", "max_price": "",
            "max_mileage": "", "min_year": "", "max_year": "", "exclude": "", "sources": "facebook"}
    r = client.post("/searches/new", data={"csrf": token(client, "/searches/new"), "name": "gr-corolla", **form})
    assert r.status_code == 400 and "A search with this name already exists" in r.text
    assert len(st.searches()) == 1


def test_schedule_hours_that_never_run_are_rejected(env):
    st, _, client = env
    r = client.post("/settings", data={"csrf": token(client, "/settings"), "every_hours": "3", "start_hour": "22",
                                       "end_hour": "6", "sched_groups": "4-door", "schedule_enabled": "on",
                                       "min_gap_minutes": "45", "areas": "phoenix", "max_per_run": "5"})
    assert r.status_code == 400 and "Until must be later than From" in r.text
    assert (st.settings()["schedule"]["start_hour"], st.settings()["schedule"]["end_hour"]) == (8, 22)


def test_results_prefer_saved_thumbnail(env, monkeypatch, tmp_path):
    st, _, client = env
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    (thumbs / "77.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(f, "THUMB_DIR", thumbs)
    l = f.Listing(id="77", url="u", title="2024 Toyota gr corolla", price=30000, image="https://cdn/expiring.jpg")
    monkeypatch.setattr(f, "saved_results", lambda con, cfg, searches: [l])
    html = client.get("/?group=4-door").text
    assert 'src="/thumbs/77.jpg"' in html and "expiring" not in html
    assert client.get("/thumbs/77.jpg").content == b"jpg"


@pytest.mark.parametrize("host,ok", [("localhost:8787", True), ("127.0.0.1:8787", True),
                                     ("mypc.tail1234.ts.net:8787", True), ("100.101.2.3:8787", True),
                                     ("evil.example.com", False), ("rebind.attacker.net:8787", False)])
def test_host_header_must_be_ours(env, host, ok):
    _, _, client = env
    assert (client.get("/", headers={"host": host}).status_code == 200) is ok


def test_ip_guard_with_real_addresses(tmp_path):
    from app.web import client_allowed
    assert client_allowed("127.0.0.1") and client_allowed("100.101.2.3") and client_allowed("::1")
    assert not client_allowed("192.168.1.5") and not client_allowed("8.8.8.8") and not client_allowed("testclient")


# ---------------- UI: keep scroll position, menu placement

def test_pages_restore_scroll_after_a_toggle(env):
    _, _, client = env
    html = client.get("/searches").text
    assert "sessionStorage" in html and "scrollTo" in html          # remembers scroll across the reload


def test_menu_moves_to_top_on_wide_screens(env):
    _, _, client = env
    css = client.get("/static/app.css").text
    assert "@media (min-width:" in css and ".tabs{top:0" in css.replace(" ", "")


def test_settings_say_they_were_saved(env):
    st, _, client = env
    form = {"csrf": token(client, "/settings"), "every_hours": "3", "start_hour": "8", "end_hour": "22",
            "sched_groups": "4-door", "min_gap_minutes": "45", "areas": "phoenix", "max_per_run": "5"}
    assert "Settings saved." in client.post("/settings", data=form).text
    assert "Settings saved." not in client.get("/settings").text


def test_settings_show_progress_while_running(env):
    _, runner, client = env
    runner.running, runner.progress = True, {"stage": "searching", "done": 17, "total": 40, "run_id": 1}
    html = client.get("/settings").text
    assert '"done": 17' in html and "Run now" not in html


def test_listing_without_price_or_miles_still_renders(env, monkeypatch):
    _, _, client = env
    l = f.Listing(id="5", url="u", title="2024 <b>GR</b> Corolla", is_new=True)
    monkeypatch.setattr(f, "saved_results", lambda con, cfg, searches: [l])
    for path in ("/", "/?group=4-door&sort=price"):
        html = client.get(path).text
        assert "No price" in html and "Miles not listed" in html and "<b>GR</b>" not in html


def test_switches_show_their_state(env):
    st, _, client = env
    sid = st.searches()[0].id
    assert 'aria-checked="true" aria-label="GR Corolla"' in client.get("/searches").text
    html = client.post(f"/searches/{sid}/toggle", data={"csrf": token(client, "/searches")}).text
    assert 'aria-checked="false" aria-label="GR Corolla"' in html


def test_searches_show_the_last_run_of_each_group(env):
    st, _, client = env
    st.save_search(Search(name="brz", group="Twins", phrasings=["brz"], include=["brz"]))
    st.save_search(Search(name="xterra", group="Overland", phrasings=["xterra"], include=["xterra"]))
    old = st.start_run("schedule", ["4-door"])
    both = st.start_run("manual", ["Twins", "4-door"])
    twins = st.start_run("manual", ["Twins"])
    st.finish_run(old, status="ok")
    st.finish_run(both, status="limited", new=2)
    st.finish_run(twins, status="ok", new=18)
    html = client.get("/searches").text
    assert sorted(re.findall(r'href="/runs/(\d+)"', html)) == [str(both), str(twins)]
    assert "Limited by Facebook" in html and "18 new" in html and "Not run yet" in html


def test_runs_page_is_gone_but_details_remain(env):
    st, _, client = env
    rid = st.start_run("manual", ["4-door"])
    r = client.get("/runs", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/searches"      # old bookmarks
    assert 'href="/runs"' not in client.get("/").text
    assert client.get(f"/runs/{rid}").status_code == 200


def test_home_is_only_results_and_settings_runs_things(env):
    _, _, client = env
    home, settings = client.get("/").text, client.get("/settings").text
    assert "<form" not in home and "Sort by" in home
    assert "Run now" in settings and "Not checked yet" in settings
    menu = re.search(r'<nav class="tabs".*?</nav>', home, re.S).group(0)
    assert re.findall(r'href="(/[^"]*)"', menu) == ["/", "/searches", "/settings"]


def test_old_results_link_keeps_its_group_and_sort(env):
    _, _, client = env
    r = client.get("/results?group=4-door&sort=price", follow_redirects=False)
    assert r.headers["location"] == "/?group=4-door&sort=price"
    assert client.get("/results", follow_redirects=False).headers["location"] == "/"


def test_starting_a_run_goes_to_its_progress(env):
    _, _, client = env
    r = client.post("/run", data={"csrf": token(client), "groups": "4-door"}, follow_redirects=False)
    assert r.headers["location"] == "/settings"


def test_home_screen_icon_and_name(env):
    _, _, client = env
    m = client.get("/manifest.webmanifest").json()
    assert (m["name"], m["short_name"]) == ("MarketScrape", "MScrape")
    html = client.get("/").text
    assert 'name="apple-mobile-web-app-title" content="MScrape"' in html
    apple = re.search(r'rel="apple-touch-icon" href="([^"]+)"', html).group(1)      # iPhones ignore SVG icons
    for url in [apple] + [i["src"] for i in m["icons"] if i["type"] == "image/png"]:
        assert client.get(url).content.startswith(b"\x89PNG"), url


def test_group_switch_controls_its_searches(env):
    st, _, client = env
    for n in ("civic", "integra"):
        st.save_search(Search(name=n, group="4-door", phrasings=[n], include=[n]))
    ids = {s.name: s.id for s in st.searches()}
    group = "/groups/4-door/toggle"

    def tap(url):
        """Tap a switch; return (group on?, searches shown on, searches a run would use)."""
        html = client.post(url, data={"csrf": token(client, "/searches")}).text
        shown = dict((label, v == "true") for v, label in re.findall(r'aria-checked="(\w+)" aria-label="([^"]+)"', html))
        main = shown.pop("4-door group")
        return main, sorted(k for k, v in shown.items() if v), sorted(s["name"] for s in st.engine_config()["search"])

    assert tap(f"/searches/{ids['civic']}/toggle") == (True, ["GR Corolla", "Integra"], ["gr-corolla", "integra"])
    assert tap(group) == (False, [], [])
    assert tap(group) == (True, ["GR Corolla", "Integra"], ["gr-corolla", "integra"])      # civic stays off
    assert tap(group) == (False, [], [])
    assert tap(f"/searches/{ids['civic']}/toggle") == (True, ["Civic"], ["civic"])         # only the one tapped
    assert tap(f"/searches/{ids['civic']}/toggle") == (False, [], [])                      # last one off -> group off
    assert tap(group) == (True, ["Civic", "GR Corolla", "Integra"], ["civic", "gr-corolla", "integra"])


def test_color_switch_survives_an_edit(env):
    st, _, client = env
    s = st.searches()[0]
    url = f"/searches/{s.id}"
    form = {"name": s.name, "group": s.group, "phrasings": "\n".join(s.phrasings), "include": ", ".join(s.include)}
    client.post(url, data={**form, "csrf": token(client, url), "colorful_only": "on"})
    assert st.get_search(s.id).colorful_only
    assert re.search(r'name="colorful_only"[^>]*checked', client.get(url).text)
    client.post(url, data={**form, "csrf": token(client, url)})
    assert not st.get_search(s.id).colorful_only


def test_home_labels_prices_only_where_there_is_something_to_compare(env, monkeypatch):
    _, _, client = env
    cars = [f.Listing("1", "u", title="2023 Honda civic type r", price=44000, year=2023, mileage=16048),
            f.Listing("2", "u", title="2020 Toyota camry", price=18000, year=2020, mileage=40000)]
    monkeypatch.setattr(f, "saved_results", lambda con, cfg, searches: list(cars))
    home = client.get("/").text
    assert home.count('class="deal') == 1 and "Fair price" in home and "Usually $44,400" in home
    assert "January 2027" in home
    cars.pop(0)
    assert "January 2027" not in client.get("/").text


def test_home_hides_overpriced_cars_and_says_how_many(env, monkeypatch):
    _, _, client = env
    cars = [f.Listing("1", "u", title="2023 Honda civic type r", price=47588, year=2023, mileage=16048),
            f.Listing("2", "u", title="2025 Honda civic type r", price=46000, year=2025, mileage=24187)]
    monkeypatch.setattr(f, "saved_results", lambda con, cfg, searches: list(cars))
    home = client.get("/").text
    assert "$47,588" not in home and "$46,000" in home
    assert "1 listing<" in home and "1 overpriced car hidden" in home
