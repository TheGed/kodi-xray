import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from xray.config.settings import Settings
from xray.db.store import Database
from xray.gallery.builder import GalleryBuilder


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
    db.set_photos_asked(person, True)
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


IMAGES = "https://image.tmdb.org/t/p/"
KODI = [IMAGES + "original/a.jpg"]
TMDB = [IMAGES + "w300/b.jpg", IMAGES + "original/a.jpg"]


def _builder(db, asked, answer=lambda: None):
    def images(identifier):
        if not identifier.startswith("tmdb:"):
            return []
        asked.append(identifier)
        answer()
        return [f"{IMAGES}w300/{name}.jpg" for name in "abc"]

    recognizer = SimpleNamespace(ready=True, model_id="m", model_version="v",
                                 align=lambda image, _face: image, embed=lambda _image: np.ones(3))
    builder = GalleryBuilder(Settings(), db, recognizer, SimpleNamespace(get_person_images=images))
    builder._download_batches = lambda urls, _left, _failures: ((url, np.zeros((9, 9, 3), np.uint8)) for url in urls)
    builder._select_reference_face = lambda image: (object(), 1.0, image)
    builder._try_portrait = lambda *_a: None
    return builder


def _tmdb_cast(db, media, name="A"):
    person = db.upsert_person("tmdb:1", name, ["kodi:a"])
    db.enqueue_gallery(media, person, TMDB)
    return person


@pytest.mark.parametrize("arrives", ["first", "while the job runs", "after it"])
def test_the_first_billed_get_all_their_photos_whenever_tmdbs_cast_arrives(tmp_path, arrives):
    """Until engine 31, whoever the worker took before TMDb's cast came kept Kodi's one photo for good."""
    db, asked = _db(tmp_path), []
    builder = _builder(db, asked)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("kodi:a", "A")
    db.enqueue_gallery(media, person, KODI)
    if arrives == "first":
        _tmdb_cast(db, media)
    elif arrives == "while the job runs":
        embed = builder.recognizer.embed
        builder.recognizer.embed = lambda image: (asked or _tmdb_cast(db, media)) and embed(image)
    assert builder.run_one()
    if arrives == "after it":
        _tmdb_cast(db, media)
    while builder.run_one():
        pass
    assert {source.rsplit("/", 1)[-1] for source in db.embedding_sources(person, "m", "v")} == {"a.jpg", "b.jpg", "c.jpg"}
    assert db.count_embeddings(person, "m", "v") == 3  # none of them twice
    for _ in range(3):  # every press sends the cast again
        db.enqueue_gallery(media, person, KODI)
        _tmdb_cast(db, media)
    assert not builder.run_one() and asked == ["tmdb:1"]


def test_a_cast_saved_by_an_older_engine_is_completed_when_the_title_is_opened(tmp_path):
    db, asked = _db(tmp_path), []
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("kodi:a", "A", ["tmdb:1"])
    db.enqueue_gallery(media, person, KODI)
    db.add_embedding(person, np.ones(3), "m", "v", KODI[0], 1.0)
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET state='done',attempts=4")
        connection.execute("ALTER TABLE people DROP COLUMN photos_asked")
    db.initialize()
    db.initialize()
    builder = _builder(db, asked)
    assert not builder.run_one()  # nothing is fetched for titles nobody opens
    db.enqueue_gallery(media, person, KODI)
    assert builder.run_one() and not builder.run_one()
    assert db.count_embeddings(person, "m", "v") == 3


def test_a_job_out_of_tries_is_tried_again_once_the_tmdb_id_is_known(tmp_path):
    """Neon, 2026-12-21: queued again with four tries used, which no worker ever takes."""
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("kodi:a", "A")
    _fail_four_times(db, media, person, KODI, asked=False)
    db.upsert_person("tmdb:1", "A", ["kodi:a"])
    db.enqueue_gallery(media, person, KODI)
    assert db.claim_gallery_job()["attempts"] == 0

    late = db.upsert_person("kodi:b", "B")  # the id comes during the last try, which works
    db.enqueue_gallery(media, late, KODI)
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET attempts=3 WHERE person_id=?", (late,))
    job = db.claim_gallery_job()
    db.upsert_person("tmdb:2", "B", ["kodi:b"])
    db.finish_gallery_job(job["id"], claim=job)
    assert db.claim_gallery_job()["person_id"] == late


def test_an_outage_that_used_all_tries_is_over_after_an_hour_of_presses(tmp_path):
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "A")
    _fail_four_times(db, media, person, TMDB)
    db.set_photos_asked(person, False)
    for _ in range(3):  # presses do not push the hour away
        with db.connect() as connection:
            connection.execute("UPDATE gallery_jobs SET updated_at=updated_at-1500")
        assert db.claim_gallery_job() is None
        db.enqueue_gallery(media, person, TMDB)
    assert db.claim_gallery_job()["attempts"] == 0


def test_a_job_cut_off_half_way_still_gets_the_other_photos(tmp_path):
    db, asked = _db(tmp_path), []
    builder = _builder(db, asked)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = _tmdb_cast(db, media)
    whole = builder._download_batches

    def closed(urls, left, failures):
        yield next(whole(urls, left, failures))
        raise KeyboardInterrupt  # Kodi closes

    builder._download_batches = closed
    with pytest.raises(KeyboardInterrupt):
        builder.run_one()
    assert db.count_embeddings(person, "m", "v") == 1
    db.recover_gallery_jobs()
    builder._download_batches = whole
    assert builder.run_one() and db.count_embeddings(person, "m", "v") == 3


def test_people_waiting_for_more_photos_are_counted_once(tmp_path):
    """CB1, 2026-12-21: "Getting cast photos · 67 of 98" for a cast of 67."""
    db = _db(tmp_path)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    for number in range(3):
        person = db.upsert_person(f"kodi:{number}", str(number))
        db.set_roles(media, person, ["Role"])
        db.add_embedding(person, np.ones(3), "m", "v", f"https://a/{number}.jpg", 1.0)
    assert db.gallery_counts(media, "m", "v") == (3, 0)
    db.enqueue_gallery(media, 1, ["https://b/1.jpg"])
    assert db.gallery_counts(media, "m", "v") == (2, 1)
    db.enqueue_gallery(media, 2, ["https://b/2.jpg"])
    db.enqueue_gallery(media, 3, ["https://b/3.jpg"])
    assert db.gallery_counts(media, "m", "v") == (1, 3)  # there is somebody to match with


def test_when_tmdb_does_not_answer_it_is_asked_again_an_hour_later(tmp_path):
    def down():
        raise httpx.ConnectError("no network")

    db, asked = _db(tmp_path), []
    builder = _builder(db, asked, down)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = _tmdb_cast(db, media)
    assert builder.run_one()
    _tmdb_cast(db, media)
    assert not builder.run_one() and len(asked) == 1  # not at every press
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET updated_at=updated_at-3601")
    _tmdb_cast(db, media)
    assert builder.run_one() and len(asked) == 2
    assert not db.person_checked_since(person, time.time() - 60)


def test_a_person_known_from_kodi_alone_is_not_fetched_again(tmp_path):
    db, asked = _db(tmp_path), []
    builder = _builder(db, asked)
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("kodi:a", "A")
    db.enqueue_gallery(media, person, KODI)
    assert builder.run_one()
    db.enqueue_gallery(media, person, KODI)
    assert not builder.run_one() and asked == []


def _fail_four_times(db, media, person, urls, asked=True):
    db.enqueue_gallery(media, person, urls)
    if asked:
        db.set_photos_asked(person, True)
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


def test_cleanup_keeps_active_title_then_reclaims_it(tmp_path, monkeypatch):
    db = _db(tmp_path)
    media = db.upsert_media("old", "kodi-screen", 0, {})
    pid = db.upsert_person("actor-a", "A")
    db.set_roles(media, pid, ["A"])
    db.enqueue_gallery(media, pid, ["a"])
    job = db.claim_gallery_job()
    db.upsert_media("new", "kodi-screen", 0, {})
    monkeypatch.setattr(db, "_over", lambda *_a, **_kw: True)
    monkeypatch.setattr(db, "SPACE_CHECK_EVERY", 0)
    assert db.make_room()["media"] == 0
    assert db.person(pid)["external_id"] == "actor-a"
    db.finish_gallery_job(job["id"], claim=job)
    assert db.make_room()["media"] == 1


def test_delayed_gallery_writes_do_not_follow_reused_ids(tmp_path):
    db = _db(tmp_path)

    def claim(name):
        media = db.upsert_media(name, "kodi-screen", 0, {})
        pid = db.upsert_person(name, name)
        db.set_roles(media, pid, [name])
        db.enqueue_gallery(media, pid, [name])
        return db.claim_gallery_job()

    old = claim("A")
    with db.connect() as cx:
        cx.execute("DELETE FROM media")
        db._drop_orphans(cx)
    new = claim("B")
    pid = old["person_id"]
    assert pid == new["person_id"] and old["id"] == new["id"]
    db.add_embedding(pid, np.ones(4), "m", "v", "A", 1, claim=old)
    db.set_portrait(pid, tmp_path / "A.jpg", claim=old)
    db.finish_gallery_job(old["id"], claim=old)
    assert not db.person(pid)["portrait_path"]
    assert db.gallery_counts(new["media_id"], "m", "v") == (0, 1)


def test_new_urls_during_final_attempt_get_their_own_budget(tmp_path):
    db = _db(tmp_path)
    mid = db.upsert_media("film", "kodi-screen", 0, {})
    pid = db.upsert_person("actor", "Actor")
    db.enqueue_gallery(mid, pid, ["old"])
    for _ in range(3):
        job = db.claim_gallery_job()
        db.finish_gallery_job(job["id"], "failed", claim=job)
    job = db.claim_gallery_job()
    db.enqueue_gallery(mid, pid, ["new"])
    assert db.claim_gallery_job() is None
    db.finish_gallery_job(job["id"], "failed", claim=job)
    fresh = db.claim_gallery_job()
    assert fresh["attempts"] == 0 and fresh["urls_json"] == '["new"]'


@pytest.mark.parametrize("first", ["Kodi's photo", "nothing"])
@pytest.mark.parametrize("failure,again", [
    (httpx.ConnectTimeout("slow"), True), (429, True), (503, True), ("dns", True), (404, False), ("no picture", False)])
def test_photos_whose_site_did_not_answer_are_asked_for_again(tmp_path, first, failure, again):
    """TMDb's API answered but its pictures did not: four tries in seconds, then never again."""
    import socket

    if isinstance(failure, int):
        failure = httpx.HTTPStatusError("x", request=None, response=httpx.Response(failure))
    elif isinstance(failure, str):
        cause, failure = failure, RuntimeError(failure)
        failure.__cause__ = socket.gaierror() if cause == "dns" else None
    db, asked = _db(tmp_path), []
    builder = _builder(db, asked)
    whole = builder._download_batches
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    if first != "nothing":
        db.enqueue_gallery(media, db.upsert_person("kodi:a", "A"), KODI)
        assert builder.run_one()

    def down(_urls, _left, failures):
        failures.append(failure)
        return iter(())

    builder._download_batches = down
    person = _tmdb_cast(db, media)
    while builder.run_one():
        pass
    before = db.count_embeddings(person, "m", "v")
    assert before == (first != "nothing")
    builder._download_batches = whole
    _tmdb_cast(db, media)
    assert not builder.run_one()  # not at every press
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET updated_at=updated_at-?", (Database.ASK_RETRY + 1,))
    _tmdb_cast(db, media)
    assert builder.run_one() == again
    assert (db.count_embeddings(person, "m", "v") > before) == again


def test_a_failed_photo_of_kodis_never_holds_up_tmdbs(tmp_path):
    db, asked = _db(tmp_path), []
    builder = _builder(db, asked)
    whole, media = builder._download_batches, db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("kodi:a", "A")
    fail = {"b"}

    def partly(urls, _left, failures):
        for url in urls:
            if url[-5] in fail:
                failures.append(httpx.ConnectTimeout("slow"))
            else:
                yield url, np.zeros((9, 9, 3), np.uint8)

    builder._download_batches = partly
    two = [IMAGES + "original/a.jpg", IMAGES + "original/b.jpg"]
    db.enqueue_gallery(media, person, two)
    assert builder.run_one() and db.count_embeddings(person, "m", "v") == 1
    later = "UPDATE gallery_jobs SET updated_at=updated_at-7200"
    with db.connect() as connection:
        connection.execute(later)
    db.enqueue_gallery(media, person, two)  # an hour later the other one works: then it is over
    fail.clear()
    assert builder.run_one() and db.count_embeddings(person, "m", "v") == 2
    with db.connect() as connection:
        connection.execute(later)
    db.enqueue_gallery(media, person, two)
    assert not builder.run_one() and not asked

    other = db.upsert_person("kodi:b", "B")
    fail.add("b")
    db.enqueue_gallery(media, other, two)
    assert builder.run_one()
    db.upsert_person("tmdb:2", "B", ["kodi:b"])  # seconds later, not an hour
    db.enqueue_gallery(media, other, two)
    builder._download_batches = whole
    assert builder.run_one() and asked == ["tmdb:2"]
