"""Runs the engine one run at a time, records each run, sends de-duplicated notifications."""
import threading
import traceback
from datetime import datetime, timedelta

import fbm_scraper

from app.market import overpriced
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
        self._thread = threading.Thread(target=self.run, args=(groups, trigger, started),
                                        name="marketplace-run", daemon=True)
        self._thread.start()
        started.wait(5)                          # the lock is held before start() returns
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
                fresh = [l for l in out.new if not self.store.was_notified(l.id) and not overpriced(l)]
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
