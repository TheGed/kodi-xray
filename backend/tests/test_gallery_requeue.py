import numpy as np

from xray.db.store import Database


def _db(tmp_path):
    db = Database(tmp_path / "x.db")
    db.initialize()
    return db


def test_done_person_with_faces_is_not_requeued_when_urls_change(tmp_path):
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.enqueue_gallery(media, person, ["https://a/1.jpg"])
    job = db.claim_gallery_job()
    db.add_embedding(person, np.ones(128, dtype=np.float32), "m", "v", "https://a/1.jpg", 0.9)
    db.finish_gallery_job(int(job["id"]))
    db.enqueue_gallery(media, person, ["https://b/1.jpg", "https://a/1.jpg"])
    assert db.gallery_counts(media, "m", "v")[1] == 0


def test_done_person_without_faces_is_requeued_for_new_urls(tmp_path):
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.enqueue_gallery(media, person, ["https://a/1.jpg"])
    db.finish_gallery_job(int(db.claim_gallery_job()["id"]))
    db.enqueue_gallery(media, person, ["https://b/1.jpg"])
    assert db.gallery_counts(media, "m", "v")[1] == 1
