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


# -- 1.4.3 Web UI: engine switch, server TMDb key, readiness (owner 2026-12-16, review D-05/15/16) ----

def _session(kodi, monkeypatch, stage="complete", props=None, device="installed"):
    from types import SimpleNamespace

    bridge = importlib.import_module("resources.lib.web_service")
    setup = importlib.import_module("resources.lib.setup_profile")
    session = bridge.Session.__new__(bridge.Session)
    session.model_attempt = session.tmdb_check = session.link = None
    properties = dict(props or {})
    session.home = SimpleNamespace(getProperty=lambda k: properties.get(k, ""), setProperty=properties.__setitem__)
    session.prefs = SimpleNamespace(read=lambda: {"revision": "r"})
    monkeypatch.setattr(bridge, "_playing", lambda: False)
    monkeypatch.setattr(bridge.first_run, "read_setup_progress",
                        lambda: SimpleNamespace(stage=setup.Stage(stage)))
    monkeypatch.setattr(bridge.first_run, "device_check", lambda *_: {"internal": device})
    monkeypatch.setattr(session, "_checkpoint", lambda a, b, c, commit=None: commit and commit())
    return bridge, session, properties


@pytest.mark.parametrize("props,ready", [
    ({"XRay.EngineModels": "ok"}, True),
    ({"XRay.EngineModels": "ok", "XRay.RestartEngine": "true"}, False),
    ({"XRay.EngineModels": "ok", "XRay.EngineStartError": "x"}, False),
    ({"XRay.EngineModels": "missing"}, False),
])
def test_models_are_ready_only_when_the_new_engine_checked_them(kodi, monkeypatch, props, ready):
    """Review D-05: the page said ready and Finish Setup then failed with 409."""
    bridge, session, _ = _session(kodi, monkeypatch, props=props)
    assert session._models_ready() is ready
    session.model_attempt = "7"
    props_now = dict(props, **{"XRay.EngineAttempt": "7"})
    session.home.getProperty = lambda k: props_now.get(k, "")
    assert session._models_ready() is False  # the engine before this tab's TMDb change


def test_review_waits_for_the_restarted_engine(kodi, monkeypatch):
    bridge, session, props = _session(kodi, monkeypatch, stage="in-progress",
                                      props={"XRay.EngineModels": "ok", "XRay.RestartEngine": "true"})
    kodi.settings["tmdb_token"] = session.tmdb_check = "x" * 32
    assert session.dispatch("review", {"revision": "r"}) == (409, {})


def test_finished_profile_switches_to_a_ready_internal_engine(kodi, monkeypatch):
    bridge, session, _ = _session(kodi, monkeypatch)
    kodi.settings.update(engine_mode="external", tmdb_token="x" * 32, engine_path="")
    monkeypatch.setattr(bridge.engine, "installed_version", lambda: "engine-v27")
    assert session.dispatch("switch", {"revision": "r", "value": "internal"}) == (200, {"ok": True})
    assert kodi.settings["engine_mode"] == "internal"


@pytest.mark.parametrize("stage,token,device", [
    ("in-progress", "x" * 32, "installed"),    # First Setup has its own steps
    ("complete", "", "installed"),             # no key yet: the key page comes first
    ("complete", "x" * 32, "download"),        # not installed (a version.txt alone is not enough)
    ("complete", "x" * 32, "unsupported"),     # Android and other devices without Internal
    ("complete", "x" * 32, "missing_path"),    # a custom engine file that is gone
    ("complete", "x" * 32, "insufficient_space"),
])
def test_switch_never_changes_the_engine_before_it_is_ready(kodi, monkeypatch, stage, token, device):
    bridge, session, _ = _session(kodi, monkeypatch, stage=stage, device=device)
    kodi.settings.update(engine_mode="external", tmdb_token=token, engine_path="")
    monkeypatch.setattr(bridge.engine, "installed_version", lambda: "engine-v26")
    assert session.dispatch("switch", {"revision": "r", "value": "internal"})[0] == 400
    assert kodi.settings["engine_mode"] == "external"


@pytest.mark.parametrize("answer,device,switched", [
    ("ok", "installed", True), ("invalid", "installed", False), ("unavailable", "installed", False),
    ("ok", "unsupported", False), ("ok", "missing_path", False), ("ok", "download", False),
])
def test_key_and_engine_switch_together_or_not_at_all(kodi, monkeypatch, answer, device, switched):
    bridge, session, _ = _session(kodi, monkeypatch, device=device)
    wizard = importlib.import_module("resources.lib.first_setup")
    kodi.settings.update(engine_mode="external", tmdb_token="", engine_path="")
    monkeypatch.setattr(bridge.engine, "installed_version", lambda: "engine-v27")
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: answer)
    status = session.dispatch("tmdb", {"revision": "r", "value": "k" * 32, "target": "internal"})[0]
    assert (status == 200) is switched
    assert (kodi.settings["engine_mode"] == "internal") is switched
    assert (kodi.settings["tmdb_token"] == "k" * 32) is switched


class _Records:
    revision = "s1"

    def entries(self):
        return [("a1", "https://192.168.1.150:8787", True), ("b2", "https://192.168.1.160:8787", False)]

    def prepare(self, revision, key):
        from types import SimpleNamespace
        return SimpleNamespace(token=SimpleNamespace(certificate="c" * 64))


@pytest.mark.parametrize("login,key_answer,expected", [
    (None, "ok", (200, {"ok": True})),
    (401, "ok", (200, {"wrongPassword": True})),
    (429, "ok", (429, {})),
    (None, "invalid", (200, {"badKey": True})),
    (None, "unavailable", (400, {})),
])
def test_server_tmdb_key_changes_with_that_servers_password(kodi, monkeypatch, login, key_answer, expected):
    bridge, session, _ = _session(kodi, monkeypatch)
    wizard = importlib.import_module("resources.lib.first_setup")
    kodi.settings.update(engine_mode="external", backend_url="https://192.168.1.150:8787")
    calls = []

    class Link:
        def __init__(self, url, name, certificate):
            calls.append(("open", url, certificate))
            self.cookie = ""

        def status(self):
            return {"initialized": True}

        def post(self, action, **body):
            calls.append((action, sorted(body)))
            if action == "login":
                if login:
                    raise bridge.Rejected(login)
                self.cookie = "signed-in"

    monkeypatch.setattr(bridge, "Link", Link)
    monkeypatch.setattr(bridge.setup_hooks, "store", lambda: _Records())
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: key_answer)
    answer = session.dispatch("servertmdb", {"revision": "r", "serverRevision": "s1", "key": "b2",
                                             "value": "t" * 32, "password": "secret"})
    assert answer == expected
    if key_answer == "ok":
        assert calls[0] == ("open", "https://192.168.1.160:8787", "c" * 64)
        assert ("tmdb", ["tmdb"]) in calls if expected[1].get("ok") else ("tmdb", ["tmdb"]) not in calls
        if login is None:
            assert calls[-1] == ("logout", [])
    else:
        assert calls == []  # an unchecked key never reaches the server
    assert kodi.settings["engine_mode"] == "external"
    assert kodi.settings["backend_url"] == "https://192.168.1.150:8787"


def test_server_tmdb_refuses_an_unknown_server_or_bad_input(kodi, monkeypatch):
    bridge, session, _ = _session(kodi, monkeypatch)
    monkeypatch.setattr(bridge.setup_hooks, "store", lambda: _Records())
    base = {"revision": "r", "serverRevision": "s1", "value": "t" * 32, "password": "secret"}
    assert session.dispatch("servertmdb", dict(base, key="zz"))[0] == 409  # forgotten meanwhile
    assert session.dispatch("servertmdb", dict(base, key="a1", password=""))[0] == 400
    assert session.dispatch("servertmdb", dict(base, key="a1", password="   "))[0] == 400
    assert session.dispatch("servertmdb", dict(base, key="a1", value="short")) == (200, {"badKey": True})
    assert session.dispatch("servertmdb", dict(base, key="a1", serverRevision="old"))[0] == 409


@pytest.mark.parametrize("pin", ["", "not-a-digest"])
def test_server_tmdb_never_sends_a_password_to_an_unpinned_server(kodi, monkeypatch, pin):
    """Review 1.4.3: an empty pin let Link trust whatever answered (trust on first use)."""
    from types import SimpleNamespace

    bridge, session, _ = _session(kodi, monkeypatch)
    wizard = importlib.import_module("resources.lib.first_setup")

    class Records(_Records):
        def prepare(self, revision, key):
            return SimpleNamespace(token=SimpleNamespace(certificate=pin))

    monkeypatch.setattr(bridge.setup_hooks, "store", lambda: Records())
    monkeypatch.setattr(bridge, "Link", lambda *a: pytest.fail("no connection"))
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: pytest.fail("no TMDb call"))
    assert session.dispatch("servertmdb", {"revision": "r", "serverRevision": "s1", "key": "a1",
                                           "value": "t" * 32, "password": "secret"})[0] == 409


def test_server_tmdb_stops_when_the_server_identity_changed(kodi, monkeypatch):
    bridge, session, _ = _session(kodi, monkeypatch)
    wizard = importlib.import_module("resources.lib.first_setup")
    sent = []

    class Link:
        cookie = ""

        def __init__(self, *a):
            pass

        def status(self):
            raise ValueError("Server identity changed. Check the address.")

        def post(self, action, **body):
            sent.append(action)

    monkeypatch.setattr(bridge, "Link", Link)
    monkeypatch.setattr(bridge.setup_hooks, "store", lambda: _Records())
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: "ok")
    with pytest.raises(ValueError):  # serve() answers 400
        session.dispatch("servertmdb", {"revision": "r", "serverRevision": "s1", "key": "a1",
                                        "value": "t" * 32, "password": "secret"})
    assert sent == []


def test_cancel_ends_the_server_sign_in_even_during_playback_or_a_stale_tab(kodi, monkeypatch):
    """Review 1.4.3: Back on the sign-in page failed with 403 or 409 and left a server session."""
    bridge, session, _ = _session(kodi, monkeypatch)
    calls = []

    class Link:
        pending, cookie = {"request": "r", "proof": "p"}, "signed-in"

        def post(self, action, **body):
            calls.append(action)

    session.link = Link()
    monkeypatch.setattr(bridge, "_playing", lambda: True)
    assert session.dispatch("cancel", {"revision": "stale"}) == (200, {"ok": True})
    assert calls == ["cancel", "logout"] and session.link is None


def test_web_and_native_forget_clear_status_and_staged_grants(kodi, monkeypatch):
    bridge, session, _ = _session(kodi, monkeypatch)
    forgotten = []
    monkeypatch.setattr(bridge.setup_hooks, "store", lambda: _Records())
    monkeypatch.setattr(bridge.setup_hooks, "forget_server", lambda *a: forgotten.append(a[1:]))
    session.recent_check = ("x", "y")
    assert session.dispatch("forget", {"revision": "r", "serverRevision": "s1", "key": "b2"})[0] == 200
    assert forgotten == [("s1", "b2")] and session.recent_check is None
    wizard = importlib.import_module("resources.lib.first_setup")
    assert "forget_server" in Path(wizard.__file__).read_text(encoding="utf-8")


def test_reauth_skips_the_second_probe_of_a_rejected_key(kodi, monkeypatch):
    """Review D-16: select had just found the key rejected; link probed it twice more."""
    bridge, session, _ = _session(kodi, monkeypatch)
    probes = []

    class Candidate:
        token = type("T", (), {"certificate": "c" * 64})()

        def verify(self, timeout):
            probes.append(timeout)
            return ("token", None)

    class Records(_Records):
        def prepare(self, revision, key=None, **_):
            return Candidate()

    class Link:
        pending, cookie = None, ""

        def __init__(self, url, name, certificate):
            self.url, self.certificate = url, certificate

        def status(self):
            return {"initialized": True, "claimable": False}

    monkeypatch.setattr(bridge, "Link", Link)
    monkeypatch.setattr(bridge.setup_hooks, "recover_link", lambda *_: None)
    monkeypatch.setattr(bridge.setup_hooks, "device_name", lambda: "TV")
    answer = session._inspect(Records(), "https://192.168.1.160:8787", "p", "r", reauth=True)
    assert answer[0] == 200 and probes == []
    session._inspect(Records(), "https://192.168.1.160:8787", "p", "r")
    assert probes == [8]


def test_advanced_settings_are_marked_and_integers_bounded(kodi):
    from pathlib import Path as P

    prefs = importlib.import_module("resources.lib.web_preferences")
    schema = prefs.parse_schema(P(__file__).parents[1] / "script.kodi.xray/resources/settings.xml")
    assert schema["timeout"]["advanced"] and not schema["frame_source"]["advanced"]
    assert prefs.valid(schema["timeout"], "120") and not prefs.valid(schema["timeout"], "99999")
    assert not prefs.valid(schema["timeout"], "0")
    assert prefs.valid(schema["pause_debounce_ms"], "350") and not prefs.valid(schema["pause_debounce_ms"], "99999")


def test_web_ui_pages_have_back_and_updates_appear_once():
    """Owner 2026-12-16: visible Back on sub pages, the back gesture through history.
    Review D-15: engine update controls only in the Updates tab."""
    from xray.web_assets import KODI

    for page in ("function engines", "function tmdbPage", "function installPage", "function linkPage",
                 "function serverTmdb", "function connectPage", "function review"):
        body = KODI.split(page, 1)[1].split("\nfunction ", 1)[0]
        assert "backButton(" in body or "'Back'" in body, page
    assert "history.pushState" in KODI and "addEventListener('popstate'" in KODI
    assert "!UPDATES.includes(id)" in KODI


# -- Owner 2026-12-17: Web UI on or off in X-Ray Settings, never in the Web UI itself --------------

def get_page(web):
    status = []
    env = {"REQUEST_METHOD": "GET", "SCRIPT_NAME": web.MOUNT, "PATH_INFO": "/"}
    body = web.application(env, lambda code, _: status.append(code))
    return int(status[0].split()[0]), body[0].decode()


def test_web_ui_off_shows_where_to_turn_it_on_and_starts_nothing(kodi, web, monkeypatch):
    import sys
    from xray import web_assets

    monkeypatch.setitem(sys.modules, "xray_web_assets", web_assets)
    started = []
    monkeypatch.setattr(web, "_request", lambda *a: started.append(a) or (200, {}))
    headers = {"HTTP_X-XRAY": "1", "HTTP_X-XRAY-SESSION": "c" * 32}
    assert "<script" in get_page(web)[1] and post(web, **headers)[0] == 200  # on by default
    kodi.settings["web_ui"] = "false"
    status, page = get_page(web)
    assert status == 200 and "<script" not in page and "Kodi X-Ray" in page
    assert "Web UI is off" in page and "Kodi X-Ray → Settings → Setup → Web UI" in page
    assert post(web, **headers)[0] == 503 and len(started) == 1


def test_the_web_ui_switch_is_never_in_the_web_ui(kodi):
    prefs = importlib.import_module("resources.lib.web_preferences")
    settings = Path(__file__).parents[1] / "script.kodi.xray/resources/settings.xml"
    assert "web_ui" not in prefs.parse_schema(settings)
    from xml.etree import ElementTree

    setting = ElementTree.parse(settings).find(".//category[@id='general']//setting[@id='web_ui']")
    assert setting.get("type") == "boolean" and setting.findtext("default") == "true"


def test_web_ui_gate_fails_closed_inside_kodi(kodi, web, monkeypatch):
    """Neon gate #4: only a missing xbmcaddon (no Kodi) counts as on; an unreadable setting is off."""
    import sys

    def broken(*_):
        raise RuntimeError("add-on not found")

    monkeypatch.setattr(sys.modules["xbmcaddon"], "Addon", broken)
    assert web.web_ui_off() is True
    monkeypatch.setitem(sys.modules, "xbmcaddon", None)  # import raises ImportError
    assert web.web_ui_off() is False


def test_web_bridge_ends_once_the_web_ui_is_turned_off(kodi):
    import threading
    import time

    bridge = importlib.import_module("resources.lib.web_service")
    home = importlib.import_module("xbmcgui").Window(10000)
    thread = threading.Thread(target=bridge.serve, args=(home,), daemon=True)
    thread.start()
    for _ in range(100):
        if home.getProperty("XRay.WebBridge"):
            break
        time.sleep(0.01)
    assert home.getProperty("XRay.WebBridge")
    home.setProperty("XRay.WebOff", "true")
    thread.join(1.0)  # within one 0.4 s accept timeout
    assert not thread.is_alive() and not home.getProperty("XRay.WebBridge")
