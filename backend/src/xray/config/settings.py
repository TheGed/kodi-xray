from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator


class ServerSettings(BaseModel):
    listen: str = "0.0.0.0"
    port: int = Field(8787, ge=1, le=65535)
    workers: int = Field(1, ge=1, le=4)


class PathMap(BaseModel):
    kodi_prefix: str
    backend_prefix: Path

    @field_validator("kodi_prefix")
    @classmethod
    def nfs_prefix_only(cls, value: str) -> str:
        if not value.lower().startswith("nfs://") or not value.endswith("/"):
            raise ValueError("kodi_prefix must be an nfs:// prefix ending in /")
        return value


class MediaSettings(BaseModel):
    # Empty in screenshot-only deployments: no file system access is needed.
    roots: list[Path] = Field(default_factory=list)
    ffmpeg: str = "/usr/bin/ffmpeg"
    ffprobe: str = "/usr/bin/ffprobe"
    frame_dir: Path = Path("/run/xray")
    max_decode_width: int = Field(1280, ge=320, le=3840)
    # Engine 20, Picture source Video file: videos kept open between X-Ray presses (one per
    # Kodi device playing) and frames decoded at once (a 4K decode holds a few hundred MB).
    max_open_videos: int = Field(4, ge=1, le=16)
    max_parallel_video_reads: int = Field(2, ge=1, le=8)


class ScreenSettings(BaseModel):
    """Frames captured by Kodi (screenshot mode) instead of read from files."""

    enabled: bool = True
    max_upload_bytes: int = Field(16 * 1024**2, ge=256 * 1024, le=64 * 1024**2)


class DatabaseSettings(BaseModel):
    path: Path = Path("/var/lib/xray/xray.db")
    # Housekeeping, run by the worker about once a day while idle.
    analysis_retention_days: int = Field(30, ge=1)
    # Titles not opened for this long lose their cast links; people who are
    # then in no title lose their face vectors and portrait.
    media_retention_days: int = Field(180, ge=7)
    portrait_width: int = Field(200, ge=64, le=1000)


class RecognitionSettings(BaseModel):
    provider: Literal["opencv_sface"] = "opencv_sface"
    model_dir: Path = Path("/var/lib/xray/models")
    detector_model: str = "face_detection_yunet_2023mar.onnx"
    recognizer_model: str = "face_recognition_sface_2021dec.onnx"
    model_id: str = "opencv-sface"
    model_version: str = "2021dec"
    detector_threshold: float = Field(0.45, ge=0, le=1)
    match_threshold: float = Field(0.48, ge=-1, le=1)
    # Screen mode: below the threshold, still offer the closest cast member as a "possible"
    # match (flagged accepted=false) when it is at least possible_floor close, and its
    # similarity and its lead over the second-closest actor add up to possible_total.
    # Engine 37 (owner, 2026-12-29): 0.30 used to be enough whatever the lead. With 80 people of
    # up to five photos some stranger reaches 0.30 on 42 faces of 100 (11 with 20 people of one
    # photo). On 1,732 film frames wrong cards went from 145 to 23, right ones from 67 to 47.
    possible_floor: float = Field(0.27, ge=-1, le=1)
    possible_total: float = Field(0.42, ge=-1, le=3)
    # Engine 30: the length of SFace's vector before normalising tells a clear face from a hand, a
    # microphone or a back of a head. Below this no "possible" name is offered and no role photo is
    # compared. Measured for this model only: of 122 boxes with no face 110 were below, of 201 faces 11.
    clear_face: float = Field(6.5, ge=0)
    # Engine 37: an unclear face is only a sure match from here. Of 10 such matches 6 were wrong,
    # ornaments and a back of a head among them, all at 0.40 or less; one right one (0.36) is lost.
    unclear_match: float = Field(0.42, ge=-1, le=1)
    # Engine 30: a name that only a role photo gives needs a little of the actor in it (their own
    # photos), or a role photo that fits this well by itself (a mask, Gollum). On 1,469 frames of
    # eight films: 104 right names and no wrong one, against 109 and 39 with one pool of photos.
    role_support: float = Field(0.15, ge=-1, le=1)
    role_alone: float = Field(0.475, ge=-1, le=1)
    # Screen mode: faces the detector is less sure of (rotated, lying down) are
    # kept from this score, but only shown when the match is accepted.
    weak_detector_threshold: float = Field(0.30, ge=0, le=1)
    match_margin: float = Field(0.10, ge=0, le=2)
    fast_match_threshold: float = Field(0.45, ge=-1, le=1)
    fast_match_margin: float = Field(0.14, ge=0, le=2)
    min_face_pixels: int = Field(42, ge=16, le=512)
    # Faces smaller than this (but above min_face_pixels) are never accepted;
    # in screen mode they can only be offered as "possible" matches.
    confident_face_pixels: int = Field(42, ge=16, le=512)
    # Eye distance / face-box width. Backs of heads and hair that the detector
    # mistakes for faces measure 0.06-0.18; faces turned to the camera ~0.3-0.45.
    min_eye_ratio: float = Field(0.22, ge=0, le=1)


class AnalysisSettings(BaseModel):
    neighbor_offset_sec: float = Field(0.5, ge=0, le=2)
    max_faces: int = Field(12, ge=1, le=32)
    cache_window_sec: float = Field(0.5, gt=0, le=3)
    adaptive_neighbors: bool = True


class CacheSettings(BaseModel):
    # engine-v16: the cache limit until the Kodi add-on sets one (Settings, in MB). 100 MB is
    # thousands of cast photos; small Android boxes have little room (owner, 2026-12-12).
    max_bytes: int = Field(100 * 1024**2, ge=10 * 1024**2)


class MetadataSettings(BaseModel):
    tmdb_base_url: str = "https://api.themoviedb.org/3"
    # w300 is plenty: SFace works on a 112 px aligned face.
    tmdb_image_base_url: str = "https://image.tmdb.org/t/p/w300"
    tvmaze_enabled: bool = False
    tvmaze_base_url: str = "https://api.tvmaze.com"
    max_cast: int = Field(80, ge=1, le=100)
    reference_images_per_actor: int = Field(5, ge=1, le=8)


class DebugSettings(BaseModel):
    store_frames: bool = False


class BackgroundIndexSettings(BaseModel):
    enabled: bool = False


class Settings(BaseModel):
    server: ServerSettings = Field(default_factory=ServerSettings)
    media: MediaSettings = Field(default_factory=MediaSettings)
    screen: ScreenSettings = Field(default_factory=ScreenSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    recognition: RecognitionSettings = Field(default_factory=RecognitionSettings)
    analysis: AnalysisSettings = Field(default_factory=AnalysisSettings)
    cache: CacheSettings = Field(default_factory=CacheSettings)
    metadata: MetadataSettings = Field(default_factory=MetadataSettings)
    debug: DebugSettings = Field(default_factory=DebugSettings)
    background_index: BackgroundIndexSettings = Field(default_factory=BackgroundIndexSettings)
    # Optional: only the upstream NFS file mode needs path maps.
    path_maps: list[PathMap] = Field(default_factory=list)
    # Set only by the loopback engine launcher. Shared server credentials from
    # 1.3.x are never carried forward into the device authorization scheme.
    api_token: SecretStr | None = None
    tmdb_token: SecretStr | None = None

    @model_validator(mode="after")
    def require_a_frame_source(self) -> "Settings":
        if not self.path_maps and not self.screen.enabled:
            raise ValueError("configure path_maps or enable screen mode")
        return self


_local_key = None


def configure_loopback_key(key: str | None) -> None:
    global _local_key
    if key is not None and len(key) < 24:
        raise RuntimeError("Missing Internal engine credential")
    _local_key = key
    load_settings.cache_clear()


@lru_cache(maxsize=1)
def load_settings() -> Settings:
    config_path = Path(os.environ.get("XRAY_CONFIG", "/etc/xray/xray.yaml"))
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    raw["api_token"] = _local_key
    tmdb_token = os.environ.get("XRAY_TMDB_TOKEN")
    if tmdb_token:
        raw["tmdb_token"] = tmdb_token
    return Settings.model_validate(raw)
