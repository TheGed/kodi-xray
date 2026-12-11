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


def test_person_checked_since_sees_other_titles_only(tmp_path):
    db = _db(tmp_path)
    a = db.upsert_media("a", "kodi-screen", 0.0, {})
    b = db.upsert_media("b", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.enqueue_gallery(a, person, ["https://a/1.jpg"])
    first = db.claim_gallery_job()
    db.finish_gallery_job(int(first["id"]))
    db.enqueue_gallery(b, person, ["https://a/1.jpg"])
    second = db.claim_gallery_job()
    assert db.person_checked_since(person, int(second["id"]), 0)
    assert not db.person_checked_since(person, int(first["id"]), 0)
