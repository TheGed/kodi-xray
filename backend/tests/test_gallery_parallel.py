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

    def add_embedding(self, _pid, _vector, _mid, _mv, url, _quality):
        self.added.append(url)

    def finish_gallery_job(self, job_id, error=None):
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
