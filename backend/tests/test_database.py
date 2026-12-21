import time
from pathlib import Path

import numpy as np
import pytest

from xray.db import Database


def test_cache_roundtrip_and_wal(tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"not-real-video")
    database = Database(tmp_path / "xray.db")
    database.initialize()
    media_id = database.upsert_media("key", media, 120.0, {"title": "Movie"})
    response = {"people": [], "unknown_faces": 0}
    database.put_analysis(media_id, 12.5, 25, "model", response, 99.0)
    assert database.get_cached(media_id, 25, "model") == response
    with database.connect() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_detection_persistence_and_invalidation(tmp_path):
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"not-real-video")
    database = Database(tmp_path / "xray.db")
    database.initialize()
    media_id = database.upsert_media("key", media, 120.0, {"title": "Movie"})
    person_id = database.upsert_person("tmdb:1", "Actor")
    database.set_roles(media_id, person_id, ["Role"])
    response = {
        "people": [
            {
                "actor": {"id": "tmdb:1", "name": "Actor"},
                "bbox": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4},
                "similarity": 0.75,
                "top2_margin": 0.2,
                "accepted": True,
            }
        ],
        "unknown_faces": 0,
    }
    database.put_analysis(media_id, 12.5, 25, "model", response, 99.0)
    assert database.stats()["detections"] == 1
    assert database.invalidate_media("key") == 1
    assert database.stats()["detections"] == 0


def test_gallery_and_cast_preserve_complete_character_names(tmp_path):
    media = tmp_path / "movie.mkv"
    media.touch()
    database = Database(tmp_path / "xray.db")
    database.initialize()
    media_id = database.upsert_media("key", media, 120.0, {})
    first = database.upsert_person("tmdb:1", "Actor")
    second = database.upsert_person("tmdb:2", "Uncredited character")
    database.set_roles(media_id, second, [])
    database.set_roles(media_id, first, ["Zulu", "Dr. Henry Jones, Jr.", "Alpha", "Alpha"])
    database.set_roles(media_id, first, ["Series, role"], series=True)
    for person_id in (first, second):
        database.add_embedding(person_id, np.array([1.0]), "model", "1", "fixture", 1.0)

    roles = ["Alpha", "Dr. Henry Jones, Jr.", "Zulu"]
    series_roles = ["Alpha", "Dr. Henry Jones, Jr.", "Series, role", "Zulu"]
    cast = database.media_cast("key")
    assert [(p["id"], p["roles"]) for p in cast] == [("tmdb:2", []), ("tmdb:1", roles)]
    series = database.media_cast("key", series=True)
    assert [(p["id"], p["roles"], p["in_episode"]) for p in series] == [
        ("tmdb:2", [], True), ("tmdb:1", series_roles, True),
    ]
    gallery = database.gallery_for_media(media_id, "model", "1")
    assert {p["external_id"]: p["roles"] for p in gallery} == {"tmdb:1": series_roles, "tmdb:2": []}


def test_changed_gallery_urls_requeue_completed_job(tmp_path):
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"not-real-video")
    database = Database(tmp_path / "xray.db")
    database.initialize()
    media_id = database.upsert_media("key", media, 120.0, {"title": "Episode"})
    person_id = database.upsert_person("tmdb:1", "Actor")

    database.enqueue_gallery(media_id, person_id, ["https://images/one.jpg"])
    job = database.claim_gallery_job()
    assert job is not None
    database.set_photos_asked(person_id, True)
    database.finish_gallery_job(job["id"])
    database.enqueue_gallery(media_id, person_id, ["https://images/one.jpg"])
    with database.connect() as connection:
        unchanged = connection.execute("SELECT state,attempts FROM gallery_jobs").fetchone()
    assert tuple(unchanged) == ("done", 1)

    database.enqueue_gallery(
        media_id,
        person_id,
        ["https://images/one.jpg", "https://images/two.jpg"],
    )
    with database.connect() as connection:
        changed = connection.execute("SELECT state,attempts,error FROM gallery_jobs").fetchone()
    assert tuple(changed) == ("queued", 0, None)


def test_provider_aliases_reuse_existing_person_and_embeddings(tmp_path):
    database = Database(tmp_path / "xray.db")
    database.initialize()
    original = database.upsert_person("tvmaze:107466", "Ingvar Eggert Sigurðsson")
    database.add_embedding(original, np.asarray([1.0, 0.0]), "test", "1", "https://tvmaze/photo.jpg", 0.9)

    linked = database.upsert_person("tmdb:55584", "Ingvar E. Sigurðsson", ["tvmaze:107466"])

    assert linked == original
    assert database.upsert_person("tmdb:55584", "Ingvar E. Sigurðsson") == original
    assert database.upsert_person("tvmaze:107466", "Ingvar Eggert Sigurðsson") == original
    assert database.person_external_ids(original) == ["tmdb:55584", "tvmaze:107466"]
    assert database.count_embeddings(original, "test", "1") == 1
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 1


def test_conflicting_provider_aliases_do_not_silently_merge_people(tmp_path):
    database = Database(tmp_path / "xray.db")
    database.initialize()
    database.upsert_person("tvmaze:1", "Actor One")
    database.upsert_person("tvmaze:2", "Actor Two")

    with pytest.raises(ValueError, match="conflicting person identifiers"):
        database.upsert_person("tmdb:1", "Actor One", ["tvmaze:1", "tvmaze:2"])

    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 2


def test_initialize_backfills_provider_aliases_for_existing_people(tmp_path):
    database = Database(tmp_path / "xray.db")
    database.initialize()
    with database.connect() as connection:
        connection.execute("INSERT INTO people(external_id,name,created_at,updated_at) VALUES('tvmaze:1','Actor',0,0)")

    database.initialize()
    linked = database.upsert_person("tmdb:1", "Actor", ["tvmaze:1"])

    assert database.person_external_ids(linked) == ["tmdb:1", "tvmaze:1"]


def test_gallery_queue_serves_the_title_opened_last_and_its_own_cast_first(tmp_path, monkeypatch):
    import time as clock
    database = Database(tmp_path / "xray.db")
    database.initialize()
    now = [1000.0]
    monkeypatch.setattr(clock, "time", lambda: now[0])
    old = database.upsert_media("old", "kodi-screen", 60.0, {"title": "Episode 1"})
    people = [database.upsert_person("tmdb:%d" % i, "P%d" % i) for i in range(4)]
    database.set_roles(old, people[0], ["A"])
    database.set_roles(old, people[1], ["B"], series=True)
    database.enqueue_gallery(old, people[0], ["u0"])
    database.enqueue_gallery(old, people[1], ["u1"])
    now[0] += 60
    new = database.upsert_media("new", "kodi-screen", 60.0, {"title": "Episode 2"})
    database.set_roles(new, people[2], ["C"], series=True)
    database.set_roles(new, people[3], ["D"])
    database.enqueue_gallery(new, people[2], ["u2"])  # series cast queued before the episode cast
    database.enqueue_gallery(new, people[3], ["u3"])
    order = []
    while (job := database.claim_gallery_job()) is not None:
        order.append(job["person_id"])
        database.set_photos_asked(job["person_id"], True)
        database.finish_gallery_job(job["id"])
    assert order == [people[3], people[2], people[0], people[1]]



def _space(monkeypatch, database, free):
    """Fake disk with `free["bytes"]` free, checked every time."""
    import shutil
    from collections import namedtuple

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: usage(0, 0, free["bytes"]))
    monkeypatch.setattr(database, "SPACE_CHECK_EVERY", 0)


def test_short_of_space_clears_the_oldest_and_goes_on_saving(tmp_path, monkeypatch):
    """A cache: under 300 MB free the oldest analyses go first, then the titles opened longest
    ago with the people only they had (and their photos); new data is saved as usual."""
    from xray.db import store

    database = Database(tmp_path / "xray.db")
    database.initialize()
    free = {"bytes": 10 << 30}
    _space(monkeypatch, database, free)
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x")
    ids = {}
    for number, key in enumerate(["old", "middle", "new"]):
        ids[key] = database.upsert_media(key, media, 120.0, {"title": key})
        person = database.upsert_person(f"tmdb:{key}", key)
        database.set_roles(ids[key], person, ["Role"])
        portrait = tmp_path / f"{key}.jpg"
        portrait.write_bytes(b"jpg")
        database.set_portrait(person, portrait)
        database.put_analysis(ids[key], 1.0, 2, "model", {"people": [], "unknown_faces": number}, 9.0)
        time.sleep(0.01)  # the order they were opened
    shared = database.upsert_person("tmdb:shared", "Shared")
    database.set_roles(ids["old"], shared, ["Role"])
    database.set_roles(ids["new"], shared, ["Role"])
    collided = database.upsert_person("kodi:old-actor", "Legacy actor")
    database.set_roles(ids["old"], collided, ["Legacy role"])
    database.set_portrait(collided, tmp_path / "new.jpg")
    database.put_analysis(ids["new"], 1.0, 2, "model", {"people": [], "unknown_faces": 2}, 9.0)

    with database.connect() as connection:
        analyses_before = connection.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
    assert analyses_before >= 1
    real_delete = database.connect

    def counting_free():
        # frees 100 MB per title deleted, nothing per analysis
        with real_delete() as connection:
            titles = connection.execute("SELECT COUNT(*) FROM media").fetchone()[0]
        return store.LOW_SPACE - (1 << 20) + (3 - titles) * (100 << 20)

    monkeypatch.setattr(database, "_free_bytes", counting_free)
    removed = database.make_room()
    # one title freed 100 MB: enough. The oldest went, with its own person and photo.
    assert removed["media"] == 1 and removed["analyses"] == analyses_before
    with database.connect() as connection:
        titles = [row[0] for row in connection.execute("SELECT media_key FROM media ORDER BY id")]
        people = {row[0] for row in connection.execute("SELECT external_id FROM people")}
    assert titles == ["middle", "new"]
    assert people == {"tmdb:middle", "tmdb:new", "tmdb:shared"}  # shared is still in "new"
    assert not (tmp_path / "old.jpg").exists() and (tmp_path / "new.jpg").exists()
    # saving goes on
    database.enqueue_gallery(ids["new"], shared, ["https://example.com/a.jpg"])
    assert database.claim_gallery_job()["person_id"] == shared


def test_the_title_opened_last_always_stays(tmp_path, monkeypatch):
    database = Database(tmp_path / "xray.db")
    database.initialize()
    _space(monkeypatch, database, {"bytes": 1})  # the disk is full for other reasons
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x")
    for key in ["a", "b"]:
        media_id = database.upsert_media(key, media, 120.0, {"title": key})
        database.set_roles(media_id, database.upsert_person(f"tmdb:{key}", key), ["Role"])
        time.sleep(0.01)
    database.put_analysis(media_id, 1.0, 2, "model", {"people": [], "unknown_faces": 0}, 9.0)
    assert database.get_cached(media_id, 2, "model") == {"people": [], "unknown_faces": 0}  # still saved
    with database.connect() as connection:
        assert [row[0] for row in connection.execute("SELECT media_key FROM media")] == ["b"]


def test_reusable_database_pages_count_as_free(tmp_path, monkeypatch):
    import shutil
    from collections import namedtuple

    database = Database(tmp_path / "xray.db")
    database.initialize()
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: namedtuple("u", "total used free")(0, 0, 1000))
    with database.connect() as connection:
        connection.execute("CREATE TABLE filler(x BLOB)")
        connection.executemany("INSERT INTO filler VALUES(?)", [(b"\0" * 4000,)] * 50)
    with database.connect() as connection:
        connection.execute("DELETE FROM filler")
    assert database._free_bytes() > 1000 + 40 * 4000


def test_over_the_cache_limit_clears_the_oldest_titles_down_to_90_percent(tmp_path, monkeypatch):
    """engine-v16 (owner, 2026-12-12): a limit in MB; over it the oldest titles go, with the
    people only they had, until 90 % of the limit; the title opened last stays."""
    from xray.db import store

    database = Database(tmp_path / "xray.db", default_cache=10 << 20)
    database.initialize()
    _space(monkeypatch, database, {"bytes": 10 << 30})
    monkeypatch.setattr(database, "CHUNK_PAUSE", 0)
    media = tmp_path / "movie.mkv"
    media.write_bytes(b"x")
    portraits = database.portrait_dir()
    portraits.mkdir(parents=True, exist_ok=True)
    for key in ["a", "b", "c", "d"]:
        media_id = database.upsert_media(key, media, 120.0, {"title": key})
        person = database.upsert_person(f"tmdb:{key}", key)
        database.set_roles(media_id, person, ["Role"])
        photo = portraits / f"{key}.jpg"
        photo.write_bytes(b"j" * (4 << 20))  # 4 MB each: 16 MB, over the 10 MB limit
        database.set_portrait(person, photo)
        time.sleep(0.01)
    assert database.used_bytes() > 16 << 20
    removed = database.make_room()
    assert removed["media"] == 2  # 16 -> 12 -> 8 MB: under 9 (90 % of 10), so it stops there
    with database.connect() as connection:
        assert [row[0] for row in connection.execute("SELECT media_key FROM media ORDER BY id")] == ["c", "d"]
    assert database.used_bytes() <= 9 << 20 and (portraits / "d.jpg").exists()
    # the API process only ever clears for free space, never for the limit
    for key in ["e", "f", "g"]:
        photo = portraits / f"{key}.jpg"
        photo.write_bytes(b"j" * (4 << 20))
    assert database.make_room(cache_limit=False) == {"analyses": 0, "media": 0, "people": 0}


def test_cache_limit_is_stored_and_never_more_than_the_disk_holds(tmp_path, monkeypatch):
    from xray.db import store

    database = Database(tmp_path / "xray.db", default_cache=100 << 20)
    database.initialize()
    free = {"bytes": store.LOW_SPACE + (50 << 20)}
    _space(monkeypatch, database, free)
    assert database.cache_state()["limit_bytes"] <= database.cache_state()["max_bytes"]
    state = database.set_cache_limit(500 << 20)  # only about 50 MB more fits
    assert state["limit_bytes"] == state["max_bytes"] < 60 << 20
    free["bytes"] = 10 << 30
    assert database.set_cache_limit(20 << 20)["limit_bytes"] == 20 << 20
    assert Database(tmp_path / "xray.db", default_cache=100 << 20).cache_limit() == 20 << 20  # kept
    assert database.set_cache_limit(1)["limit_bytes"] == store.MIN_CACHE


def test_one_clean_up_at_a_time(tmp_path, monkeypatch):
    database = Database(tmp_path / "xray.db", default_cache=10 << 20)
    database.initialize()
    monkeypatch.setattr(database, "SPACE_CHECK_EVERY", 0)
    database._room_lock.acquire()  # another thread is clearing
    calls = []
    monkeypatch.setattr(database, "_clear", lambda *a: calls.append(a))
    monkeypatch.setattr(database, "_over", lambda *_a, **_k: True)
    assert database.make_room() == {"analyses": 0, "media": 0, "people": 0} and calls == []
    database._room_lock.release()
    database.make_room()
    assert len(calls) == 1
