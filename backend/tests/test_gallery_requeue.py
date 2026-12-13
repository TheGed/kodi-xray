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


def _fail_four_times(db, media, person, urls):
    db.enqueue_gallery(media, person, urls)
    for _ in range(4):
        job = db.claim_gallery_job()
        db.finish_gallery_job(int(job["id"]), "no faces")
    assert db.claim_gallery_job() is None


def test_an_exhausted_job_reopened_with_the_same_urls_is_not_counted_as_fetching(tmp_path):
    """Review #6: four failures, then the title opened again: state 'queued', attempts 4. Kodi
    waited for a job no worker would ever claim."""
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.set_roles(media, person, ["Hero"])
    _fail_four_times(db, media, person, ["https://a/1.jpg"])
    db.enqueue_gallery(media, person, ["https://a/1.jpg"])
    assert db.claim_gallery_job() is None
    assert db.gallery_counts(media, "m", "v")[1] == 0
    assert db.media_cast("k", series=True)[0]["ready"] is True  # nothing left to wait for


def test_a_job_left_running_by_a_stopped_worker_is_taken_back(tmp_path):
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.enqueue_gallery(media, person, ["https://a/1.jpg"])
    assert db.claim_gallery_job() is not None  # the worker stops here (engine exits)
    assert db.claim_gallery_job() is None
    assert db.recover_gallery_jobs() == 1  # the next worker starts
    job = db.claim_gallery_job()
    assert job is not None and job["attempts"] == 0  # the interrupted try is not counted


def test_a_running_job_past_its_lease_is_claimed_again(tmp_path):
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.enqueue_gallery(media, person, ["https://a/1.jpg"])
    job = db.claim_gallery_job()
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET updated_at=? WHERE id=?", (1.0, job["id"]))
    assert db.gallery_counts(media, "m", "v")[1] == 1  # will be fetched again
    assert db.claim_gallery_job()["id"] == job["id"]


def test_a_job_to_try_again_is_still_outstanding_and_a_held_job_stays_held(tmp_path):
    """Review 2.7: 'retry' counted as nothing left to fetch, and a re-queue took a running job
    away from its worker."""
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A", [])
    db.enqueue_gallery(media, person, ["https://x/1.jpg"])
    job = db.claim_gallery_job()
    db.enqueue_gallery(media, person, ["https://x/2.jpg"])  # the session asks again while it runs
    with db.connect() as c:
        assert tuple(c.execute("SELECT state,attempts FROM gallery_jobs").fetchone()) == ("running", 1)
    db.finish_gallery_job(job["id"], "timeout")
    assert db.gallery_counts(media, "m", "v")[1] == 1  # tried again: still to come
    with db.connect() as c:
        c.execute("UPDATE gallery_jobs SET attempts=4")
    assert db.gallery_counts(media, "m", "v")[1] == 0  # out of tries: nothing more will come
