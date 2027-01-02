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
    r = Runner(st, pipeline=lambda cfg, s: outcome(["1", "2"]),
               notifier=lambda cfg, new, page: sent.append([l.id for l in new]))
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


def test_overpriced_cars_send_no_alert(tmp_path):
    st, sent = store(tmp_path), []
    cars = [listing("1"), listing("2")]
    for l, price in zip(cars, (34000, 48000)):
        l.year, l.price = 2024, price
    r = Runner(st, pipeline=lambda cfg, s: f.RunOutcome(results=cars, new=cars, pages=40, pages_cut_short=0, seconds={}),
               notifier=lambda cfg, new, page: sent.extend(l.id for l in new))
    r.run(["4-door"], "manual")
    assert sent == ["1"]
