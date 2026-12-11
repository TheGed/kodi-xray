from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import Any

import numpy as np

from xray.api.schemas import FrameXRayRequest, XRayRequest
from xray.config import Settings
from xray.db import Database
from xray.media import FrameExtractor, SecurePathResolver
from xray.metadata import MetadataProvider
from xray.privacy import media_identity_key
from xray.recognition.backend import FaceObservation, FaceRecognitionBackend, frame_from_upload, load_bgr
from xray.recognition.matching import MatchResult, match_embedding

logger = logging.getLogger("xray.analyzer")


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

    def analyze(self, request: XRayRequest) -> dict[str, Any]:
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
        cached = self.database.get_cached(media_id, bucket, self.recognizer.model_id)
        if cached:
            cached["cache_hit"] = True
            cached["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
            return cached
        if not self.recognizer.ready:
            raise RuntimeError("face recognition model is unavailable")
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
                    request, media_id, media_key, bucket, central.shape, [], 0, started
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
                        request, media_id, media_key, bucket, central.shape, people, 0, started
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
                request, media_id, media_key, bucket, central.shape, people, unknown, started
            )
        finally:
            self.extractor.cleanup(workspace)

    def register_screen_media(self, media: Any, cast_from_metadata: bool = True) -> tuple[int, str]:
        """Create or reuse the media row for an item identified by its ids only."""
        media_key = media_identity_key(media)
        media_id = self.database.upsert_media(
            media_key, "kodi-screen", 0.0, media.model_dump(exclude={"cast", "file"})
        )
        self._sync_cast(media_id, media.cast)
        if cast_from_metadata and not media.cast and not self.database.media_has_roles(media_id):
            self._sync_metadata_cast(media_id, self.metadata.get_cast(media))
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
        started = time.monotonic()
        media_id, media_key = self.register_screen_media(request.media)
        bucket = round(request.playback.position / self.settings.analysis.cache_window_sec)
        cached = self.database.get_cached(media_id, bucket, self.recognizer.model_id)
        crew = self.crew_for(media_id, request.media)
        if cached:
            cached["cache_hit"] = True
            cached["source"] = "video" if request.pixel_format == "bgra" else "screen"
            cached["crew"] = crew
            cached["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
            return cached
        if not self.recognizer.ready:
            raise RuntimeError("face recognition model is unavailable")
        frame = self._downscale(
            frame_from_upload(image_bytes, request.pixel_format, request.width, request.height, request.color)
        )
        gallery = self.database.gallery_for_media(
            media_id, self.recognizer.model_id, self.recognizer.model_version
        )
        people = []
        unknown = 0
        for face in self._distinct(self.recognizer.detect(frame)):
            if not self._facing_camera(face):
                continue  # back of a head or hair: not a face anyone would ask about
            vector = self.recognizer.embed(self.recognizer.align(frame, face))
            match = match_embedding(
                vector,
                gallery,
                self.settings.recognition.match_threshold,
                self.settings.recognition.match_margin,
            )
            best = match.candidate
            logger.info(
                "frame face best=%s similarity=%.3f margin=%.3f accepted=%s",
                best, match.best, match.margin, match.accepted,
            )
            small = min(face.bbox[2], face.bbox[3]) < self.settings.recognition.confident_face_pixels
            if match.accepted and match.person is not None and not small:
                people.append(self._person(face, match, frame.shape))
            elif (
                match.candidate_person is not None
                and match.best >= self.settings.recognition.possible_threshold
            ):
                # Low score: show the closest cast member, flagged as possible.
                possible = MatchResult(
                    match.candidate_person, match.best, match.second, match.margin, False,
                    match.candidate, match.candidate_person,
                )
                people.append(self._person(face, possible, frame.shape))
            else:
                unknown += 1
        people.sort(key=lambda person: (not person["accepted"], -person["similarity"]))
        # One actor is one face: keep the best match, other faces become unrecognised.
        seen: set[str] = set()
        unique = []
        for person in people:
            actor_id = str(person["actor"]["id"])
            if actor_id in seen:
                unknown += 1
                continue
            seen.add(actor_id)
            unique.append(person)
        people = unique
        response = self._store_response(
            request, media_id, media_key, bucket, frame.shape, people, unknown, started
        )
        response["source"] = "video" if request.pixel_format == "bgra" else "screen"
        response["crew"] = crew
        return response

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
        height, width = image_shape[:2]
        x, y, w, h = face.bbox
        return {
            "actor": {"id": match.person["external_id"], "name": match.person["name"]},
            "roles": match.person["roles"],
            "bbox": {
                "x": max(0.0, min(1.0, x / width)),
                "y": max(0.0, min(1.0, y / height)),
                "w": max(1 / width, min(1.0, w / width)),
                "h": max(1 / height, min(1.0, h / height)),
            },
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
    ) -> dict[str, Any]:
        latency = round((time.monotonic() - started) * 1000, 2)
        response = {
            "timestamp": request.playback.position,
            "media_key": media_key,
            "frame": {"width": image_shape[1], "height": image_shape[0]},
            "people": people,
            "unknown_faces": unknown,
            "cache_hit": False,
            "latency_ms": latency,
        }
        self.database.put_analysis(
            media_id,
            request.playback.position,
            bucket,
            self.recognizer.model_id,
            response,
            latency,
        )
        return response

    def _sync_cast(self, media_id: int, cast: list[Any]) -> None:
        from xray.metadata.providers import KodiMetadataProvider

        provider = KodiMetadataProvider()
        for item in cast:
            person = provider._person(item)
            person_id = self.database.upsert_person(person.external_id, person.name, person.external_aliases)
            self.database.set_roles(media_id, person_id, person.roles)
            self.database.enqueue_gallery(media_id, person_id, person.image_urls)

    def sync_metadata_cast(self, media_id: int, cast: list[Any]) -> None:
        self._sync_metadata_cast(media_id, cast)

    def _sync_metadata_cast(self, media_id: int, cast: list[Any]) -> None:
        for person in cast:
            person_id = self.database.upsert_person(person.external_id, person.name, person.external_aliases)
            self.database.set_roles(media_id, person_id, person.roles)
            self.database.enqueue_gallery(media_id, person_id, person.image_urls)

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
