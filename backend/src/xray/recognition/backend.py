from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import math
import os
import threading
from pathlib import Path

import numpy as np

from xray.config import Settings


@dataclass(frozen=True)
class FaceObservation:
    bbox: tuple[float, float, float, float]
    landmarks: tuple[tuple[float, float], ...]
    detector_confidence: float
    raw: np.ndarray


class FaceRecognitionBackend(ABC):
    model_id: str
    model_version: str

    @property
    @abstractmethod
    def ready(self) -> bool: ...

    @abstractmethod
    def detect(self, image: np.ndarray, min_confidence: float | None = None,
               min_pixels: int | None = None) -> list[FaceObservation]: ...

    @abstractmethod
    def align(self, image: np.ndarray, face: FaceObservation) -> np.ndarray: ...

    @abstractmethod
    def embed(self, aligned_face: np.ndarray) -> np.ndarray: ...

    def embed_measured(self, aligned_face: np.ndarray) -> tuple[np.ndarray, float]:
        """The vector, and how clear a face the model saw (its length before normalising)."""
        return self.embed(aligned_face), float("inf")

    def background(self):
        """Face work nobody waits for; a backend may run it with less CPU."""
        return nullcontext()

    # Engine 29: while a press is analysed, background face work starts no new piece (the piece
    # already running finishes): the press has the models and the CPU to itself.
    _presses = 0
    _press_gate = threading.Condition()

    @contextmanager
    def press(self):
        with FaceRecognitionBackend._press_gate:
            FaceRecognitionBackend._presses += 1
        try:
            yield
        finally:
            with FaceRecognitionBackend._press_gate:
                FaceRecognitionBackend._presses -= 1
                FaceRecognitionBackend._press_gate.notify_all()

    @staticmethod
    def wait_for_presses(limit: float = 10.0) -> None:
        """Background work waits while presses are analysed, at most `limit` seconds."""
        with FaceRecognitionBackend._press_gate:
            FaceRecognitionBackend._press_gate.wait_for(lambda: FaceRecognitionBackend._presses == 0, limit)


def quota_threads(cpu_max: str | None, cfs_quota: str | None = None, cfs_period: str | None = None) -> int | None:
    """Whole CPUs a container's CPU limit allows, rounded up, or None with no limit.

    OpenCV rounds a fractional limit down (Docker ``cpus: 1.5`` -> 1 thread), which left the
    engine single-threaded under the compose file's old 1.5: two threads are ~20 % faster
    there (Debian VM, 2026-12-17). cgroup v2 ``cpu.max`` ("150000 100000" or "max 100000"),
    else cgroup v1 quota and period."""
    try:
        if cpu_max:
            quota, period = cpu_max.split()[:2]
        elif cfs_quota and cfs_period:
            quota, period = cfs_quota.strip(), cfs_period.strip()
        else:
            return None
        if quota == "max" or int(quota) <= 0 or int(period) <= 0:
            return None
        return max(1, math.ceil(int(quota) / int(period)))
    except (ValueError, ZeroDivisionError):
        return None


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


# Threads for the face work a press waits for. Owner 2026-12-17: 4 is the sweet spot, no setting.
# Ryzen 5 7600 (12 threads), detection of a 1920-wide frame: 1 thread 101 ms, 4 -> 69 ms,
# 12 -> 49 ms for almost twice the CPU time (Mozilla's on-device inference also caps at 4).
PRESS_THREADS = 4


def press_threads() -> int:
    """At most PRESS_THREADS, the machine's CPUs and a container's CPU limit (rounded up)."""
    try:
        cpus = len(os.sched_getaffinity(0))  # Linux: the CPUs this process may run on (cpusets)
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
    wanted = min(PRESS_THREADS, cpus or 1)
    allowed = quota_threads(_read("/sys/fs/cgroup/cpu.max"), _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"),
                            _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
    return max(1, min(wanted, allowed or wanted))


class OpenCvSFaceBackend(FaceRecognitionBackend):
    """YuNet detection + SFace aligned embeddings via OpenCV DNN."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.model_id = settings.recognition.model_id
        self.model_version = settings.recognition.model_version
        self._detector = None
        self._recognizer = None
        self._load_error: str | None = None
        # One recognizer serves every request (FastAPI's thread pool) and the bundled gallery:
        # OpenCV's detector keeps its input size between setInputSize and detect, and neither
        # native model is safe for concurrent calls (review #2). One lock for both.
        self._lock = threading.Lock()
        # Face work nobody waits for (cast photos in the background) runs on one thread: the
        # least CPU per photo, so a busy PC or a small server never feels it.
        self._local = threading.local()
        self._threads = press_threads()
        self._threads_set: int | None = None
        self._cv2 = None
        self._load()

    @contextmanager
    def background(self):
        """Face work in this block runs on one thread (see __init__)."""
        before = getattr(self._local, "background", False)
        self._local.background = True
        try:
            yield
        finally:
            self._local.background = before

    def _set_threads(self) -> None:
        """Called under the lock: OpenCV's thread count is per process; set only when it changes
        (press <-> background), so other OpenCV calls rarely see it move."""
        if self._cv2 is not None:
            wanted = 1 if getattr(self._local, "background", False) else self._threads
            if wanted != self._threads_set:
                self._cv2.setNumThreads(wanted)
                self._threads_set = wanted

    def _load(self) -> None:
        detector_path = self.settings.recognition.model_dir / self.settings.recognition.detector_model
        recognizer_path = self.settings.recognition.model_dir / self.settings.recognition.recognizer_model
        if not detector_path.is_file() or not recognizer_path.is_file():
            self._load_error = "model files are missing"
            return
        try:
            import cv2

            self._cv2 = cv2
            # OpenCV 5.1 warns about its own default target each time a face model is loaded.
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
            self._set_threads()  # the press threads from the start, for every OpenCV call
            self._detector = cv2.FaceDetectorYN.create(
                str(detector_path),
                "",
                (320, 320),
                min(self.settings.recognition.detector_threshold,
                    self.settings.recognition.weak_detector_threshold),
                0.3,
                5000,
            )
            self._recognizer = cv2.FaceRecognizerSF.create(str(recognizer_path), "")
        except Exception as exc:  # OpenCV reports several non-standard exception types.
            self._load_error = str(exc)
            self._detector = None
            self._recognizer = None

    @property
    def ready(self) -> bool:
        return self._detector is not None and self._recognizer is not None

    @property
    def load_error(self) -> str | None:
        return self._load_error

    def detect(self, image: np.ndarray, min_confidence: float | None = None,
               min_pixels: int | None = None) -> list[FaceObservation]:
        """Faces scored at least min_confidence (default: the normal detector threshold) and at
        least min_pixels on their short side (default: min_face_pixels; smaller for a scaled-down image)."""
        if not self.ready:
            raise RuntimeError(self._load_error or "recognition model unavailable")
        height, width = image.shape[:2]
        with self._lock:
            self._set_threads()
            self._detector.setInputSize((width, height))
            _, matrix = self._detector.detect(image)
        if matrix is None:
            return []
        floor = self.settings.recognition.detector_threshold if min_confidence is None else min_confidence
        smallest = self.settings.recognition.min_face_pixels if min_pixels is None else min_pixels
        observations = []
        for row in matrix[: self.settings.analysis.max_faces]:
            x, y, w, h = (float(value) for value in row[:4])
            if float(row[14]) < floor or min(w, h) < smallest:
                continue
            landmarks = tuple((float(row[index]), float(row[index + 1])) for index in range(4, 14, 2))
            observations.append(
                FaceObservation(
                    bbox=(x, y, w, h),
                    landmarks=landmarks,
                    detector_confidence=float(row[14]),
                    raw=np.asarray(row, dtype=np.float32),
                )
            )
        return observations

    def align(self, image: np.ndarray, face: FaceObservation) -> np.ndarray:
        if not self.ready:
            raise RuntimeError("recognition model unavailable")
        with self._lock:
            self._set_threads()
            return self._recognizer.alignCrop(image, face.raw)

    def embed(self, aligned_face: np.ndarray) -> np.ndarray:
        return self.embed_measured(aligned_face)[0]

    def embed_measured(self, aligned_face: np.ndarray) -> tuple[np.ndarray, float]:
        if not self.ready:
            raise RuntimeError("recognition model unavailable")
        with self._lock:
            self._set_threads()
            feature = self._recognizer.feature(aligned_face)
        vector = np.asarray(feature, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if norm <= 1e-12:
            raise RuntimeError("recognizer produced a zero embedding")
        return vector / norm, norm


def load_bgr(path: Path) -> np.ndarray:
    try:
        return decode_bgr(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"unable to decode frame {path.name}") from exc



def decode_bgr(data: bytes) -> np.ndarray:
    """Decode an uploaded PNG/JPEG frame; alpha (Kodi PNG screenshots) is dropped."""
    import cv2

    buffer = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(buffer, cv2.IMREAD_COLOR) if buffer.size else None
    if image is None or image.size == 0:
        raise ValueError("uploaded frame is not a decodable PNG or JPEG image")
    return image


def unpack_frame(data: bytes | memoryview, sizes: list[int], width: int | None, height: int | None,
                 max_bytes: int) -> bytes:
    """engine-v30: the BGRA frame a TV sent as PNG strips, pixel for pixel. Each strip's own
    header is checked before it is decoded, so a small upload can never claim a huge picture;
    the whole frame has the limit an unpacked one has."""
    import cv2

    if not width or not height or sum(sizes) != len(data):
        raise ValueError("packed frame size does not match its strips")
    if width * height * 4 > max_bytes:
        raise ValueError("packed frame is too large")
    view, start, top = memoryview(data), 0, 0
    frame = np.empty((height, width, 4), dtype=np.uint8)
    for size in sizes:
        strip = view[start:start + size]
        start += size
        if size < 33 or bytes(strip[:8]) != b"\x89PNG\r\n\x1a\n" or bytes(strip[12:16]) != b"IHDR":
            raise ValueError("packed frame is not made of PNG strips")
        strip_width, rows = int.from_bytes(strip[16:20], "big"), int.from_bytes(strip[20:24], "big")
        if strip_width != width or not 0 < rows <= height - top:
            raise ValueError("packed frame strips do not match width and height")
        image = cv2.imdecode(np.frombuffer(strip, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.shape != (rows, width, 3):
            raise ValueError("packed frame strip is not a decodable PNG image")
        cv2.cvtColor(image, cv2.COLOR_BGR2BGRA, dst=frame[top:top + rows])
        top += rows
    if top != height:
        raise ValueError("packed frame strips do not match width and height")
    return frame.tobytes()


SURFACE_SIZE = (1920, 1080)


def frame_from_upload(data: bytes, pixel_format: str, width: int | None, height: int | None, color: str,
                      display_aspect: float | None = None) -> np.ndarray:
    """Build a BGR frame for detection from what Kodi sent."""
    import cv2

    if pixel_format == "bgra":
        if not width or not height or len(data) != width * height * 4:
            raise ValueError("raw frame size does not match width and height")
        # Engine 29: OpenCV's own conversion, 0.8 ms instead of 14 ms for a strided copy (Debian).
        image = cv2.cvtColor(np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4), cv2.COLOR_BGRA2BGR)
        image = unstretched(image, display_aspect)
    else:
        image = decode_bgr(data)
    if pixel_format == "bgra" and color != "dv_tunnel" and looks_like_dv_tunnel(image):
        color = "dv_tunnel"
    if color == "dv_tunnel":
        # Dolby Vision before reshaping: green holds luma, red/blue hold chroma
        # and low bits. Use luma only and stretch its compressed PQ range.
        luma = np.ascontiguousarray(image[:, :, 1])
        luma = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(luma)
        return cv2.cvtColor(luma, cv2.COLOR_GRAY2BGR)
    if color == "hdr":
        # PQ/HLG frames look flat; equalise lightness, keep colour.
        lab = cv2.cvtColor(np.ascontiguousarray(image), cv2.COLOR_BGR2LAB)
        lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    return np.ascontiguousarray(image)


def unstretched(image: np.ndarray, display_aspect: float | None) -> np.ndarray:
    """engine-v28: the Android Surface helper's PixelCopy frame is always 1920x1080, the
    picture stretched to fill it (2.39:1 vertically, 4:3 horizontally; phase 4, Sony): drawn
    back to the video's display aspect, so faces have their true shape. Wider than 16:9 keeps
    the width, narrower keeps the height. Anything else is left as it came."""
    import cv2

    if not display_aspect or (image.shape[1], image.shape[0]) != SURFACE_SIZE:
        return image
    width, height = SURFACE_SIZE
    if abs(display_aspect / (width / height) - 1.0) <= 0.02:
        return image
    if display_aspect > width / height:
        size = (width, max(16, round(width / display_aspect)))
    else:
        size = (max(16, round(height * display_aspect)), height)
    return cv2.resize(np.ascontiguousarray(image), size, interpolation=cv2.INTER_AREA)


def looks_like_dv_tunnel(image: np.ndarray) -> bool:
    """A DV frame captured before reshaping has a nearly constant red channel
    around 128 while green carries the picture (measured on CB1)."""
    sample = image[::8, ::8]
    red, green = sample[:, :, 2].astype(np.float32), sample[:, :, 1].astype(np.float32)
    return float(red.std()) < 4.0 and abs(float(red.mean()) - 128.0) < 10.0 and float(green.std()) > 4.0
