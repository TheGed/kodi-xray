import json
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from xray.config.settings import Settings
from xray.db.store import Database
from xray.gallery.builder import GalleryBuilder
from xray.recognition.backend import load_bgr


@pytest.fixture(autouse=True)
def nobody_waits(monkeypatch):
    """A gallery count asked by another test in this run never lifts the pace here."""
    monkeypatch.setattr(GalleryBuilder, "_waited_until", [0.0])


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

    def set_photos_asked(self, _pid, _answered, _on_tmdb=True):
        pass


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


@pytest.fixture
def portrait_cache(tmp_path):
    path = tmp_path / "画像_ğüş" / "xray.db"
    settings = Settings.model_validate(
        {"database": {"path": str(path)}, "screen": {"enabled": True}, "api_token": "x" * 32}
    )
    database = Database(path)
    database.initialize()
    return GalleryBuilder(settings, database, None, None)


def legacy_portrait(builder, name="古い.jpg"):
    import cv2

    path = builder.portrait_dir / name
    path.parent.mkdir(exist_ok=True)
    ok, encoded = cv2.imencode(".jpg", np.zeros((750, 500, 3), np.uint8))
    assert ok
    path.write_bytes(encoded.tobytes())
    return path


def test_prune_stale_removes_old_titles_orphans_and_shrinks_portraits(portrait_cache):
    builder = portrait_cache
    database = builder.database
    old = database.upsert_media("old-key", "kodi-screen", 0.0, {"title": "Old"})
    new = database.upsert_media("new-key", "kodi-screen", 0.0, {"title": "New"})
    shared = database.upsert_person("tmdb:1", "Shared Actor")
    only_old = database.upsert_person("tmdb:2", "Old Actor")
    old_collision = database.upsert_person("kodi:a-b", "Old Legacy Actor")
    database.set_roles(old, shared, ["A"])
    database.set_roles(new, shared, ["A"])
    database.set_roles(old, only_old, ["B"])
    database.set_roles(old, old_collision, ["C"])
    portrait = legacy_portrait(builder, "tmdb_2.jpg")
    database.set_portrait(only_old, portrait)
    big = legacy_portrait(builder)
    database.set_portrait(shared, big)
    database.set_portrait(old_collision, big)
    with database.connect() as connection:
        connection.execute("UPDATE media SET updated_at=0 WHERE id=?", (old,))

    result = builder.maintain()

    assert result["media"] == 1 and result["people"] == 2
    assert not portrait.exists()
    assert database.person(shared) is not None and database.person(only_old) is None
    assert load_bgr(big).shape[1] == 200 and result["portraits_shrunk"] == 1


def portrait_claim(database, external_id):
    media = database.upsert_media(external_id, "kodi-screen", 0, {})
    person = database.upsert_person(external_id, external_id)
    database.set_roles(media, person, ["Actor"])
    database.enqueue_gallery(media, person, ["photo"])
    job = database.claim_gallery_job()
    assert job["person_id"] == person
    return job


def test_colliding_legacy_ids_and_stale_claims_keep_their_own_files(portrait_cache):
    builder = portrait_cache
    db = builder.database
    paths = []
    for external_id, color in [("kodi:a-b", 0), ("kodi:a_b", 255)]:
        stale = portrait_claim(db, external_id)
        db.recover_gallery_jobs()
        current = db.claim_gallery_job()
        builder._store_portrait(current, np.full((10, 10, 3), color, np.uint8))
        path = db.portrait(external_id)
        builder._store_portrait(stale, np.full((10, 10, 3), 128, np.uint8))
        # A current claim seeing an already-filled row leaves the existing file alone too.
        builder._store_portrait(current, np.full((10, 10, 3), 128, np.uint8))
        assert db.portrait(external_id) == path and load_bgr(path).mean() == color
        db.finish_gallery_job(current["id"], claim=current)
        paths.append(path)

    assert len(set(paths)) == 2 and sorted(builder.portrait_dir.iterdir()) == sorted(paths)


def test_failed_resize_preserves_legacy_jpeg_and_does_not_count_it(portrait_cache, monkeypatch):
    path = legacy_portrait(portrait_cache)
    original = path.read_bytes()

    def fail_replace(self, target):
        assert self.is_file() and target == path
        raise OSError("simulated replacement failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    assert portrait_cache.maintain()["portraits_shrunk"] == 0
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("failure", ["encode", "write", "replace", "database"])
def test_portrait_write_failure_leaves_no_unpublished_file(portrait_cache, monkeypatch, failure):
    import cv2
    from xray.gallery import builder as module

    db = portrait_cache.database
    job = portrait_claim(db, "kodi:actor")

    def fail(*args, **kwargs):
        raise OSError("simulated storage failure")

    if failure == "encode":
        monkeypatch.setattr(cv2, "imencode", lambda *_args: (False, None))
    elif failure == "write":
        create_temp = module.NamedTemporaryFile

        def short_write(*args, **kwargs):
            output = create_temp(*args, **kwargs)
            write = output.write
            output.write = lambda data: write(data[:10])
            return output

        monkeypatch.setattr(module, "NamedTemporaryFile", short_write)
    elif failure == "replace":
        monkeypatch.setattr(Path, "replace", fail)
    else:
        monkeypatch.setattr(db, "set_portrait", fail)
    with pytest.raises((OSError, RuntimeError)):
        portrait_cache._store_portrait(job, np.zeros((10, 10, 3), np.uint8))
    assert db.portrait("kodi:actor") is None
    assert list(portrait_cache.portrait_dir.iterdir()) == []


def test_eviction_after_portrait_write_leaves_no_file(portrait_cache, monkeypatch):
    db = portrait_cache.database
    job = portrait_claim(db, "kodi:evicted")
    set_portrait = db.set_portrait

    def evict_then_set(person_id, path, *, claim):
        assert path.is_file()
        with db.connect() as connection:
            connection.execute("DELETE FROM media WHERE id=?", (job["media_id"],))
            db._drop_orphans(connection)
        return set_portrait(person_id, path, claim=claim)

    monkeypatch.setattr(db, "set_portrait", evict_then_set)
    portrait_cache._store_portrait(job, np.zeros((10, 10, 3), np.uint8))
    assert db.person(job["person_id"]) is None
    assert list(portrait_cache.portrait_dir.iterdir()) == []


@pytest.mark.parametrize("persistent", [True, False])
def test_portrait_failure_never_costs_a_match_or_repeats_inference(portrait_cache, monkeypatch, persistent):
    builder = portrait_cache
    db = builder.database
    job = portrait_claim(db, "kodi:actor")
    image = np.zeros((10, 10, 3), np.uint8)
    builder.metadata = SimpleNamespace(get_person_images=lambda _id: [])
    builder.recognizer = SimpleNamespace(ready=True, model_id="m", model_version="1",
                                        align=lambda img, face: img, embed=lambda img: np.ones(4))
    builder._download = lambda _url: image
    builder._select_reference_face = lambda img: ("face", 1.0, img)
    builder.REST = 0

    attempts, embeddings = [], []
    replace = Path.replace
    builder.recognizer.embed = lambda img: embeddings.append(True) or np.ones(4)

    def flaky_replace(path, target):
        attempts.append(path)
        if persistent or len(attempts) == 1:
            raise OSError("simulated replacement failure")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    builder.process(job)
    assert db.embedding_sources(job["person_id"], "m", "1") == {"photo"}
    assert db.gallery_counts(job["media_id"], "m", "1") == (1, 0)
    assert not builder.run_one()
    assert len(embeddings) == 1 and len(attempts) == 2
    if persistent:
        assert db.portrait("kodi:actor") is None and not list(builder.portrait_dir.iterdir())
    else:
        assert load_bgr(db.portrait("kodi:actor")).shape == image.shape


def test_recover_interrupted_portrait_publication_preserves_references(portrait_cache, monkeypatch):
    db = portrait_cache.database
    kept = portrait_claim(db, "kodi:kept")
    portrait_cache._store_portrait(kept, np.zeros((10, 10, 3), np.uint8))
    db.finish_gallery_job(kept["id"], claim=kept)
    path = db.portrait("kodi:kept")
    old = legacy_portrait(portrait_cache)
    unrelated = path.parent / "other.tmp"
    unrelated.touch()
    job = portrait_claim(db, "kodi:lost")
    # Simulate exit between file publication and the claim check. No finally runs.
    leftover = []

    def interrupted(_, target, **kwargs):
        leftover.extend(target.parent.glob("xray-p-*.tmp"))
        leftover.append(target)
        return False

    with monkeypatch.context() as ctx:
        ctx.setattr(db, "set_portrait", interrupted)
        ctx.setattr(Path, "unlink", lambda *a, **kw: None)
        ctx.setattr(Path, "replace", lambda src, dst: dst.write_bytes(src.read_bytes()))
        portrait_cache._store_portrait(job, np.ones((10, 10, 3), np.uint8))
    assert len(leftover) == 2
    assert all(f.is_file() for f in leftover)
    assert db.recover_gallery_jobs() == 1
    assert not any(f.exists() for f in leftover)
    assert path.is_file() and old.is_file() and unrelated.is_file()


def test_a_person_tmdb_was_asked_about_this_week_is_not_asked_again():
    db = FakeDb()
    db.count_embeddings = lambda *_a: 2  # TMDb had only two usable photos
    seen = []
    db.person_checked_since = lambda pid, since: seen.append(pid) or since > time.time() - 8 * 86400
    recognizer = SimpleNamespace(ready=True, model_id="m", model_version="1")
    settings = SimpleNamespace(metadata=SimpleNamespace(reference_images_per_actor=5))
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.settings, builder.database, builder.recognizer = settings, db, recognizer
    builder.metadata = SimpleNamespace(get_person_images=lambda _id: (_ for _ in ()).throw(AssertionError("asked TMDb")))
    assert builder.run_one()
    assert db.finished == (1, None) and seen == [7] and db.added == []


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


def test_face_work_runs_without_rests_while_a_press_waits():
    """Engine 29: the gentle pace for background photos, full speed while a press waits for them."""
    builder = GalleryBuilder.__new__(GalleryBuilder)

    def run(pieces):
        started = time.monotonic()
        for _ in range(pieces):
            with builder._cpu:
                time.sleep(0.05)
        return time.monotonic() - started

    assert run(2) >= 0.19  # nobody waits: a rest as long as each piece
    GalleryBuilder.press_waits()
    assert run(2) < 0.15  # a press waits: no rest
    GalleryBuilder._waited_until[0] = time.monotonic() - 0.01  # WAIT_HOLD after the last count
    assert run(1) >= 0.095


def dedupe_db(stored):
    db = FakeDb()
    db.embedding_sources = lambda *_a: set(stored)
    db.count_embeddings = lambda *_a: len(stored)
    db.person_checked_since = lambda *_a: False  # due for another look
    return db


@pytest.mark.parametrize("stored,expected", [
    ([], ["https://image.tmdb.org/t/p/w300/a.jpg", "https://image.tmdb.org/t/p/w300/b.jpg",
          "https://img.example/c/a.jpg"]),
    (["https://image.tmdb.org/t/p/original/b.jpg"],
     ["https://image.tmdb.org/t/p/w300/a.jpg", "https://img.example/c/a.jpg"]),
])
def test_one_size_of_each_tmdb_photo_becomes_a_reference(stored, expected):
    """Phase 5/7 M2: Kodi's original and TMDb's w300 of one photo are one reference, a sized one."""
    db = dedupe_db(stored)
    kodi = ["https://image.tmdb.org/t/p/original/a.jpg", "https://image.tmdb.org/t/p/original/b.jpg",
            "https://img.example/c/a.jpg"]  # another host: never keyed by file name
    db.claim_gallery_job = lambda: {"id": 1, "person_id": 7, "urls_json": json.dumps(kodi)}
    db.person_external_ids = lambda _pid: ["tmdb:7"]
    recognizer = SimpleNamespace(ready=True, model_id="m", model_version="1",
                                 align=lambda img, face: img, embed=lambda img: np.zeros(128))
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.settings = SimpleNamespace(metadata=SimpleNamespace(reference_images_per_actor=5))
    builder.database, builder.recognizer, builder.REST = db, recognizer, 0.0
    builder.metadata = SimpleNamespace(get_person_images=lambda _id: [
        "https://image.tmdb.org/t/p/w300/a.jpg", "https://image.tmdb.org/t/p/w300/b.jpg"])
    fetched = []
    builder._download = lambda url: fetched.append(url) or np.zeros((10, 10, 3), np.uint8)
    builder._select_reference_face = lambda image: ("face", 1.0, image)
    assert builder.run_one()
    assert db.finished == (1, None)
    assert sorted(fetched) == sorted(db.added) == sorted(expected)


def test_existing_galleries_use_one_size_of_each_photo(tmp_path):
    """References stored in two sizes before engine 29 count once when matching, no rebuild."""
    db = Database(tmp_path / "xray.db")
    db.initialize()
    media = db.upsert_media("key", "kodi-screen", 0.0, {"title": "Film"})
    person, other = db.upsert_person("tmdb:1", "One"), db.upsert_person("tmdb:2", "Two")
    for pid in (person, other):
        db.set_roles(media, pid, ["Role"])
    sources = {
        (person, "https://image.tmdb.org/t/p/original/x.jpg"): [1.0, 0.0],
        (person, "https://image.tmdb.org/t/p/w300/x.jpg"): [0.0, 1.0],
        (person, "https://image.tmdb.org/t/p/w300/y.jpg"): [0.6, 0.8],
        (other, "https://image.tmdb.org/t/p/original/x.jpg"): [0.8, 0.6],  # another person's own photo
        (other, "kodi"): [0.3, 0.9],
        (other, "kodi "): [0.9, 0.3],
    }
    for (pid, source), vector in sources.items():
        db.add_embedding(pid, np.asarray(vector, dtype=np.float32), "m", "1", source, 1.0)
    gallery = db.gallery_for_media(media, "m", "1")
    kept = sorted((row["person_id"], tuple(np.round(row["vector"], 1))) for row in gallery)
    assert kept == sorted([(person, (0.0, 1.0)), (person, (0.6, 0.8)), (other, (0.8, 0.6)),
                           (other, (0.3, 0.9)), (other, (0.9, 0.3))])


def test_photo_key_names_one_tmdb_photo_in_any_size():
    from xray.imageurls import photo_key

    wrapped = "image://https%3a%2f%2fimage.tmdb.org%2ft%2fp%2foriginal%2fa.jpg/"
    assert photo_key(wrapped) == photo_key("https://image.tmdb.org/t/p/h632/a.jpg") == "tmdb:a.jpg"
    for other in ("https://img.example/t/p/w300/a.jpg", "https://image.tmdb.org/a.jpg", "photo"):
        assert photo_key(other) == other
