"""Screenshot mode: frames come from Kodi, media is identified by ids, and
stream URLs (which carry debrid tokens) never leak anywhere."""

import base64
import json
import logging
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from xray.api.schemas import FrameXRayRequest, MediaPayload
from xray.config import Settings
from xray.db import Database
from xray.privacy import media_identity_key, redact_url
from xray.recognition.analyzer import SceneAnalyzer
from xray.recognition.backend import FaceObservation

SECRET = "tb-secret-token-0123456789"
STREAM = f"https://store-042.weur.tb-cdn.earth/dl/abc/Film.mkv?token={SECRET}&user=me#frag"


def screen_settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(
        {"api_token": "x" * 32, "database": {"path": str(tmp_path / "xray.db")}}
    )


# --- redaction -------------------------------------------------------------


def test_redact_url_drops_query_fragment_and_credentials():
    assert redact_url(STREAM) == "https://store-042.weur.tb-cdn.earth/dl/abc/Film.mkv?REDACTED"
    assert SECRET not in redact_url(STREAM)
    assert redact_url("https://user:pw@host/x.mkv") == "https://host/x.mkv"


@pytest.mark.parametrize(
    "value",
    ["nfs://nas/media/Film.mkv", "/storage/videos/Film.mkv", "C:\\Videos\\Film.mkv", ""],
)
def test_redact_url_keeps_plain_paths(value):
    assert redact_url(value) == value


def test_media_payload_never_holds_the_token():
    media = MediaPayload.model_validate({"file": STREAM, "media_type": "movie"})
    assert SECRET not in media.model_dump_json()


# --- identity --------------------------------------------------------------


def movie(**extra):
    return MediaPayload.model_validate(
        {"media_type": "movie", "unique_ids": {"tmdb": "238", "imdb": "tt0068646"}, **extra}
    )


def test_identity_ignores_stream_url_and_token():
    first = movie(file=STREAM)
    second = movie(file="https://other-node.tb-cdn.earth/dl/abc/Film.mkv?token=new")
    assert media_identity_key(first) == media_identity_key(second) == media_identity_key(movie())


def test_identity_separates_episodes():
    base = {"media_type": "episode", "show_unique_ids": {"tmdb": "1396"}, "season": 5}
    e13 = MediaPayload.model_validate({**base, "episode": 13})
    e14 = MediaPayload.model_validate({**base, "episode": 14})
    assert media_identity_key(e13) != media_identity_key(e14)


def test_identity_requires_ids_or_title():
    with pytest.raises(ValueError):
        media_identity_key(MediaPayload.model_validate({}))
    assert media_identity_key(MediaPayload.model_validate({"title": "Home video"}))


def test_settings_without_path_maps_are_valid_in_screen_mode(tmp_path):
    settings = screen_settings(tmp_path)
    assert settings.path_maps == [] and settings.screen.enabled
    with pytest.raises(ValueError):
        Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": False}})


# --- analysis --------------------------------------------------------------


class FakeRecognizer:
    model_id = "test-model"
    model_version = "1"
    ready = True

    def detect(self, image):
        return [
            FaceObservation(
                bbox=(100.0, 50.0, 80.0, 100.0),
                landmarks=(),
                detector_confidence=0.9,
                raw=np.zeros(15, dtype=np.float32),
            )
        ]

    def align(self, image, _face):
        return image

    def embed(self, _image):
        return np.asarray([1.0, 0.0], dtype=np.float32)


class FakeMetadata:
    def __init__(self):
        self.calls = 0

    def get_cast(self, _media):
        self.calls += 1
        return []

    def get_crew(self, _media):
        return [{"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Director"}]


def seed_actor(database: Database, media_id: int) -> None:
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    database.add_embedding(
        person, np.asarray([1.0, 0.0], dtype=np.float32), "test-model", "1", "tmdb", 1.0
    )


def build(tmp_path: Path):
    settings = screen_settings(tmp_path)
    database = Database(settings.database.path)
    database.initialize()
    analyzer = SceneAnalyzer(settings, database, None, None, FakeRecognizer(), FakeMetadata())
    return settings, database, analyzer


def png(width=1920, height=1080) -> bytes:
    import cv2

    ok, encoded = cv2.imencode(".png", np.zeros((height, width, 3), dtype=np.uint8))
    assert ok
    return encoded.tobytes()


def frame_request(**media) -> FrameXRayRequest:
    return FrameXRayRequest.model_validate(
        {
            "client_id": "cb1",
            "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}, **media},
            "playback": {"position": 600.0},
            "image": base64.b64encode(png()).decode(),
        }
    )


def test_analyze_frame_matches_single_frame_and_downscales(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)

    result = analyzer.analyze_frame(request, png())

    assert result["source"] == "screen"
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    assert result["people"][0]["roles"] == ["Don Vito Corleone"]
    # 1920 wide screenshot is reduced to the 1280 default decode width.
    assert result["frame"] == {"width": 1280, "height": 720}
    assert result["crew"] == [{"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Director"}]
    again = analyzer.analyze_frame(request, png())
    assert again["cache_hit"] is True and again["source"] == "screen"
    assert again["crew"] == result["crew"]
    # Crew survives later metadata upserts of the same title.
    analyzer.register_screen_media(request.media)
    assert database.media_crew(1)[0]["name"] == "Francis Ford Coppola"


def test_token_is_never_written_to_the_database(tmp_path):
    settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    analyzer.analyze_frame(request, png())
    raw = Path(settings.database.path).read_bytes()
    assert SECRET.encode() not in raw
    with sqlite3.connect(settings.database.path) as connection:
        dump = "\n".join(connection.iterdump())
    assert SECRET not in dump and "tb-cdn" not in dump


def test_corrupt_image_is_a_client_error(tmp_path):
    _settings, _database, analyzer = build(tmp_path)
    with pytest.raises(ValueError):
        analyzer.analyze_frame(frame_request(), b"not an image at all")


# --- API -------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import xray.api.app as app_module

    settings, database, analyzer = build(tmp_path)

    class Svc:
        pass

    svc = Svc()
    svc.settings = settings
    svc.database = database
    svc.analyzer = analyzer
    svc.recognizer = analyzer.recognizer
    svc.metadata = analyzer.metadata
    svc.metrics = {"requests": 0, "cache_hits": 0, "cache_misses": 0, "errors": 0}
    monkeypatch.setattr(app_module, "services", lambda: svc)
    return TestClient(app_module.app), svc


AUTH = {"Authorization": "Bearer " + "x" * 32}


def test_frame_endpoint_and_session_start_without_file(client, caplog):
    http, svc = client
    caplog.set_level(logging.INFO)
    media = {
        "file": STREAM, "media_type": "movie", "unique_ids": {"tmdb": "238"},
        "cast": [{"name": "Marlon Brando", "roles": ["Vito"]}],
    }
    started = http.post(
        "/api/v1/session/start", headers=AUTH, json={"client_id": "cb1", "media": media}
    )
    assert started.status_code == 202, started.text
    body = {
        "client_id": "cb1",
        "media": media,
        "playback": {"position": 12.0},
        "image": base64.b64encode(png(640, 360)).decode(),
    }
    response = http.post("/api/v1/xray/frame", headers=AUTH, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "screen"
    # Session start asks TMDb even when Kodi supplied a cast list.
    assert svc.metadata.calls == 1
    everything = started.text + response.text + caplog.text
    assert SECRET not in everything


def test_validation_errors_do_not_echo_input(client):
    http, _svc = client
    body = {"client_id": "", "media": {"file": STREAM}, "playback": {"position": -1}, "image": "x"}
    response = http.post("/api/v1/xray/frame", headers=AUTH, json=body)
    assert response.status_code == 422
    assert SECRET not in response.text and "tb-cdn" not in response.text
    assert all(set(item) == {"loc", "msg"} for item in response.json()["detail"])


def test_frame_endpoint_rejects_bad_base64_and_oversize(client):
    http, svc = client
    body = {"client_id": "cb1", "media": {"title": "x"}, "playback": {"position": 1}}
    bad = http.post("/api/v1/xray/frame", headers=AUTH, json={**body, "image": "%%%%" * 8})
    assert bad.status_code == 422
    svc.settings.screen.max_upload_bytes = 256 * 1024
    big = base64.b64encode(b"\0" * (300 * 1024)).decode()
    assert http.post("/api/v1/xray/frame", headers=AUTH, json={**body, "image": big}).status_code == 413


def test_frame_endpoint_requires_auth(client):
    http, _svc = client
    assert http.post("/api/v1/xray/frame", json={}).status_code == 401


# --- metadata for ids-only items --------------------------------------------


def tmdb_provider(tmp_path, monkeypatch, responses):
    from pydantic import SecretStr

    from xray.metadata.providers import TmdbMetadataProvider

    settings = screen_settings(tmp_path).model_copy(update={"tmdb_token": SecretStr("t" * 32)})
    provider = TmdbMetadataProvider(settings)
    calls = []

    def get(path, params=None):
        calls.append(path)
        return responses[path]

    monkeypatch.setattr(provider, "_get", get)
    return provider, calls


def test_movie_with_only_imdb_id_is_found_on_tmdb(tmp_path, monkeypatch):
    provider, calls = tmdb_provider(
        tmp_path,
        monkeypatch,
        {
            "/find/tt0068646": {"movie_results": [{"id": 238}]},
            "/movie/238/credits": {"cast": [{"id": 3084, "name": "Marlon Brando", "character": "Don Vito Corleone"}]},
        },
    )
    media = MediaPayload.model_validate({"media_type": "movie", "unique_ids": {"imdb": "tt0068646"}})
    cast = provider.get_cast(media)
    assert [person.name for person in cast] == ["Marlon Brando"]
    assert calls == ["/find/tt0068646", "/movie/238/credits"]


def test_pov_episode_uses_show_id_for_episode_credits(tmp_path, monkeypatch):
    provider, calls = tmdb_provider(
        tmp_path,
        monkeypatch,
        {"/tv/1396/season/5/episode/14/credits": {"cast": [], "guest_stars": [{"id": 1, "name": "Guest", "character": "X"}]}},
    )
    media = MediaPayload.model_validate(
        {
            "media_type": "episode", "show": "Breaking Bad", "season": 5, "episode": 14,
            "unique_ids": {"tmdb": "1396"}, "show_unique_ids": {"tmdb": "1396"},
        }
    )
    assert [person.name for person in provider.get_cast(media)] == ["Guest"]
    assert calls == ["/tv/1396/season/5/episode/14/credits"]


def test_crew_lists_directors_first_and_maps_writer_jobs(tmp_path, monkeypatch):
    provider, _calls = tmdb_provider(
        tmp_path,
        monkeypatch,
        {"/movie/238/credits": {"cast": [], "crew": [
            {"id": 3083, "name": "Mario Puzo", "job": "Screenplay"},
            {"id": 3083, "name": "Mario Puzo", "job": "Novel"},
            {"id": 1776, "name": "Francis Ford Coppola", "job": "Director", "profile_path": "/ffc.jpg"},
            {"id": 1776, "name": "Francis Ford Coppola", "job": "Screenplay", "profile_path": "/ffc.jpg"},
            {"id": 9, "name": "Gordon Willis", "job": "Director of Photography"},
        ]}},
    )
    media = MediaPayload.model_validate({"media_type": "movie", "unique_ids": {"tmdb": "238"}})
    crew = provider.get_crew(media)
    assert crew == [
        {"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Director",
         "image": "https://image.tmdb.org/t/p/w185/ffc.jpg"},
        {"id": "tmdb:3083", "name": "Mario Puzo", "job": "Writer"},
        {"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Writer",
         "image": "https://image.tmdb.org/t/p/w185/ffc.jpg"},
    ]
    # Cast and crew share one credits request.
    provider.get_cast(media)
    assert _calls == ["/movie/238/credits"]


def test_crew_falls_back_to_kodi_names_without_tmdb(tmp_path):
    from xray.metadata.providers import CompositeMetadataProvider

    media = MediaPayload.model_validate(
        {"media_type": "episode", "director": ["Jamie Babbit"], "writer": ["Steve Martin"]}
    )
    crew = CompositeMetadataProvider(screen_settings(tmp_path)).get_crew(media)
    assert crew == [
        {"id": None, "name": "Jamie Babbit", "job": "Director"},
        {"id": None, "name": "Steve Martin", "job": "Writer"},
    ]


def test_raw_bgra_dv_frame_uses_green_luma(tmp_path):
    from xray.recognition.backend import frame_from_upload

    width, height = 64, 32
    raw = np.zeros((height, width, 4), dtype=np.uint8)
    raw[:, :, 0] = 200  # blue: noise / low bits in a DV tunnel
    raw[:, :, 1] = np.tile(np.linspace(0, 120, width, dtype=np.uint8), (height, 1))
    raw[:, :, 2] = 127  # red: chroma
    frame = frame_from_upload(raw.tobytes(), "bgra", width, height, "dv_tunnel")
    assert frame.shape == (height, width, 3)
    assert (frame[:, :, 0] == frame[:, :, 1]).all() and (frame[:, :, 1] == frame[:, :, 2]).all()
    assert frame[:, -1, 1].mean() > frame[:, 0, 1].mean()
    # Detected automatically even when the add-on did not flag it.
    auto = frame_from_upload(raw.tobytes(), "bgra", width, height, "sdr")
    assert (auto == frame).all()
    normal = raw.copy()
    normal[:, :, 2] = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
    sdr = frame_from_upload(normal.tobytes(), "bgra", width, height, "sdr")
    assert (sdr[:, :, 0] == 200).all()
    with pytest.raises(ValueError):
        frame_from_upload(raw.tobytes()[:-4], "bgra", width, height, "sdr")


def test_frame_endpoint_accepts_raw_capture(client):
    http, _svc = client
    raw = np.zeros((360, 640, 4), dtype=np.uint8).tobytes()
    body = {
        "client_id": "cb1",
        "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}},
        "playback": {"position": 3.0},
        "image": base64.b64encode(raw).decode(),
        "pixel_format": "bgra", "width": 640, "height": 360, "color": "dv_tunnel",
    }
    response = http.post("/api/v1/xray/frame", headers=AUTH, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "video"


def test_media_cast_lists_whole_cast_in_billing_order(client):
    http, _svc = client
    media = {
        "media_type": "movie", "unique_ids": {"tmdb": "238"},
        "cast": [{"name": "Marlon Brando", "roles": ["Vito"]}],
    }
    started = http.post("/api/v1/session/start", headers=AUTH, json={"client_id": "cb1", "media": media})
    key = started.json()["media_key"]
    response = http.get("/api/v1/media/{}/cast".format(key), headers=AUTH)
    assert response.status_code == 200, response.text
    cast = response.json()["cast"]
    assert cast and {"id", "name", "roles", "portrait", "image"} <= set(cast[0])
    assert http.get("/api/v1/media/{}/cast".format("0" * 64), headers=AUTH).status_code == 404
    assert http.get("/api/v1/media/{}/cast".format(key)).status_code == 401


def test_low_score_face_is_returned_as_possible_match(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    # cos = 0.30: below the 0.48 default threshold, above the 0.20 floor.
    database.add_embedding(person, np.asarray([0.3, 0.9539392], dtype=np.float32), "test-model", "1", "t", 1.0)
    result = analyzer.analyze_frame(request, png())
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    assert result["people"][0]["accepted"] is False
    assert abs(result["people"][0]["similarity"] - 0.3) < 0.01
    assert result["unknown_faces"] == 0


def test_very_low_score_face_stays_unknown(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    database.add_embedding(person, np.asarray([0.1, 0.9949874], dtype=np.float32), "test-model", "1", "t", 1.0)
    result = analyzer.analyze_frame(request, png())
    assert result["people"] == [] and result["unknown_faces"] == 1


def test_small_face_is_only_a_possible_match(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    # The fake face is 80x100 px; treat anything under 90 px as too small to be sure.
    analyzer.settings.recognition.confident_face_pixels = 90
    result = analyzer.analyze_frame(request, png())
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    assert result["people"][0]["accepted"] is False


@pytest.mark.parametrize(
    "token, expect_header, expect_query",
    [("0123456789abcdef0123456789abcdef", False, True), ("eyJhbGciOiJIUzI1NiJ9.long.token", True, False)],
)
def test_tmdb_accepts_api_key_or_read_access_token(tmp_path, monkeypatch, token, expect_header, expect_query):
    import httpx

    from xray.metadata import providers

    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        seen["api_key"] = request.url.params.get("api_key")
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    provider = providers.TmdbMetadataProvider(screen_settings(tmp_path))
    provider.token = token
    assert provider._get("/configuration") == {"ok": True}
    assert (seen["auth"] == "Bearer " + token) is expect_header
    assert (seen["api_key"] == token) is expect_query
