"""Role photos (engine 30): the actor as the character looks in one title, never a photo of the actor."""
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from xray import imageurls
from xray.api.schemas import CastMember, FrameMetadata, MediaPayload, PlaybackPayload
from xray.config.settings import Settings
from xray.db.store import Database, role_title
from xray.gallery.builder import GalleryBuilder
from xray.metadata import tvdb
from xray.metadata.providers import CompositeMetadataProvider, KodiMetadataProvider, PersonMetadata
from xray.recognition.analyzer import ANALYZER_VERSION, SceneAnalyzer
from xray.recognition.backend import FaceObservation

OWN, ROLE = np.asarray([1.0, 0.0, 0.0]), np.asarray([0.0, 1.0, 0.0])
MOVIE = {"media_type": "movie", "title": "The Dark Knight", "unique_ids": {"imdb": "tt0468569", "tmdb": "155"}}
STILL = "https://artworks.thetvdb.com/joker.jpg"


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "xray.db")
    database.initialize()
    return database


def actor(db, media, number, name, *vectors, role="Role"):
    person = db.upsert_person(f"tmdb:{number}", name)
    db.set_roles(media, person, [role])
    for index, vector in enumerate(vectors):
        db.add_embedding(person, vector, "m", "1", f"https://image.tmdb.org/t/p/w300/{number}-{index}.jpg", 1.0)
    return person


def role_photo(db, media, person, vector=ROLE, url=STILL):
    db.enqueue_role_photos(media, person, [url])
    db.finish_role_photo(db.claim_role_photo(), vector, "m:1")


# --- what a photo belongs to -------------------------------------------------


def test_a_role_photo_belongs_to_the_movie_or_the_whole_show():
    episode = {"media_type": "episode", "unique_ids": {"tmdb": "999"}, "show_unique_ids": {"tvdb": "81189", "imdb": "tt0903747"}}
    assert role_title(MOVIE, "k") == "movie:imdb:tt0468569"
    assert role_title(episode, "k") == role_title({**episode, "unique_ids": {}}, "other") == "show:imdb:tt0903747"
    assert role_title({"media_type": "video"}, "k") == "file:k"
    assert role_title({**MOVIE, "unique_ids": {"tmdb": "155"}}, "k") == "movie:tmdb:155"
    assert role_title({**episode, "show_unique_ids": {"tvmaze": "169"}}, "k") == "show:tvmaze:169"


@pytest.mark.parametrize("kind", ["video", "unknown"])
def test_a_number_of_an_unknown_kind_of_title_is_not_taken_for_a_movies(kind):
    assert role_title({"media_type": kind, "unique_ids": {"tmdb": "1396", "tvdb": "81189"}}, "k") == "file:k"
    assert role_title({**MOVIE, "media_type": kind}, "k") == role_title(MOVIE, "k")


def test_the_answers_of_engine_29_are_not_used():
    assert int(ANALYZER_VERSION) >= 11


def test_the_actors_own_photos_and_portrait_never_see_a_role_photo(db):
    movie, other = db.upsert_media("a", "x", 0.0, MOVIE), db.upsert_media("b", "x", 0.0, {"title": "Another film"})
    ledger = actor(db, movie, 1810, "Heath Ledger", OWN)
    db.set_roles(other, ledger, ["Ennis"])
    role_photo(db, movie, ledger)

    assert [row["vector"].tolist() for row in db.role_gallery(movie, "m", "1")] == [ROLE.tolist()]
    assert db.role_gallery(movie, "m", "2") == []  # another model cannot read these faces
    assert db.role_gallery(other, "m", "1") == []
    for media in (movie, other):
        assert [row["vector"].tolist() for row in db.gallery_for_media(media, "m", "1")] == [OWN.tolist()]
    assert db.count_embeddings(ledger, "m", "1") == 1 and db.person(ledger)["portrait_path"] is None
    assert db.gallery_counts(movie, "m", "1") == (1, 0)  # nothing waits for a role photo


def test_every_episode_of_a_show_shares_its_characters(db):
    show = {"media_type": "episode", "show_unique_ids": {"tmdb": "1396"}}
    first, second = (db.upsert_media(key, "x", 0.0, show) for key in "ab")
    person = actor(db, first, 1, "One", OWN)
    db.set_roles(second, person, ["Role"])
    role_photo(db, first, person)
    assert len(db.role_gallery(second, "m", "1")) == 1


def test_a_new_role_photo_drops_the_title_answers_and_goes_with_the_title(db):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    person = actor(db, movie, 1, "One", OWN)
    db.put_analysis(movie, 1.0, 2, "m", {"people": []}, 1.0)
    db.enqueue_role_title(movie)
    seen = db.answers_changed
    role_photo(db, movie, person)
    assert db.get_cached(movie, 2, "m") is None and db.answers_changed > seen

    db.prune_stale(time.time() + 1, time.time() + 1)
    with db.connect() as connection:
        left = [connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("media", "people", "role_photos", "role_titles")]
    assert left == [0, 0, 0, 0]


def test_a_title_without_a_role_title_does_not_keep_the_photos_of_others(db):
    movie, other = db.upsert_media("a", "x", 0.0, MOVIE), db.upsert_media("b", "x", 0.0, {"title": "x"})
    person = actor(db, movie, 1, "One", OWN)
    db.set_roles(other, person, ["Role"])
    role_photo(db, movie, person)
    with db.connect() as connection:
        connection.execute("UPDATE media SET metadata_json='{\"role_title\":null}' WHERE id=?", (other,))
        connection.execute("DELETE FROM media WHERE id=?", (movie,))
        db._drop_orphans(connection)
        assert connection.execute("SELECT COUNT(*) FROM role_photos").fetchone()[0] == 0


def test_looking_for_waiting_photos_reads_no_other(db):
    with db.connect() as connection:
        for where in ("state='queued'", "person_id=1"):
            plan = connection.execute(f"EXPLAIN QUERY PLAN SELECT 1 FROM role_photos WHERE {where}").fetchone()
            assert "idx_role_photos_" in plan["detail"]


def test_character_pictures_kept_as_actor_photos_by_older_engines_go_once(tmp_path):
    db = Database(tmp_path / "xray.db")
    db.initialize()
    with db.connect() as connection:
        connection.execute("DELETE FROM engine_settings")  # as an engine before 30 left it
    person = db.upsert_person("tmdb:1", "One")
    drawing, photo = "https://static.tvmaze.com/vi.jpg", "https://image.tmdb.org/t/p/w300/one.jpg"
    for url in (drawing, photo):
        db.add_embedding(person, OWN, "m", "1", url, 1.0)
    db.initialize()
    assert db.embedding_sources(person, "m", "1") == {photo}
    db.add_embedding(person, OWN, "m", "1", drawing, 1.0)  # TVmaze's photo of the actor, fetched since
    db.initialize()
    assert db.embedding_sources(person, "m", "1") == {photo, drawing}


def test_a_waiting_job_of_character_pictures_only_goes_once(tmp_path):
    db = Database(tmp_path / "xray.db")
    db.initialize()
    media = db.upsert_media("a", "x", 0.0, {"title": "x"})
    maze, tmdb = "https://static.tvmaze.com/a.jpg", "https://image.tmdb.org/t/p/w300/a.jpg"
    people = [db.upsert_person(f"tmdb:{n}", str(n)) for n in range(3)]
    for person, urls in zip(people, ([maze], [maze, tmdb], [tmdb])):
        db.enqueue_gallery(media, person, urls)
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET urls_json='[]' WHERE person_id=?", (people[2],))  # looked up by TMDb id
        connection.execute("DELETE FROM engine_settings")
    db.initialize()
    with db.connect() as connection:
        jobs = [tuple(row) for row in connection.execute("SELECT person_id,urls_json FROM gallery_jobs ORDER BY person_id")]
    assert jobs == [(people[1], f'["{tmdb}"]'), (people[2], "[]")]


def test_whoever_lost_their_photos_gets_new_ones_when_the_title_is_opened(tmp_path):
    db = Database(tmp_path / "xray.db")
    db.initialize()
    media = db.upsert_media("a", "x", 0.0, {"media_type": "episode", "show_unique_ids": {"tmdb": "5"}})
    maze, tmdb = "https://static.tvmaze.com/a.jpg", "https://image.tmdb.org/t/p/w300/a.jpg"
    people = {}
    for name, urls in {"maze": [maze], "both": [tmdb, maze], "tmdb": [tmdb]}.items():
        people[name] = person = db.upsert_person(f"tmdb:{name}", name)
        db.set_roles(media, person, ["Role"])
        db.set_portrait(person, tmp_path / f"{name}.jpg")
        db.enqueue_gallery(media, person, urls)
        for url in urls:
            db.add_embedding(person, OWN, "m", "1", url, 1.0)
        db.set_photos_asked(person, True)
    with db.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET state='done'")
        connection.execute("DELETE FROM engine_settings")
    db.initialize()
    assert not db.claim_gallery_job()  # a title nobody opens fetches nothing
    assert [bool(db.person(person)["portrait_path"]) for person in people.values()] == [False, True, True]
    for name, urls in {"maze": [maze], "both": [tmdb, maze], "tmdb": [tmdb]}.items():
        db.enqueue_gallery(media, people[name], urls)
    assert {db.claim_gallery_job()["person_id"] for _ in range(2)} == {people["maze"], people["both"]}
    assert not db.claim_gallery_job()


# --- sources -----------------------------------------------------------------


def test_a_picture_from_a_character_site_in_kodis_cast_is_a_role_photo():
    person = KodiMetadataProvider._person(CastMember(name="One", image_urls=[
        "image://https%3a%2f%2fstatic.tvmaze.com%2fvi.jpg/", STILL, "https://image.tmdb.org/t/p/w300/one.jpg"]))
    assert person.image_urls == ["https://image.tmdb.org/t/p/w300/one.jpg"]
    assert person.role_image_urls == ["https://static.tvmaze.com/vi.jpg", STILL]
    assert not imageurls.is_role_photo("https://static.tvmaze.com.evil.example/vi.jpg")


def serve(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(tvdb.httpx, "Client", lambda **options: real(transport=httpx.MockTransport(handler), **options))


def test_tvdb_gives_pictures_of_characters_and_renews_its_token(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v4/login":
            return httpx.Response(200, json={"data": {"token": f"t{calls.count('/v4/login')}"}})
        if request.headers["authorization"] == "Bearer t1":
            return httpx.Response(401)
        if request.url.path.startswith("/v4/search/remoteid/"):
            return httpx.Response(200, json={"data": [{"series": {"id": 3}}, {"movie": {"id": 7}}]})
        return httpx.Response(200, json={"data": {"characters": [
            {"personName": "Heath Ledger", "image": "/joker.jpg", "personImgURL": "/ledger.jpg"},
            {"personName": "Christian Bale", "image": "https://artworks.thetvdb.com/bale.jpg", "personImgURL": "https://artworks.thetvdb.com/bale.jpg"},
            {"personName": "Nobody", "image": None}, {"personName": None, "image": "/crew.jpg"}]}})

    serve(monkeypatch, handler)
    monkeypatch.setenv("XRAY_TVDB_KEY", " secret \n")
    roles = tvdb.TvdbRoles()
    assert roles.key == "secret"
    assert roles.movie("tt0468569") == [("Heath Ledger", STILL)]
    assert calls == ["/v4/login", "/v4/search/remoteid/tt0468569", "/v4/login", "/v4/search/remoteid/tt0468569", "/v4/movies/7/extended"]


def test_tvdb_addresses_are_compared_in_one_form_and_namesakes_left_out(monkeypatch):
    art = "artworks.thetvdb.com/"

    def handler(request):
        if request.url.path == "/v4/login":
            return httpx.Response(200, json={"data": {"token": "t"}})
        if request.url.path.startswith("/v4/search/remoteid/"):
            return httpx.Response(200, json={"data": [{"movie": {"id": 7}}]})
        return httpx.Response(200, json={"data": {"characters": [
            {"personName": "A", "peopleId": 1, "image": "banners/a.jpg"},
            {"personName": "B", "peopleId": 2, "image": f"http://{art}b.jpg", "peopleType": "Guest Star"},
            {"personName": "C", "peopleId": 3, "image": "/c.jpg", "personImgURL": f"https://{art}c.jpg"},
            {"personName": "D", "peopleId": 4, "image": f"http://{art}d.jpg", "personImgURL": "d.jpg"},
            {"personName": "E", "peopleId": 5, "image": "https://example.com/e.jpg"},
            {"personName": "Chris Jones", "peopleId": 6, "image": "/f.jpg"},
            {"personName": "Chris Jonés", "peopleId": 7, "image": None},
            {"personName": "G", "peopleId": 8, "image": "/g.jpg"}, {"personName": "G", "peopleId": 8, "image": "/h.jpg"}]}})

    serve(monkeypatch, handler)
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    assert tvdb.TvdbRoles().movie("tt1") == [
        (name, f"https://{art}{path}") for name, path in (("A", "banners/a.jpg"), ("B", "b.jpg"), ("G", "g.jpg"), ("G", "h.jpg"))]
    serve(monkeypatch, lambda request: pytest.fail("asked"))
    assert tvdb.TvdbRoles().movie("tt1/../2") == tvdb.TvdbRoles().movie("tt1?x=1") == []


@pytest.mark.parametrize("role,names", [
    ("Bruce Banner / The Hulk", {"brucebanner", "hulk"}), ("E.V. (voice)", {"ev"}), ("The", {"the"}), ("", set()), (None, set())])
def test_a_role_is_compared_by_the_names_in_it(role, names):
    assert tvdb.characters_of(role) == names


@pytest.mark.parametrize("official", [True, False])
def test_a_character_without_a_photo_in_the_movie_gets_those_of_its_franchise(monkeypatch, official):
    """Owner, 2026-12-21: Spider-Man: Brand New Day has no photo of Hulk, the Avengers movies have. Only
    the same actor as the same character: an unofficial list, or none, looks nobody up."""
    def of(image, name="Bruce Banner / Hulk", year="2018", movie=11, series=None):
        return {"name": name, "image": image and f"https://artworks.thetvdb.com/{image}", "personImgURL": "/ruffalo.jpg",
                "movieId": movie, "seriesId": series, "movie" if movie else "series": {"year": year}}

    asked = []

    def handler(request):
        path = request.url.path.removeprefix("/v4")
        asked.append(path)
        if path == "/login":
            return httpx.Response(200, json={"data": {"token": "t"}})
        if path.startswith("/search"):
            return httpx.Response(200, json={"data": [{"movie": {"id": 5}}]})
        if path == "/movies/5/extended":
            extras = [{"personName": f"Extra {n}", "peopleId": 100 + n, "name": f"Guest {n}",
                       "sort": None if n < 20 else 9 + n} for n in range(30)]
            lists = [{"id": 4, "isOfficial": official}, {"id": 9, "isOfficial": False}]
            return httpx.Response(200, json={"data": {"lists": lists, "characters": extras + [
                {"personName": "Tom Holland", "peopleId": 1, "name": "Spider-Man", "image": "https://artworks.thetvdb.com/spidey.jpg", "sort": 1},
                {"personName": "Mark Ruffalo", "peopleId": 2, "name": "Bruce Banner / Hulk", "image": "", "sort": 3},
                {"personName": "A Director", "peopleId": 3, "name": None, "sort": 0}]}})
        if path == "/people/2/extended":
            return httpx.Response(200, json={"data": {"characters": [
                of("avengers.jpg", "Bruce Banner / The Hulk", "2012", 10), of("infinity.jpg"), of("infinity.jpg"),
                of("other-role.jpg", "Dave Toschi"), of("ruffalo.jpg"), of("person/actor.jpg"), of(None),
                of("another-hulk.jpg", movie=77), of("drawing.jpg", movie=12), of("gone.jpg", movie=13), of("episode.jpg", movie=None),
                of("zero.jpg", movie=0, series=0), of("show.jpg", "Hulk", "2022", None, 20)]}})
        if path == "/lists/4/extended":
            return httpx.Response(200, json={"data": {"entities": [
                {"movieId": 10}, {"movieId": 11}, {"movieId": 12}, {"movieId": 13}, {"movieId": None, "seriesId": 20},
                {"movieId": None, "seriesId": None, "episodeId": 5}, {"movieId": 0, "seriesId": 0}]}})
        if path in ("/movies/10/extended", "/movies/11/extended", "/series/20/extended"):
            return httpx.Response(200, json={"data": {"genres": [{"name": "Action"}]}})
        if path == "/movies/12/extended":
            return httpx.Response(200, json={"data": {"genres": [{"name": "Animation"}]}})
        return httpx.Response(404)

    serve(monkeypatch, handler)
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    found = tvdb.TvdbRoles().movie("tt1")
    assert "/lists/9/extended" not in asked and len(asked) == len(set(asked))
    if not official:
        assert found == [("Tom Holland", "https://artworks.thetvdb.com/spidey.jpg")]
        assert not [path for path in asked if path.startswith("/people")]
        return
    assert found == [
        ("Tom Holland", "https://artworks.thetvdb.com/spidey.jpg"),
        ("Mark Ruffalo", "https://artworks.thetvdb.com/show.jpg"),
        ("Mark Ruffalo", "https://artworks.thetvdb.com/infinity.jpg"),
        ("Mark Ruffalo", "https://artworks.thetvdb.com/avengers.jpg")]
    people = [path for path in asked if path.startswith("/people")]
    assert people[0] == "/people/2/extended" and len(people) == tvdb.ELSEWHERE  # the first billed, no more
    assert "/people/1/extended" not in people and "/people/3/extended" not in people


def test_photos_found_before_tvdb_stops_answering_are_kept_and_the_rest_asked_for_later(db, monkeypatch):
    def handler(request):
        path = request.url.path.removeprefix("/v4")
        if path == "/people/3/extended":
            return httpx.Response(503)
        return httpx.Response(200, json={"data": {
            "/login": {"token": "t"}, "/search/remoteid/tt0468569": [{"movie": {"id": 7}}],
            "/lists/4/extended": {"entities": [{"movieId": 8}]}, "/movies/8/extended": {"genres": []},
            "/people/2/extended": {"characters": [{"name": "Two", "movieId": 8, "image": "/two.jpg"}]},
            "/movies/7/extended": {"lists": [{"id": 4, "isOfficial": True}], "characters": [
                {"personName": "One", "peopleId": 1, "name": "One", "image": "/one.jpg", "sort": 1},
                {"personName": "Two", "peopleId": 2, "name": "Two", "sort": 2},
                {"personName": "Three", "peopleId": 3, "name": "Three", "sort": 3}]}}[path]})

    serve(monkeypatch, handler)
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    media = db.upsert_media("m", "x", 0.0, MOVIE)
    for number, name in enumerate(("One", "Two", "Three"), 1):
        actor(db, media, number, name)
    db.enqueue_role_title(media)
    roles = tvdb.TvdbRoles()
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.database, builder.metadata = db, SimpleNamespace(movie_roles=lambda ids, own=None: roles.movie(ids["imdb"], own))
    builder.role_step()
    with db.connect() as connection:
        assert [row[0].rsplit("/", 1)[-1] for row in connection.execute(
            "SELECT source FROM role_photos ORDER BY person_id")] == ["one.jpg", "two.jpg"]
        assert connection.execute("SELECT state FROM role_titles").fetchone()[0] == "failed"  # again in an hour


def test_a_movies_own_characters_do_not_wait_for_the_rest_of_the_franchise(db, monkeypatch):
    """The look-ups in the other titles took eight seconds, with nothing to see until they ended."""
    seen = []

    def handler(request):
        path = request.url.path.removeprefix("/v4")
        if path == "/people/2/extended":  # the franchise is being looked up
            seen.append(db.claim_role_photo()["source"].rsplit("/", 1)[-1])
        return httpx.Response(200, json={"data": {
            "/login": {"token": "t"}, "/search/remoteid/tt0468569": [{"movie": {"id": 7}}],
            "/lists/4/extended": {"entities": [{"movieId": 8}]}, "/movies/8/extended": {"genres": []},
            "/people/2/extended": {"characters": [{"name": "Two", "movieId": 8, "image": "/two.jpg"}]},
            "/movies/7/extended": {"lists": [{"id": 4, "isOfficial": True}], "characters": [
                {"personName": "One", "peopleId": 1, "name": "One", "image": "/one.jpg", "sort": 1},
                {"personName": "Two", "peopleId": 2, "name": "Two", "sort": 2}]}}[path]})

    serve(monkeypatch, handler)
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    media = db.upsert_media("m", "x", 0.0, MOVIE)
    for number, name in enumerate(("One", "Two"), 1):
        actor(db, media, number, name)
    db.enqueue_role_title(media)
    roles = tvdb.TvdbRoles()
    builder = GalleryBuilder.__new__(GalleryBuilder)
    builder.database, builder.metadata = db, SimpleNamespace(movie_roles=lambda ids, own=None: roles.movie(ids["imdb"], own))
    builder.role_step()
    assert seen == ["one.jpg"] and {source.rsplit("/", 1)[-1] for _, source in db.role_photo_sources(media)} == {"one.jpg", "two.jpg"}


def test_the_worker_reads_several_character_photos_but_actors_come_first(monkeypatch):
    from xray import worker as loop

    order, lock, together = [], threading.Lock(), [0, 0]
    jobs, photos = ["a1", "a2"], list("ghijklmnopqrstu")
    titles = ["title"]

    class Builder:
        PEOPLE_AT_ONCE, ROLES_AT_ONCE = GalleryBuilder.PEOPLE_AT_ONCE, GalleryBuilder.ROLES_AT_ONCE

        def __init__(self, *_):
            pass

        def claim(self):
            return jobs.pop(0) if jobs else None

        def process(self, job):
            time.sleep(0.05)
            order.append(job)

        def look_up_title(self, title):
            order.append(title)  # no photo: done while the actors' are still coming

        def read_role_photo(self, name):
            with lock:
                if name == "h":
                    jobs.append("late")  # another title is opened meanwhile
                together[0] += 1
                together[1] = max(together)
            time.sleep(0.05)
            with lock:
                together[0] -= 1
                order.append(name)

    database = SimpleNamespace(recover_gallery_jobs=lambda: 0, role_work=lambda: bool(photos), role_title_waits=lambda: bool(titles),
                               claim_role_title=lambda: titles.pop(),
                               claim_role_photo=lambda: photos.pop(0) if photos else None,  # by the loop itself, one by one
                               gallery_jobs_added=threading.Event())
    monkeypatch.setattr(loop, "GalleryBuilder", Builder)
    monkeypatch.setattr(loop, "CompositeMetadataProvider", lambda _settings: None)
    monkeypatch.setattr(loop, "load_settings", lambda: None)
    end = time.monotonic() + 5
    loop.run_loop(lambda: len(order) == 19 or time.monotonic() > end, recognizer=object(), database=database)
    assert order.pop(0) == "title" and len(order) == 18 and set(order[:2]) == {"a1", "a2"}  # nobody's character before the actors' own
    assert together[1] == GalleryBuilder.ROLES_AT_ONCE
    assert order.index("late") < order.index("u")  # never behind the character photos still waiting


def look_up(db):
    title = db.claim_role_title()["title"]
    db.finish_role_title(title, [])


def test_movies_looked_up_by_an_older_engine_are_asked_about_once_more(db, tmp_path):
    media = db.upsert_media("m", "x", 0.0, MOVIE)
    actor(db, media, 1, "One")
    db.enqueue_role_title(media)
    look_up(db)
    db.enqueue_role_title(media)
    assert db.claim_role_title() is None
    with db.connect() as connection:
        connection.execute("DELETE FROM engine_settings WHERE key='role_photos_elsewhere'")
    db.initialize()
    db.enqueue_role_title(media)
    look_up(db)
    db.initialize()
    db.enqueue_role_title(media)
    assert db.claim_role_title() is None


def test_a_release_carries_the_key_it_was_built_with(monkeypatch):
    monkeypatch.delenv("XRAY_TVDB_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "xray.metadata.tvdb_key", SimpleNamespace(KEY="packed"))
    assert tvdb.api_key() == "packed"
    monkeypatch.setenv("XRAY_TVDB_KEY", "own")
    assert tvdb.api_key() == "own"


def test_without_a_key_or_an_id_tvdb_is_never_asked(monkeypatch):
    serve(monkeypatch, lambda request: pytest.fail("asked"))
    monkeypatch.delenv("XRAY_TVDB_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "xray.metadata.tvdb_key", None)
    settings = Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": True}})
    assert CompositeMetadataProvider(settings).movie_roles({"imdb": "tt0468569"}) == []
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    provider = CompositeMetadataProvider(settings)
    assert provider.movie_roles({}) == provider.movie_roles({"imdb": "0468569"}) == []


SHOW = {"media_type": "episode", "title": "Pilot", "show_unique_ids": {"imdb": "tt14688458"}, "season": 1}


@pytest.mark.parametrize("number,imdb,searched", [("403245", "tt1", False), ("", "tt14688458", True), ("999", "tt14688458", True)])
def test_a_show_gives_its_characters_but_not_its_makers(monkeypatch, number, imdb, searched):
    asked = []

    def handler(request):
        path = request.url.path.removeprefix("/v4")
        asked.append(path)
        if path == "/series/999/extended":
            return httpx.Response(404)
        return httpx.Response(200, json={"data": {
            "/login": {"token": "t"},
            "/search/remoteid/tt14688458": [{"movie": {"id": 1}}, {"series": {"id": None}}, {"series": {"id": 403245}}],
            "/series/403245/extended": {"characters": [
                {"personName": "Rebecca Ferguson", "peopleId": 1, "name": "Juliette", "image": "/juliette.jpg", "personImgURL": "/rf.jpg"},
                {"personName": "The Creator", "peopleId": 2, "name": None, "image": "/creator.jpg", "peopleType": "Actor"},
                {"personName": "The Host", "peopleId": 6, "name": "Host", "image": "/host.jpg", "peopleType": "Host"},
                {"personName": "One Of", "peopleId": 7, "name": "Left", "image": "/both.jpg"},
                {"personName": "The Two", "peopleId": 8, "name": None, "image": "/both.jpg"},
                {"personName": "Jo Doe", "peopleId": 9, "name": "C", "image": "/c.jpg"},
                {"personName": "Jo Doe", "peopleId": None, "name": "D", "image": "/d.jpg"},
                {"personName": "Common", "peopleId": 3, "name": "Sims", "image": "/common.jpg", "personImgURL": "/common.jpg"},
                {"personName": "Ann Lee", "peopleId": 4, "name": "A", "image": "/a.jpg"},
                {"personName": "Ann Lee", "peopleId": 5, "name": "B", "image": "/b.jpg"}]}}[path]})

    serve(monkeypatch, handler)
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    assert tvdb.TvdbRoles().show(number, imdb) == [("Rebecca Ferguson", "https://artworks.thetvdb.com/juliette.jpg")]
    assert ("/search/remoteid/tt14688458" in asked) == searched


def test_a_show_is_found_by_its_own_ids_only(monkeypatch):
    settings = Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": True}, "tmdb_token": "y"})
    monkeypatch.setenv("XRAY_TVDB_KEY", "secret")
    provider, asked = CompositeMetadataProvider(settings), []
    provider.tvdb.show = lambda number, imdb: asked.append((number, imdb)) or []
    provider.tmdb._get = lambda path: {"tvdb_id": 371980, "imdb_id": "tt11280740"} if path == "/tv/95396/external_ids" else pytest.fail(path)
    for ids in ({"tvdb": 1, "tmdb": 95396}, {"imdb": "tt2"}, {"tmdb": "95396"}, {"tvdb": "0", "imdb": "2", "tmdb": 95396},
                {"tvmaze": 5}, {"tmdb": "../1"}):
        provider.show_roles(ids)
    severance = ("371980", "tt11280740")
    assert asked == [("1", ""), ("", "tt2"), severance, severance, ("", ""), ("", "")]


def test_another_episode_gets_its_guests_without_asking_again(db):
    """The show's list is kept: a guest of episode 2 is nobody in episode 1's cast."""
    asked = []
    answer = [("Regular", "https://artworks.thetvdb.com/r.jpg"), ("Guest Two", "https://artworks.thetvdb.com/2.jpg"),
              ("Guest Three", "https://artworks.thetvdb.com/3.jpg"), ("Late", "https://artworks.thetvdb.com/l.jpg")]
    builder, media = GalleryBuilder.__new__(GalleryBuilder), []
    builder.database = db

    def show_roles(ids):
        asked.append(ids)
        open_episode("c", "Guest Three")  # on another Kodi, while the site answers
        return answer

    builder.metadata = SimpleNamespace(show_roles=show_roles)

    def open_episode(key, *names):
        episode = MediaPayload(**{**SHOW, "episode": ord(key)})
        media.append(opened(db, episode, [PersonMetadata(f"tmdb:{name}", name, ["Role"]) for name in names])[0])

    def pictured():
        with db.connect() as connection:
            return {row[0] for row in connection.execute(
                "SELECT p.name FROM role_photos r JOIN people p ON p.id=r.person_id WHERE r.title='show:imdb:tt14688458'")}

    open_episode("a", "Regular")
    open_episode("b", "Regular", "Guest Two")  # before the worker came to it
    builder.role_step()
    assert pictured() == {"Regular", "Guest Two", "Guest Three"} and asked == [{"imdb": "tt14688458"}]
    open_episode("d", "Nobody Known")
    open_episode("d", "Nobody Known", "Late")  # the rest of its cast came at a later opening
    assert pictured() == {"Regular", "Guest Two", "Guest Three", "Late"} and db.claim_role_title() is None

    with db.connect() as connection:  # a month later the site is asked again, however often it was watched
        connection.execute("UPDATE role_titles SET updated_at=updated_at-?", (Database.ROLE_RECHECK + 1,))
    open_episode("d", "Nobody Known")
    builder.role_step()
    assert len(asked) == 2


def test_titles_an_older_engine_looked_up_are_not_asked_about_at_once(tmp_path):
    db = Database(tmp_path / "xray.db")
    db.initialize()
    media = db.upsert_media("m", "x", 0.0, MOVIE)
    actor(db, media, 1, "One")
    db.enqueue_role_title(media)
    look_up(db)
    with db.connect() as connection:  # as engine 33 left it
        connection.execute("ALTER TABLE role_titles DROP COLUMN photos")
    db.initialize()
    db.enqueue_role_title(media)
    assert db.claim_role_title() is None


# --- the background work -----------------------------------------------------


class Faces:
    model_id, model_version, ready = "m", "1", True

    def __init__(self, vector=ROLE):
        self.vector = vector

    def align(self, image, _face):
        return image

    def embed(self, _image):
        return np.asarray(self.vector, np.float32)


def worker(db, photos, vector=ROLE):
    settings = Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": True}})
    asked = []
    builder = GalleryBuilder(settings, db, Faces(vector), SimpleNamespace(
        movie_roles=lambda ids, own=None: asked.append(ids) or photos, show_roles=lambda ids: []))
    builder._download = lambda url: np.zeros((8, 8, 3), np.uint8)
    builder._select_reference_face = lambda image: ("face", 1.0, image)
    builder.asked = asked
    return builder


def run(builder):
    steps = 0
    while builder.database.role_work():
        steps += 1
        assert steps < 20, "the worker never rests"
        try:
            builder.role_step()
        except RuntimeError:
            pass
    return steps


def test_a_movie_is_looked_up_once_and_only_a_certain_name_gets_its_picture(db):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    penelope, *_ = [actor(db, movie, n, name) for n, name in enumerate(("Penélope Cruz", "Twin", "Twin", "A", "B"), 1)]
    builder = worker(db, [("Penelope Cruz", STILL), ("Twin", STILL + "2"), ("A", STILL + "3"), ("B", STILL + "3"), ("Stranger", STILL + "4")])
    db.enqueue_role_title(movie)
    assert run(builder) == 2
    assert [row["person_id"] for row in db.role_gallery(movie, "m", "1")] == [penelope]
    db.upsert_media("a", "x", 0.0, MOVIE)
    db.enqueue_role_title(movie)  # the same movie opened again
    assert run(builder) == 0 and builder.asked == [MOVIE["unique_ids"]]


def test_a_picture_of_another_actor_of_the_title_is_not_kept(db):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    actor(db, movie, 1, "Ben Kingsley", ROLE)
    actor(db, movie, 2, "Mark Ivanir", OWN)
    db.enqueue_role_title(movie)
    assert run(worker(db, [("Mark Ivanir", STILL)])) == 2
    assert db.role_gallery(movie, "m", "1") == []
    # Nor listed among this person's photos, nor read again.
    assert [photo["kind"] for photo in db.person_photos("tmdb:2", "Mark Ivanir")] == ["actor"] and not db.role_work()


def test_a_failed_picture_or_lookup_waits_before_it_is_tried_again(db, monkeypatch):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    person = actor(db, movie, 1, "One", OWN)
    builder = worker(db, [("One", STILL)])
    builder._download = lambda url: (_ for _ in ()).throw(RuntimeError("offline"))
    db.enqueue_role_title(movie)
    assert run(builder) == 2 and db.role_gallery(movie, "m", "1") == []
    db.enqueue_role_photos(movie, person, [STILL])
    assert not db.role_work()
    later = time.time() + db.ROLE_RETRY + 1
    monkeypatch.setattr("xray.db.store.time.time", lambda: later)
    db.enqueue_role_photos(movie, person, [STILL])
    builder._download = lambda url: np.zeros((8, 8, 3), np.uint8)
    assert run(builder) == 1 and len(db.role_gallery(movie, "m", "1")) == 1


def opened(db, media, cast):
    """What a session start does: the title first, its cast once the look-up answered."""
    analyzer = SceneAnalyzer(Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": True}}), db, None, None, None, None)
    movie, _key = analyzer.register_screen_media(media, cast_from_metadata=False)
    waiting = db.role_work()
    analyzer.sync_metadata_cast(movie, cast)
    analyzer.look_up_characters(movie)
    return movie, waiting


LEDGER = PersonMetadata("tmdb:1810", "Heath Ledger", ["Joker"], [], [])


def test_a_movie_is_looked_up_only_once_its_cast_is_known(db):
    builder = worker(db, [("Heath Ledger", STILL)])
    _movie, waiting = opened(db, MediaPayload(**MOVIE), [])
    assert not waiting and run(builder) == 0  # the cast look-up found nobody: nothing is asked yet
    movie, waiting = opened(db, MediaPayload(**MOVIE), [LEDGER])
    assert not waiting and run(builder) == 2 and len(db.role_gallery(movie, "m", "1")) == 1


def test_a_movie_opened_again_tries_failed_photos_after_an_hour_and_the_lookup_after_a_month(db, monkeypatch):
    builder = worker(db, [("Heath Ledger", STILL)])
    builder._download = lambda url: (_ for _ in ()).throw(RuntimeError("offline"))
    start, media = time.time(), MediaPayload(**MOVIE)
    opened(db, media, [LEDGER])
    assert run(builder) == 2
    opened(db, media, [LEDGER])
    assert run(builder) == 0
    builder._download = lambda url: np.zeros((8, 8, 3), np.uint8)
    monkeypatch.setattr("xray.db.store.time.time", lambda: start + 2 * 3600)
    movie, _ = opened(db, media, [LEDGER])
    assert run(builder) == 1 and len(builder.asked) == 1 and len(db.role_gallery(movie, "m", "1")) == 1
    monkeypatch.setattr("xray.db.store.time.time", lambda: start + 31 * 86400)
    opened(db, media, [LEDGER])
    assert run(builder) == 1 and len(builder.asked) == 2  # the photo it has is not read again


def test_a_lookup_that_matched_nobody_of_a_partial_cast_is_matched_again(db):
    builder = worker(db, [("Heath Ledger", STILL)])
    media = MediaPayload(**MOVIE, cast=[CastMember(name="Extra")])
    opened(db, media, KodiMetadataProvider().get_cast(media))  # TMDb did not answer: only Kodi's cast
    assert run(builder) == 1
    movie, _ = opened(db, media, [LEDGER])  # the answer is kept: no need to ask again
    assert run(builder) == 1 and len(db.role_gallery(movie, "m", "1")) == 1 and len(builder.asked) == 1


def test_an_episode_opened_offline_gets_kodis_role_photos_at_a_later_opening(db, monkeypatch):
    media = MediaPayload(media_type="episode", show_unique_ids={"tvmaze": "169"}, cast=[CastMember(name="One", image_urls=[STILL])])
    cast, builder = KodiMetadataProvider().get_cast(media), worker(db, [])
    builder._download = lambda url: (_ for _ in ()).throw(RuntimeError("offline"))
    opened(db, media, cast)
    assert run(builder) == 2 and builder.asked == []  # the show looked up, and the photo
    builder._download = lambda url: np.zeros((8, 8, 3), np.uint8)
    later = time.time() + 2 * 3600
    monkeypatch.setattr("xray.db.store.time.time", lambda: later)
    episode, _ = opened(db, media, cast)
    assert run(builder) == 1 and len(db.role_gallery(episode, "m", "1")) == 1


@pytest.mark.parametrize("table", ["role_titles", "role_photos"])
def test_two_workers_never_take_the_same_work(db, table):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    person = actor(db, movie, 1, "One", OWN)
    db.enqueue_role_title(movie)
    db.enqueue_role_photos(movie, person, [STILL])
    claim, taken = db.claim_role_title if table == "role_titles" else db.claim_role_photo, []
    second = threading.Thread(target=lambda: taken.append(claim()))
    with db.connect() as first:
        first.execute("BEGIN IMMEDIATE")
        first.execute(f"UPDATE {table} SET state='failed'")
        second.start()
        time.sleep(0.3)  # the second worker looks while the first has not committed
    second.join()
    assert taken == [None]


def test_a_photo_left_by_a_title_whose_ids_changed_keeps_nobody_busy(db):
    movie = db.upsert_media("a", "x", 0.0, {"title": "x"})
    person = actor(db, movie, 1, "One", OWN)
    db.enqueue_role_photos(movie, person, [STILL])
    db.upsert_media("a", "x", 0.0, {"media_type": "episode", "show_unique_ids": {"tmdb": "5"}})
    assert not db.role_work() and db.claim_role_photo() is None


# --- the press ---------------------------------------------------------------


class Press(Faces):
    def __init__(self, vector, clearness=10.0, confidence=0.9, size=100.0):
        super().__init__(vector)
        self.clearness, self.confidence, self.size = clearness, confidence, size

    def detect(self, _image, min_confidence=None, min_pixels=None):
        return [FaceObservation((10.0, 10.0, self.size, self.size), (), self.confidence, np.zeros(15, np.float32))]

    def embed_measured(self, _image):
        return np.asarray(self.vector, np.float32), self.clearness


def press(db, tmp_path, recognizer):
    settings = Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": True},
                                        "recognition": {"match_threshold": 0.36, "model_dir": str(tmp_path)}})
    analyzer = SceneAnalyzer(settings, db, None, None, recognizer, SimpleNamespace(get_cast=lambda _m: [], get_crew=lambda _m: []))
    media = MediaPayload(**MOVIE)
    movie, _key = analyzer.register_screen_media(media, cast_from_metadata=False)
    if not db.media_has_roles(movie):
        role_photo(db, movie, actor(db, movie, 1810, "Heath Ledger", OWN, role="Joker"))
        actor(db, movie, 3894, "Christian Bale", np.asarray([0.0, 0.0, 1.0]))
    request = FrameMetadata(client_id="t", media=media, playback=PlaybackPayload(position=1.0), width=200, height=200,
                               pixel_format="bgra", use_cache=False)
    answer = analyzer.analyze_frame(request, bytes(200 * 200 * 4))
    return [(person["actor"]["name"], person["accepted"]) for person in answer["people"]]


def look(own, role, bale=0.0):
    return np.asarray([own, role, bale])


def test_a_role_photo_makes_a_sure_match(db, tmp_path):
    assert press(db, tmp_path, Press(look(0.1, 0.8))) == [("Heath Ledger", True)]


def test_a_weaker_role_match_needs_something_of_the_actor(db, tmp_path):
    assert press(db, tmp_path, Press(look(0.16, 0.40))) == [("Heath Ledger", True)]
    assert press(db, tmp_path, Press(look(0.14, 0.40))) == []
    assert press(db, tmp_path, Press(look(0.0, 0.48))) == [("Heath Ledger", True)]  # a mask, Gollum


@pytest.mark.parametrize("recognizer", [
    Press(look(0.2, 0.35)),                   # close to the role photo, not close enough: no Possible from it
    Press(look(0.1, 0.8), clearness=6.4),     # not a clear face
    Press(look(0.1, 0.8), confidence=0.4),    # the detector is unsure
    Press(look(0.1, 0.8), size=41.0),         # too small
], ids=["possible", "unclear", "unsure", "small"])
def test_a_role_photo_alone_never_gives_less_than_a_sure_match(db, tmp_path, recognizer):
    assert press(db, tmp_path, recognizer) == []


def test_an_unclear_face_is_no_possible_and_only_a_good_match(db, tmp_path):
    assert press(db, tmp_path, Press(look(0.33, 0.0))) == [("Heath Ledger", False)]
    assert press(db, tmp_path, Press(look(0.33, 0.0), clearness=6.4)) == []
    assert press(db, tmp_path, Press(look(0.9, 0.0), clearness=4.0)) == [("Heath Ledger", True)]
    assert press(db, tmp_path, Press(look(0.41, 0.0))) == [("Heath Ledger", True)]
    assert press(db, tmp_path, Press(look(0.41, 0.0), clearness=5.1)) == []  # an ornament, a back of a head


# --- the photos of one person, as the add-on lists them (engine 31) -----------


def test_a_persons_photos_are_listed_with_their_site_kind_and_title(db):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    show = {"media_type": "episode", "title": "Pilot", "show": "Roar", "show_unique_ids": {"tvmaze": "7"}}
    ledger = actor(db, movie, 1810, "Heath Ledger", OWN, OWN, role="Joker")
    role_photo(db, movie, ledger)
    episode = db.upsert_media("b", "x", 0.0, show)
    db.set_roles(episode, ledger, ["Conor"])
    role_photo(db, episode, ledger, vector=None, url="https://static.tvmaze.com/conor.jpg")  # no face in it
    db.enqueue_role_photos(movie, ledger, ["https://artworks.thetvdb.com/waiting.jpg"])  # not read yet

    photos = db.person_photos("tmdb:1810")
    assert [(p["kind"], p["site"], p.get("title"), p.get("roles"), p["used"]) for p in photos] == [
        ("actor", "TMDb", None, None, True), ("actor", "TMDb", None, None, True),
        ("character", "TVmaze", "Roar", ["Conor"], False),  # the title opened last first
        ("character", "TheTVDB", "The Dark Knight", ["Joker"], True)]
    assert photos[0]["url"] == "https://image.tmdb.org/t/p/w300/1810-0.jpg" and photos[3]["url"] == STILL


def test_a_photo_on_the_owners_network_is_never_listed(db):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    person = actor(db, movie, 1, "Actor", OWN)
    for source in ("smb://user:pass@nas/actor.jpg", "https://cdn.example/a.jpg?key=secret",
                   "image://https%3a%2f%2fwww.fanart.example%2fa.jpg/"):
        db.add_embedding(person, OWN, "m", "1", source, 1.0)
    assert [(p["url"], p["site"]) for p in db.person_photos("tmdb:1")][1:] == [
        ("https://www.fanart.example/a.jpg", "fanart.example")]


def test_photos_belong_to_one_person_by_id_and_by_an_unshared_name(db):
    movie = db.upsert_media("a", "x", 0.0, MOVIE)
    actor(db, movie, 1, "Chris Evans", OWN)
    assert len(db.person_photos(None, "chris evans")) == 1
    assert db.person_photos("tmdb:99", "Chris Evans") is None  # another person's id: never by name
    actor(db, movie, 2, "Chris Evans")
    assert db.person_photos(None, "Chris Evans") is None
    assert db.person_photos("tmdb:2") == []  # in the cast, nothing saved
    assert db.person_photos(None, None) is None


@pytest.mark.parametrize("paced, rest", [(True, GalleryBuilder.REST), (False, 0.0)])
def test_only_a_home_server_reads_photos_without_pauses(monkeypatch, paced, rest):
    """On the Kodi device a film may be playing next to it."""
    from xray import worker as loop

    seen = []

    class Builder(GalleryBuilder):
        def __init__(self, *_):
            pass

        def claim(self):
            seen.append(self._rest())

    monkeypatch.setattr(loop, "GalleryBuilder", Builder)
    monkeypatch.setattr(loop, "CompositeMetadataProvider", lambda _settings: None)
    monkeypatch.setattr(loop, "load_settings", lambda: None)
    monkeypatch.setattr(GalleryBuilder, "_waited_until", [0.0])
    database = SimpleNamespace(recover_gallery_jobs=lambda: 0, role_work=lambda: False, role_title_waits=lambda: False,
                               gallery_jobs_added=threading.Event())
    database.gallery_jobs_added.set()
    loop.run_loop(lambda: bool(seen), recognizer=object(), database=database, paced=paced)
    assert seen == [rest]
