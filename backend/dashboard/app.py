"""FastAPI application: API, security middleware, static frontend."""
from __future__ import annotations

import hmac
import logging
import secrets
import time
from contextlib import asynccontextmanager
from zoneinfo import ZoneInfo
from datetime import datetime

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictInt

from . import __version__
from .collectors import build
from .collectors.gsuite import close_all as close_google
from .config import Config
from .display import DisplayClient, DisplayRefused, DisplayUnavailable, is_local_request
from .httpclient import Http
from .textutil import clean_text
from .bibtex import to_bibtex
from .scheduler import Scheduler
from .store import Store
from .reader import Reader, ReaderError
from .notify import Notifier, NotifyError

log = logging.getLogger("dashboard")

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
MODES = ("home", "focus", "night")


class ShareRequest(BaseModel):
    id: str


class ReadRequest(BaseModel):
    id: str


class PaperAction(BaseModel):
    id: str
    action: str


class TaskAction(BaseModel):
    action: str
    id: int | None = None
    text: str | None = None


class Brightness(BaseModel):
    pct: StrictInt


class Tap(BaseModel):
    target: str
    x: float
    y: float


class TouchTest(BaseModel):
    diagnosis: str
    width: float
    height: float
    taps: list[Tap]


DIAGNOSES = ("ok", "rotated_1", "rotated_3", "rotated_180", "mirrored_x", "mirrored_y", "unclear")


class SettingsUpdate(BaseModel):
    privacy: bool | None = None
    mode: str | None = None


def create_app(cfg: Config) -> FastAPI:
    store = Store(cfg.state_dir / "dashboard.db")
    scheduler = Scheduler(store)
    http = Http(gaps={"export.arxiv.org": float(cfg.sources.get("research", {}).get("arxiv_gap_seconds", 3.5)),
                      "api.crossref.org": 1.0, "api.openalex.org": 0.5, "www.theguardian.com": 1.0,
                      "hacker-news.firebaseio.com": 0.05})
    for c in build(cfg.enabled_modules, cfg, http):
        scheduler.register(c)
    display = DisplayClient(cfg.display_socket)
    reader = Reader()
    notifier = Notifier(cfg.state_dir, str(cfg.raw.get("notify", {}).get("server", "https://ntfy.sh")))
    csrf_token = secrets.token_urlsafe(32)
    started = time.time()
    ui = {"last_poll": None}   # when a real browser last fetched /api/state (diagnostic only)
    tz = ZoneInfo(cfg.timezone)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await scheduler.start()
        log.info("dashboard %s up on %s:%s with modules %s", __version__, cfg.host, cfg.port, list(scheduler.collectors))
        try:
            yield
        finally:
            await scheduler.stop()
            await http.aclose()
            await reader.aclose()
            await notifier.aclose()
            await close_google()
            store.close()

    app = FastAPI(title="Personal dashboard", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.scheduler, app.state.csrf = store, scheduler, csrf_token

    allowed_hosts = set(cfg.allowed_hosts)

    @app.middleware("http")
    async def security(request: Request, call_next):
        # DNS-rebinding defence: only answer for hostnames we expect.
        if request.headers.get("host", "") not in allowed_hosts:
            return JSONResponse({"error": "bad host"}, status_code=421)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin", "")
            ok_origins = {f"http://{h}" for h in allowed_hosts}
            if origin not in ok_origins:
                return JSONResponse({"error": "bad origin"}, status_code=403)
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent, csrf_token):
                return JSONResponse({"error": "bad csrf token"}, status_code=403)
            if not request.headers.get("content-type", "").startswith("application/json"):
                return JSONResponse({"error": "json only"}, status_code=415)
        resp: Response = await call_next(request)
        if request.method == "GET" and request.url.path == "/api/state" and "mozilla" in request.headers.get("user-agent", "").lower():
            ui["last_poll"] = time.time()
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        if request.url.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/health")
    def health():
        lp = ui["last_poll"]
        return {"ok": True, "version": __version__, "uptime_s": int(time.time() - started),
                "ui_last_poll_age_s": None if lp is None else round(time.time() - lp, 1)}

    @app.get("/api/session")
    def session():
        return {"csrf": csrf_token}

    @app.get("/api/state")
    def state():
        now = time.time()
        return {
            "server_time": now,
            "server_time_local": datetime.fromtimestamp(now, tz).isoformat(timespec="seconds"),
            "timezone": cfg.timezone,
            "locale": {"language": cfg.language, "hour12": cfg.hour12},
            "version": __version__,
            "settings": {"privacy": store.get_setting("privacy", False), "mode": store.get_setting("mode", "home")},
            "saved_ids": store.saved_ids(),
            "tasks": store.list_tasks(),
            "sources": scheduler.snapshot(now),
        }

    @app.post("/api/settings")
    def update_settings(body: SettingsUpdate):
        if body.mode is not None:
            if body.mode not in MODES:
                raise HTTPException(422, f"mode must be one of {MODES}")
            store.set_setting("mode", body.mode)
        if body.privacy is not None:
            store.set_setting("privacy", body.privacy)
        return {"privacy": store.get_setting("privacy", False), "mode": store.get_setting("mode", "home")}

    @app.post("/api/touchtest")
    def touchtest_post(body: TouchTest):
        if body.diagnosis not in DIAGNOSES or len(body.taps) > 8 or not (100 <= body.width <= 10000 and 100 <= body.height <= 10000):
            raise HTTPException(422, "bad touch test result")
        if any(t.target not in ("tl", "tr", "br", "bl", "c") or not (-1 <= t.x <= 10000 and -1 <= t.y <= 10000) for t in body.taps):
            raise HTTPException(422, "bad tap")
        store.set_setting("touchtest", {"at": time.time(), **body.model_dump()})
        return {"ok": True}

    @app.get("/api/touchtest")
    def touchtest_get():
        return store.get_setting("touchtest", None) or {}

    @app.post("/api/papers")
    def paper_action(body: PaperAction):
        if body.action == "unsave":
            store.unsave_paper(body.id[:64])
            return {"saved_ids": store.saved_ids()}
        if body.action != "save":
            raise HTTPException(422, "action must be save or unsave")
        # The record comes from the backend's own research data, never from the request body.
        snap = (scheduler.snapshot().get("research") or {}).get("data") or {}
        paper = next((i for i in snap.get("items", []) if i.get("id") == body.id), None)
        if paper is None:
            raise HTTPException(404, "paper is no longer in the current research list")
        store.save_paper(paper)
        return {"saved_ids": store.saved_ids()}

    def find_item(item_id: str) -> dict | None:
        """The article record comes from the backend's own stored data, never from the request."""
        snaps = scheduler.snapshot()
        stack = [(snaps.get(n) or {}).get("data") for n in ("news", "aitech", "research", "opportunities")]
        stack.append({"saved": store.list_saved()})
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if node.get("id") == item_id and isinstance(node.get("url"), str):
                    return node
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)
        return None

    @app.post("/api/read")
    async def read_item(body: ReadRequest):
        item = find_item(body.id[:64])
        if item is None:
            raise HTTPException(404, "that item is no longer in the current lists")
        try:
            page = await reader.read(item["url"])
        except ReaderError as exc:
            raise HTTPException(502, str(exc)) from None
        return {"title": item.get("title") or page["title"], "page_title": page["title"], "host": page["host"],
                "url": page["url"], "blocks": page["blocks"], "truncated": page["truncated"], "empty": page["empty"]}

    @app.get("/api/saved")
    def saved():
        return {"items": store.list_saved()}

    @app.get("/api/saved.bib")
    def saved_bib():
        return Response(to_bibtex(store.list_saved()), media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="saved-papers.bib"'})

    @app.post("/api/tasks")
    def task_action(body: TaskAction):
        if body.action == "add":
            text = clean_text(body.text, 200)
            if not text:
                raise HTTPException(422, "text is required")
            store.add_task(text)
        elif body.action in ("toggle", "delete") and body.id is not None:
            (store.toggle_task if body.action == "toggle" else store.delete_task)(body.id)
        else:
            raise HTTPException(422, "bad task action")
        return {"tasks": store.list_tasks()}

    # --- display helper (brightness, screen off). Remote requests may wake, never dim or turn off. ---
    async def display_call(op: str, **args: int) -> dict:
        try:
            return await display.call(op, **args)
        except DisplayUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        except DisplayRefused as exc:
            raise HTTPException(409, str(exc)) from None

    def require_local(request: Request) -> None:
        if not is_local_request(request.client.host if request.client else None, request.headers):
            raise HTTPException(403, "only the screen itself may do this")

    @app.post("/api/share")
    async def share_item(body: ShareRequest, request: Request):
        require_local(request)
        item = find_item(body.id[:64])
        if item is None:
            raise HTTPException(404, "that item is no longer in the current lists")
        try:
            await notifier.send(item.get("title") or "", item["url"])
        except NotifyError as exc:
            raise HTTPException(503, str(exc)) from None
        return {"ok": True}

    @app.get("/api/display")
    async def display_status(request: Request):
        local = is_local_request(request.client.host if request.client else None, request.headers)
        try:
            return {"available": True, "local": local, **await display.call("status")}
        except (DisplayUnavailable, DisplayRefused) as exc:
            return {"available": False, "local": local, "reason": str(exc)}

    @app.post("/api/display/brightness")
    async def display_brightness(body: Brightness, request: Request):
        require_local(request)
        return await display_call("set_brightness", pct=body.pct)

    @app.post("/api/display/off")
    async def display_off(request: Request):
        require_local(request)
        return await display_call("off")

    @app.post("/api/display/wake")
    async def display_wake():
        return await display_call("wake")

    # Static frontend last, so /api/* wins.
    if cfg.frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(cfg.frontend_dir), html=True), name="frontend")
    return app
