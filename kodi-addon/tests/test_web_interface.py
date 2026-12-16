"""Kodi owns web login. The add-on must not ask for a second TV confirmation."""
import importlib
from io import BytesIO
import json
from pathlib import Path

import pytest

from test_service import kodi  # noqa: F401


@pytest.fixture
def web(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "webinterface.xray"))
    return importlib.import_module("application")


def post(web, **headers):
    status = []
    env = {"REQUEST_METHOD": "POST", "SCRIPT_NAME": web.MOUNT, "PATH_INFO": "/api/status",
           "HTTP_HOST": "media.local:8080", "HTTP_ORIGIN": "http://media.local:8080",
           "CONTENT_LENGTH": "2", "CONTENT_TYPE": "application/json", "wsgi.input": BytesIO(b"{}")}
    payload = web.application(dict(env, **headers), lambda code, _: status.append(code))
    return int(status[0].split()[0]), json.loads(payload[0])


@pytest.mark.parametrize("separator", ["-", "_"])
def test_kodi_and_standard_wsgi_headers(web, monkeypatch, separator):
    # Kodi 22 uppercases header names but keeps hyphens.
    tab = "c" * 32
    headers = {"HTTP_X" + separator + "XRAY": "1",
               "HTTP_X" + separator + "XRAY" + separator + "SESSION": tab}
    calls = []

    def request(action, session, data):
        calls.append((action, session, data))
        return 200, {"status": "complete"}

    monkeypatch.setattr(web, "_request", request)
    assert post(web, **headers) == (200, {"status": "complete"})
    assert post(web, HTTP_ORIGIN="http://other.local:8080", **headers)[0] == 403
    assert post(web)[0] == 403
    assert post(web, CONTENT_LENGTH="9999", **headers)[0] == 403
    assert calls == [("status", tab, {})]


def test_status_has_no_second_approval_and_writes_still_wait_for_playback(kodi, monkeypatch):
    bridge = importlib.import_module("resources.lib.web_service")
    state = bridge.Session.__new__(bridge.Session)
    monkeypatch.setattr(state, "state", lambda: {"status": "complete"})
    monkeypatch.setattr(bridge, "_playing", lambda: True)
    assert state.dispatch("status", {}) == (200, {"status": "complete"})
    assert state.dispatch("save", {}) == (403, {})


def test_tmdb_retry_reuses_login_after_interrupted_approval(kodi, monkeypatch):
    from types import SimpleNamespace

    bridge = importlib.import_module("resources.lib.web_service")
    session = bridge.Session.__new__(bridge.Session)
    calls = []

    class Link:
        cookie, pending, first = "", None, False
        deadline = float("inf")
        profile, revision, url = "profile", "v1", "https://example.invalid"

        def post(self, action, **body):
            calls.append(action)
            if action == "login":
                self.cookie = "signed-in"
            elif action == "approve" and calls.count("approve") == 1:
                raise TimeoutError()

        def status(self):
            return {"signedIn": bool(self.cookie), "tmdb": False}

        def begin(self):
            self.pending = {"request": "example", "proof": "mock"}

        def poll(self):
            return "fixture"

    link = session.link = Link()
    records = SimpleNamespace(revision="v1", prepare=lambda *args, **kwargs: "candidate")
    monkeypatch.setattr(bridge.setup_hooks, "confirm_link", lambda *args: None)
    monkeypatch.setattr(session, "_save_link", lambda *args: None)

    def send(**data):
        return session._connect(records, "profile", "rev", data)

    assert send(password="test") == (200, {"needsKey": True})
    assert send(tmdb="b"*32) == (400, {})
    assert link.pending is None and link.cookie
    assert send(tmdb="b"*32) == (200, {"connected": True})
    assert not link.cookie and session.link is None
    assert calls == ["login", "approve", "cancel", "approve", "logout"]


def test_web_tmdb_records_attempt_before_settings_callback(kodi, monkeypatch):
    from types import SimpleNamespace

    bridge = importlib.import_module("resources.lib.web_service")
    wizard = importlib.import_module("resources.lib.first_setup")
    session = bridge.Session.__new__(bridge.Session)
    properties = {"XRay.EngineAttempt": "old"}
    session.home = SimpleNamespace(getProperty=properties.get, setProperty=properties.__setitem__)
    session.prefs = SimpleNamespace(read=lambda: {"revision": "r"})
    kodi.settings["engine_mode"] = "internal"
    monkeypatch.setattr(bridge, "_playing", lambda: False)
    monkeypatch.setattr(bridge.first_run, "read_setup_progress", lambda: None)
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: "ok")
    monkeypatch.setattr(session, "_checkpoint", lambda a, b, c, commit: commit())
    monkeypatch.setattr(bridge, "_set", lambda *args: properties.update({"XRay.EngineAttempt": "new"}))
    assert session.dispatch("tmdb", {"revision": "r", "value": "x"*32})[0] == 200
    assert session.model_attempt == "old" and properties["XRay.EngineAttempt"] == "new"
