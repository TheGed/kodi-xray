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
        database.finish_gallery_job(job["id"])
    assert order == [people[3], people[2], people[0], people[1]]
