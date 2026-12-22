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
n = store.recover_interrupted_runs()
if n:
    print(f"marked {n} interrupted run(s) as failed")
runner = Runner(store)
Scheduler(store, runner).start()
uvicorn.run(create_app(store, runner), host="0.0.0.0", port=8787, log_config=None, access_log=False)
