from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, HttpUrl, field_validator

from xray.privacy import redact_url


class CastMember(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    roles: list[str] = Field(default_factory=list)
    image_urls: list[str] = Field(default_factory=list)


class MediaPayload(BaseModel):
    # Screenshot mode sends no file. Anything that does arrive is reduced to
    # scheme/host/path at parse time, so a stream token never reaches the
    # database, logs or responses.
    file: str = ""
    media_type: Literal["movie", "episode", "video", "unknown"] = "unknown"
    title: str | None = None
    year: int | None = None
    show: str | None = None
    season: int | None = None
    episode: int | None = None
    unique_ids: dict[str, str] = Field(default_factory=dict)
    show_unique_ids: dict[str, str] = Field(default_factory=dict)
    cast: list[CastMember] = Field(default_factory=list)
    director: list[str] = Field(default_factory=list, max_length=20)
    writer: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("file", mode="before")
    @classmethod
    def strip_credentials(cls, value: object) -> object:
        return redact_url(value) if isinstance(value, str) else value


class SessionStartRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)
    kodi_version: str | None = None
    platform: str | None = None
    media: MediaPayload


class ExternalEngine(BaseModel):
    version: int = Field(ge=1, le=999999)
    distribution: Literal["docker", "windows"]


class SessionStartResponse(BaseModel):
    state: Literal["accepted"] = "accepted"
    media_key: str
    gallery_ready: int = 0
    gallery_queued: int = 0
    crew: list["CrewResponse"] = Field(default_factory=list)
    cast_scope: str | None = None  # film, episode or show: the add-on's cast button before any answer
    external_engine: ExternalEngine | None = None


class PlaybackPayload(BaseModel):
    position: float = Field(ge=0)


class CacheLimit(BaseModel):
    """engine-v16: the cache limit the add-on's settings ask for."""

    limit_mb: int = Field(ge=10, le=1 << 30)


class XRayRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=128)
    media: MediaPayload
    playback: PlaybackPayload
    # engine-v15: the add-on asks /api/v1/xray/progress/{progress_id} while it waits.
    progress_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,64}$")


class FrameMetadata(XRayRequest):
    """Paused frame captured by Kodi itself, everything but the picture.

    ``pixel_format`` "encoded" is a PNG/JPEG file; "bgra" is the raw buffer from
    xbmc.RenderCapture (``width`` x ``height`` x 4). ``color`` says how to read
    it: "dv_tunnel" is a Dolby Vision frame before the player's DV processing,
    whose green channel carries the luma.
    """

    use_cache: bool = True  # 1.2.1: false when Kodi cannot timestamp the capture
    pixel_format: Literal["encoded", "bgra"] = "encoded"
    width: int | None = Field(default=None, ge=16, le=7680)
    height: int | None = Field(default=None, ge=16, le=4320)
    color: Literal["sdr", "hdr", "dv_tunnel"] = "sdr"
    # engine-v28: the video's display aspect, for a 1920x1080 frame from the Android Surface
    # helper, whose PixelCopy stretches the picture to fill it. A value out of range is ignored.
    display_aspect: float | None = None
    # engine-v30: the "bgra" picture came as PNG strips, top to bottom, of these sizes in bytes
    # (a TV on Wi-Fi sends 1.8 MB instead of 8.3). Same pixels, no loss.
    packed: list[Annotated[int, Field(ge=1)]] | None = Field(default=None, min_length=1, max_length=16)

    @field_validator("display_aspect", mode="before")
    @classmethod
    def sane_aspect(cls, value: object) -> object:
        if value is None or isinstance(value, bool):  # JSON true is not an aspect of 1.0
            return None
        try:
            aspect = float(value)
        except (TypeError, ValueError):
            return None
        return aspect if math.isfinite(aspect) and 0.5 <= aspect <= 4.0 else None


class FrameXRayRequest(FrameMetadata):
    """FrameMetadata with the picture as Base64 in the JSON body (/api/v1/xray/frame)."""

    image: str = Field(min_length=16, max_length=96 * 1024**2)


class VideoXRayRequest(XRayRequest):
    """engine-v13, Picture source: Video file. The add-on serves the video it is playing at
    ``video_url`` (its own file server, home network only); the engine reads the frame at
    ``playback.position`` from it. ``color`` as in FrameXRayRequest."""

    video_url: str = Field(min_length=12, max_length=512)
    color: Literal["sdr", "hdr", "dv_tunnel"] = "sdr"


class VideoOpenRequest(BaseModel):
    """engine-v20: the add-on's file server address of the video that just started playing
    (as in VideoXRayRequest) and where it plays: the engine opens it ahead of the first press."""

    video_url: str = Field(min_length=12, max_length=512)
    position: float = Field(default=0.0, ge=0)


class VideoCloseRequest(BaseModel):
    """engine-v20: the playback of this video ended: the engine closes it."""

    video_url: str = Field(min_length=12, max_length=512)


class ActorResponse(BaseModel):
    id: str
    name: str


class BBoxResponse(BaseModel):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class PersonResponse(BaseModel):
    actor: ActorResponse
    roles: list[str]
    bbox: BBoxResponse
    similarity: float
    top2_margin: float
    accepted: bool
    match_reasons: list[Literal["small_region", "low_similarity", "close_candidates"]] = Field(default_factory=list)


class CrewResponse(BaseModel):
    id: str | None = None
    name: str
    job: Literal["Director", "Writer"]
    image: str | None = None


class FrameResponse(BaseModel):
    width: int
    height: int


class XRayResponse(BaseModel):
    timestamp: float
    media_key: str
    frame: FrameResponse
    people: list[PersonResponse]
    unknown_faces: int
    retry_with_gallery: bool = False
    # Boxes of faces nobody was matched to (0..1 like person boxes): the panel keeps them clear.
    unknown_boxes: list[dict[str, float]] = Field(default_factory=list)
    cache_hit: bool = False
    latency_ms: float
    # Screen mode: cast members with reference photos, and photo jobs still queued. While any
    # are queued the answer may miss people; clients can show progress and ask again.
    gallery_ready: int = 0
    gallery_queued: int = 0
    # film, episode (the list is this episode's own) or show (only the show's credits found)
    cast_scope: str | None = None
    source: Literal["file", "screen", "video"] = "file"
    crew: list[CrewResponse] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str
    version: str
    checks: dict[str, Any]

