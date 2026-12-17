from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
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
    def detect(self, image: np.ndarray, min_confidence: float | None = None) -> list[FaceObservation]: ...

    @abstractmethod
    def align(self, image: np.ndarray, face: FaceObservation) -> np.ndarray: ...

    @abstractmethod
    def embed(self, aligned_face: np.ndarray) -> np.ndarray: ...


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
        self._load()

    def _load(self) -> None:
        detector_path = self.settings.recognition.model_dir / self.settings.recognition.detector_model
        recognizer_path = self.settings.recognition.model_dir / self.settings.recognition.recognizer_model
        if not detector_path.is_file() or not recognizer_path.is_file():
            self._load_error = "model files are missing"
            return
        try:
            import cv2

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

    def detect(self, image: np.ndarray, min_confidence: float | None = None) -> list[FaceObservation]:
        """Faces scored at least min_confidence (default: the normal detector threshold)."""
        if not self.ready:
            raise RuntimeError(self._load_error or "recognition model unavailable")
        height, width = image.shape[:2]
        with self._lock:
            self._detector.setInputSize((width, height))
            _, matrix = self._detector.detect(image)
        if matrix is None:
            return []
        floor = self.settings.recognition.detector_threshold if min_confidence is None else min_confidence
        observations = []
        for row in matrix[: self.settings.analysis.max_faces]:
            x, y, w, h = (float(value) for value in row[:4])
            if float(row[14]) < floor or min(w, h) < self.settings.recognition.min_face_pixels:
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
            return self._recognizer.alignCrop(image, face.raw)

    def embed(self, aligned_face: np.ndarray) -> np.ndarray:
        if not self.ready:
            raise RuntimeError("recognition model unavailable")
        with self._lock:
            feature = self._recognizer.feature(aligned_face)
        vector = np.asarray(feature, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if norm <= 1e-12:
            raise RuntimeError("recognizer produced a zero embedding")
        return vector / norm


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


SURFACE_SIZE = (1920, 1080)


def frame_from_upload(data: bytes, pixel_format: str, width: int | None, height: int | None, color: str,
                      display_aspect: float | None = None) -> np.ndarray:
    """Build a BGR frame for detection from what Kodi sent."""
    import cv2

    if pixel_format == "bgra":
        if not width or not height or len(data) != width * height * 4:
            raise ValueError("raw frame size does not match width and height")
        image = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)[:, :, :3]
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
