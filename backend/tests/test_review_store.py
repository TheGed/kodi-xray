"""Review #5, #16 and #17: what the engine keeps about cast photos and roles, and two processes
starting on one database."""
import json
import sqlite3
import threading

import numpy as np

from xray.api.schemas import CastMember
from xray.db.store import Database
from xray.metadata.providers import KodiMetadataProvider


def test_kodi_thumbnails_with_credentials_are_never_kept():
    member = CastMember(name="A", roles=["R"], image_urls=[
        "image://https%3a%2f%2fimage.tmdb.org%2ft%2fp%2fw185%2fa.jpg/",
        "image://smb%3a%2f%2fme%3asecret%40nas%2fa.jpg/",
        "https://cdn.example/a.jpg?token=abc",
        "https://me:secret@cdn.example/a.jpg",
    ])
    person = KodiMetadataProvider._person(member)
    assert person.image_urls == ["https://image.tmdb.org/t/p/w185/a.jpg"]


def test_addresses_kept_before_are_cleaned_on_start(tmp_path):
    db = Database(tmp_path / "x.db")
    db.initialize()
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("kodi:1", "A", [])
    db.enqueue_gallery(media, person, ["https://a/1.jpg", "smb://me:secret@nas/a.jpg", "https://a/2.jpg?sig=x"])
    db.initialize()  # the next engine start
    raw = (tmp_path / "x.db").read_bytes()
    with sqlite3.connect(tmp_path / "x.db") as connection:
        urls = json.loads(connection.execute("SELECT urls_json FROM gallery_jobs").fetchone()[0])
    assert urls == ["https://a/1.jpg"]


def test_an_actor_without_a_character_name_is_recognised_and_listed(tmp_path):
    db = Database(tmp_path / "x.db")
    db.initialize()
    media = db.upsert_media("k", "kodi-screen", 0.0, {})
    person = db.upsert_person("tmdb:1", "Nameless", [])
    db.set_roles(media, person, [])
    db.add_embedding(person, np.ones(128, dtype=np.float32), "m", "v", "https://a/1.jpg", 0.9)
    gallery = db.gallery_for_media(media, "m", "v")
    assert [(g["name"], g["roles"]) for g in gallery] == [("Nameless", [])]
    assert [(c["name"], c["roles"]) for c in db.media_cast("k")] == [("Nameless", [])]
    db.set_roles(media, person, ["Hero"])  # a name later: listed with it, no empty one
    assert db.media_cast("k")[0]["roles"] == ["Hero"]


def test_two_processes_initialising_an_old_database_together(tmp_path):
    """Both read the columns, then both add one: the second failed (duplicate column) and, in
    the bundled engine, the gallery worker thread died. Each start pauses between its check and
    its change, so both checks would happen first if nothing kept them apart."""
    from contextlib import contextmanager

    path = tmp_path / "x.db"
    with sqlite3.connect(path) as connection:  # before the series column (WAL, as every engine left it)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE roles (id INTEGER PRIMARY KEY, media_id INTEGER NOT NULL,"
                           " person_id INTEGER NOT NULL, role TEXT NOT NULL, UNIQUE(media_id, person_id, role))")
    both_checked = threading.Barrier(2)

    class Paused:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, sql, *args):
            result = self.connection.execute(sql, *args)
            if sql.startswith("PRAGMA table_info(roles)"):
                rows = result.fetchall()
                try:
                    both_checked.wait(1.0)  # the other start checks now, if it can
                except threading.BrokenBarrierError:
                    pass
                return rows
            return result

    class Slow(Database):
        @contextmanager
        def connect(self):
            with Database.connect(self) as connection:
                yield Paused(connection)

    errors = []

    def init():
        try:
            Slow(path).initialize()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=init) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
    with sqlite3.connect(path) as connection:
        assert "series" in {row[1] for row in connection.execute("PRAGMA table_info(roles)")}
