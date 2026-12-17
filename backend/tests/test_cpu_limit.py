"""OpenCV threads: up to four for a press (within the machine and a container limit), one for
face work nobody waits for."""
from xray.recognition import backend


def test_whole_cpus_a_limit_allows_round_up():
    assert backend.quota_threads("150000 100000") == 2
    assert backend.quota_threads("200000 100000") == 2
    assert backend.quota_threads("100000 100000") == 1
    assert backend.quota_threads("50000 100000") == 1
    assert backend.quota_threads(None, "150000", "100000") == 2


def test_no_limit_leaves_opencv_alone():
    assert backend.quota_threads("max 100000") is None
    assert backend.quota_threads(None, "-1", "100000") is None
    assert backend.quota_threads(None) is None
    assert backend.quota_threads("garbage") is None


class FakeCv2:
    def __init__(self):
        self.threads = []

    def setNumThreads(self, n):
        self.threads.append(n)


def test_presses_use_up_to_four_threads_within_the_machine_and_the_limit(monkeypatch):
    files = {}
    monkeypatch.setattr(backend, "_read", files.get)
    for cpus, limit, expected in ((12, None, 4), (2, None, 2), (1, None, 1), (12, "150000 100000", 2),
                                  (4, "800000 100000", 4), (12, "max 100000", 4)):
        files["/sys/fs/cgroup/cpu.max"] = limit
        monkeypatch.setattr(backend.os, "cpu_count", lambda cpus=cpus: cpus)
        assert backend.press_threads() == expected


def test_background_face_work_runs_on_one_thread(tmp_path, monkeypatch):
    from xray.config import Settings

    monkeypatch.setattr(backend, "press_threads", lambda: 4)
    settings = Settings()
    settings.recognition.model_dir = tmp_path  # no models: nothing native is loaded
    recognizer = backend.OpenCvSFaceBackend(settings)
    recognizer._cv2 = cv2 = FakeCv2()
    recognizer._set_threads()
    with recognizer.background():
        recognizer._set_threads()
    recognizer._set_threads()
    assert cv2.threads == [4, 1, 4]


def test_background_face_work_waits_while_a_press_is_analysed(tmp_path):
    import threading
    import time

    from xray.config import Settings

    settings = Settings()
    settings.recognition.model_dir = tmp_path
    recognizer = backend.OpenCvSFaceBackend(settings)
    waited = []
    with recognizer.press():
        worker = threading.Thread(target=lambda: (recognizer.wait_for_presses(5), waited.append(time.monotonic())))
        worker.start()
        time.sleep(0.2)
        assert not waited  # still waiting while the press runs
        ended = time.monotonic()
    worker.join(2)
    assert waited and waited[0] >= ended
    started = time.monotonic()
    recognizer.wait_for_presses(5)  # no press: no wait
    assert time.monotonic() - started < 0.1


def test_a_committed_photo_job_wakes_the_gallery_worker(tmp_path):
    from xray.db import Database

    database = Database(tmp_path / "x.db", 10 << 20)
    database.initialize()
    media = database.upsert_media("m", "kodi-screen", 0.0, {})
    person = database.upsert_person("tmdb:1", "Someone")
    assert not database.gallery_jobs_added.is_set()
    with database.connect() as connection:
        database.enqueue_gallery(media, person, ["https://image.tmdb.org/t/p/w185/a.jpg"], connection=connection)
        assert not database.gallery_jobs_added.is_set()  # not before the commit
    assert database.gallery_jobs_added.is_set()
