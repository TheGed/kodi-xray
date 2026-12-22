"""Review #4 and #7: every redirect is checked before it is requested, and a photo's size is
bounded while it downloads and once it is decoded."""
import socket

import httpx
import numpy as np
import pytest

from xray.gallery import builder as module
from xray.gallery.builder import GalleryBuilder


def jpeg(width, height):
    import cv2

    ok, data = cv2.imencode(".jpg", np.full((height, width, 3), 128, np.uint8))
    assert ok
    return data.tobytes()


@pytest.fixture
def gallery(monkeypatch):
    requested = []
    routes = {}

    def handler(request):
        requested.append(str(request.url))
        return routes[str(request.url)](request)

    real = httpx.Client
    monkeypatch.setattr(module.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    private = {"intranet.example", "localhost"}

    def reject(host):
        if host in private:
            raise RuntimeError("private reference hosts are not allowed")

    builder = GalleryBuilder.__new__(GalleryBuilder)

    monkeypatch.setattr(builder, "_reject_private_host", reject)
    return builder, routes, requested


def test_a_redirect_into_the_home_network_is_never_requested(gallery):
    builder, routes, requested = gallery
    routes["https://img.example/a.jpg"] = lambda r: httpx.Response(302, headers={"location": "https://cdn.example/b.jpg"})
    routes["https://cdn.example/b.jpg"] = lambda r: httpx.Response(301, headers={"location": "https://intranet.example/admin"})
    routes["https://intranet.example/admin"] = lambda r: httpx.Response(200, content=jpeg(10, 10),
                                                                         headers={"content-type": "image/jpeg"})
    with pytest.raises(RuntimeError, match="private"):
        builder._download("https://img.example/a.jpg")
    assert "https://intranet.example/admin" not in requested


def test_a_redirect_to_plain_http_is_asked_for_over_https(gallery):
    """TVmaze sometimes sends a photo's first request to the same address over http."""
    builder, routes, requested = gallery
    photo = httpx.Response(200, content=jpeg(40, 30), headers={"content-type": "image/jpeg"})
    answers = [httpx.Response(302, headers={"location": "http://img.example/a.jpg"}), photo]
    routes["https://img.example/a.jpg"] = lambda r: answers.pop(0)
    assert builder._download("https://img.example/a.jpg").shape == (30, 40, 3)
    assert requested == ["https://img.example/a.jpg"] * 2


def test_plain_http_into_the_home_network_or_in_circles_gives_up(gallery):
    builder, routes, requested = gallery
    routes["https://img.example/a.jpg"] = lambda r: httpx.Response(302, headers={"location": "http://intranet.example/admin"})
    with pytest.raises(RuntimeError, match="private"):
        builder._download("https://img.example/a.jpg")
    routes["https://img.example/c.jpg"] = lambda r: httpx.Response(302, headers={"location": "http://img.example/c.jpg"})
    with pytest.raises(RuntimeError, match="too many"):
        builder._download("https://img.example/c.jpg")
    assert all(url.startswith("https://img.example/") for url in requested)


def test_public_redirects_are_followed(gallery):
    builder, routes, _requested = gallery
    routes["https://img.example/a.jpg"] = lambda r: httpx.Response(302, headers={"location": "/b.jpg"})
    routes["https://img.example/b.jpg"] = lambda r: httpx.Response(200, content=jpeg(40, 30),
                                                                   headers={"content-type": "image/jpeg"})
    assert builder._download("https://img.example/a.jpg").shape == (30, 40, 3)


def test_an_oversized_body_is_given_up_while_it_downloads(gallery):
    builder, routes, _requested = gallery
    sent = []

    def endless():
        for _ in range(64):
            sent.append(1)
            yield b"\0" * (1 << 20)

    routes["https://img.example/a.jpg"] = lambda r: httpx.Response(200, content=endless(),
                                                                   headers={"content-type": "image/jpeg"})
    with pytest.raises(RuntimeError, match="10 MiB"):
        builder._download("https://img.example/a.jpg")
    assert len(sent) <= 12  # not the whole 64 MiB


def test_a_large_photo_is_kept_small_once_decoded(gallery):
    builder, routes, _requested = gallery
    routes["https://img.example/a.jpg"] = lambda r: httpx.Response(200, content=jpeg(4000, 3000),
                                                                   headers={"content-type": "image/jpeg"})
    assert builder._download("https://img.example/a.jpg").shape == (1200, 1600, 3)


@pytest.mark.parametrize("addresses,public", [
    (["1.1.1.1", "2606:4700::1111", "::ffff:1.1.1.1"], True),
    (["1.1.1.1", "192.168.1.20"], False),  # all DNS answers must be public
    (["::ffff:100.64.0.1"], False),
    (["100.64.0.1"], False),
    (["::ffff:127.0.0.1"], False),
    (["::ffff:224.0.0.1"], False),
    (["224.0.0.1"], False),
    (["ff02::1"], False),
    (["fec0::1"], False),
    (["0.0.0.0"], False),
    (["::"], False),
    ([], False),
])
def test_gallery_requires_public_unicast_dns_answers(monkeypatch, addresses, public):
    def resolve(host, port, *, type):
        assert (host, port, type) == ("images.example", 443, socket.SOCK_STREAM)
        return [(None, None, None, None, (address, port)) for address in addresses]

    monkeypatch.setattr(module.socket, "getaddrinfo", resolve)
    if public:
        GalleryBuilder._reject_private_host("images.example")
    else:
        with pytest.raises(RuntimeError):
            GalleryBuilder._reject_private_host("images.example")


def test_photos_share_one_client_that_keeps_no_cookies(gallery):
    builder, routes, _requested = gallery
    seen = []

    def photo(request):
        seen.append(request.headers.get("cookie"))
        return httpx.Response(200, content=jpeg(10, 10), headers={"content-type": "image/jpeg", "set-cookie": "a=1; Path=/"})

    routes["https://img.example/a.jpg"] = photo
    builder._download("https://img.example/a.jpg")
    client = builder._client
    builder._download("https://img.example/a.jpg")
    assert builder._client is client and seen == [None, None]


def test_a_kept_connection_the_site_has_closed_costs_no_photo(gallery):
    builder, routes, requested = gallery
    answers = [None, httpx.Response(200, content=jpeg(10, 10), headers={"content-type": "image/jpeg"})]

    def photo(request):
        answer = answers.pop(0)
        if answer is None:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)
        return answer

    routes["https://img.example/a.jpg"] = photo
    assert builder._download("https://img.example/a.jpg").shape == (10, 10, 3) and len(requested) == 2
