"""Review #2: one recognizer serves every request (thread pool) and the gallery: the native
detector's input size and its detect() belong together, and SFace is shared too."""
import threading
from pathlib import Path

import numpy as np

from xray.config import Settings
from xray.recognition.backend import OpenCvSFaceBackend


class Detector:
    def __init__(self):
        self.size, self.wrong = None, []
        self.second_size_set = threading.Event()
        self.calls = 0

    def setInputSize(self, size):
        if self.size is not None:
            self.second_size_set.set()
        self.size = size

    def detect(self, image):
        self.calls += 1
        if self.calls == 1:
            self.second_size_set.wait(0.5)  # the other request gets its chance to change the size
        height, width = image.shape[:2]
        if self.size != (width, height):
            self.wrong.append((self.size, (width, height)))
        return None, None


def backend(tmp_path: Path) -> OpenCvSFaceBackend:
    settings = Settings.model_validate({"media": {"roots": [str(tmp_path)]}, "api_token": "x" * 24,
                                        "recognition": {"model_dir": str(tmp_path / "no-models")}})
    instance = OpenCvSFaceBackend(settings)
    instance._detector, instance._recognizer = Detector(), object()
    return instance


def test_two_requests_never_detect_with_each_others_input_size(tmp_path):
    recognizer = backend(tmp_path)
    frames = [np.zeros((100, 160, 3), np.uint8), np.zeros((720, 1280, 3), np.uint8)]
    threads = [threading.Thread(target=recognizer.detect, args=(frame,)) for frame in frames]
    threads[0].start()
    threads[1].start()
    for thread in threads:
        thread.join(5)
    assert recognizer._detector.calls == 2
    assert recognizer._detector.wrong == []


def test_the_shared_sface_model_is_used_by_one_thread_at_a_time(tmp_path):
    recognizer = backend(tmp_path)
    inside, overlaps = [0], []

    class SFace:
        def feature(self, _face):
            inside[0] += 1
            overlaps.append(inside[0])
            threading.Event().wait(0.05)
            inside[0] -= 1
            return np.ones(128, np.float32)

    recognizer._recognizer = SFace()
    threads = [threading.Thread(target=recognizer.embed, args=(np.zeros((112, 112, 3), np.uint8),))
               for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(overlaps) == 4 and max(overlaps) == 1
