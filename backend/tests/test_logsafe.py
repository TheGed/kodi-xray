"""Issue #2: a v3 TMDb key must never reach a log line."""

import io
import logging

import httpx
import pytest

from xray.logsafe import RedactFilter, quiet_and_redact, redact

KEY = "0123456789abcdef0123456789abcdef"


def test_redact_hides_every_api_key_value():
    url = f"https://api.themoviedb.org/3/person/342?language=en-US&api_key={KEY}"
    assert KEY not in redact(url) and "api_key=[redacted]" in redact(url)
    assert redact(f'GET /3/x?api_key={KEY}&page=2 "HTTP/1.1 200 OK"').endswith('&page=2 "HTTP/1.1 200 OK"')
    assert redact("nothing secret") == "nothing secret"


@pytest.fixture
def captured():
    root = logging.getLogger()
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(name)s %(message)s"))
    saved = (root.handlers[:], root.level, logging.getLogger("httpx").level)
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    yield stream
    root.handlers[:], root.level = saved[0], saved[1]
    logging.getLogger("httpx").setLevel(saved[2])


def test_httpx_request_lines_and_errors_carry_no_key(captured):
    quiet_and_redact()
    quiet_and_redact()  # twice: still one filter per handler
    assert sum(isinstance(f, RedactFilter) for f in logging.getLogger().handlers[0].filters) == 1
    url = f"https://api.themoviedb.org/3/person/342?api_key={KEY}"
    logging.getLogger("httpx").info("HTTP Request: GET %s", url)  # below WARNING now: dropped
    logging.getLogger("httpx").warning("HTTP Request: GET %s", url)
    try:
        raise RuntimeError(f"failed for {url}")
    except RuntimeError:
        logging.getLogger("xray.worker").exception("lookup failed: %s", url)
    text = captured.getvalue()
    assert KEY not in text
    assert text.count("api_key=[redacted]") >= 3


def test_tmdb_http_errors_do_not_carry_the_key(monkeypatch):
    from xray.config.settings import Settings  # noqa: F401  (import check only)
    from xray.metadata import providers

    def handler(request):
        return httpx.Response(401, request=request)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **kw: real_client(transport=transport, **kw))
    provider = providers.TmdbMetadataProvider.__new__(providers.TmdbMetadataProvider)
    provider.token = KEY
    provider.settings = type("S", (), {"metadata": type("M", (), {"tmdb_base_url": "https://api.themoviedb.org/3"})()})()
    with pytest.raises(httpx.HTTPStatusError) as caught:
        provider._get("/person/342")
    assert KEY not in str(caught.value) and "api_key=[redacted]" in str(caught.value)
