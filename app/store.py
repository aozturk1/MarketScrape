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
    "filters": {"require_mileage": True, "max_age_days": 168, "min_price": 5000,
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
SEARCH_FIELDS = ("phrasings", "include", "min_price", "max_price", "max_mileage", "min_year", "max_year",
                 "exclude", "colorful_only", "sources")


class Store:
    def __init__(self, path):
        self.con = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")      # readers/writers don't block each other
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
            self.con.execute("INSERT INTO app_settings VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))
            self.con.commit()

    # ---- groups
    def groups(self) -> list[dict]:
        with self.lock:
            rows = self.con.execute("SELECT name, enabled, on_schedule FROM app_groups ORDER BY pos, name").fetchall()
        return [{"name": r["name"], "enabled": bool(r["enabled"]), "on_schedule": bool(r["on_schedule"])}
                for r in rows]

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
        return Search(id=r["id"], name=r["name"], group=r["grp"], enabled=bool(r["enabled"]),
                      **json.loads(r["data"]))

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
        data = json.dumps({k: getattr(s, k) for k in SEARCH_FIELDS})
        self.set_group(s.group)
        with self.lock:
            if s.id is None:
                cur = self.con.execute("INSERT INTO app_searches (name, grp, enabled, data) VALUES (?,?,?,?)",
                                       (s.name, s.group, int(s.enabled), data))
                s.id = cur.lastrowid
            else:
                self.con.execute("UPDATE app_searches SET name=?, grp=?, enabled=?, data=? WHERE id=?",
                                 (s.name, s.group, int(s.enabled), data, s.id))
            self.con.commit()
        return s.id

    def name_taken(self, name: str, except_id: int | None = None) -> bool:
        with self.lock:
            r = self.con.execute("SELECT id FROM app_searches WHERE name=?", (name,)).fetchone()
        return r is not None and r["id"] != except_id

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

    # ---- the switches on the Searches page
    def toggle_group(self, name: str) -> None:
        """Off turns off everything in the group; on brings back the searches that were on."""
        g = next((g for g in self.groups() if g["name"] == name), None)
        if not g:
            return
        searches = self.searches(name)
        if not g["enabled"] and not any(s.enabled for s in searches):
            for s in searches:                           # nothing to bring back: turn them all on
                self.set_search_enabled(s.id, True)
        self.set_group(name, enabled=not g["enabled"])

    def toggle_search(self, sid: int) -> None:
        s = self.get_search(sid)
        if not s:
            return
        group_on = any(g["enabled"] for g in self.groups() if g["name"] == s.group)
        if group_on:
            self.set_search_enabled(sid, not s.enabled)
            if not any(x.enabled for x in self.searches(s.group)):
                self.set_group(s.group, enabled=False)
        else:                                            # shown as off: turn on just this one
            for x in self.searches(s.group):
                self.set_search_enabled(x.id, x.id == sid)
            self.set_group(s.group, enabled=True)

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
            self.con.execute("UPDATE app_runs SET finished=?, status=?, pages=?, cut_short=?, new=?, "
                             "seconds=?, error=? WHERE id=?",
                             (datetime.now().isoformat(timespec="seconds"), status, pages, cut_short, new,
                              json.dumps(seconds or {}), error, run_id))
            self.con.commit()

    def recover_interrupted_runs(self) -> int:
        """At startup: runs still 'running' were cut off by the app stopping; mark them failed."""
        with self.lock:
            n = self.con.execute("UPDATE app_runs SET status='failed', finished=?, "
                                 "error='Interrupted: the app stopped during this run' WHERE status='running'",
                                 (datetime.now().isoformat(timespec="seconds"),)).rowcount
            self.con.commit()
        return n

    def _run_dict(self, r) -> dict:
        d = dict(r)
        d["groups"] = json.loads(d["groups"] or "[]")
        d["seconds"] = json.loads(d["seconds"] or "{}")
        return d

    def runs(self, limit: int = 50) -> list[dict]:
        with self.lock:
            rows = self.con.execute("SELECT * FROM app_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._run_dict(r) for r in rows]

    def last_run_by_group(self) -> dict[str, dict]:
        """Each group's most recent run, alone or together with other groups."""
        latest = {}
        for r in self.runs(limit=-1):                    # newest first; -1: no limit in SQLite
            for g in r["groups"]:
                latest.setdefault(g, r)
        return latest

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
            return self.con.execute("SELECT 1 FROM app_notified WHERE listing_id=?",
                                    (listing_id,)).fetchone() is not None

    def mark_notified(self, listing_ids: list[str]) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self.lock:
            self.con.executemany("INSERT OR IGNORE INTO app_notified VALUES (?, ?)", [(i, now) for i in listing_ids])
            self.con.commit()
