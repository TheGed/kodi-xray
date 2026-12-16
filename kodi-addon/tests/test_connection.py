"""Setup checks use fake Kodi state and an in-memory HTTP transport."""
import importlib
from xml.etree import ElementTree

import pytest

from test_service import ADDON, kodi, service  # noqa: F401

URL = "https://example.invalid:8787"
TOKEN = "xrd1_" + "A" * 43
SECOND = "xrd1_" + "B" * 43


@pytest.fixture
def check(kodi):
    return importlib.import_module("resources.lib.connection")


@pytest.mark.parametrize("code,body,expected", [
    (200, b"{}", "connected"),
    (200, b'{"external_engine":{"version":25,"distribution":"docker"}}', "connected"),
    (401, b"do not print", "token"), (403, b"{}", "token"),
    (302, b"{}", "unavailable"), (500, b"{}", "unavailable"),
    (200, b"[]", "unavailable"), (200, b"{", "unavailable"),
    (200, b'{"external_engine":{"version":true}}', "unavailable"),
    (200, b'{"status":"ok"}', "unavailable"), (200, b"{}" + b" " * 4095, "unavailable"),
])
def test_single_ping(check, monkeypatch, code, body, expected):
    requests = []

    def send(self, method, url, data, headers, limit):
        requests.append((method, url, headers["Authorization"], data, limit))
        return code, "application/json; charset=utf-8", body, "https://other.invalid/"

    monkeypatch.setattr(check.XRayApi, "_send", send)
    state, identity = check.probe(URL, TOKEN, 5)
    assert state == expected
    assert requests == [("GET", URL + "/api/v1/ping?identity=true", "Bearer " + TOKEN, None, 4097)]
    assert identity == ({"version": 25, "distribution": "docker"} if b"docker" in body else None)


def test_invalid_details_never_open_a_connection(check, monkeypatch):
    monkeypatch.setattr(check.XRayApi, "_send", lambda *_: pytest.fail("unexpected request"))
    for url in ("", "ftp://server", URL + "?secret", "https://user@server", "http://host:99999",
                "http://[", URL + "#extra", URL + "\n"):
        assert check.probe(url, TOKEN, 5)[0] == "address"
    for token in ("", "__not_configured__", "token\r\nheader"):
        assert check.probe(URL, token, 5)[0] in ("missing", "token")


def test_saved_credentials_checked_once_off_playback(service, check, kodi, monkeypatch, tmp_path):
    home = importlib.import_module("resources.lib.home")
    calls = []
    monkeypatch.setattr(check, "SETTLE", 0)
    monkeypatch.setattr(check, "probe", lambda *args: calls.append(args) or (
        "connected", {"version": 25, "distribution": "windows", "echo": TOKEN}))
    tasks = []
    service._thread = lambda work, name: tasks.append((name, work))
    kodi.settings.update(engine_mode="external", backend_url=URL)
    service.settings_changed()
    service.tick()
    assert not tasks
    kodi.settings.update(linked_key=TOKEN)
    service.settings_changed()
    service.settings_changed()
    service.tick()
    assert [name for name, _ in tasks] == ["kodi-xray-connection"]
    tasks.pop()[1]()
    service.tick()
    addon = home.xbmcaddon.Addon()
    assert home.check(addon) == (None, "Connected · External engine 25")
    assert home.check(addon) == (None, "Connected · External engine 25")
    kodi.settings.update(panel_style="faces")
    service.settings_changed()
    service.tick()
    assert not tasks and calls == [(URL, TOKEN, 10)]
    saved = (tmp_path / check.external_engine.SNAPSHOT).read_text()
    assert TOKEN not in saved and URL not in saved
    assert not service.home.getProperty(check.BUSY)
    kodi.settings.update(backend_url="https://other.invalid")
    service.settings_changed()
    service.tick()
    assert not tasks  # Do not auto-send the old token to a changed address.
    assert home.check(addon) == ("server", "Test connection")


def test_test_connection_manual_action_and_old_server(check, kodi, service, monkeypatch):
    action = ElementTree.parse(ADDON / "resources/settings.xml").find(".//setting[@id='test_connection']")
    assert action.findtext("data") == "SetProperty(XRay.SettingsAction,test_connection,home)"
    assert action.findtext("dependencies/dependency") == "external"
    assert action.findtext("control/close") == "true"
    kodi.settings.update(engine_mode="external", backend_url=URL, linked_key=TOKEN)
    service.settings_changed()
    calls = []
    def spawn(work, name):
        assert name == "kodi-xray-connection"
        work()
    service._thread = spawn
    monkeypatch.setattr(check, "probe", lambda *args: calls.append(args) or ("connected", None))
    monkeypatch.setattr(check.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(check.MONITOR, "waitForAbort", lambda _delay: service.tick())
    service.home.setProperty("XRay.Service", "true")
    check.run()
    assert kodi.oks == ["Connected"] and len(calls) == 1
    service.tick()
    assert len(calls) == 1
    check.run()
    assert len(calls) == 2 and kodi.oks == ["Connected", "Connected"]
    assert check.external_engine.snapshot(URL)["version"] is None
    assert TOKEN not in str(service.home.props)


def test_late_answer_cannot_win_even_after_switching_back(service, check, kodi, monkeypatch):
    tasks = []
    service._thread = lambda work, name: tasks.append(work)
    monkeypatch.setattr(check, "SETTLE", 0)
    monkeypatch.setattr(check, "probe", lambda *_: ("connected", {"version": 25}))
    kodi.settings.update(engine_mode="external", backend_url=URL, linked_key=TOKEN)
    service.settings_changed()
    service.tick()
    for token in ("different", TOKEN):
        kodi.settings.update(linked_key=token)
        service.settings_changed()
        service.tick()
    assert len(tasks) == 1
    tasks.pop()()
    service.tick()
    assert check.external_engine.snapshot(URL) == {}
    service.tick()
    monkeypatch.setattr(check, "probe", lambda *_: ("token", None))
    tasks.pop()()
    service.tick()
    home = importlib.import_module("resources.lib.home")
    assert home.check(home.xbmcaddon.Addon()) == ("server", "Finish Setup")
    assert not service.home.getProperty(check.BUSY)


def test_multiple_server_versions_preserve_legacy_data(check):
    store = check.external_engine
    a = {"server": store.server_key(URL), "connection": "connected", "version": 23}
    store.write_state(store.SNAPSHOT, a)
    b = "http://other.invalid"
    store.remember(b, {"version": 25, "distribution": "docker"}, checked=True)
    assert store.snapshot(URL) == a
    assert store.snapshot(b)["version"] == 25
    store.forget_status(b)
    assert store.snapshot(b) == {} and store.snapshot(URL) == a


def test_pin_change_requires_explicit_forget(check, tmp_path):
    profiles = importlib.import_module("resources.lib.server_profiles")
    servers = profiles.LinkedServers(tmp_path)
    original = profiles.DeviceKey(TOKEN, "a" * 64)
    replacement = profiles.DeviceKey(SECOND, "b" * 64)
    first = servers.prepare("", url=URL, token=original)
    assert servers.finish(first, ("connected", None))
    change = servers.prepare(servers.revision, url=URL, token=replacement)
    with pytest.raises(profiles.Conflict):
        servers.finish(change, ("connected", None))
    assert profiles.LinkedServers(tmp_path).current()[1].certificate == original.certificate
    servers.forget(servers.revision, first.key)
    again = servers.prepare(servers.revision, url=URL, token=replacement)
    assert servers.finish(again, ("connected", None))
    assert profiles.LinkedServers(tmp_path).current()[1].certificate == replacement.certificate


def test_manual_check_pairs_new_server_only_on_completed_profile(check, kodi, monkeypatch):
    setup = importlib.import_module("resources.lib.first_run")
    hooks = importlib.import_module("resources.lib.setup_hooks")
    profiles = importlib.import_module("resources.lib.setup_profile")
    kodi.settings.update(engine_mode="external", backend_url="server.local:8787", linked_key="")
    calls = []
    monkeypatch.setattr(hooks, "authorize_server", lambda endpoint: calls.append(endpoint) or True)
    monkeypatch.setattr(check.external_engine, "snapshot", lambda *_: {"connection": "connected", "version": 25})
    target = check.credentials(check.xbmcaddon.Addon())
    monkeypatch.setattr(setup, "read_setup_progress", lambda: profiles.Profile(profiles.Stage.IN_PROGRESS))
    assert not check._pair_after_setup(target)
    assert not calls
    monkeypatch.setattr(setup, "read_setup_progress", lambda: profiles.Profile(profiles.Stage.COMPLETE))
    assert check._pair_after_setup(target)
    assert calls == ["https://server.local:8787"]
    assert kodi.oks == ["Connected · External engine 25"]
    kodi.settings["backend_url"] = "another.local:8787"
    assert check._pair_after_setup(target)
    assert len(calls) == 1


def test_linked_switch_needs_current_verified_candidate(check, tmp_path, monkeypatch):
    profiles = importlib.import_module("resources.lib.server_profiles")
    servers = profiles.LinkedServers(tmp_path)
    first = servers.prepare("", url=URL + "/", token=TOKEN)
    monkeypatch.setattr(check, "probe", lambda url, token, _: (
        "connected" if (url, token) == (URL, TOKEN) else "token", None))
    assert TOKEN not in repr(first)
    assert servers.finish(first, first.verify(5))
    old = servers.revision
    other = "https://other.invalid"
    bad = servers.prepare(old, url=other, token="xrd1_" + "C" * 43)
    assert not servers.finish(bad, bad.verify(5))
    assert servers.current() == (URL, TOKEN)
    cancelled = servers.prepare(old, url=other, token=SECOND)
    servers.cancel()
    with pytest.raises(profiles.Conflict):
        servers.finish(cancelled, ("connected", None))
    second = servers.prepare(old, url=other, token=SECOND)
    assert servers.finish(second, ("connected", None))
    assert servers.current() == (other, SECOND)
    with pytest.raises(profiles.Conflict):
        servers.prepare(old, key=first.key)
    servers = profiles.LinkedServers(tmp_path)
    assert len(servers.entries()) == 2 and TOKEN not in repr(servers.entries())
    with pytest.raises(ValueError):
        servers.prepare(servers.revision, key=first.key, url=other)
    stale = servers.prepare(servers.revision, key=first.key)
    switch = servers.prepare(servers.revision, key=first.key)
    with pytest.raises(profiles.Conflict):
        servers.finish(stale, ("connected", None))
    assert servers.finish(switch, switch.verify(5))
    assert profiles.LinkedServers(tmp_path).current() == (URL, TOKEN)


def test_linked_switch_survives_failed_write_and_clear_data(check, tmp_path, monkeypatch):
    profiles = importlib.import_module("resources.lib.server_profiles")
    maintenance = importlib.import_module("resources.lib.maintenance")
    servers = profiles.LinkedServers(tmp_path)
    first = servers.prepare("", url=URL, token=TOKEN)
    servers.finish(first, ("connected", None))
    second = servers.prepare(servers.revision, url="https://new.invalid", token=SECOND)
    def fail(*_):
        raise OSError("disk full")
    with monkeypatch.context() as patch:
        patch.setattr(profiles.os, "replace", fail)
        with pytest.raises(OSError):
            servers.finish(second, ("connected", None))
    assert servers.current() == (URL, TOKEN)
    assert len(list((tmp_path / "trust").iterdir())) == 1
    for action in ("clear_data", "remove_engine"):
        assert not maintenance.perform(action)
    assert profiles.LinkedServers(tmp_path).current() == (URL, TOKEN)
    path = tmp_path / "trust" / "linked.json"
    path.write_text("corrupt")
    with pytest.raises(ValueError):
        profiles.LinkedServers(tmp_path)
    assert path.read_text() == "corrupt"


def test_rename_linked_server_is_atomic_and_survives_reselection(check, tmp_path, monkeypatch):
    profiles = check.server_profiles
    records = profiles.LinkedServers(tmp_path)
    token = profiles.DeviceKey(TOKEN, "a" * 64)
    one = records.prepare("", url=URL, token=token)
    assert records.finish(one, ("connected", None))
    two = records.prepare(records.revision, url="https://other.invalid", token=SECOND)
    assert records.finish(two, ("connected", None))
    revision = records.revision
    stale = profiles.LinkedServers(tmp_path)
    pending = stale.prepare(revision, key=one.key)
    assert records.name(one.key) == records.name("unknown key") == ""
    for invalid in ("", "  ", "x" * 61, "x\0", "\tName", "Name\n", "A\u202eB", "A\u2028B", None):
        with pytest.raises(ValueError):
            records.rename(revision, one.key, invalid)
    assert records.revision == revision

    def fail(*_):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(profiles.os, "replace", fail)
        with pytest.raises(OSError):
            records.rename(revision, one.key, "Living room")
    assert profiles.LinkedServers(tmp_path).name(one.key) == ""
    assert len(list((tmp_path / "trust").iterdir())) == 1

    records.rename(revision, one.key, "  Living room  ")
    assert records.revision != revision
    with pytest.raises(profiles.Conflict):
        stale.rename(revision, one.key, "Stale")
    with pytest.raises(profiles.Conflict):
        stale.finish(pending, ("connected", None))
    records = profiles.LinkedServers(tmp_path)
    assert records.name(one.key) == "Living room"
    assert records.entries() == [(one.key, URL, False), (two.key, two.url, True)]
    assert records.current() == (two.url, SECOND)
    assert records.finish(records.prepare(records.revision, key=one.key), ("connected", None))
    records = profiles.LinkedServers(tmp_path)
    assert records.name(one.key) == "Living room"
    assert records.current() == (URL, TOKEN)
    assert records.current()[1].certificate == token.certificate


def test_home_waits_for_the_current_external_check(service, check, kodi, monkeypatch):
    home = importlib.import_module("resources.lib.home")
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(check, "SETTLE", 0)
    monkeypatch.setattr(check, "probe", lambda *_: ("connected", {"version": 25}))
    def open_settings(_):
        kodi.settings.update(engine_mode="external", backend_url=URL, linked_key=TOKEN)
    monkeypatch.setattr(home.xbmcaddon.Addon, "openSettings", open_settings, raising=False)
    service.home.setProperty("XRay.Service", "true")
    calls = []
    def wait(_):
        calls.append(1)
        if len(calls) == 1:
            service.settings_changed()
        elif len(calls) == 2:
            service.tick()
        else:
            pytest.fail("did not stop waiting for the check")
        return False
    monkeypatch.setattr(home.MONITOR, "waitForAbort", wait)
    service._thread = lambda work, name: work()
    home._open_settings(home.xbmcaddon.Addon())
    assert home._menu_status(True)[2:] == (None, "Connected · External engine 25")
    assert len(calls) == 2


def test_connection_timeout_and_idle_service(check, service, kodi, monkeypatch):
    def timeout(*_):
        raise check.ApiError("synthetic timeout", kind="timeout")
    monkeypatch.setattr(check.XRayApi, "_send", timeout)
    assert check.probe(URL, TOKEN, 2) == ("timeout", None)
    kodi.settings.update(engine_mode="external", backend_url=URL, linked_key=TOKEN)
    monkeypatch.setattr(check.xbmcgui, "Window", lambda *_: service.home)
    check.run()
    assert len(kodi.oks) == 1 and "service" in kodi.oks[0]
    assert not service.home.getProperty(check.REQUEST)


def test_never_fall_back_to_saved_shared_token(check, kodi, tmp_path):
    profiles = check.server_profiles
    kodi.settings.update(engine_mode="external", backend_url=URL, api_token="obsolete")
    addon = check.xbmcaddon.Addon()
    assert profiles.credential_for(addon) == ""
    store = profiles.LinkedServers(tmp_path)
    for target, key in [(URL, "obsolete"), ("http://server.invalid", TOKEN)]:
        with pytest.raises(ValueError):
            store.prepare("", url=target, token=key)
    link = store.prepare("", url=URL, token=TOKEN)
    store.finish(link, ("connected", None))
    assert profiles.credential_for(addon) == TOKEN
    kodi.settings.update(backend_url="https://different.invalid")
    assert not profiles.credential_for(addon)
    xml = ElementTree.parse(ADDON / "resources/settings.xml")
    assert xml.findtext(".//setting[@id='api_token']/level") == "4"
