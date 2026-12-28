from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import shutil
import sqlite3
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from xray.api.schemas import FrameXRayRequest, VideoXRayRequest, XRayRequest
from xray.config import Settings
from xray.db import Database
from xray.db.store import PersonIdentityConflict
from xray.media import FrameExtractor, SecurePathResolver
from xray.metadata import MetadataProvider
from xray import progress
from xray.privacy import media_identity_key
from xray.recognition.backend import FaceObservation, FaceRecognitionBackend, frame_from_upload, load_bgr, unpack_frame
from xray.recognition.matching import MatchResult, match_embedding

logger = logging.getLogger("xray.analyzer")

# Part of the analysis cache key: a paused frame is analysed again after an
# engine update instead of returning a result made with the old rules.
ANALYZER_VERSION = "12"  # engine 37: Possible needs a lead, an unclear face a better score (11: role photos)
# Size of the quick look at a turned frame (someone lying down) before its full-size detection.
TURNED_PROBE_SCALE = 0.5
# How long an unchanged title and cast (same request data) skips its database writes.
REGISTERED_REUSE_SEC = 300.0


def _resolved(picture_id: Any) -> str:
    return picture_id() if callable(picture_id) else picture_id


class SceneAnalyzer:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        resolver: SecurePathResolver,
        extractor: FrameExtractor,
        recognizer: FaceRecognitionBackend,
        metadata: MetadataProvider,
    ):
        self.settings = settings
        self.database = database
        self.resolver = resolver
        self.extractor = extractor
        self.recognizer = recognizer
        self.metadata = metadata
        self._video_share_key = secrets.token_bytes(32)
        # media_key -> (media_id, fingerprint of the request's title and cast, monotonic time)
        self._registered: dict[str, tuple[int, str, float]] = {}
        self._last_registered: str | None = None
        # Engine 29: an answer is kept in the cache after it was sent (its picture digest and the
        # database write cost ~40 ms on a small server). One writer keeps them in order; a cache
        # lookup waits for writes still in flight, so the cache behaves as before.
        self._stores = ThreadPoolExecutor(max_workers=1, thread_name_prefix="xray-store")
        self._last_store: Future | None = None

    @property
    def _cache_id(self) -> str:
        return "{}@{}".format(self.recognizer.model_id, ANALYZER_VERSION)

    def _picture_cache_id(self, source: str, color: str) -> str:
        """A screen capture, a render capture and a file decode are different pictures of one
        moment, and so is each colour handling (review #10): each has its own cache entry."""
        return "{}/{}/{}/{}".format(self._cache_id, self.recognizer.model_version, source, color)

    def analyze(self, request: XRayRequest) -> dict[str, Any]:
        """Mapped file (NFS): the press goes before background face work, as in _analyze_image."""
        press = getattr(self.recognizer, "press", None)
        with press() if press is not None else nullcontext():
            return self._analyze_mapped(request)

    def _analyze_mapped(self, request: XRayRequest) -> dict[str, Any]:
        started = time.monotonic()
        resolved = self.resolver.resolve(request.media.file)
        probe = self.extractor.probe(resolved.path)
        if request.playback.position > probe.duration + 1:
            raise ValueError("playback position exceeds media duration")
        media_key = resolved.media_key(probe.duration)
        media_id = self.database.upsert_media(
            media_key, resolved.path, probe.duration, request.media.model_dump(exclude={"cast"})
        )
        self._sync_cast(media_id, request.media.cast)
        if not request.media.cast and not self.database.media_has_roles(media_id):
            self._sync_metadata_cast(media_id, self.metadata.get_cast(request.media))
        bucket = round(request.playback.position / self.settings.analysis.cache_window_sec)
        self.wait_for_stores()
        cached = self.database.get_cached(media_id, bucket, self._cache_id)
        if cached and cached.get("timestamp") == request.playback.position:
            cached["cache_hit"] = True
            cached["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
            return cached
        if not self.recognizer.ready:
            raise RuntimeError("face recognition model is unavailable")
        changes = getattr(self.database, "answers_changed", None)  # before the gallery is read
        gallery = self.database.gallery_for_media(
            media_id, self.recognizer.model_id, self.recognizer.model_version
        )
        workspace, central_path = self.extractor.extract_central(
            resolved.path, request.playback.position, probe
        )
        try:
            central = load_bgr(central_path)
            central_faces = self.recognizer.detect(central)

            # Neighbor frames cannot change the result when the paused frame has no
            # detectable faces, so avoid two expensive decodes in that common case.
            if not central_faces:
                return self._store_response(
                    request, media_id, media_key, bucket, central.shape, [], 0, started, unchanged_since=changes
                )

            central_evidence = [
                (face, self.recognizer.embed(self.recognizer.align(central, face)))
                for face in central_faces
            ]

            if self.settings.analysis.adaptive_neighbors:
                fast_threshold = max(
                    self.settings.recognition.match_threshold,
                    self.settings.recognition.fast_match_threshold,
                )
                fast_margin = max(
                    self.settings.recognition.match_margin,
                    self.settings.recognition.fast_match_margin,
                )
                fast_matches = [
                    match_embedding(vector, gallery, fast_threshold, fast_margin)
                    for _face, vector in central_evidence
                ]
                if all(match.accepted for match in fast_matches):
                    people = [
                        self._person(face, match, central.shape)
                        for (face, _vector), match in zip(central_evidence, fast_matches)
                    ]
                    return self._store_response(
                        request, media_id, media_key, bucket, central.shape, people, 0, started,
                        unchanged_since=changes,
                    )

            neighbor_paths = self.extractor.extract_neighbors(
                resolved.path, request.playback.position, probe, workspace
            )
            neighbor_faces = [self._embedded_faces(load_bgr(path)) for path in neighbor_paths]
            people = []
            unknown = 0
            for face, vector in central_evidence:
                evidence = [vector]
                for observations in neighbor_faces:
                    candidate = self._temporal_candidate(face, vector, observations, central.shape)
                    if candidate is not None:
                        evidence.append(candidate)
                combined = np.mean(np.stack(evidence), axis=0)
                combined /= max(float(np.linalg.norm(combined)), 1e-12)
                match = match_embedding(
                    combined,
                    gallery,
                    self.settings.recognition.match_threshold,
                    self.settings.recognition.match_margin,
                )
                if not match.accepted or match.person is None:
                    unknown += 1
                    continue
                people.append(self._person(face, match, central.shape))
            return self._store_response(
                request, media_id, media_key, bucket, central.shape, people, unknown, started,
                unchanged_since=changes,
            )
        finally:
            self.extractor.cleanup(workspace)

    def register_screen_media(self, media: Any, cast_from_metadata: bool = True) -> tuple[int, str]:
        """Create or reuse the media row for an item identified by its ids only.

        Session start and every press send the same title and cast: writing them again costs
        40–80 ms on a small server (each write commits). An unchanged request within a few
        minutes reuses the row, checked by a read so a pruned or rebuilt row is written again."""
        media_key = media_identity_key(media)
        fingerprint = hashlib.sha256(json.dumps(
            media.model_dump(exclude={"file"}), sort_keys=True, default=str).encode()).hexdigest()
        known = self._registered.get(media_key)
        # Only the title last registered: coming back to another one moves it to the front again
        # (updated_at decides the gallery's order and which title the cache keeps; review).
        if known and media_key == self._last_registered and known[1] == fingerprint and time.monotonic() - known[2] < REGISTERED_REUSE_SEC \
                and self.database.media_id(media_key) == known[0]:
            return known[0], media_key
        media_id = self.database.upsert_media(
            media_key, "kodi-screen", 0.0, media.model_dump(exclude={"cast", "file"})
        )
        self._last_registered = media_key
        self._sync_cast(media_id, media.cast)
        if cast_from_metadata and not media.cast and not self.database.media_has_roles(media_id):
            self._sync_metadata_cast(media_id, self.metadata.get_cast(media))
        if media.cast or self.database.media_has_roles(media_id):
            # (a cast lookup that found nobody is tried again at the next press)
            self._registered[media_key] = (media_id, fingerprint, time.monotonic())
        return media_id, media_key

    def crew_for(self, media_id: int, media: Any) -> list[dict[str, Any]]:
        crew = self.database.media_crew(media_id)
        if crew is None:
            getter = getattr(self.metadata, "get_crew", None)
            crew = getter(media) if getter else []
            self.database.set_media_crew(media_id, crew)
        return crew

    def analyze_frame(self, request: FrameXRayRequest, image_bytes: bytes) -> dict[str, Any]:
        """Recognise faces in one frame captured by Kodi (screenshot mode).

        There are no neighbour frames, so every face is matched once with the
        normal acceptance threshold and margin. The frame already went through
        Kodi's own tone mapping, so HDR and Dolby Vision need no handling here.
        """
        if request.packed:  # engine 30: the same pixels, so the same identity as an unpacked frame
            image_bytes = unpack_frame(image_bytes, request.packed, request.width, request.height,
                                       self.settings.screen.max_upload_bytes)
        # The same reported pause time can represent two different screenshots.
        # Compare the uploaded pixels and their interpretation, never save the image.
        identity = None
        if request.use_cache:
            # engine-v28: and the aspect a Surface frame is drawn back to (a stretched and an
            # unstretched reading of the same pixels never share an answer).
            aspect = f":{request.display_aspect!r}" if request.display_aspect is not None else ""
            # Engine 29: worked out only when needed (a cached answer to compare, or the answer
            # kept after it was sent): 23 ms for a 1080p frame on a small server CPU.
            known: list[str] = []

            def identity() -> str:
                if not known:
                    digest = hashlib.sha256(f"{request.pixel_format}:{request.width}:{request.height}{aspect}:".encode())
                    digest.update(image_bytes)
                    known.append(digest.hexdigest())
                return known[0]
        return self._analyze_image(
            request,
            lambda: frame_from_upload(image_bytes, request.pixel_format, request.width, request.height, request.color,
                                      request.display_aspect),
            "video" if request.pixel_format == "bgra" else "screen",
            picture_id=identity,
        )

    def analyze_video(self, request: VideoXRayRequest) -> dict[str, Any]:
        """Picture source: Video file. Only reuse an exact time on the same video share."""
        from xray.media.stream import decoded_color, frame_from_url

        # After 1.2.1 (Form 5): two cuts of a movie can show different people at
        # the same time. Even the first Video file add-on gives each share a
        # random URL. Keep only a keyed digest, unusable after an engine restart.
        share = hmac.digest(self._video_share_key, request.video_url.encode(), "sha256").hex()
        return self._analyze_image(
            request,
            lambda: decoded_color(frame_from_url(request.video_url, request.playback.position), request.color),
            "file",
            picture_id=share,
        )

    def _analyze_image(
        self, request: XRayRequest, load_frame, source: str, *, picture_id: Any = None
    ) -> dict[str, Any]:
        press = getattr(self.recognizer, "press", None)
        try:
            with press() if press is not None else nullcontext():
                return self._analyze_picture(request, load_frame, source, picture_id=picture_id)
        except Exception:
            progress.discard(getattr(request, "progress_id", None))
            raise

    def _analyze_picture(
        self, request: XRayRequest, load_frame, source: str, *, picture_id: Any = None
    ) -> dict[str, Any]:
        started = time.monotonic()
        media_id, media_key = self.register_screen_media(request.media)
        bucket = round(request.playback.position / self.settings.analysis.cache_window_sec)
        # While cast photos are still being fetched the answer is incomplete: never served from
        # or kept in the cache, and the client is told how many are left (it can look again).
        ready, queued = self.database.gallery_counts(
            media_id, self.recognizer.model_id, self.recognizer.model_version
        )
        cache_id = self._picture_cache_id(source, getattr(request, "color", "sdr"))
        cacheable = not queued and getattr(request, "use_cache", True)
        if cacheable:
            self.wait_for_stores()
        cached = self.database.get_cached(media_id, bucket, cache_id) if cacheable else None
        if cached and picture_id is not None and cached.pop("_picture_id", None) != _resolved(picture_id):
            cached = None  # Also covers legacy rows with no share.
        if cached and cached.pop("_gallery_ready", None) != ready:
            cached = None  # Episode credits may have arrived since an early, apparently complete result.
        # After 1.2.1: refresh only a legacy Possible result missing the checks.
        # Reuse all other exact frames, including a deliberate empty reason list.
        if cached and any(p.get("accepted") is False and "match_reasons" not in p for p in cached.get("people", [])):
            cached = None
        crew = self.crew_for(media_id, request.media)
        scope = self.database.cast_scope_by_id(media_id)
        pid, kind = getattr(request, "progress_id", None), "file" if source == "file" else "screen"
        if cached and cached.get("timestamp") == request.playback.position:
            progress.report(pid, kind, "done")
            cached["gallery_ready"], cached["gallery_queued"] = ready, 0
            cached["cast_scope"] = scope
            cached["cache_hit"] = True
            cached["source"] = source
            cached["crew"] = crew
            cached["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
            return cached
        if not self.recognizer.ready:
            raise RuntimeError("face recognition model is unavailable")
        progress.report(pid, kind, "reading")
        frame = self._downscale(load_frame())
        progress.report(pid, kind, "detecting")
        changes = getattr(self.database, "answers_changed", None)  # before the gallery is read
        gallery = self.database.gallery_for_media(
            media_id, self.recognizer.model_id, self.recognizer.model_version
        )
        role_gallery = self.database.role_gallery(media_id, self.recognizer.model_id, self.recognizer.model_version) \
            if hasattr(self.database, "role_gallery") else []
        rec = self.settings.recognition
        people = []
        unknown_boxes: list[dict[str, float]] = []
        faces = list(self._frame_faces(frame))
        # Form 1: the same upright coordinates as the final answer. The
        # transient progress entry never gets identities, crops or weak hits.
        boxes = []
        if pid:
            for face, view, _ in faces:
                if face.detector_confidence >= rec.detector_threshold:
                    boxes.append(self._box(view, frame.shape))
                    if len(boxes) == progress.MAX_BOXES:
                        break
        geometry = dict(pending_boxes=boxes, frame={"width": frame.shape[1], "height": frame.shape[0]}, source=source)
        progress.report(pid, kind, "matching", 0, len(faces), **geometry)
        retry_with_gallery = False
        for index, (face, view, image) in enumerate(faces):
            weak = face.detector_confidence < rec.detector_threshold
            if weak and min(view.bbox[2], view.bbox[3]) < rec.confident_face_pixels:
                # Engine 29: unsure and small can never be shown (a small face is never accepted,
                # an unsure one only as accepted) nor ask for a retry: no embedding (25-40 ms).
                progress.report(pid, kind, "matching", index + 1, len(faces), **geometry)
                continue
            aligned = self.recognizer.align(image, face)
            measured = getattr(self.recognizer, "embed_measured", None)
            vector, clearness = measured(aligned) if measured else (self.recognizer.embed(aligned), float("inf"))
            progress.report(pid, kind, "matching", index + 1, len(faces), **geometry)
            match = match_embedding(vector, gallery, rec.match_threshold, rec.match_margin)
            small = min(view.bbox[2], view.bbox[3]) < rec.confident_face_pixels
            clear = clearness >= rec.clear_face
            as_role = False
            if role_gallery and clear and not (weak or small or match.accepted):
                # Engine 30: the actor as the character looks in this title. Only ever a sure match:
                # otherwise the answer stays what the actors' own photos gave.
                in_role = match_embedding(vector, gallery + role_gallery, rec.match_threshold, rec.match_margin)
                if in_role.accepted and (
                    in_role.best >= rec.role_alone
                    or max((float(np.dot(vector, item["vector"])) for item in gallery
                            if item["person_id"] == in_role.person["person_id"]), default=-1.0) >= rec.role_support
                ):
                    match, as_role = in_role, True
            logger.info(
                "frame face best=%s similarity=%.3f margin=%.3f accepted=%s detector=%.2f clear=%.1f%s%s",
                match.candidate, match.best, match.margin, match.accepted, face.detector_confidence, clearness,
                " role" if as_role else "", " rotated" if view is not face else "",
            )
            if match.accepted and match.person is not None and not small and (clear or match.best >= rec.unclear_match):
                people.append(self._person(view, match, frame.shape))
            elif weak:
                # Only a future confident match could make this detection visible.
                retry_with_gallery |= not small
                continue  # an unsure detection is only worth showing as a sure match
            elif match.candidate_person is not None and clear and self._possible(match) \
                    and not match.candidate_person.get("series"):
                # (someone from elsewhere in the series is only shown as a sure match)
                # Low score: show the closest cast member, flagged as possible.
                possible = MatchResult(
                    match.candidate_person, match.best, match.second, match.margin, False,
                    match.candidate, match.candidate_person,
                )
                # A1 (owner): report each failed check before rounding. An old engine's
                # similarity alone cannot tell the add-on why a match is uncertain.
                person = self._person(view, possible, frame.shape)
                reasons = []
                if small:
                    reasons.append("small_region")
                if match.best < rec.match_threshold:
                    reasons.append("low_similarity")
                if match.second > -1.0 and match.margin < rec.match_margin:
                    reasons.append("close_candidates")
                person["match_reasons"] = reasons
                people.append(person)
            else:
                unknown_boxes.append(self._box(view, frame.shape))
        people.sort(key=lambda person: (not person["accepted"], -person["similarity"]))
        # One actor is one face: keep the best match, other faces become unrecognised.
        seen: set[str] = set()
        unique = []
        for person in people:
            actor_id = str(person["actor"]["id"])
            if actor_id in seen:
                unknown_boxes.append(person["bbox"])
                continue
            seen.add(actor_id)
            unique.append(person)
        people = unique
        unknown = len(unknown_boxes)
        response = self._store_response(
            request, media_id, media_key, bucket, frame.shape, people, unknown, started, unknown_boxes,
            store=cacheable, cache_id=cache_id, picture_id=picture_id,
            gallery_ready=ready, retry_with_gallery=retry_with_gallery, unchanged_since=changes,
        )
        response["source"] = source
        response["crew"] = crew
        response["gallery_ready"], response["gallery_queued"] = ready, queued
        response["cast_scope"] = scope
        progress.report(pid, kind, "done")
        return response

    def _possible(self, match: MatchResult) -> bool:
        """Close enough to offer as "possible": it stands out from the second-closest actor, the
        more so the lower it is (0.33 vs 0.32 is noise). With a single actor in the gallery there
        is no second one (second = -1): no lead to trust."""
        rec = self.settings.recognition
        lead = match.margin if match.second > -1.0 else 0.0
        return match.best >= rec.possible_floor and match.best + lead >= rec.possible_total

    def _frame_faces(self, frame: np.ndarray):
        """(face to align, the same face in frame coordinates, image it belongs to).

        Normal and weak detections first; only when none faces the camera, the
        frame is turned 90 degrees both ways (someone lying down), and the boxes
        are mapped back to the upright frame."""
        rec = self.settings.recognition
        faces = [f for f in self._distinct(self.recognizer.detect(frame, min_confidence=rec.weak_detector_threshold))
                 if self._facing_camera(f)]
        if faces:
            return [(face, face, frame) for face in faces]
        import cv2

        height, width = frame.shape[:2]
        both = [(code, np.ascontiguousarray(cv2.rotate(frame, code)))
                for code in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE)]
        # A hint either way pays for both full-size passes: at half size the detector can see
        # a lying face in the other direction than at full size (real frames, 2026-12-17).
        if not any(self._turned_face_hint(turned) for _code, turned in both):
            return []
        found = []
        for code, turned in both:
            for face in self._distinct(self.recognizer.detect(turned)):
                if not self._facing_camera(face):
                    continue
                x, y, w, h = face.bbox
                if code == cv2.ROTATE_90_CLOCKWISE:
                    upright = (y, height - (x + w), h, w)
                else:
                    upright = (width - (y + h), x, h, w)
                found.append((face, replace(face, bbox=upright), turned))
        # The same face can turn up in both directions: keep the surer one.
        kept = []
        for item in sorted(found, key=lambda entry: -entry[0].detector_confidence):
            if not any(self._overlap(item[1].bbox, other[1].bbox) > 0.5 for other in kept):
                kept.append(item)
        return kept

    def _turned_face_hint(self, turned: np.ndarray) -> bool:
        """A quick look at half size before the full-size detection of a turned frame.

        Most frames with no upright face have no face at all, and the two turned full-size
        detections cost ~400 ms on a small server CPU. Only a hint of a face pays for the
        full-size passes, so the faces found (and their landmarks) come from full size as before."""
        import cv2

        rec = self.settings.recognition
        height, width = turned.shape[:2]
        probe = cv2.resize(turned, (max(1, round(width * TURNED_PROBE_SCALE)), max(1, round(height * TURNED_PROBE_SCALE))),
                           interpolation=cv2.INTER_AREA)
        hints = self.recognizer.detect(probe, min_confidence=rec.weak_detector_threshold,
                                       min_pixels=max(1, int(rec.min_face_pixels * TURNED_PROBE_SCALE)))
        # Any face at half size (review): its eyes can look closer than at full size.
        return bool(hints)

    @staticmethod
    def _overlap(a, b) -> float:
        ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
        iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
        return ix * iy / max(1e-9, min(a[2] * a[3], b[2] * b[3]))

    @staticmethod
    def _box(face: FaceObservation, image_shape: tuple[int, ...]) -> dict[str, float]:
        height, width = image_shape[:2]
        x, y, w, h = face.bbox
        return {
            "x": max(0.0, min(1.0, x / width)),
            "y": max(0.0, min(1.0, y / height)),
            "w": max(1 / width, min(1.0, w / width)),
            "h": max(1 / height, min(1.0, h / height)),
        }

    @staticmethod
    def _distinct(faces: list[FaceObservation]) -> list[FaceObservation]:
        """One box per face: on close-ups the detector can return a box inside another."""
        kept: list[FaceObservation] = []
        for face in sorted(faces, key=lambda f: -f.detector_confidence):
            x, y, w, h = face.bbox
            inside = False
            for other in kept:
                ox, oy, ow, oh = other.bbox
                ix = max(0.0, min(x + w, ox + ow) - max(x, ox))
                iy = max(0.0, min(y + h, oy + oh) - max(y, oy))
                if ix * iy > 0.5 * min(w * h, ow * oh):
                    inside = True
                    break
            if not inside:
                kept.append(face)
        return kept

    def _facing_camera(self, face: FaceObservation) -> bool:
        if len(face.landmarks) < 2 or face.bbox[2] <= 0:
            return True
        (rx, ry), (lx, ly) = face.landmarks[0], face.landmarks[1]
        eyes = ((rx - lx) ** 2 + (ry - ly) ** 2) ** 0.5
        return eyes / face.bbox[2] >= self.settings.recognition.min_eye_ratio

    def _downscale(self, image: np.ndarray) -> np.ndarray:
        import cv2

        limit = self.settings.media.max_decode_width
        height, width = image.shape[:2]
        if width <= limit:
            return image
        scale = limit / width
        return cv2.resize(image, (limit, max(1, round(height * scale))), interpolation=cv2.INTER_AREA)

    @staticmethod
    def _person(
        face: FaceObservation, match: MatchResult, image_shape: tuple[int, ...]
    ) -> dict[str, Any]:
        if match.person is None:
            raise ValueError("accepted match must include a person")
        return {
            "actor": {"id": match.person["external_id"], "name": match.person["name"]},
            "roles": match.person["roles"],
            "bbox": SceneAnalyzer._box(face, image_shape),
            "similarity": round(match.best, 4),
            "top2_margin": round(match.margin, 4),
            "accepted": match.accepted,
        }

    def _store_response(
        self,
        request: XRayRequest,
        media_id: int,
        media_key: str,
        bucket: int,
        image_shape: tuple[int, ...],
        people: list[dict[str, Any]],
        unknown: int,
        started: float,
        unknown_boxes: list[dict[str, float]] | None = None,
        store: bool = True,
        cache_id: str | None = None,
        picture_id: Any = None,
        gallery_ready: int = 0,
        retry_with_gallery: bool = False,
        unchanged_since: int | None = None,
    ) -> dict[str, Any]:
        latency = round((time.monotonic() - started) * 1000, 2)
        response = {
            "timestamp": request.playback.position,
            "media_key": media_key,
            "frame": {"width": image_shape[1], "height": image_shape[0]},
            "people": people,
            "unknown_faces": unknown,
            "unknown_boxes": unknown_boxes or [],
            "cache_hit": False,
            "latency_ms": latency,
        }
        if retry_with_gallery:
            response["retry_with_gallery"] = True
        if store:
            # Keep the existing bucket and replace its row across playbacks.
            # The share belongs only in the cached copy, never in the API result.
            stored = json.loads(json.dumps(response))  # the caller adds to the response after this
            position, cache_id = request.playback.position, cache_id or self._cache_id

            def keep() -> None:
                row = stored
                if picture_id is not None:
                    row = dict(stored, _picture_id=_resolved(picture_id), _gallery_ready=gallery_ready)
                extra = {} if unchanged_since is None else {"unchanged_since": unchanged_since}
                self.database.put_analysis(media_id, position, bucket, cache_id, row, latency, **extra)

            self._last_store = self._stores.submit(self._logged, keep)
        return response

    @staticmethod
    def _logged(work) -> None:
        try:
            work()
        except Exception:  # a lost cache entry only means the next press looks again
            logger.warning("keeping an answer in the cache failed", exc_info=True)

    def wait_for_stores(self) -> None:
        """Answers sent but not yet kept: wait until they are (a cache lookup sees them). The one
        writer works in order, so an empty task behind them is done once they are."""
        if self._last_store is not None:
            self._stores.submit(lambda: None).result()

    def _cast_person(self, person, *, connection: sqlite3.Connection, media_id: int | None = None) -> int | None:
        fields = (person.external_id, person.name, person.external_aliases)
        try:
            return self.database.upsert_person(*fields, connection=connection)
        except PersonIdentityConflict:
            if media_id is not None and self.database.join_kodi_credit(
                    media_id, person.external_id, person.external_aliases, connection=connection):
                return self.database.upsert_person(*fields, connection=connection)
            # Engine 23: an existing Kodi credit may have a separate TMDb record
            # on another title. Never merge roles or photos on a name match alone.
            logger.warning("Skipped an ambiguous cast link, preserving existing identities")
            return None

    def _sync_cast(self, media_id: int, cast: list[Any]) -> None:
        from xray.metadata.providers import KodiMetadataProvider

        if not cast:
            return
        provider = KodiMetadataProvider()
        # 1.4.0: reuse the handle for this Kodi cast only. Each DB method commits
        # or rolls back on exit, so the gallery worker can write between steps.
        with self.database.connect() as connection:
            for item in cast:
                person = provider._person(item)
                person_id = self._cast_person(person, connection=connection)
                if person_id is None:
                    continue
                self.database.set_roles(media_id, person_id, person.roles, connection=connection)
                self.database.enqueue_gallery(media_id, person_id, person.image_urls, connection=connection)
                if person.role_image_urls:
                    self.database.enqueue_role_photos(media_id, person_id, person.role_image_urls, connection=connection)

    def sync_metadata_cast(self, media_id: int, cast: list[Any]) -> None:
        """At session start, which looks the characters up once the whole series' cast is known too."""
        self._sync_metadata_cast(media_id, cast, look_up=False)

    def sync_series_cast(self, media_id: int, cast: list[Any]) -> int:
        """The rest of a series' cast (TMDb aggregate credits), so a face from a recap or a
        flashback is still known. Kept apart from this episode's cast: not listed in All cast,
        and photos are fetched after the episode's own. Returns how many were added."""
        from xray.metadata.providers import _normalize_name

        own = self.database.media_cast_by_id(media_id) or []
        listed = {row["id"] for row in own}
        # Kodi's library lists an episode's people under kodi: ids, TMDb under tmdb: ids: the same
        # person is matched by name too, so nobody is in the gallery (or the list) twice.
        # Two TMDb numbers are two people, whatever their names.
        by_name = {_normalize_name(row["name"]): row["id"] for row in own if not row["id"].startswith("tmdb:")}
        order, twins = [], []
        added = 0
        with self.database.connect() as connection:  # one for all, as in _sync_cast
            for person in cast:
                twin = by_name.get(_normalize_name(person.name))
                if person.external_id in listed or twin:
                    order.append(person.external_id if person.external_id in listed else twin)
                    if twin and person.external_id not in listed:
                        twins.append(person.external_id)
                    continue
                person_id = self._cast_person(person, connection=connection)
                if person_id is None:
                    continue
                order.append(person.external_id)
                self.database.set_roles(media_id, person_id, person.roles or ["Series cast"], series=True,
                                        connection=connection)
                self.database.enqueue_gallery(media_id, person_id, person.image_urls, connection=connection)
                added += 1
        self.database.set_series_order(media_id, order)
        self.database.drop_series_roles(media_id, twins)  # left by an earlier sync
        return added

    def _sync_metadata_cast(self, media_id: int, cast: list[Any], look_up: bool = True) -> None:
        # Engine 35: one connection for all. Opening one for each step of each person took 4 s for
        # 80 people on the server.
        with self.database.connect() as connection:
            for person in cast:
                person_id = self._cast_person(person, connection=connection, media_id=media_id)
                if person_id is None:
                    continue
                self.database.set_roles(media_id, person_id, person.roles, connection=connection)
                self.database.enqueue_gallery(media_id, person_id, person.image_urls, connection=connection)
                if person.role_image_urls:
                    self.database.enqueue_role_photos(media_id, person_id, person.role_image_urls, connection=connection)
        if look_up:
            self.look_up_characters(media_id)

    def look_up_characters(self, media_id: int) -> None:
        """TheTVDB's photos of a title's characters: now when they are known, else by the worker."""
        from xray.metadata.tvdb import match_roles

        match_roles(self.database, media_id, self.database.enqueue_role_title(media_id))

    def _embedded_faces(self, image: np.ndarray) -> list[tuple[FaceObservation, np.ndarray]]:
        result = []
        for face in self.recognizer.detect(image):
            result.append((face, self.recognizer.embed(self.recognizer.align(image, face))))
        return result

    @staticmethod
    def _temporal_candidate(
        central_face: FaceObservation,
        central_vector: np.ndarray,
        neighbors: list[tuple[FaceObservation, np.ndarray]],
        central_shape: tuple[int, ...],
    ) -> np.ndarray | None:
        if not neighbors:
            return None
        cx = central_face.bbox[0] + central_face.bbox[2] / 2
        cy = central_face.bbox[1] + central_face.bbox[3] / 2
        diagonal = float(np.hypot(central_shape[1], central_shape[0]))
        candidates = []
        for face, vector in neighbors:
            nx = face.bbox[0] + face.bbox[2] / 2
            ny = face.bbox[1] + face.bbox[3] / 2
            distance = float(np.hypot(cx - nx, cy - ny)) / diagonal
            similarity = float(np.dot(central_vector, vector))
            if distance <= 0.15 and similarity >= 0.30:
                candidates.append((similarity - distance, vector))
        return max(candidates, key=lambda pair: pair[0])[1] if candidates else None
