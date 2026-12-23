"""Phone-first web UI. Only localhost and Tailscale clients are served; every form needs the CSRF token."""
import ipaddress
import re
import secrets
import socket
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import fbm_scraper
from app.display import clock, limits, nice_name, when
from app.models import Search, parse_form
from app.scheduler import next_run
from app.store import AREA_NAMES, Store

HERE = Path(__file__).resolve().parent
ALLOWED_NETS = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]


def client_allowed(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return any(ip in net for net in ALLOWED_NETS)


def host_allowed(host_header: str | None) -> bool:
    """Only names that mean this PC: blocks DNS-rebinding pages that resolve to 127.0.0.1."""
    h = (host_header or "").strip().lower()
    h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
    if h in ("localhost", socket.gethostname().lower()) or h.endswith(".ts.net"):
        return True
    return client_allowed(h)


def create_app(store: Store, runner, allow_any_client: bool = False) -> FastAPI:
    app = FastAPI(title="MarketScrape", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    def thumb(l) -> str:
        """Saved photo (doesn't expire) if the engine downloaded one, else Facebook's link."""
        return f"/thumbs/{l.id}.jpg" if (fbm_scraper.THUMB_DIR / f"{l.id}.jpg").exists() else l.image
    templates.env.globals.update(age_text=fbm_scraper.age_text, area_names=AREA_NAMES, thumb=thumb,
                                 nice_name=nice_name, when=when, clock=clock, limits=limits,
                                 css_version=int((HERE / "static" / "app.css").stat().st_mtime))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not allow_any_client and not client_allowed(request.client.host if request.client else None):
            return HTMLResponse("Not available on this network", status_code=403)
        if not host_allowed(request.headers.get("host")):
            return HTMLResponse("Unknown host", status_code=403)
        token = request.cookies.get("csrf") or secrets.token_urlsafe(24)
        request.state.csrf = token
        if request.method == "POST":
            # read the raw body (Starlette replays it to the endpoint); parsing the form here
            # would consume it and the endpoint would see an empty form
            sent = parse_qs((await request.body()).decode("utf-8", "replace")).get("csrf", [None])[0]
            if not request.cookies.get("csrf") or sent != request.cookies.get("csrf"):
                return HTMLResponse("Form expired - go back and try again", status_code=403)
        response = await call_next(request)
        if "csrf" not in request.cookies:
            response.set_cookie("csrf", token, httponly=True, samesite="strict")
        return response

    def page(request: Request, name: str, status_code: int = 200, **ctx):
        ctx.update(csrf=request.state.csrf, tab=name.split(".")[0])
        return templates.TemplateResponse(request, name, ctx, status_code=status_code)

    def group_names() -> list[str]:
        return [g["name"] for g in store.groups()]

    # ---------------- Home
    def home_ctx():
        st = store.settings()
        new = []
        try:
            cfg = store.engine_config(st["default_groups"])
            new = [l for l in fbm_scraper.saved_results(fbm_scraper.db(), cfg, cfg["search"]) if l.is_new][:12]
        except Exception:
            pass
        return {"last": store.last_run(), "next": next_run(datetime.now(), st["schedule"]), "settings": st,
                "running": runner.running, "progress": runner.progress, "groups": group_names(), "new": new}

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return page(request, "home.html", **home_ctx())

    @app.get("/status.json")
    def status():
        last = store.last_run()
        return JSONResponse({"running": runner.running, "progress": runner.progress,
                             "last": {k: last[k] for k in ("id", "status", "started", "new")} if last else None})

    @app.post("/run")
    async def run_now(request: Request):
        form = await request.form()
        groups = form.getlist("groups") or store.settings()["default_groups"]
        if runner.running:
            return page(request, "home.html", message="A run is already in progress.", **home_ctx())
        if runner.too_soon() and not form.get("confirm"):
            return page(request, "home.html", confirm_groups=groups,
                        message="The last run was less than 45 minutes ago. Facebook may cut this short.",
                        **home_ctx())
        runner.start(groups, "manual")
        return RedirectResponse("/", status_code=303)

    @app.post("/toggle/schedule")
    def toggle_schedule():
        s = store.settings()["schedule"]
        store.set_setting("schedule", {**s, "enabled": not s.get("enabled", True)})
        return RedirectResponse("/", status_code=303)

    @app.post("/toggle/notify")
    def toggle_notify():
        n = store.settings()["notify"]
        store.set_setting("notify", {**n, "enabled": not n.get("enabled", True)})
        return RedirectResponse("/", status_code=303)

    # ---------------- Results
    @app.get("/results", response_class=HTMLResponse)
    def results(request: Request, group: str | None = None, sort: str = "new"):
        groups = group_names()
        group = group if group in groups else (store.settings()["default_groups"] or groups or [None])[0]
        cfg = store.engine_config([group] if group else None)
        items = fbm_scraper.saved_results(fbm_scraper.db(), cfg, cfg["search"])
        keys = {"price": lambda l: (l.price or 10**9),
                "miles": lambda l: (l.mileage if l.mileage is not None else 10**9),
                "year": lambda l: -(l.year or 0),
                "new": lambda l: (not l.is_new, l.listed_days if l.listed_days is not None else 10**6)}
        items.sort(key=keys.get(sort, keys["new"]))
        return page(request, "results.html", items=items, groups=groups, group=group, sort=sort)

    # ---------------- Searches
    @app.get("/searches", response_class=HTMLResponse)
    def searches(request: Request):
        by_group = {g["name"]: {"group": g, "searches": store.searches(g["name"])} for g in store.groups()}
        return page(request, "searches.html", by_group=by_group, settings=store.settings())

    def form_page(request, s: Search, errors=(), status_code=200):
        return page(request, "search_form.html", s=s, errors=list(errors), groups=group_names(),
                    status_code=status_code)

    @app.get("/searches/new", response_class=HTMLResponse)
    def new_search(request: Request):
        return form_page(request, Search(name="", group=(group_names() or ["4-door"])[0], phrasings=[], include=[]))

    @app.get("/searches/{sid}", response_class=HTMLResponse)
    def edit_search(request: Request, sid: int):
        s = store.get_search(sid)
        if not s:
            return HTMLResponse("No such search", status_code=404)
        return form_page(request, s)

    async def save(request: Request, sid: int | None):
        form = await request.form()
        data = {k: form.get(k, "") for k in ("name", "group", "phrasings", "include", "exclude", "min_price",
                                              "max_price", "max_mileage", "min_year", "max_year")}
        data["sources"] = form.getlist("sources") or ["facebook"]
        s, errors = parse_form(data)
        s.id = sid
        existing = store.get_search(sid) if sid is not None else None
        if existing:
            s.enabled = existing.enabled
        if s.name and store.name_taken(s.name, except_id=sid):
            errors.append("A search with this name already exists")
        if errors:
            return form_page(request, s, errors, status_code=400)
        store.save_search(s)
        return RedirectResponse("/searches", status_code=303)

    @app.post("/searches/new")
    async def create_search(request: Request):
        return await save(request, None)

    @app.post("/searches/{sid}")
    async def update_search(request: Request, sid: int):
        return await save(request, sid)

    @app.post("/searches/{sid}/delete")
    def delete_search(sid: int):
        store.delete_search(sid)
        return RedirectResponse("/searches", status_code=303)

    @app.post("/searches/{sid}/toggle")
    def toggle_search(sid: int):
        s = store.get_search(sid)
        if s:
            store.set_search_enabled(sid, not s.enabled)
        return RedirectResponse("/searches", status_code=303)

    @app.post("/groups/{name}/toggle")
    def toggle_group(name: str):
        g = next((g for g in store.groups() if g["name"] == name), None)
        if g:
            store.set_group(name, enabled=not g["enabled"])
        return RedirectResponse("/searches", status_code=303)

    # ---------------- Settings
    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, saved: int = 0):
        return page(request, "settings.html", settings=store.settings(), groups=group_names(),
                    all_areas=list(AREA_NAMES), done="Settings saved." if saved else None)

    @app.post("/settings")
    async def save_settings(request: Request):
        form = await request.form()

        def num(key, default, lo, hi):
            try:
                return min(hi, max(lo, int(str(form.get(key, default)))))
            except ValueError:
                return default
        st = store.settings()
        if num("end_hour", 22, 1, 24) <= num("start_hour", 8, 0, 23):
            return page(request, "settings.html", status_code=400, settings=st, groups=group_names(),
                        all_areas=list(AREA_NAMES),
                        message="Until must be later than From (for example From 8, Until 22).")
        store.set_setting("schedule", {"enabled": form.get("schedule_enabled") == "on",
                                       "every_hours": num("every_hours", 3, 1, 24),
                                       "start_hour": num("start_hour", 8, 0, 23),
                                       "end_hour": num("end_hour", 22, 1, 24),
                                       "groups": form.getlist("sched_groups") or st["schedule"]["groups"]})
        store.set_setting("notify", {**st["notify"], "enabled": form.get("notify_enabled") == "on",
                                     "phone": form.get("phone") == "on", "windows": form.get("windows") == "on",
                                     "ntfy_topic": str(form.get("ntfy_topic", "")).strip(),
                                     "max_per_run": num("max_per_run", 5, 1, 50)})
        areas = [a for a in form.getlist("areas") if a in AREA_NAMES]
        if areas:
            store.set_setting("locations", areas)
        store.set_setting("min_gap_minutes", num("min_gap_minutes", 45, 0, 600))
        return RedirectResponse("/settings?saved=1", status_code=303)

    # ---------------- Runs
    @app.get("/runs", response_class=HTMLResponse)
    def runs(request: Request):
        return page(request, "runs.html", runs=store.latest_runs())

    @app.get("/runs/{rid}", response_class=HTMLResponse)
    def run_detail(request: Request, rid: int):
        r = store.get_run(rid)
        if not r:
            return HTMLResponse("No such run", status_code=404)
        return page(request, "run_detail.html", run=r)

    @app.get("/thumbs/{name}")
    def thumbnail(name: str):
        if not re.fullmatch(r"\d+\.jpg", name) or not (fbm_scraper.THUMB_DIR / name).exists():
            return HTMLResponse("No such photo", status_code=404)
        return FileResponse(fbm_scraper.THUMB_DIR / name, media_type="image/jpeg")

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(HERE / "static" / "manifest.webmanifest", media_type="application/manifest+json")

    return app
