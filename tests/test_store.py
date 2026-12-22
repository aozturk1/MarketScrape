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


def test_interrupted_runs_are_marked_failed(tmp_path):
    st, _ = make(tmp_path)
    rid = st.start_run("schedule", ["4-door"])
    assert st.recover_interrupted_runs() == 1
    r = st.get_run(rid)
    assert r["status"] == "failed" and "Interrupted" in r["error"] and r["finished"]


def test_store_and_engine_db_use_wal_with_long_busy_timeout(tmp_path):
    st, _ = make(tmp_path)
    assert st.con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert st.con.execute("PRAGMA busy_timeout").fetchone()[0] >= 30000


def test_name_taken(tmp_path):
    st, _ = make(tmp_path)
    sid = st.save_search(Search(name="z", group="4-door", phrasings=["z"], include=["z"]))
    assert st.name_taken("z") and not st.name_taken("z", except_id=sid) and not st.name_taken("y")
