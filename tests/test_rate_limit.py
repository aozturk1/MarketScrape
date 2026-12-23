"""When Facebook answers scrolling with "Rate limit exceeded", stop asking. Its page retries refused
requests nonstop (~80 in 10s per tab), which hammers FB and helps nobody. Real headless browser, fake Facebook."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fbm_scraper as f  # noqa: E402

PAGE = """<body style="height:90000px"><div aria-label="Close" onclick="this.remove()">x</div><div id=c></div><script>
let n = 0, busy = false;
function add(k) { for (let i = 0; i < k; i++, n++) {
  const a = document.createElement('a'); a.href = '/marketplace/item/' + (1000 + n) + '/';
  a.innerText = '$30,000\\n2024 Toyota gr corolla\\nPhoenix, AZ'; a.style.display = 'block'; c.append(a); } }
async function more() {
  if (busy || n >= 60) return; busy = true;
  try {
    const r = await (await fetch('/api/graphql/', {method: 'POST',
      headers: {'x-fb-friendly-name': 'CometMarketplaceSearchContentPaginationQuery'}})).json();
    busy = false;
    if (r.errors) setTimeout(more, 20); else add(15);      // like FB: refused -> ask again at once
  } catch (e) { busy = false; setTimeout(more, 20); }
}
add(15); addEventListener('scroll', more);
</script></body>"""


@pytest.fixture
def facebook(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    real_sleep = f.time.sleep
    state = {"limited": False, "asked": 0, "loads": 0, "lifts_after_wait": False}

    def sleep(s):
        if s >= 45 and state["lifts_after_wait"]:       # the quiet wait before the retry
            state["limited"] = False
        real_sleep(min(s, 0.05))

    monkeypatch.setattr(f.time, "sleep", sleep)

    def serve(route):
        if "/api/graphql" in route.request.url:
            state["asked"] += 1
            body = {"errors": [{"message": "Rate limit exceeded", "code": 1675004}]} if state["limited"] else {"data": {}}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        else:
            state["loads"] += 1
            route.fulfill(status=200, content_type="text/html", body=PAGE)

    with sync_api.sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route("**/*", serve)
        yield ctx, state
        browser.close()


JOBS = {f"gr-corolla@{c}": f"https://www.facebook.com/marketplace/{c}/search" for c in ("a", "b", "c")}


def run(ctx):
    return f.scrape_in_batches(ctx, JOBS, dict.fromkeys(JOBS, 8), 64, None, 0)


def test_stops_asking_once_limited_and_keeps_first_screen(facebook):
    ctx, state = facebook
    state["limited"] = True
    out = run(ctx)
    assert {j: len(c) for j, c in out.items()} == dict.fromkeys(JOBS, 15)
    assert f.is_limited(ctx)
    assert state["asked"] <= 4 * len(JOBS), "kept hammering after being refused"
    assert state["loads"] == 2 * len(JOBS), "should retry exactly once"


def test_waits_quietly_then_gets_full_pages_when_the_limit_lifts(facebook):
    """Real runs on 2026-12-22 were refused at first and full a minute later."""
    ctx, state = facebook
    state.update(limited=True, lifts_after_wait=True)
    out = run(ctx)
    assert all(len(c) == 60 for c in out.values())
    assert not f.is_limited(ctx)


def test_scrolls_fully_when_not_limited(facebook):
    ctx, state = facebook
    out = run(ctx)
    assert all(len(c) == 60 for c in out.values())
    assert not f.is_limited(ctx)


def test_limited_run_does_not_blame_the_sort(monkeypatch):
    """A limited page is short, not badly sorted: don't reload it or remember it as unsorted."""
    from test_search_plan import CFG, GRC, fake_con
    calls = []
    con = fake_con()
    con.execute("INSERT INTO seen VALUES ('1', '{\"search\": \"gr-corolla\"}')")   # a known model -> sorted first
    monkeypatch.setattr(f, "is_limited", lambda ctx: True, raising=False)
    monkeypatch.setattr(f, "reset_fb_session", lambda ctx: None)
    monkeypatch.setattr(f, "scrape_in_batches", lambda ctx, urls, *a: calls.append(1) or
                        {j: [{"id": "9", "text": "$1\n2019 Honda civic\nPhoenix, AZ", "img": ""}] for j in urls})
    f.search_all(None, {**CFG, "passes": 2, "pass_gap": 0}, [GRC], con)
    assert len(calls) == 1
    assert con.execute("SELECT count(*) FROM unsorted_jobs").fetchone()[0] == 0
