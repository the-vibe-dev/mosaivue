from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from ..config import load_settings
from ..constants import SETUP_TOKEN_PATH, STATIC_DIR
from ..db import get_session_factory, init_db
from ..events import EventBus
from ..logging_utils import configure_logging
from ..models import Layout, User
from ..renderer.rpc import RendererRPCClient
from ..security import KeyManager, generate_setup_token
from ..services.activity import record, transitions
from ..services.cameras import CameraService
from ..services.capabilities import write_capabilities
from ..services.event_stream import authenticated_events, event_session_valid
from ..services.live import LivePool
from ..services.stream_work import StreamWorkPool
from ..version import __version__
from .dependencies import AuthContext, get_cipher, require_auth
from .routes_access import router as access_router
from .routes_auth import router as auth_router
from .routes_backup import router as backup_router
from .routes_cameras import router as cameras_router
from .routes_display import router as display_router
from .routes_layouts import router as layouts_router
from .routes_logs import router as logs_router
from .routes_onvif import router as onvif_router
from .routes_playlists import router as playlists_router
from .routes_renderer import router as renderer_router
from .routes_rotations import router as rotations_router
from .routes_schedules import router as schedules_router
from .routes_system import router as system_router
from .routes_update import router as update_router

LOGGER = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = load_settings()
    configure_logging(settings.log_level)
    init_db()
    KeyManager().load_or_create()
    with get_session_factory()() as db:
        user_count = db.scalar(select(func.count()).select_from(User)) or 0
    if user_count == 0 and not SETUP_TOKEN_PATH.exists():
        generate_setup_token()
        LOGGER.warning("Initial setup is required; the one-time token is stored at %s", SETUP_TOKEN_PATH)
    app.state.events = EventBus()
    app.state.renderer = RendererRPCClient()
    app.state.stream_work = StreamWorkPool(
        concurrency=settings.preview_concurrency,
        cache_ttl_seconds=settings.preview_cache_ttl_seconds,
    )

    async def refresh_capabilities() -> None:
        try:
            await asyncio.to_thread(write_capabilities)
        except Exception:
            LOGGER.exception("Unable to write initial capabilities report")

    # The installer already saved a capability report. Probing every GStreamer
    # plugin again can take over a minute on a Pi 3, so serve HTTP first.
    app.state.live = LivePool()
    app.state.health_history = deque(maxlen=720)

    async def observe_renderer() -> None:
        previous = None
        while True:
            await asyncio.sleep(5)
            try:
                status = await app.state.renderer.call("status")
            except Exception:
                status = {"state": "UNAVAILABLE", "streams": {}}
            summary = summarize_wall(status)
            summary.update(app.state.live.sample(summary["live"] == len(summary["streams"])))
            for event in transitions(app.state.health_history[-1] if app.state.health_history else {}, summary):
                await asyncio.to_thread(record, "wall.health", event)
                await app.state.events.publish("wall.health", event)
            app.state.health_history.append(summary)
            identity = (summary["state"], status.get("active_layout_id"), status.get("active_revision_id"),
                        status.get("focused"), status.get("rotation_paused"), summary["streams"])
            if previous is not None and identity != previous:
                await app.state.events.publish("renderer.status", summary)
            previous = identity

    refresh_task = asyncio.create_task(refresh_capabilities())
    observer = asyncio.create_task(observe_renderer())
    try:
        yield
    finally:
        observer.cancel()
        with suppress(asyncio.CancelledError):
            await observer
        await app.state.live.close()
        await app.state.stream_work.close()
        refresh_task.cancel()
        with suppress(asyncio.CancelledError):
            await refresh_task


def summarize_wall(status: dict) -> dict:
    from datetime import UTC, datetime

    streams = {
        slot: {key: stream.get(key) for key in ("state", "camera_id", "restart_count", "switch_count")}
        for slot, stream in status.get("streams", {}).items()
    }
    return {"timestamp": datetime.now(UTC).isoformat(), "state": status.get("state"),
            "active_layout_id": status.get("active_layout_id"), "focused": status.get("focused"),
            "streams": streams, "live": sum(stream["state"] == "LIVE" for stream in streams.values())}


def create_app() -> FastAPI:
    app = FastAPI(
        title="Mosaivue API",
        description="Local-first RTSP camera wall control plane",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        route = request.scope.get("route")
        if route and request.method in {"POST", "PUT", "PATCH", "DELETE"} and response.status_code < 400:
            auth = getattr(request.state, "auth", None)
            template = route.path.removeprefix("/api/v1")
            await asyncio.to_thread(record, f"{request.method} /api/v1{template}",
                                    {"status": response.status_code}, auth.user.id if auth else None)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; style-src-attr 'unsafe-inline'; "
            "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        )
        if request.url.path == "/api/redoc":
            response.headers["Content-Security-Policy"] += "; style-src-elem 'self' 'unsafe-inline'; worker-src blob:"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/docs", include_in_schema=False)
    @app.get("/api/redoc", include_in_schema=False)
    def documentation(request: Request) -> HTMLResponse:
        bundle = "redoc.standalone" if request.url.path == "/api/redoc" else "swagger-ui-bundle"
        return HTMLResponse(
            '<!doctype html><html lang="en"><head><title>Mosaivue API</title>'
            '<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<link rel="stylesheet" href="/assets/docs/swagger-ui.css"></head>'
            '<body><div id="api-reference"></div>'
            f'<script src="/assets/docs/{bundle}.js"></script>'
            '<script src="/assets/docs-init.js"></script></body></html>'
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def ready() -> JSONResponse:
        try:
            async with asyncio.timeout(4):
                status = await app.state.renderer.call("status")
            with get_session_factory()() as db:
                configured = db.scalar(select(Layout.id).where(Layout.active.is_(True))) is not None
            summary = summarize_wall(status)
            expected = status.get("expected_streams", len(summary["streams"]))
            ready = (
                status.get("state") in {"READY", "RUNNING"}
                and (not configured or bool(status.get("active_layout_id")))
                and (expected == 0 or summary["live"] > 0)
            )
            return JSONResponse({"ready": ready, "live": summary["live"]}, status_code=200 if ready else 503)
        except Exception:
            return JSONResponse({"ready": False}, status_code=503)

    api = APIRouter(prefix="/api/v1")

    @api.get("/health/history", tags=["system"])
    async def health_history(_: AuthContext = Depends(require_auth)) -> list[dict]:
        return list(app.state.health_history)

    for router in (
        auth_router,
        access_router,
        cameras_router,
        onvif_router,
        layouts_router,
        rotations_router,
        display_router,
        playlists_router,
        renderer_router,
        schedules_router,
        system_router,
        logs_router,
        backup_router,
        update_router,
    ):
        api.include_router(router)

    @api.get("/status", tags=["system"])
    async def status_alias(_: AuthContext = Depends(require_auth)) -> dict[str, object]:
        """Compatibility status endpoint matching the documented API root."""
        try:
            renderer = await app.state.renderer.call("status")
        except Exception as exc:
            renderer = {"state": "UNAVAILABLE", "error": str(exc), "streams": {}}
        return {"status": "ok", "renderer": renderer}

    @api.get("/events", tags=["events"])
    async def events(request: Request) -> StreamingResponse:
        token = request.cookies.get("mosaivue_session")
        if not token or not await asyncio.to_thread(event_session_valid, token):
            raise HTTPException(status_code=401, detail="Session expired or invalid")
        return StreamingResponse(
            authenticated_events(request.app.state.events, token, request.is_disconnected),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
        )

    @api.get("/live", tags=["live"])
    async def live_limits(_: AuthContext = Depends(require_auth)) -> dict:
        return {"enabled": load_settings().web_preview_enabled, "limit": app.state.live.limit}

    @api.get("/live/{camera_id}", tags=["live"])
    async def live(camera_id: str, request: Request, profile_id: str | None = None) -> StreamingResponse:
        token = request.cookies.get("mosaivue_session")
        if not token or not await asyncio.to_thread(event_session_valid, token):
            raise HTTPException(401, "Sign in to view cameras")
        settings = load_settings()
        if not settings.web_preview_enabled:
            raise HTTPException(403, "Web viewing disabled")
        try:
            with get_session_factory()() as db:
                _, profile, url = CameraService(db, get_cipher()).resolve_stream_url(camera_id, profile_id)
                config = {"url": url, "transport": profile.transport, "ca": settings.rtsp_tls_ca_file}
                key = app.state.stream_work.fingerprint(profile=profile.id, **config)
        except (KeyError, ValueError) as exc:
            raise HTTPException(404, "Camera or profile unavailable") from exc
        stream = app.state.live.open(key, config, token)
        if stream is None:
            raise HTTPException(503, "Live stream budget occupied", headers={"Retry-After": "15"})
        return StreamingResponse(stream, media_type="video/mp4", headers={
            "Cache-Control": "no-store", "X-Accel-Buffering": "no",
        })

    app.include_router(api)

    static_path = Path(STATIC_DIR)
    if static_path.exists():
        assets = static_path / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{path:path}", include_in_schema=False, response_model=None)
        async def frontend(path: str) -> FileResponse | JSONResponse:
            if path.startswith("api/"):
                return JSONResponse({"detail": "Not found"}, status_code=404)
            candidate = static_path / path
            if path and candidate.is_file() and static_path in candidate.resolve().parents:
                return FileResponse(candidate)
            index = static_path / "index.html"
            if index.exists():
                return FileResponse(index)
            return JSONResponse({"detail": "Frontend assets are not installed"}, status_code=503)

    return app


app = create_app()


def main() -> None:
    settings = load_settings()
    uvicorn.run(
        "mosaivue.api.app:app",
        host=settings.bind,
        port=settings.port,
        log_config=None,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1,::1",
    )


if __name__ == "__main__":
    main()
