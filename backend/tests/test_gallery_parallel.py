import json
import time
from types import SimpleNamespace

import numpy as np

from xray.gallery.builder import GalleryBuilder


class FakeDb:
    def __init__(self):
        self.path = SimpleNamespace(parent=None)
        self.added = []

    def make_room(self):
        return {}
        self.finished = None

    def claim_gallery_job(self):
        urls = ["https://img/{}.jpg".format(i) for i in range(8)]
        return {"id": 1, "person_id": 7, "urls_json": json.dumps(urls)}

    def person(self, _pid):
        return {"external_id": "tmdb:7", "portrait_path": "stored"}

    def count_embeddings(self, *_a):
        return 0

    def person_external_ids(self, _pid):
        return []

    def embedding_sources(self, *_a):
        return set()

    def add_embedding(self, _pid, _vector, _mid, _mv, url, _quality, *, claim):
        self.added.append(url)

    def finish_gallery_job(self, job_id, error=None, *, claim):
        self.finished = (job_id, error)


def test_downloads_run_together_and_bad_images_are_skipped():
    db = FakeDb()
    recognizer = SimpleNamespace(ready=True, model_id="m", model_version="1",
                                 align=lambda img, face: img, embed=lambda img: np.zeros(128))
    settings = SimpleNamespace(metadata=SimpleNamespace(reference_images_per_actor=5))
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.settings, builder.database, builder.recognizer, builder.metadata = settings, db, recognizer, None

    def download(url):
        time.sleep(0.2)
        if url.endswith("/1.jpg"):
            raise RuntimeError("broken image")
        return np.zeros((10, 10, 3), np.uint8)

    builder._download = download
    builder._select_reference_face = lambda image: ("face", 1.0, image)
    started = time.monotonic()
    assert builder.run_one()
    elapsed = time.monotonic() - started
    assert db.finished == (1, None)
    assert db.added == ["https://img/{}.jpg".format(i) for i in (0, 2, 3, 4, 5)]
    assert elapsed < 0.7  # two parallel batches, not six sequential downloads


def test_prune_stale_removes_old_titles_orphans_and_shrinks_portraits(tmp_path):
    import cv2
    from xray.config.settings import Settings
    from xray.db.store import Database

    database = Database(tmp_path / "xray.db")
    database.initialize()
    old = database.upsert_media("old-key", "kodi-screen", 0.0, {"title": "Old"})
    new = database.upsert_media("new-key", "kodi-screen", 0.0, {"title": "New"})
    shared = database.upsert_person("tmdb:1", "Shared Actor")
    only_old = database.upsert_person("tmdb:2", "Old Actor")
    database.set_roles(old, shared, ["A"])
    database.set_roles(new, shared, ["A"])
    database.set_roles(old, only_old, ["B"])
    portrait = tmp_path / "portraits" / "tmdb_2.jpg"
    portrait.parent.mkdir()
    cv2.imwrite(str(portrait), np.zeros((750, 500, 3), np.uint8))
    database.set_portrait(only_old, portrait)
    big = tmp_path / "portraits" / "tmdb_1.jpg"
    cv2.imwrite(str(big), np.zeros((750, 500, 3), np.uint8))
    with database.connect() as connection:
        connection.execute("UPDATE media SET updated_at=0 WHERE id=?", (old,))

    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.settings = Settings.model_validate(
        {"database": {"path": str(tmp_path / "xray.db")}, "screen": {"enabled": True}, "api_token": "x" * 32}
    )
    builder.database = database
    builder.portrait_dir = tmp_path / "portraits"
    result = builder.maintain()

    assert result["media"] == 1 and result["people"] == 1
    assert not portrait.exists()
    assert database.person(shared) is not None and database.person(only_old) is None
    assert cv2.imread(str(big)).shape[1] == 200 and result["portraits_shrunk"] == 1


def test_person_checked_for_another_title_this_week_is_not_asked_again():
    db = FakeDb()
    db.count_embeddings = lambda *_a: 2  # TMDb had only two usable photos
    seen = []
    db.person_checked_since = lambda pid, job_id, since: seen.append((pid, job_id)) or since > time.time() - 8 * 86400
    recognizer = SimpleNamespace(ready=True, model_id="m", model_version="1")
    settings = SimpleNamespace(metadata=SimpleNamespace(reference_images_per_actor=5))
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.settings, builder.database, builder.recognizer = settings, db, recognizer
    builder.metadata = SimpleNamespace(get_person_images=lambda _id: (_ for _ in ()).throw(AssertionError("asked TMDb")))
    assert builder.run_one()
    assert db.finished == (1, None) and seen == [(7, 1)] and db.added == []


class QueueDb(FakeDb):
    """Jobs for several people (one of them twice, for two titles)."""

    def __init__(self, people):
        super().__init__()
        import threading
        self.lock = threading.Lock()
        self.jobs = [{"id": i, "person_id": p, "state": "queued",
                      "urls_json": json.dumps(["https://img/{}-{}.jpg".format(p, k) for k in range(5)])}
                     for i, p in enumerate(people, 1)]
        self.done = []

    def claim_gallery_job(self):
        with self.lock:
            for job in self.jobs:
                if job["state"] == "queued":
                    job["state"] = "running"
                    return job
        return None

    def release_gallery_job(self, job_id):
        with self.lock:
            next(j for j in self.jobs if j["id"] == job_id)["state"] = "queued"

    def finish_gallery_job(self, job_id, error=None, *, claim):
        with self.lock:
            next(j for j in self.jobs if j["id"] == job_id)["state"] = "done"
            self.done.append((job_id, error))


def test_four_people_at_once_with_one_face_job_and_six_downloads_at_a_time():
    """Owner, 2026-12-12: faster photos without a sudden load on a small Kodi box or a server."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    db = QueueDb([1, 2, 3, 4, 5, 6, 7, 1])  # person 1 again, for another title
    gauge = {"cpu": 0, "cpu_max": 0, "dl": 0, "dl_max": 0, "people": set(), "together": 0}
    lock = threading.Lock()

    def count(key, step):
        with lock:
            gauge[key] += step
            gauge[key + "_max"] = max(gauge[key + "_max"], gauge[key])

    def download(url):
        count("dl", 1)
        time.sleep(0.05)
        count("dl", -1)
        return np.zeros((10, 10, 3), np.uint8)

    def select(image):
        count("cpu", 1)
        time.sleep(0.005)
        count("cpu", -1)
        return "face", 1.0, image

    recognizer = SimpleNamespace(ready=True, model_id="m", model_version="1",
                                 align=lambda img, face: img, embed=lambda img: np.zeros(128))
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.settings = SimpleNamespace(metadata=SimpleNamespace(reference_images_per_actor=5))
    builder.database, builder.recognizer, builder.metadata = db, recognizer, None
    builder._download, builder._select_reference_face = download, select
    builder.REST = 0.0  # the pace has its own test
    seen_together = []

    per_person, twice = {}, []

    def process(job):
        with lock:
            seen_together.append(set(GalleryBuilder._in_flight))
            per_person[job["person_id"]] = per_person.get(job["person_id"], 0) + 1
            if per_person[job["person_id"]] != 1:
                twice.append(job["person_id"])  # (an assert here would die quietly in the thread)
        builder.process(job)
        with lock:
            per_person[job["person_id"]] -= 1

    started = time.monotonic()
    with ThreadPoolExecutor(builder.PEOPLE_AT_ONCE) as pool:
        futures = []
        while True:
            futures = [f for f in futures if not f.done()]
            while len(futures) < builder.PEOPLE_AT_ONCE:
                job = builder.claim()
                if not job:
                    break
                futures.append(pool.submit(process, job))
            if not futures and all(j["state"] == "done" for j in db.jobs):
                break
            time.sleep(0.01)
    elapsed = time.monotonic() - started
    assert sorted(j for j, _e in db.done) == list(range(1, 9)) and all(e is None for _j, e in db.done)
    assert gauge["cpu_max"] == 1                    # the face work never runs twice at once
    assert 2 <= gauge["dl_max"] <= GalleryBuilder.DOWNLOADS
    assert max(len(s) for s in seen_together) > 1   # people fetched together
    assert elapsed < 8 * 0.05                        # faster than one after the other
    assert GalleryBuilder._in_flight == set() and twice == []


def test_face_work_rests_as_long_as_it_took():
    """At most half the time busy with faces, however many people are fetched at once."""
    import threading

    builder = GalleryBuilder.__new__(GalleryBuilder)
    spans = []

    def work():
        with builder._cpu:
            started = time.monotonic()
            time.sleep(0.05)
            spans.append((started, time.monotonic()))

    threads = [threading.Thread(target=work) for _ in range(3)]
    started = time.monotonic()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    spans.sort()
    assert all(b[0] >= a[1] + 0.045 for a, b in zip(spans, spans[1:]))  # one at a time, a rest between
    assert time.monotonic() - started >= 0.29
