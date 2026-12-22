from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import logging
import os
import re
import shutil
import sys
import time
import uuid
from functools import lru_cache
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from starlette.requests import ClientDisconnect
from starlette.routing import get_route_path

from xray import __version__
from xray.server_auth import DeviceGrants
from xray.server_web import install_routes
from xray import progress as xray_progress_store
from xray.api.schemas import (
    CacheLimit,
    FrameMetadata,
    FrameXRayRequest,
    HealthResponse,
    SessionStartRequest,
    SessionStartResponse,
    VideoCloseRequest,
    VideoOpenRequest,
    VideoXRayRequest,
    XRayRequest,
    XRayResponse,
)
from xray.config import Settings, load_settings
from xray.db import Database
from xray.gallery import GalleryBuilder
from xray.logsafe import quiet_and_redact
from xray.media import FrameExtractor, PathResolutionError, SecurePathResolver
from xray.metadata import CompositeMetadataProvider
from xray.recognition import OpenCvSFaceBackend
from xray.recognition.analyzer import SceneAnalyzer


logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
quiet_and_redact()  # no TMDb key in the server's log (issue #2)
logger = logging.getLogger("xray.api")


class Services:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.database = Database(settings.database.path, settings.cache.max_bytes)
        self.database.initialize()
        self.resolver = SecurePathResolver(settings)
        self.extractor = FrameExtractor(settings)
        self.recognizer = OpenCvSFaceBackend(settings)
        self.metadata = CompositeMetadataProvider(settings)
        self.analyzer = SceneAnalyzer(
            settings, self.database, self.resolver, self.extractor, self.recognizer, self.metadata
        )
        self.metrics = {"requests": 0, "cache_hits": 0, "cache_misses": 0, "errors": 0}
        from xray.media import stream

        stream.configure(settings.media.max_open_videos, settings.media.max_parallel_video_reads)


@lru_cache(maxsize=1)
def services() -> Services:
    return Services(load_settings())


LAST_AUTH = [time.monotonic()]  # last authenticated request (engine --idle-exit)


def require_auth(request: Request, authorization: str | None = Header(default=None)) -> None:
    if request.scope.get("xray.authorized"):
        return  # checked before the body was read (request_logging)
    settings = services().settings
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="bearer token required")
    supplied = authorization[7:]
    if settings.api_token is not None:
        accepted = supplied.isascii() and hmac.compare_digest(supplied, settings.api_token.get_secret_value())
    else:
        # External engines accept only locally issued grants over a protected connection.
        grants = DeviceGrants(getattr(app.state, "auth_dir", settings.database.path.parent))
        accepted = request.scope["scheme"] == "https" and grants.accepts(supplied)
        if accepted and os.name == "nt":
            grants.note_activity(supplied, request.client.host if request.client else "")
    if not accepted:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid bearer token")
    request.scope["xray.authorized"] = True
    LAST_AUTH[0] = time.monotonic()


app = FastAPI(title="Kodi X-Ray", version=__version__, docs_url=None, redoc_url=None)


install_routes(app)


OPEN_PATHS = {"/api/v1/health", "/api/v1/ready"}
DISCARDED_MAX = 24 << 20  # the largest request Kodi sends: a 16 MiB picture in Base64
DISCARD_SEC = 10.0  # its device may be gone


async def _discard_body(request: Request) -> None:
    """Read and dropped, never kept: a Kodi still sending its picture would see a lost connection
    instead of the 401 that tells it to link again."""
    async def discard() -> None:
        left = DISCARDED_MAX
        async for chunk in request.stream():
            left -= len(chunk)
            if left < 0:
                return

    try:
        await asyncio.wait_for(discard(), DISCARD_SEC)
    except (ClientDisconnect, asyncio.TimeoutError):
        pass


@app.middleware("http")
async def request_logging(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    started = time.monotonic()
    response = None
    try:
        path = get_route_path(request.scope)  # as the routes see it (behind a proxy's own prefix too)
        if path.startswith("/api/") and path.rstrip("/") not in OPEN_PATHS:
            # Before the body: FastAPI reads all of it first, so anyone on the network could fill
            # the server's memory without a token.
            try:
                await run_in_threadpool(require_auth, request, request.headers.get("authorization"))
            except HTTPException as exc:
                await _discard_body(request)
                response = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                                        headers={"Connection": "close"})
                return response
        response = await call_next(request)
        if path.startswith("/setup/") and response.status_code in (200, 202):
            LAST_AUTH[0] = time.monotonic()
        return response
    finally:
        elapsed = round((time.monotonic() - started) * 1000, 2)
        logger.info(
            json.dumps(
                {
                    "timestamp": time.time(),
                    "level": "info",
                    "request_id": request_id,
                    "operation": f"{request.method} {request.url.path}",
                    "status": response.status_code if response else 500,
                    "latency_ms": elapsed,
                },
                separators=(",", ":"),
            )
        )
        if response:
            response.headers["X-Request-ID"] = request_id


def _checks() -> dict[str, object]:
    svc = services()
    media_checks = []
    for root in svc.settings.media.roots:
        media_checks.append({"path": str(root), "readable": root.is_dir() and bool(root.stat())})
    return {
        "api": True,
        "db": svc.database.health(),
        "model": {
            "ready": svc.recognizer.ready,
            "id": svc.recognizer.model_id,
            "version": svc.recognizer.model_version,
            "error": getattr(svc.recognizer, "load_error", None),
        },
        "media": media_checks,
        "file_mode": bool(svc.settings.path_maps),
        "screen_mode": svc.settings.screen.enabled,
        "video_file": True,  # engine-v13: /api/v1/xray/video (Picture source: Video file)
        "progress": True,  # engine-v15: /api/v1/xray/progress/{progress_id}
        "gallery": True,  # engine-v15: /api/v1/media/{media_key}/gallery, crew in session/start
        "cache": True,  # engine-v16: GET/PUT /api/v1/cache (the cache limit in MB)
        "ffmpeg": Path(svc.settings.media.ffmpeg).is_file(),
        "ffprobe": Path(svc.settings.media.ffprobe).is_file(),
    }


@app.get("/health", response_model=HealthResponse)
@app.get("/api/v1/health", response_model=HealthResponse)
def health() -> dict:
    return {"status": "ok", "version": __version__, "checks": _checks()}


@app.get("/ready", response_model=HealthResponse)
@app.get("/api/v1/ready", response_model=HealthResponse)
def ready():
    checks = _checks()
    # ffmpeg is only needed when frames are read from files (NFS mode).
    tools = not checks["file_mode"] or (checks["ffmpeg"] and checks["ffprobe"])
    okay = bool(checks["db"] and tools)
    okay = okay and bool(checks["model"]["ready"])
    okay = okay and all(item["readable"] for item in checks["media"])
    payload = {"status": "ready" if okay else "not-ready", "version": __version__, "checks": checks}
    return JSONResponse(status_code=200 if okay else 503, content=payload)


@lru_cache(maxsize=1)
def external_engine() -> dict | None:
    """Packaged server identity, reported on authenticated setup and playback requests."""
    tag = os.environ.get("XRAY_DOCKER_ENGINE_RELEASE", "")
    distribution = "docker"
    if os.name == "nt" and getattr(sys, "frozen", False):
        distribution = "windows"
        try:
            tag = Path(sys.executable).with_name("server-engine-release.txt").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
    match = re.fullmatch(r"engine-v([1-9][0-9]{0,5})", tag)
    return {"version": int(match[1]), "distribution": distribution} if match else None


@app.post(
    "/api/v1/session/start",
    response_model=SessionStartResponse,
    dependencies=[Depends(require_auth)],
    status_code=202,
)
def session_start(request: SessionStartRequest) -> dict:
    svc = services()
    mapped = bool(svc.settings.path_maps) and request.media.file.lower().startswith("nfs://")
    if not mapped:
        if not svc.settings.screen.enabled:
            raise HTTPException(status_code=422, detail="screen mode is disabled")
        media_id, media_key = svc.analyzer.register_screen_media(
            request.media, cast_from_metadata=False
        )
    else:
        resolved = svc.resolver.resolve(request.media.file)
        probe = svc.extractor.probe(resolved.path)
        media_key = resolved.media_key(probe.duration)
        media_id = svc.database.upsert_media(
            media_key, resolved.path, probe.duration, svc.metadata.resolve_media(request.media)
        )
    # Both registrations prepare the same credits. The worker fetches the
    # episode's reference portraits before the rest of the series.
    media = request.media
    if hasattr(svc.metadata, "session_cast"):
        cast, scope, failed = svc.metadata.session_cast(media)
    else:
        cast = svc.metadata.get_cast(media)
        scope = svc.metadata.cast_scope(media) if hasattr(svc.metadata, "cast_scope") else None
        failed = False
    svc.analyzer.sync_metadata_cast(media_id, cast)
    if hasattr(svc.metadata, "series_cast"):
        series = svc.metadata.series_cast(media)
        if series is not None:
            svc.analyzer.sync_series_cast(media_id, series)
    svc.analyzer.look_up_characters(media_id)
    if scope and (not failed or not svc.database.cast_scope_by_id(media_id)):
        svc.database.set_cast_scope(media_id, scope)
    if failed:
        # 1.3.2: preserve saved credits. Another lookup here could return an
        # episode that was never added to this session's cast.
        crew = svc.database.media_crew(media_id) or svc.metadata.kodi_crew(media)
    elif mapped:
        crew = svc.analyzer.crew_for(media_id, media)
    else:
        crew = svc.metadata.get_crew(media)
        svc.database.set_media_crew(media_id, crew)
    gallery_ready, gallery_queued = svc.database.gallery_counts(
        media_id, svc.recognizer.model_id, svc.recognizer.model_version
    )
    return {
        "state": "accepted",
        "media_key": media_key,
        "gallery_ready": gallery_ready,
        "gallery_queued": gallery_queued,
        # engine-v15: the add-on shows the crew from the X-Ray press on, before any answer
        "crew": crew,
        "cast_scope": svc.database.cast_scope_by_id(media_id),
        "external_engine": external_engine(),
    }


@app.post("/api/v1/xray", response_model=XRayResponse, dependencies=[Depends(require_auth)])
async def xray(request: XRayRequest) -> dict:
    svc = services()
    svc.metrics["requests"] += 1
    try:
        result = await run_in_threadpool(svc.analyzer.analyze, request)
    except (PathResolutionError, ValueError) as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if result["cache_hit"]:
        svc.metrics["cache_hits"] += 1
    else:
        svc.metrics["cache_misses"] += 1
    return result


@app.post("/api/v1/xray/frame", response_model=XRayResponse, dependencies=[Depends(require_auth)])
async def xray_frame(request: FrameXRayRequest) -> dict:
    """Analyse a frame Kodi captured itself; no media file or URL is involved."""
    svc = services()
    if not svc.settings.screen.enabled:
        raise HTTPException(status_code=422, detail="screen mode is disabled")
    try:
        image = base64.b64decode(request.image, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail="image is not valid base64") from exc
    if len(image) > svc.settings.screen.max_upload_bytes:
        raise HTTPException(status_code=413, detail="image is too large")
    return await _analyze_frame(svc, request, image)


async def _analyze_frame(svc: Services, frame: FrameMetadata, image: bytes | memoryview) -> dict:
    svc.metrics["requests"] += 1
    try:
        result = await run_in_threadpool(svc.analyzer.analyze_frame, frame, image)
    except ValueError as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    svc.metrics["cache_hits" if result["cache_hit"] else "cache_misses"] += 1
    return result


FRAME_METADATA_MAX = 1024**2  # the JSON part of a raw frame: media (at most 50 cast), playback


@app.post("/api/v1/xray/frame/raw", response_model=XRayResponse, dependencies=[Depends(require_auth)])
async def xray_frame_raw(request: Request, x_metadata_length: int = Header(ge=2, le=FRAME_METADATA_MAX)) -> dict:
    """engine-v29: /api/v1/xray/frame without Base64 and its 11 MB JSON string per 1920x1080 frame.
    The body (application/octet-stream) is the request's JSON fields but "image", X-Metadata-Length
    bytes, then the picture's own bytes. Same checks, limits, picture identity and answer."""
    svc = services()
    if not svc.settings.screen.enabled:
        raise HTTPException(status_code=422, detail="screen mode is disabled")
    limit = x_metadata_length + svc.settings.screen.max_upload_bytes
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise HTTPException(status_code=413, detail="image is too large")
    body = bytearray()  # read in pieces and given up past the limit, as the gallery's downloads
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(status_code=413, detail="image is too large")
    try:
        frame = FrameMetadata.model_validate_json(body[:x_metadata_length])
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    image = memoryview(body)[x_metadata_length:]  # no second copy of the picture
    if len(image) < 12:  # as the JSON form's 16 Base64 characters
        raise HTTPException(status_code=422, detail="image is missing")
    return await _analyze_frame(svc, frame, image)


@app.post("/api/v1/xray/video", response_model=XRayResponse, dependencies=[Depends(require_auth)])
async def xray_video(request: VideoXRayRequest) -> dict:
    """engine-v13, Picture source: Video file: the frame is read from the video the add-on
    serves (see xray.media.stream). 502 when it can't be read from there."""
    from xray.media.stream import VideoReadError, check_video_url

    svc = services()
    try:
        check_video_url(request.video_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    svc.metrics["requests"] += 1
    try:
        result = await run_in_threadpool(svc.analyzer.analyze_video, request)
    except VideoReadError as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        svc.metrics["errors"] += 1
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    svc.metrics["cache_hits" if result["cache_hit"] else "cache_misses"] += 1
    return result


@app.post("/api/v1/video/open", status_code=202, dependencies=[Depends(require_auth)])
async def video_open(request: VideoOpenRequest) -> dict:
    """engine-v20: open the playing video ahead of the first X-Ray press (Picture source:
    Video file) and keep it open while it plays. Answers at once; the opening runs on."""
    from xray.media.stream import check_video_url, open_video

    try:
        check_video_url(request.video_url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    services()  # the video reader's limits are set
    return {"opening": open_video(request.video_url, request.position, background=True)}


@app.post("/api/v1/video/close", dependencies=[Depends(require_auth)])
def video_close(request: VideoCloseRequest) -> dict:
    """engine-v20: the playback ended: the video kept open for it is closed."""
    from xray.media.stream import close_video

    return {"closed": close_video(request.video_url)}


@app.get("/api/v1/xray/progress/{progress_id}", dependencies=[Depends(require_auth)])
def xray_progress(progress_id: str) -> dict:
    """engine-v15: the step an X-Ray request with this progress_id is at (xray.progress)."""
    entry = xray_progress_store.get(progress_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="no such request")
    return entry


@app.get("/api/v1/people/{person_id:path}/portrait", dependencies=[Depends(require_auth)])
def portrait(person_id: str):
    path = services().database.portrait(person_id)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="portrait unavailable")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/v1/people/{person_id:path}/info", dependencies=[Depends(require_auth)])
def person_info(person_id: str, name: str | None = None, exclude: str | None = None) -> dict:
    """engine-v10: the add-on's Info screen. `person_id` "tmdb:<id>" (or "-" with `name`);
    `exclude` is a comma-separated "movie:<id>,tv:<id>" list (the title being watched)."""
    excluded = {part.strip() for part in (exclude or "").split(",") if part.strip()}
    known = None if person_id == "-" else person_id
    info = services().metadata.person_info(known, name, excluded)
    photos = services().database.person_photos(known or (info or {}).get("id"), name)
    if photos is not None:  # engine-v31: also without TMDb's answer
        info = {**(info or {}), "photos": photos}
    if info is None:
        raise HTTPException(status_code=404, detail="person info unavailable")
    return info


@app.get("/api/v1/media/{media_key}/gallery", dependencies=[Depends(require_auth)])
def media_gallery(media_key: str) -> dict:
    """engine-v15: how many of the title's cast have reference photos and how many photo jobs are
    still queued, without analysing anything (the add-on's "Getting cast photos" step)."""
    svc = services()
    media_id = svc.database.media_id(media_key)
    if media_id is None:
        raise HTTPException(status_code=404, detail="unknown media")
    ready, queued = svc.database.gallery_counts(media_id, svc.recognizer.model_id, svc.recognizer.model_version)
    if queued:
        GalleryBuilder.press_waits()  # engine-v29: a press waits for these photos: full speed
    return {"gallery_ready": ready, "gallery_queued": queued}


def _cache_answer(state: dict) -> dict:
    mb = lambda value: None if value is None else int(value // (1 << 20))
    return {"limit_mb": mb(state["limit_bytes"]), "used_mb": mb(state["used_bytes"]),
            "free_mb": mb(state["free_bytes"]), "max_mb": mb(state["max_bytes"])}


@app.get("/api/v1/cache", dependencies=[Depends(require_auth)])
def cache_get() -> dict:
    """engine-v16: the cache limit, what the cache takes, the free space and the most the limit
    can be here (MB)."""
    return _cache_answer(services().database.cache_state())


@app.put("/api/v1/cache", dependencies=[Depends(require_auth)])
def cache_put(body: CacheLimit) -> dict:
    """engine-v16: a new cache limit from the add-on's settings, at most what this disk can hold.
    The answer says what was set; the gallery worker clears the oldest down to it."""
    return _cache_answer(services().database.set_cache_limit(body.limit_mb << 20))


@app.get("/api/v1/media/{media_key}/cast", dependencies=[Depends(require_auth)])
def media_cast(media_key: str) -> dict:
    database = services().database
    cast = database.media_cast(media_key)
    if cast is None:
        raise HTTPException(status_code=404, detail="unknown media")
    # engine-v8: whether the list is this episode's own, and the whole show's cast (older
    # add-ons read only "cast").
    scope = database.cast_scope(media_key) or "film"
    series = database.media_cast(media_key, series=True) if scope != "film" else []
    if not any(not person.get("in_episode") for person in series or []):
        series = []  # no show-wide cast known: nothing to switch to
    return {"cast": cast, "scope": scope, "series": series,
            "series_ready": sum(1 for person in series if person.get("ready")),
            "series_total": len(series)}


@app.get("/api/v1/ping", dependencies=[Depends(require_auth)])
def ping(identity: bool = False) -> dict:
    """The add-on's keep-alive (engine --idle-exit) and health check: no database work,
    so it answers at once even while a frame is being analysed."""
    # 1.4.0: keep the legacy keep-alive empty. Setup asks once, before playback.
    if identity:
        server = external_engine()
        if server:
            return {"external_engine": server}
    return {}


@app.get("/api/v1/metrics", dependencies=[Depends(require_auth)])
def metrics() -> dict:
    svc = services()
    return {**svc.metrics, **svc.database.stats(), "model_status": svc.recognizer.ready}


@app.exception_handler(PathResolutionError)
def path_error(_request: Request, exc: PathResolutionError):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
def validation_error(_request: Request, exc: RequestValidationError):
    # FastAPI's default body echoes the rejected input, which could contain a
    # stream URL or a whole image. Return only where and why it failed.
    errors = [
        {"loc": [str(part) for part in error.get("loc", ())], "msg": error.get("msg", "invalid")}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})
