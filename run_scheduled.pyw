"""Run by Windows Task Scheduler (every 3 h, 8am-10pm): the usual 4-door search, no window,
output appended to logs/scheduled.log. New posts trigger phone + Windows notifications."""
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "logs" / "scheduled.log"
LOG.parent.mkdir(exist_ok=True)

with LOG.open("a", encoding="utf-8") as log:
    sys.stdout = sys.stderr = log                    # pythonw has no console to print to
    print(f"\n===== {datetime.now():%Y-%m-%d %H:%M} =====")
    try:
        sys.path.insert(0, str(ROOT))
        import fbm_scraper
        sys.argv = ["fbm_scraper.py"]               # default groups (4-door)
        fbm_scraper.main()
    except SystemExit:
        pass
    except Exception:
        traceback.print_exc()
