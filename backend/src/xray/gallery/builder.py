from __future__ import annotations

import ipaddress
import json
import logging
import socket
import sqlite3
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import numpy as np

from xray.config import Settings
from xray.db import Database
from xray.imageurls import better_size, no_cookies, photo_key
from xray.metadata import MetadataProvider
from xray.recognition import FaceRecognitionBackend
from xray.metadata.tvdb import PartialRoles, match_roles
from xray.recognition.backend import load_bgr
from xray.recognition.matching import match_embedding


class GalleryBuilder:
    RECHECK_AFTER = 7 * 24 * 3600  # a person TMDb was asked about this recently is not asked again
    # Several people at once (owner, 2026-12-12: photos were slow; measured on the server, a
    # person took 0.8 s, almost all of it waiting on TMDb, one person after the other). The
    # waiting is shared, the load is not: at most DOWNLOADS images come in at once over all
    # people, and the face work runs one at a time, on one core, so a small Kodi box or a busy
    # server never gets a sudden load from X-Ray.
    # Engine 35, measured on the server with 66 people: 4 and 6 took 15.8 s, 10 and 20 took 12.5 s,
    # 20 and 30 took 13.5 s with the first billed later: from there on the face work is the limit.
    PEOPLE_AT_ONCE = 10
    ROLES_AT_ONCE = 6  # character photos: one may be a look-up of several seconds
    DOWNLOADS = 20
    _client: httpx.Client | None = None
    _client_lock = threading.Lock()
    _cpu_lock = threading.Lock()
    REST = 1.0  # after each piece of face work, a pause as long as it took: at most half the time busy
    # Engine 29: no rest while a press waits for these photos (the add-on asks for the count every
    # 0.5 s while its dock says "Getting cast photos"). Foreground work first, as an OS scheduler
    # boosts the window in front; the pace comes back a few seconds after the last ask.
    WAIT_HOLD = 5.0
    _waited_until = [0.0]

    @classmethod
    def press_waits(cls) -> None:
        cls._waited_until[0] = time.monotonic() + cls.WAIT_HOLD

    def _rest(self) -> float:
        return 0.0 if time.monotonic() < GalleryBuilder._waited_until[0] else self.REST

    class _Paced:
        """The face work, one piece at a time over all threads, then a rest as long as it took:
        the old one-person-at-a-time worker rested while it waited for TMDb; with several people
        at once there is always work waiting. While nobody waits it runs on one thread."""

        def __init__(self, owner):
            self.owner = owner

        def __enter__(self):
            GalleryBuilder._cpu_lock.acquire()
            try:
                # Engine 29, decided once this piece's turn has come (review: not while it queued):
                # a press being analysed goes first; then one thread while nobody waits, the press
                # threads while a press waits for these photos.
                recognizer = getattr(self.owner, "recognizer", None)
                wait = getattr(recognizer, "wait_for_presses", None)
                if wait is not None:
                    wait()
                background = getattr(recognizer, "background", None)
                self.threads = background() if background is not None and self.owner._rest() > 0 else nullcontext()
                self.started = time.monotonic()
                self.threads.__enter__()
            except BaseException:
                GalleryBuilder._cpu_lock.release()
                raise

        def __exit__(self, *exc):
            try:
                self.threads.__exit__(*exc)
                time.sleep((time.monotonic() - self.started) * self.owner._rest())
            finally:
                GalleryBuilder._cpu_lock.release()
            return False

    @property
    def _cpu(self):
        return GalleryBuilder._Paced(self)
    _claim = threading.Lock()
    _downloads = threading.BoundedSemaphore(DOWNLOADS)
    _in_flight: set[int] = set()

    def __init__(
        self,
        settings: Settings,
        database: Database,
        recognizer: FaceRecognitionBackend,
        metadata: MetadataProvider,
    ):
        self.settings = settings
        self.database = database
        self.recognizer = recognizer
        self.metadata = metadata
        self.portrait_dir = database.portrait_dir()

    def maintain(self) -> dict[str, Any]:
        """Daily housekeeping: prune old data and shrink oversized portraits."""
        import cv2

        db = self.settings.database
        now = time.time()
        result = self.database.prune_stale(
            now - db.analysis_retention_days * 86400, now - db.media_retention_days * 86400
        )
        self.database.remove_orphan_portraits(result.pop("portraits"))
        shrunk = 0
        if self.portrait_dir.is_dir():
            for path in self.portrait_dir.glob("*.jpg"):
                try:
                    image = load_bgr(path)
                    if image.shape[1] > db.portrait_width:
                        shrunk += self._write_portrait(path, image, shrink_existing=True)
                except (OSError, RuntimeError, cv2.error):
                    # A corrupt legacy photo or a failed resize should not stop housekeeping.
                    continue
        result["portraits_shrunk"] = shrunk
        return result

    def run_one(self) -> bool:
        job = self.claim()
        if not job:
            return False
        self.process(job)
        return True

    def claim(self):
        """The next job, never one for a person another thread is fetching right now."""
        removed = self.database.make_room()  # over the cache limit or short of space: oldest first
        if any(removed.values()):
            logging.info("cache over its limit or disk short of space: cleared %s", removed)
        with self._claim:
            skipped = []
            try:
                while True:
                    job = self.database.claim_gallery_job()
                    if not job or int(job["person_id"]) not in self._in_flight:
                        break
                    skipped.append(job)  # the same person for another title: after this one
                    if len(skipped) > 8:
                        job = None
                        break
                if job:
                    self._in_flight.add(int(job["person_id"]))
                return job
            finally:
                for other in skipped:
                    self.database.release_gallery_job(int(other["id"]))

    def process(self, job) -> None:
        try:
            self._process(job)
        finally:
            with self._claim:
                self._in_flight.discard(int(job["person_id"]))

    def _process(self, job) -> None:
        try:
            if not self.recognizer.ready:
                raise RuntimeError("recognition model is not ready")
            person = self.database.person(int(job["person_id"]))
            if not person:
                raise RuntimeError("gallery person no longer exists")
            wanted = self.settings.metadata.reference_images_per_actor
            existing = self.database.count_embeddings(
                int(job["person_id"]), self.recognizer.model_id, self.recognizer.model_version
            )
            identifiers = self.database.person_external_ids(int(job["person_id"]))
            on_tmdb = any(identifier.startswith("tmdb:") for identifier in identifiers)
            if existing >= wanted:
                self.database.set_photos_asked(int(job["person_id"]), True, on_tmdb)  # nothing left to ask for
                self.database.finish_gallery_job(int(job["id"]), claim=job)
                return True
            # Most people have fewer than `wanted` photos on TMDb, so they never "fill up": without
            # this, every episode of a show asked TMDb again for every one of them.
            if existing and self.database.person_checked_since(
                int(job["person_id"]), time.time() - self.RECHECK_AFTER
            ):
                self.database.finish_gallery_job(int(job["id"]), claim=job)
                return True
            urls = list(dict.fromkeys(json.loads(job["urls_json"])))
            answered = True
            for identifier in identifiers:
                try:
                    images = self.metadata.get_person_images(identifier)
                except httpx.HTTPError:
                    answered = False
                    continue
                urls.extend(url for url in images if url not in urls)
            existing_sources = self.database.embedding_sources(
                int(job["person_id"]), self.recognizer.model_id, self.recognizer.model_version
            )
            # Engine 29: one size of each photo, never one already stored in another size.
            stored = {photo_key(source) for source in existing_sources}
            picked: dict[str, str] = {}
            for url in urls:
                key = photo_key(url)
                if key not in stored and (key not in picked or better_size(picked[key], url)):
                    picked[key] = url
            urls = list(picked.values())
            needs_portrait = not person.get("portrait_path")
            successes = 0
            failures: list[Exception] = []
            for url, image in self._download_batches(urls, lambda: wanted - existing - successes, failures):
                if existing + successes >= wanted:
                    break
                with self._cpu:  # the face work: one image at a time over all threads
                    face, quality, inference_image = self._select_reference_face(image)
                    if face is None:
                        continue
                    aligned = self.recognizer.align(inference_image, face)
                    vector = self.recognizer.embed(aligned)
                if needs_portrait:
                    # A presentation failure must not discard a valid embedding. Retry
                    # from these pixels once, without another download or inference.
                    self._try_portrait(job, image)
                    needs_portrait = False
                self.database.add_embedding(
                    int(job["person_id"]),
                    vector,
                    self.recognizer.model_id,
                    self.recognizer.model_version,
                    url,
                    quality,
                    claim=job,
                )
                successes += 1
            # Only now: a job cut off half way (Kodi closed) is not one that was asked. A photo whose
            # site did not answer counts as no answer: asked again an hour later, or this title kept
            # what it had for good (four tries take seconds).
            answered = answered and not any(self._unreachable(failure) for failure in failures)
            self.database.set_photos_asked(int(job["person_id"]), answered, on_tmdb)
            if existing + successes == 0:
                raise RuntimeError(str(failures[0]) if failures else "no valid reference faces were available")
            self.database.finish_gallery_job(int(job["id"]), claim=job)
        except Exception as exc:
            self.database.finish_gallery_job(int(job["id"]), str(exc), claim=job)

    def look_up_title(self, title: dict[str, Any]) -> None:
        """Ask which character photos a claimed movie or show has (engine 30)."""
        def match(photos) -> None:
            for media_id in self.database.role_title_media(title["title"]):  # others opened meanwhile
                match_roles(self.database, media_id, photos)

        try:
            if title["title"].startswith("show:"):
                photos = self.metadata.show_roles(title["unique_ids"])
            else:  # the movie's own at once: the rest of its franchise takes ~8 s more
                photos = self.metadata.movie_roles(title["unique_ids"], match)
            # First: an episode opened from here on matches its own cast.
            self.database.finish_role_title(title["title"], photos)
        except PartialRoles as part:  # keep what came; the title is looked up again in an hour
            photos = part.photos
        match(photos)

    def role_step(self) -> None:
        """One piece of work on role photos: a look-up, else one picture."""
        title = self.database.claim_role_title()
        if title:
            return self.look_up_title(title)
        photo = self.database.claim_role_photo()
        if photo:
            self.read_role_photo(photo)

    def read_role_photo(self, photo: dict[str, Any]) -> None:
        """A claimed character photo (engine 30), only while no actor's photo waits: it is checked
        against the photos of the title's other actors."""
        model = f"{self.recognizer.model_id}:{self.recognizer.model_version}"
        image = self._download_limited(photo["source"])
        with self._cpu:
            face, _quality, view = self._select_reference_face(image)
            vector = self.recognizer.embed(self.recognizer.align(view, face)) if face is not None else None
        state = "done"
        if vector is not None:
            rec = self.settings.recognition
            other = match_embedding(
                vector,
                self.database.gallery_for_media(photo["media_id"], self.recognizer.model_id, self.recognizer.model_version),
                rec.fast_match_threshold, rec.match_margin)
            if other.accepted and other.person["person_id"] != photo["person_id"]:
                vector, state = None, "other"  # plainly another actor of this title: filed under the wrong name
        self.database.finish_role_photo(photo, vector, model, state)

    def _download_batches(self, urls, remaining, failures):
        """Yield (url, image) in order, downloading as many images at once as
        faces are still needed. Downloads wait on the network, so running
        them together cuts most of the per-actor time."""
        from concurrent.futures import ThreadPoolExecutor

        index = 0
        with ThreadPoolExecutor(max_workers=5) as pool:
            while index < len(urls):
                need = remaining()
                if need <= 0:
                    return
                batch = urls[index : index + min(5, need)]
                index += len(batch)
                futures = [pool.submit(self._download_limited, url) for url in batch]
                for url, future in zip(batch, futures):
                    try:
                        image = future.result()
                    except Exception as exc:  # one bad image must not fail the actor
                        failures.append(exc)
                        continue
                    yield url, image

    @staticmethod
    def _unreachable(failure: Exception) -> bool:
        """The site did not answer; not a photo that is gone or unusable."""
        if isinstance(failure, httpx.HTTPStatusError):
            return failure.response.status_code == 429 or failure.response.status_code >= 500
        return isinstance(failure, httpx.TransportError) or isinstance(failure.__cause__, socket.gaierror)

    def _download_limited(self, url: str) -> np.ndarray:
        with self._downloads:  # over all people fetched at once
            return self._download(url)

    MAX_BYTES = 10 * 1024 * 1024
    MAX_REDIRECTS = 5
    KEPT_SIDE = 1600  # a decoded photo is kept at most this large (faces are found at 960)

    def _checked(self, url: str) -> str:
        """`url` when it is public HTTPS with no user; raises otherwise. Checked before every
        connection, each redirect too (review #4)."""
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise RuntimeError("reference image URL must be public HTTPS")
        self._reject_private_host(parsed.hostname)
        return url

    def _fetch(self, url: str) -> bytes:
        try:
            return self._fetch_once(url)
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
            return self._fetch_once(url)  # the site had closed a kept connection: once more over a new one

    def _fetch_once(self, url: str) -> bytes:
        """The body. Redirects are followed by hand, each one checked before it is requested;
        the body is read in pieces and given up past MAX_BYTES (review #7)."""
        # Engine 35: one client. A new one for every photo cost 15 ms of processor time and a TLS greeting.
        with self._client_lock:
            if self._client is None:
                self._client = httpx.Client(timeout=8, follow_redirects=False, cookies=no_cookies(), limits=httpx.Limits(
                    max_connections=self.DOWNLOADS, max_keepalive_connections=self.DOWNLOADS))
            client = self._client
        for _hop in range(self.MAX_REDIRECTS + 1):
            self._checked(url)
            with client.stream("GET", url, headers={"User-Agent": "Kodi-XRay/0.1"}) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise RuntimeError("reference image redirect has no location")
                    url = str(response.url.join(location))
                    if url.startswith("http://"):  # TVmaze's own, now and then: the same photo
                        url = "https://" + url.removeprefix("http://")  # is there over HTTPS
                    continue
                response.raise_for_status()
                if not response.headers.get("content-type", "").startswith("image/"):
                    raise RuntimeError("reference URL did not return an image")
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > self.MAX_BYTES:
                    raise RuntimeError("reference image exceeds 10 MiB")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > self.MAX_BYTES:
                        raise RuntimeError("reference image exceeds 10 MiB")
                return bytes(body)
        raise RuntimeError("reference image redirected too many times")

    def _download(self, url: str) -> np.ndarray:
        import cv2

        content = self._fetch(url)
        with self._cpu:  # decoding is face work too: one image at a time
            image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
            del content
            if image is None:
                raise RuntimeError("reference image could not be decoded")
            # Up to 20 photos wait for the face work at once: each is kept small, not at the
            # 4000 x 3000 it may arrive in (review #7).
            height, width = image.shape[:2]
            if max(height, width) > self.KEPT_SIDE:
                scale = self.KEPT_SIDE / max(height, width)
                image = cv2.resize(image, (max(1, round(width * scale)), max(1, round(height * scale))),
                                   interpolation=cv2.INTER_AREA)
        return image

    @staticmethod
    def _reject_private_host(hostname: str) -> None:
        if hostname.casefold() == "localhost":
            raise RuntimeError("private reference hosts are not allowed")
        try:
            addresses = {item[4][0] for item in socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)}
        except socket.gaierror as exc:
            raise RuntimeError("reference host could not be resolved") from exc
        if not addresses:
            raise RuntimeError("reference host could not be resolved")
        for address in addresses:
            ip = ipaddress.ip_address(address)
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, "is_site_local", False):
                raise RuntimeError("private reference hosts are not allowed")

    def _select_reference_face(self, image: np.ndarray):
        inference_image = image
        height, width = image.shape[:2]
        if max(height, width) > 960:
            import cv2

            scale = 960.0 / max(height, width)
            inference_image = cv2.resize(
                image,
                (max(1, round(width * scale)), max(1, round(height * scale))),
                interpolation=cv2.INTER_AREA,
            )
        faces = self.recognizer.detect(inference_image)
        if not faces:
            return None, 0.0, inference_image
        height, width = inference_image.shape[:2]
        ranked = sorted(
            faces,
            key=lambda face: face.bbox[2] * face.bbox[3] * face.detector_confidence,
            reverse=True,
        )
        best = ranked[0]
        area_ratio = best.bbox[2] * best.bbox[3] / (width * height)
        if area_ratio < 0.015:
            return None, 0.0, inference_image
        if len(ranked) > 1:
            best_area = best.bbox[2] * best.bbox[3]
            second_area = ranked[1].bbox[2] * ranked[1].bbox[3]
            if second_area >= best_area * 0.70:
                return None, 0.0, inference_image
        gray = inference_image.mean(axis=2)
        sharpness = float(np.var(np.diff(gray, axis=0)))
        if sharpness < 8.0:
            return None, 0.0, inference_image
        quality = min(1.0, best.detector_confidence * min(1.0, area_ratio / 0.08))
        return best, quality, inference_image

    def _try_portrait(self, job, image: np.ndarray) -> None:
        import cv2

        for attempt in range(2):
            try:
                with self._cpu:
                    self._store_portrait(job, image)
                return
            except (OSError, RuntimeError, sqlite3.Error, cv2.error):
                if attempt:
                    logging.warning("Could not save a portrait, keeping the face reference")

    def _store_portrait(self, job, image: np.ndarray) -> None:
        self.portrait_dir.mkdir(parents=True, exist_ok=True, mode=0o750)
        # Each write owns its file, so a stale claim can only remove its own copy (Neon #7).
        target = self.portrait_dir / f"xray-p-{uuid4().hex}.jpg"
        self._write_portrait(target, image)
        saved = False
        try:
            saved = self.database.set_portrait(int(job["person_id"]), target, claim=job)
        finally:
            if not saved:
                target.unlink(missing_ok=True)

    def _write_portrait(self, target: Path, image: np.ndarray, *, shrink_existing: bool = False) -> bool:
        import cv2

        # Pass bytes through OpenCV so Windows paths outside the ANSI code page work.
        small = shrink(image, self.settings.database.portrait_width)
        encoded, data = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not encoded:
            raise RuntimeError("portrait could not be encoded")
        output = NamedTemporaryFile(dir=target.parent, prefix="xray-p-", suffix=".tmp", delete=False)
        staged = Path(output.name)
        try:
            with output:
                if output.write(data.tobytes()) != data.nbytes:
                    raise OSError("short write while saving portrait")
            staged.chmod(0o640)
            with self.database.portrait_lock:
                # Cache reclamation may have removed the old file while it was decoded.
                if shrink_existing and not target.is_file():
                    return False
                staged.replace(target)
            return True
        finally:
            staged.unlink(missing_ok=True)


def shrink(image: np.ndarray, width: int) -> np.ndarray:
    import cv2

    height, current = image.shape[:2]
    if current <= width:
        return image
    return cv2.resize(image, (width, max(1, round(height * width / current))), interpolation=cv2.INTER_AREA)
