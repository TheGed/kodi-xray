"""Offline regression tests for TMDb cast connections, retries and isolation."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import socket
from threading import Barrier

import httpx
import pytest

from xray.api.schemas import MediaPayload
from xray.config import Settings
from xray.metadata import providers


BEARER = "cast-fixture-read-access"
API_KEY = "f" * 32


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def deny(*args, **kwargs):
        raise AssertionError("The metadata fixture must use a fake transport")

    monkeypatch.setattr(socket, "getaddrinfo", deny)
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket.socket, "connect_ex", deny)
    monkeypatch.setattr(socket.socket, "bind", deny)


def fake_http(request):
    assert request.url.host == "fixture.invalid"
    path = request.url.path
    if path.endswith("/aggregate_credits"):
        count = 80
    elif path.endswith("/credits"):
        count = 18
    elif "/person/" in path:
        aliases = ["Stage Name"] if path.endswith("/4") else []
        return httpx.Response(200, json={"also_known_as": aliases}, request=request)
    else:
        pytest.fail("Unexpected request")
    cast = [
        {"id": i, "name": f"Synthetic {i}", "character": f"Character {i}",
         "profile_path": f"/p{i}.jpg", "total_episode_count": 90 - i}
        for i in range(1, count + 1)
    ]
    return httpx.Response(200, json={"cast": cast}, request=request)


@pytest.fixture
def intercept(monkeypatch):
    real_client = httpx.Client

    def install(respond):
        clients = []
        requests = []

        def make_client(**kwargs):
            def dispatch(request):
                assert "cookie" not in request.headers
                assert request.url.host == "fixture.invalid"
                assert request.url.params["language"] == "en-US"
                assert set(request.extensions["timeout"].values()) == {8}
                requests.append((client, request))
                response = respond(request)
                response.headers["Set-Cookie"] = "synthetic=1; Path=/"
                return response

            client = real_client(transport=httpx.MockTransport(dispatch), **kwargs)
            clients.append(client)
            return client

        monkeypatch.setattr(httpx, "Client", make_client)
        return clients, requests

    return install


def settings(token=BEARER):
    return Settings.model_validate({
        "api_token": "a" * 32,
        "tmdb_token": token,
        "metadata": {"tmdb_base_url": "https://fixture.invalid/3", "max_cast": 80, "tvmaze_enabled": False},
    })


def episode():
    return MediaPayload(
        media_type="episode", title="Fixture", show="Episode fixture", season=5, episode=3,
        show_unique_ids={"tmdb": "1234"},
        cast=[{"name": name, "roles": [str(i)]} for i, name in enumerate(
            ["Synthetic 1", "Synthetic 2", "Synthetic 3", "Stage Name"]
        )],
    )


def assert_auth(request, token):
    if token == API_KEY:
        assert request.url.params["api_key"] == token
        assert "authorization" not in request.headers
    else:
        assert request.headers["authorization"] == "Bearer " + token
        assert "api_key" not in request.url.params


@pytest.mark.parametrize("token", [BEARER, API_KEY])
@pytest.mark.parametrize("failure", [None, "timeout", "429"])
def test_cold_and_warm_match_unpooled_requests(intercept, monkeypatch, token, failure):
    monkeypatch.setattr(providers.time, "sleep", lambda _seconds: None)

    def respond(request):
        assert_auth(request, token)
        if failure and request.url.path.endswith("/person/11"):
            if failure == "timeout":
                raise httpx.ReadTimeout("Synthetic timeout", request=request)
            return httpx.Response(429)
        return fake_http(request)

    clients, requests = intercept(respond)
    media = episode()
    outcomes = []
    # An error is not cached; too many requests at once (429) is tried once more, over the same client.
    cold_requests = 80 if failure == "429" else 79
    warm_requests = {None: 0, "timeout": 1, "429": 2}[failure]
    for pooled, cold_clients in [(False, 79), (True, 1)]:
        clients.clear()
        requests.clear()
        provider = providers.CompositeMetadataProvider(settings(token))
        if not pooled:
            # Exercise the same cast inputs with one new client per request.
            provider.tmdb._cast_http_scope = nullcontext
        cold = provider.get_cast(media)
        assert len(cold) == 18
        assert cold[3].roles == ["Character 4", "3"]
        assert "Stage Name" in cold[3].name_aliases
        assert len(requests) == cold_requests
        assert len(clients) == cold_clients
        assert all(client.is_closed for client in clients)

        warm = provider.get_cast(media)
        assert [vars(person) for person in warm] == [vars(person) for person in cold]
        warm_clients = 1 if failure else 0
        assert len(clients) == cold_clients + warm_clients
        assert len(requests) == cold_requests + warm_requests
        if failure:
            assert all(request.url.path.endswith("/person/11") for _, request in requests[cold_requests:])
        assert all(client.is_closed for client in clients)
        outcomes.append((
            [vars(person) for person in cold],
            sorted((request.method, str(request.url), sorted(request.headers.items())) for _, request in requests),
        ))
    assert outcomes[0] == outcomes[1]


def test_credit_failure_is_redacted_falls_back_and_retries(intercept, monkeypatch):
    monkeypatch.setattr(providers.time, "sleep", lambda _seconds: None)

    def respond(request):
        assert_auth(request, API_KEY)
        if not failed:
            return httpx.Response(429)
        return fake_http(request)

    failed = []
    clients, requests = intercept(respond)
    provider = providers.CompositeMetadataProvider(settings(API_KEY))
    original = provider.tmdb.get_cast

    def record_error(media):
        try:
            return original(media)
        except httpx.HTTPStatusError as exc:
            assert API_KEY not in str(exc)
            assert "api_key=[redacted]" in str(exc)
            failed.append(exc.response.status_code)
            raise

    monkeypatch.setattr(provider.tmdb, "get_cast", record_error)
    monkeypatch.setattr(provider.tvmaze, "get_cast", lambda _: [providers.PersonMetadata("tvmaze:9", "Fixture Guest")])
    media = episode()
    fallback = provider.get_cast(media)
    assert [person.name for person in fallback] == [
        "Fixture Guest", "Synthetic 1", "Synthetic 2", "Synthetic 3", "Stage Name",
    ]
    assert failed == [429]
    assert len(clients) == 1 and len(requests) == 2
    assert clients[0].is_closed
    recovered = provider.get_cast(media)
    assert len(recovered) == 19 and recovered[0].external_id == "tmdb:1"
    assert len(clients) == 2 and len(requests) == 81
    assert all(client.is_closed for client in clients)


def test_unexpected_error_closes_client_and_standalone_calls_stay_unscoped(intercept):
    def respond(request):
        if request.url.path.endswith("/movie/100/credits"):
            return httpx.Response(200, content=b"invalid JSON")
        return httpx.Response(200, json={"cast": []})

    clients, requests = intercept(respond)
    provider = providers.CompositeMetadataProvider(settings())
    with pytest.raises(ValueError):
        provider.get_cast(MediaPayload(media_type="movie", unique_ids={"tmdb": "100"}))
    assert len(clients) == len(requests) == 1 and clients[0].is_closed

    for film in ("200", "300"):
        assert provider.tmdb.get_cast(MediaPayload(media_type="movie", unique_ids={"tmdb": film})) == []
        assert clients[-1].is_closed
    assert len(clients) == len(requests) == 3


def test_no_client_without_tmdb_work(intercept):
    def unexpected(_request):
        pytest.fail("Unexpected TMDb request")

    clients, requests = intercept(unexpected)
    without_token = providers.CompositeMetadataProvider(settings(None))
    with_token = providers.CompositeMetadataProvider(settings())
    assert len(without_token.get_cast(episode())) == 4
    assert with_token.get_cast(MediaPayload(media_type="movie", title="No unique ID")) == []
    assert not clients and not requests


@pytest.mark.parametrize("same_provider", [True, False])
def test_overlapping_casts_keep_their_clients_and_auth(intercept, same_provider):
    first = providers.CompositeMetadataProvider(settings())
    second = first if same_provider else providers.CompositeMetadataProvider(settings(API_KEY))
    barrier = Barrier(2, timeout=5)

    def respond(request):
        path = request.url.path
        index = 1 if "/tt1" in path or "/movie/101/" in path else 2
        assert_auth(request, BEARER if index == 1 or same_provider else API_KEY)
        if "/find/" in path:
            barrier.wait()
            return httpx.Response(200, json={"movie_results": [{"id": 100 + index}]})
        assert path == f"/3/movie/{100 + index}/credits"
        return httpx.Response(200, json={"cast": [{"id": index, "name": f"Synthetic {index}"}]})

    clients, requests = intercept(respond)

    def get_cast(provider, index):
        media = MediaPayload(media_type="movie", unique_ids={"imdb": f"tt{index}"})
        return provider.get_cast(media)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [executor.submit(get_cast, provider, i) for i, provider in enumerate([first, second], 1)]
        assert [[person.external_id for person in job.result()] for job in results] == [["tmdb:1"], ["tmdb:2"]]
    assert len(clients) == 2 and len(requests) == 4
    for i in (1, 2):
        lookup, credits = [
            client for client, request in requests
            if request.url.path in {f"/3/find/tt{i}", f"/3/movie/{100 + i}/credits"}
        ]
        assert lookup is credits
    assert all(client.is_closed for client in clients)


def test_auth_change_inside_scope_does_not_reuse_stale_headers(intercept, monkeypatch):
    def respond(request):
        token = BEARER if request.url.path.endswith("/episode/3/credits") else API_KEY
        assert_auth(request, token)
        return fake_http(request)

    clients, requests = intercept(respond)
    provider = providers.CompositeMetadataProvider(settings())

    def rotate_token(_media):
        provider.tmdb.token = API_KEY
        return []

    monkeypatch.setattr(provider.tvmaze, "get_cast", rotate_token)
    assert len(provider.get_cast(episode())) == 18
    assert len(requests) == 79
    assert len(clients) == 79
    assert all(client.is_closed for client in clients)


def test_other_names_are_asked_for_together_and_a_failure_keeps_the_known_ones(intercept):
    """One after the other they were 13 of the 18 seconds a new episode's cast took."""
    import threading

    together = threading.Barrier(4, timeout=5)

    def respond(request):
        together.wait()  # passes only when four requests are out at once
        if request.url.path.endswith("/person/2"):
            return httpx.Response(500)
        return httpx.Response(200, json={"also_known_as": ["Other " + request.url.path.rsplit("/", 1)[-1]]})

    clients, requests = intercept(respond)
    tmdb = providers.CompositeMetadataProvider(settings()).tmdb
    people = [providers.PersonMetadata(f"tmdb:{i}", f"P{i}", name_aliases=["Known"]) for i in (1, 2, 3, 4)]
    with tmdb._cast_http_scope():
        tmdb.fill_aliases(people + people[:1])
    assert [person.name_aliases for person in people] == [["Other 1"], ["Known"], ["Other 3"], ["Other 4"]]
    assert len(clients) == 1 and len(requests) == 4 and clients[0].is_closed
