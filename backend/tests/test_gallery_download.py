"""Review #4 and #7: every redirect is checked before it is requested, and a photo's size is
bounded while it downloads and once it is decoded."""
import threading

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


def test_a_redirect_to_plain_http_is_never_requested(gallery):
    builder, routes, requested = gallery
    routes["https://img.example/a.jpg"] = lambda r: httpx.Response(302, headers={"location": "http://img.example/a.jpg"})
    with pytest.raises(RuntimeError, match="HTTPS"):
        builder._download("https://img.example/a.jpg")
    assert requested == ["https://img.example/a.jpg"]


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
