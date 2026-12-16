"""Native First Setup without Kodi, threads, a server or the public network."""
import importlib
from types import SimpleNamespace

import pytest

from test_setup_profile import kodi, setup, snapshot  # noqa: F401


@pytest.fixture
def native(kodi, setup, snapshot, monkeypatch, tmp_path):
    monkeypatch.setattr(snapshot[0], "getAddonInfo", lambda _self, key: "1.4.0" if key == "version" else "",
                        raising=False)
    wizard = importlib.import_module("resources.lib.first_setup")
    home = importlib.import_module("resources.lib.home")
    window = wizard.xbmcgui.Window(10000)
    monkeypatch.setattr(wizard.xbmcgui, "Window", lambda *_: window)
    monkeypatch.setattr(setup, "internal_usable", lambda _: True)
    monkeypatch.setattr(wizard.engine, "internal_supported", lambda: True)
    monkeypatch.setattr(wizard.engine, "engine_asset", lambda: "xray-archive")
    engine_path = tmp_path / "xray-engine"
    monkeypatch.setattr(wizard.engine, "default_engine_path", lambda: str(engine_path))
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(home, "default_engine_path", lambda: str(engine_path))
    monkeypatch.setattr(wizard.engine, "engine_version_number", lambda *_: 24)
    monkeypatch.setattr(home, "engine_version_number", lambda *_: 24)
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(wizard.http.client, "HTTPSConnection", lambda *a, **k: pytest.fail("Unexpected TMDb request"))
    monkeypatch.setattr(wizard, "_hooks", lambda: None)
    monkeypatch.setattr(wizard, "current_key", lambda: "F7")
    monkeypatch.setattr(wizard.xbmcgui, "ALPHANUM_HIDE_INPUT", 1, raising=False)

    class Row:
        def __init__(self, label, detail):
            self.label = label
            self.detail = detail

        def setArt(self, _art):
            pass

    monkeypatch.setattr(wizard.xbmcgui, "ListItem", Row, raising=False)
    return wizard, home, window, engine_path


def steps(native, monkeypatch, *choices):
    wizard = native[0]
    remaining = iter(choices)
    visits = []

    def select(_self, heading, items, **kwargs):
        match, pick = next(remaining)
        assert heading.endswith(match)
        assert len(items) <= 5 and kwargs["useDetails"]
        visits.append((heading, [(row.label, row.detail) for row in items], kwargs.get("preselect")))
        return pick

    monkeypatch.setattr(wizard.xbmcgui.Dialog, "select", select, raising=False)
    return visits


def installed(native):
    _, _, window, path = native
    path.touch()
    window.setProperty("XRay.Service", "true")
    window.setProperty("XRay.EngineModels", "ok")
    window.setProperty("XRay.EngineIdle", "true")


def test_explicit_home_autostarts_once_and_resumes_saved_step(native, setup, snapshot, monkeypatch):
    wizard, home, _, _ = native
    choices = steps(native, monkeypatch, ("Set up Kodi X-Ray", 0), ("Device check", -1),
                    ("Kodi X-Ray", -1), ("Kodi X-Ray", 0), ("Device check", -1), ("Kodi X-Ray", -1))
    home.show()
    assert setup.read_setup_progress().step == wizard.Step.DEVICE
    home.show()
    assert [rows[0][0] for heading, rows, _ in choices if heading == "Kodi X-Ray"] == ["Finish Setup"] * 3


def test_upgraded_internal_profile_finishes_with_saved_choices_and_real_model_evidence(
        native, setup, snapshot, monkeypatch, tmp_path):
    wizard, home, window, _ = native
    addon, writes, _, store = snapshot
    values = {"frame_source": "file", "shortcut_keys": "colours", "tmdb_token": "fixture-tmdb-token",
              "engine_mode": "internal", "backend_url": "https://preserved.invalid", "panel_style": "faces"}
    store(values, set(values))
    (tmp_path / setup.setup_profile.STATE_FILE).write_text(
        '{"version":1,"stage":"complete","defaults_done":2,"attempted_at":[]}', encoding="utf-8")
    installed(native)
    tested = []
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: tested.append(token) or "ok")
    choices = steps(native, monkeypatch, ("Set up Kodi X-Ray", 0), ("Device check", 0),
                    ("Connect to TMDb", 0), ("Internal engine", 0), ("Internal engine ready", 0),
                    ("Picture source", 2), ("Shortcut labels", 1), ("Ready to use X-Ray", 0), ("Kodi X-Ray", -1))
    home.show()
    assert setup.read_setup_progress().stage == wizard.Stage.COMPLETE
    assert window.getProperty("XRay.SetupChanged") == "true"
    assert tested == ["fixture-tmdb-token"]
    assert all(addon().getSetting(name) == value for name, value in values.items())
    assert not writes
    assert [focus for heading, _, focus in choices if heading.endswith(("Picture source", "Shortcut labels"))] == [2, 1]
    assert choices[-2][1][0] == ("Finish Setup", "X-Ray button · F7")
    assert choices[-1][1][0][0] == "Status"
    assert values["tmdb_token"] not in (tmp_path / setup.setup_profile.STATE_FILE).read_text(encoding="utf-8")


def test_missing_models_prevent_review_completion(native, setup, snapshot, monkeypatch):
    wizard, _, window, _ = native
    _, _, _, store = snapshot
    store({"engine_mode": "internal", "tmdb_token": "kept"}, {"engine_mode", "tmdb_token"})
    installed(native)
    window.setProperty("XRay.EngineModels", "missing")
    setup.apply_defaults()
    profile = setup.setup_progress(step=wizard.Step.REVIEW)
    steps(native, monkeypatch, ("Review", 0), ("Internal engine", -1))
    result = wizard.Wizard().run(profile)
    assert (result.stage, result.step) == (wizard.Stage.IN_PROGRESS, wizard.Step.INSTALL)
    assert window.getProperty("XRay.SetupChanged") == ""


def test_missing_asset_and_low_space_are_handled_before_download(native, monkeypatch, snapshot):
    wizard, _, _, _ = native
    captured = []

    class DisabledRow:
        def __init__(self, rows):
            captured.append(rows)

        def doModal(self):
            self.choice = 0

    monkeypatch.setattr(wizard, "ExternalOnly", DisabledRow)
    monkeypatch.setattr(wizard, "device_check", lambda *a: {"internal": "insufficient_space", "shortfall": 250 << 20})
    assert wizard.Wizard().device(None) == wizard.Step.EXTERNAL
    assert captured[0][1] == ("Internal engine unavailable", "Free up about 250 MB to install the Internal engine.")
    monkeypatch.setattr(wizard, "device_check", lambda *a: {"internal": "unsupported"})
    assert wizard.Wizard().device(None) == wizard.Step.EXTERNAL
    assert [label for label, _ in captured[1]] == [
        "External engine", "Internal engine unavailable", "Previous step"]


def test_internal_download_checks_service_before_connection(native, monkeypatch, snapshot):
    wizard, _, window, path = native
    addon, _, _, _ = snapshot
    addon().setSetting("tmdb_token", "saved-token")
    window.setProperty("XRay.Service", "true")
    window.setProperty("XRay.EngineAttempt", "original")
    controller = importlib.import_module("resources.lib.controller")

    def install(*, force):
        assert not force
        path.touch()
        window.setProperty("XRay.RestartEngine", "true")

    def tick(_seconds):
        window.clearProperty("XRay.RestartEngine")
        window.setProperty("XRay.EngineAttempt", "new")
        window.setProperty("XRay.EngineModels", "ok")
        return False

    monkeypatch.setattr(controller, "install_engine", install)
    monkeypatch.setattr(wizard.engine.MONITOR, "waitForAbort", tick)
    monkeypatch.setattr(wizard, "_tmdb_status", lambda _: "ok")
    monkeypatch.setattr(wizard.xbmcgui, "DialogProgressBG", lambda: SimpleNamespace(
        create=lambda *_: None, close=lambda: None), raising=False)
    steps(native, monkeypatch, ("Internal engine", 0))
    assert wizard.Wizard().install(None) == wizard.Step.CONNECTION


def test_failed_confirm_preserves_prior_grant_and_can_recover(native, monkeypatch, tmp_path):
    wizard = native[0]
    hooks = importlib.import_module("resources.lib.setup_hooks")
    profiles = wizard.server_profiles
    monkeypatch.setattr(hooks, "store", lambda: profiles.LinkedServers(tmp_path))
    url = "https://server.invalid:8787"
    key = profiles.DeviceKey("xrd1_" + "A" * 43, "a" * 64)
    replacement = profiles.DeviceKey("xrd1_" + "B" * 43, "a" * 64)
    records = hooks.store()
    original = records.prepare("", url=url, token=key)
    assert records.finish(original, ("connected", None))
    change = records.prepare(records.revision, url=url, token=replacement)

    def fail(_):
        raise TimeoutError()

    with pytest.raises(TimeoutError):
        hooks.confirm_link(SimpleNamespace(url=url, certificate=key.certificate, confirm=fail), change)
    assert hooks.store().current() == (url, key)
    monkeypatch.setattr(wizard.connection, "probe", lambda *_: ("token", None))
    assert hooks.recover_link(hooks.store(), url) is None
    monkeypatch.setattr(wizard.connection, "probe", lambda *_: ("connected", None))
    assert hooks.recover_link(hooks.store(), url).token == replacement
    assert hooks.store().current() == (url, key)


def test_native_review_recheck_does_not_regress_the_checkpoint(native, setup, snapshot, monkeypatch, tmp_path):
    wizard = native[0]
    hooks = importlib.import_module("resources.lib.setup_hooks")
    addon, _, _, store = snapshot
    url = "https://server.invalid:8787"
    store({"engine_mode": "external", "backend_url": url}, {"engine_mode", "backend_url"})
    setup.apply_defaults()
    review = setup.setup_progress(step=wizard.Step.REVIEW)
    records = wizard.server_profiles.LinkedServers(tmp_path)
    key = wizard.server_profiles.DeviceKey("xrd1_" + "A" * 43, "a" * 64)
    original = records.prepare("", url=url, token=key)
    assert records.finish(original, ("connected", None))
    monkeypatch.setattr(hooks, "store", lambda: wizard.server_profiles.LinkedServers(tmp_path))
    monkeypatch.setattr(wizard.server_profiles, "credential_for", lambda _: key)
    monkeypatch.setattr(wizard.connection, "probe", lambda *_: ("connected", None))
    monkeypatch.setattr(wizard.external_engine, "snapshot", lambda _: {"checked": True, "connection": "connected"})
    monkeypatch.setattr(wizard.external_engine, "remember", lambda *a, **k: None)
    monkeypatch.setattr(wizard, "_hooks", lambda: hooks)
    steps(native, monkeypatch, ("Review", 0))
    assert wizard.Wizard().review(review).stage == wizard.Stage.COMPLETE


@pytest.mark.parametrize("connected", [False, True])
def test_external_requires_hook_and_exact_active_credential(native, setup, snapshot, monkeypatch, connected):
    wizard, _, window, _ = native
    addon, _, _, store = snapshot
    address = "https://server.invalid:8787"
    store({"engine_mode": "external", "backend_url": address},
          {"engine_mode", "backend_url"})
    setup.apply_defaults()
    profile = setup.setup_progress(step=wizard.Step.REVIEW)
    calls = []
    monkeypatch.setattr(wizard, "_hooks", lambda: SimpleNamespace(
        authorize_server=lambda url: calls.append(url) or True))
    monkeypatch.setattr(wizard.external_engine, "snapshot",
                        lambda _: {"checked": True, "connection": "connected", "version": 25})
    monkeypatch.setattr(wizard.server_profiles, "credential_for", lambda _: "fixture-grant" if connected else "")
    choices = [("Review", 0)] + ([] if connected else [("Your servers", -1)])
    steps(native, monkeypatch, *choices)
    result = wizard.Wizard().run(profile)
    assert result.stage == (wizard.Stage.COMPLETE if connected else wizard.Stage.IN_PROGRESS)
    assert calls == ([address] if connected else [])
    assert bool(window.getProperty("XRay.SetupChanged")) == connected
    assert addon().getSetting("backend_url") == address


def test_external_uses_address_without_exposing_saved_secret_or_changing_settings_when_unavailable(
        native, snapshot, monkeypatch, kodi):
    wizard, _, _, _ = native
    addon, writes, _, store = snapshot
    store({"backend_url": "http://user:secret@old.invalid", "engine_mode": "external"}, {"backend_url", "engine_mode"})
    steps(native, monkeypatch, ("Your servers", 0))

    def enter(_dialog, heading, **kwargs):
        assert heading == "Server address"
        assert kwargs["defaultt"] == ""
        return "server.invalid:8787"

    monkeypatch.setattr(wizard.xbmcgui.Dialog, "input", enter, raising=False)
    assert wizard.Wizard().external(None) == wizard.Step.EXTERNAL
    assert "Server Setup is unavailable" in kodi.oks[0]
    assert addon().getSetting("backend_url").endswith("@old.invalid")
    assert not writes
    assert not wizard._address("http://example.invalid")
    assert wizard._address("server.invalid:8787") == "https://server.invalid:8787"


def test_settings_manage_saved_servers(native, setup, snapshot, monkeypatch, tmp_path):
    import runpy
    import sys
    from xml.etree import ElementTree

    from test_service import ADDON

    wizard, _, _, _ = native
    addon, _, _, store = snapshot
    hooks = importlib.import_module("resources.lib.setup_hooks")
    profiles = wizard.server_profiles
    records = profiles.LinkedServers(tmp_path)
    token = profiles.DeviceKey("xrd1_" + "A" * 43, "a" * 64)
    first_url = "https://first.invalid:8787"
    second_url = "https://second.invalid:8787"
    third_url = "https://third.invalid:8787"
    for url in (first_url, second_url, third_url):
        candidate = records.prepare(records.revision, url=url, token=token)
        assert records.finish(candidate, ("connected", None))
    second_key = records.entries()[1][0]
    records.rename(records.revision, second_key, "Spare")
    store({"engine_mode": "external", "backend_url": third_url}, {"engine_mode", "backend_url"})
    setup.apply_defaults()
    setup.setup_progress()
    complete = setup.setup_progress(verified=True)
    assert complete.stage == wizard.Stage.COMPLETE
    monkeypatch.setattr(wizard, "_hooks", lambda: hooks)
    monkeypatch.setattr(hooks, "Link", lambda *_: pytest.fail("Switching a saved server must reuse its grant"))
    monkeypatch.setattr(wizard.connection, "probe", lambda url, secret, _: (
        "connected" if url == second_url and secret == token and secret.certificate == token.certificate
        else "unavailable", None))
    monkeypatch.setattr(wizard.external_engine, "snapshot", lambda _: {"checked": True, "connection": "connected"})
    monkeypatch.setattr(wizard.external_engine, "remember", lambda *args, **kwargs: None)
    visits = steps(native, monkeypatch, ("Your servers", 2), ("Your servers", 1), ("Spare", 1),
                   ("Your servers", 1), ("Living room", 0), ("Your servers", -1))

    def rename(_dialog, heading, **kwargs):
        assert heading == "Server name" and kwargs["defaultt"] == "Spare"
        return "  Living room  "

    monkeypatch.setattr(wizard.xbmcgui.Dialog, "input", rename, raising=False)
    setting = ElementTree.parse(ADDON / "resources/settings.xml").find(".//setting[@id='manage_servers']")
    assert setting.findtext("data") == "SetProperty(XRay.SettingsAction,manage_servers,home)"
    assert setting.findtext("control/close") == "true"
    monkeypatch.setattr(sys, "argv", [str(ADDON / "default.py"), "manage_servers"])
    runpy.run_path(sys.argv[0], run_name="__main__")

    assert visits[0][1][0] == (third_url, "Active")
    assert visits[1][1][1] == ("Spare", second_url)
    assert visits[3][1][1] == ("Living room", second_url)
    assert visits[3][2] == 1
    assert visits[-1][1][1] == ("Living room", second_url + " · Active")
    assert str(token) not in repr(visits)
    assert addon().getSetting("backend_url") == second_url
    assert setup.read_setup_progress() == complete
    records = profiles.LinkedServers(tmp_path)
    assert records.name(second_key) == "Living room"
    assert [(url, active) for _, url, active in records.entries()] == [
        (first_url, False), (second_url, True), (third_url, False)]


def test_phone_completion_rereads_checkpoint_and_single_native_lock(native, setup, monkeypatch, tmp_path):
    wizard, _, window, _ = native
    setup.apply_defaults()
    profile = setup.setup_progress()
    png = tmp_path / "qr.png"
    png.touch()
    phone = wizard.PhoneHandoff("ready", "http://kodi.invalid:8080/xray", str(png))
    monkeypatch.setattr(wizard, "_hooks", lambda: SimpleNamespace(phone_handoff=lambda: phone))
    assert not wizard._phone_image(wizard.PhoneHandoff("ready", "http://user:password@kodi.invalid", str(png)))

    class Browser:
        def __init__(self, shown):
            assert shown == phone

        def choose(self):
            with setup.native_setup_lock() as locked:
                assert not locked
                assert setup.setup_progress(verified=True, expected=profile).stage == wizard.Stage.COMPLETE
            return None

    monkeypatch.setattr(wizard, "PhoneWelcome", Browser)
    with setup.native_setup_lock() as locked:
        assert locked
        assert wizard.Wizard().run(profile).stage == wizard.Stage.COMPLETE
    assert window.getProperty("XRay.SetupChanged") == "true"


def test_qr_uses_kodi_compatible_rgba_and_the_current_endpoint(native, monkeypatch, tmp_path):
    import importlib
    import struct
    from pathlib import Path

    hooks = importlib.import_module("resources.lib.setup_hooks")
    addresses = importlib.import_module("resources.lib.web_address")
    url = "http://192.168.2.9:{}/addons/webinterface.xray/"
    monkeypatch.setattr(hooks.xbmcvfs, "translatePath", lambda *_: str(tmp_path))
    monkeypatch.setattr(hooks.xbmc, "getCondVisibility", lambda *_: True)
    paths = []
    for port in (8080, 8090):
        endpoint = addresses.Endpoint("configured", url.format(port), True)
        monkeypatch.setattr(addresses, "configured_endpoint", lambda _: endpoint)
        handoff = hooks.phone_handoff()
        path = Path(handoff.qr_path)
        assert path.parent == tmp_path / ".setup-profile-qr"
        assert handoff.url == endpoint.url
        assert struct.unpack(">IIBB", path.read_bytes()[16:26]) == (270, 270, 8, 6)
        paths.append(path)
    assert paths[0] != paths[1] and not paths[0].exists() and paths[1].is_file()


def test_set_up_later_dismisses_native_after_phone_advances(native, setup, monkeypatch):
    wizard = native[0]
    setup.apply_defaults()
    profile = setup.setup_progress()
    flow = wizard.Wizard()

    def later(initial):
        setup.setup_progress(step=wizard.Step.TMDB, expected=initial)
        return None

    monkeypatch.setattr(flow, "welcome", later)
    monkeypatch.setattr(flow, "tmdb", lambda *_: pytest.fail("Set up later must dismiss"))
    assert flow.run(profile).step == wizard.Step.TMDB


def test_late_browser_save_cannot_change_completed_setup(native, setup):
    wizard = native[0]
    setup.apply_defaults()
    before = setup.setup_progress()
    done = setup.setup_progress(expected=before, verified=True)
    saved = []
    assert setup.setup_progress(expected=before, step=wizard.Step.TMDB, edit_complete=True,
                                save=lambda: saved.append("old") or True) == done
    assert not saved
    assert setup.setup_progress(expected=done, step=wizard.Step.TMDB, edit_complete=True,
                                save=lambda: saved.append("current") or True) == done
    assert saved == ["current"]


def test_old_native_choice_cannot_overwrite_phone_checkpoint(native, setup, snapshot):
    wizard, _, _, _ = native
    addon, _, _, _ = snapshot
    setup.apply_defaults()
    native_choice = setup.setup_progress(step=wizard.Step.SOURCE)
    updated = setup.setup_progress(step=wizard.Step.REVIEW, expected=native_choice)
    assert setup.setup_progress(step=wizard.Step.SHORTCUTS, expected=native_choice,
                                save=lambda: wizard._set("frame_source", "file")) == updated
    assert addon().getSetting("frame_source") == "auto"


def test_qr_stays_visible_through_intermediate_phone_checkpoints(native, setup, monkeypatch):
    wizard = native[0]
    setup.apply_defaults()
    setup.setup_progress()
    calls = []
    states = iter((wizard.Step.DEVICE, wizard.Step.TMDB, None))

    def phone_tick(_seconds):
        state = next(states)
        calls.append(state)
        if state is None:
            setup.setup_progress(verified=True)
        else:
            setup.setup_progress(step=state)
        return False

    monkeypatch.setattr(wizard.engine.MONITOR, "waitForAbort", phone_tick)
    phone = SimpleNamespace(show=lambda: calls.append("show"), setFocus=lambda _: calls.append("focus"),
                            continue_button=object(), close=lambda: calls.append("close"), dismissed=False, next=None)
    assert wizard.PhoneWelcome.choose(phone) is None
    assert calls == ["show", "focus", wizard.Step.DEVICE, wizard.Step.TMDB, None, "close"]


def test_rejected_saved_tmdb_stays_at_tmdb_and_preserves_the_key(native, snapshot, monkeypatch, kodi):
    wizard = native[0]
    addon, writes, _, store = snapshot
    store({"tmdb_token": "old-key"}, {"tmdb_token"})
    steps(native, monkeypatch, ("Connect to TMDb", 0))
    monkeypatch.setattr(wizard, "_tmdb_status", lambda _: "invalid")
    assert wizard.Wizard().tmdb(None) == wizard.Step.TMDB
    assert addon().getSetting("tmdb_token") == "old-key" and not writes
    assert "old-key" not in kodi.oks[0]


def test_interrupted_preference_write_resumes_at_same_checkpoint(native, setup, snapshot, monkeypatch):
    wizard = native[0]
    addon, _, fault, _ = snapshot
    setup.apply_defaults()
    checkpoint = setup.setup_progress(step=wizard.Step.SOURCE)
    steps(native, monkeypatch, ("Picture source", 2))
    fault["after"] = "frame_source"
    assert wizard.Wizard().source(checkpoint).stage == wizard.Stage.UNKNOWN
    assert setup.read_setup_progress() == checkpoint
    assert addon().getSetting("frame_source") == "file"
    fault["after"] = ""
    steps(native, monkeypatch, ("Picture source", 2))
    assert wizard.Wizard().source(checkpoint).step == wizard.Step.SHORTCUTS


@pytest.mark.parametrize(("token", "path", "headers", "status", "outcome"), [
    ("a" * 32, "/3/configuration?api_key=" + "a" * 32, {}, 200, "ok"),
    ("fixture-bearer", "/3/configuration", {"Authorization": "Bearer fixture-bearer"}, 401, "invalid"),
    ("fixture-bearer", "/3/configuration", {"Authorization": "Bearer fixture-bearer"}, 302, "unavailable"),
])
def test_tmdb_validation_does_not_follow_redirects(native, monkeypatch, token, path, headers, status, outcome):
    wizard = native[0]
    calls = []

    class Request:
        def __init__(self, host, timeout):
            assert host == "api.themoviedb.org" and timeout == 3

        def request(self, method, target, **kwargs):
            calls.append((method, target, kwargs["headers"]))

        def getresponse(self):
            return SimpleNamespace(status=status)

        def close(self):
            pass

    monkeypatch.setattr(wizard.http.client, "HTTPSConnection", Request)
    assert wizard._tmdb_status(token) == outcome
    assert calls == [("GET", path, headers)]


def _staged_grant(native, monkeypatch, tmp_path):
    hooks = importlib.import_module("resources.lib.setup_hooks")
    profiles = native[0].server_profiles
    monkeypatch.setattr(hooks, "store", lambda: profiles.LinkedServers(tmp_path))
    url = "https://server.invalid:8787"
    key = profiles.DeviceKey("xrd1_" + "A" * 43, "a" * 64)
    records = hooks.store()
    assert records.finish(records.prepare("", url=url, token=key), ("connected", None))
    change = records.prepare(records.revision, url=url, token=profiles.DeviceKey("xrd1_" + "B" * 43, "a" * 64))

    def fail(_):
        raise TimeoutError()

    with pytest.raises(TimeoutError):
        hooks.confirm_link(SimpleNamespace(url=url, certificate=key.certificate, confirm=fail), change)
    pending = hooks._staged_path(hooks.store(), url)
    assert pending.is_file()
    return hooks, url, pending


@pytest.mark.parametrize("outcome, kept", [("token", True), ("refused", True), ("connected", True)])
def test_a_probe_never_deletes_the_staged_grant(
        native, monkeypatch, tmp_path, outcome, kept):
    # 1.4.3 (review D-22)
    hooks, url, pending = _staged_grant(native, monkeypatch, tmp_path)
    monkeypatch.setattr(native[0].connection, "probe", lambda *_: (outcome, None))
    if outcome == "refused":
        with pytest.raises(ValueError):
            hooks.recover_link(hooks.store(), url)
    elif outcome == "connected":
        assert hooks.recover_link(hooks.store(), url) is not None
    else:
        assert hooks.recover_link(hooks.store(), url) is None
    assert pending.is_file() == kept


def test_staged_grant_from_an_older_server_list_is_deleted(native, monkeypatch, tmp_path):
    # 1.4.3 (review D-22)
    hooks, url, pending = _staged_grant(native, monkeypatch, tmp_path)
    records = hooks.store()
    records.rename(records.revision, records.entries()[0][0], "Renamed")
    monkeypatch.setattr(native[0].connection, "probe", lambda *_: pytest.fail("stale grant must not be probed"))
    assert hooks.recover_link(hooks.store(), url) is None
    assert not pending.exists()


def test_forget_server_removes_remembered_status_and_staged_grant(native, kodi, monkeypatch, tmp_path):
    # 1.4.3 (review D-22)
    hooks, url, pending = _staged_grant(native, monkeypatch, tmp_path)
    external = hooks.external_engine
    external.remember(url, {"version": 22, "distribution": "docker"}, checked=True)
    assert external.snapshot(url)
    kodi.settings.update({"engine_mode": "external", "backend_url": url})
    records = hooks.store()
    key = records.entries()[0][0]
    with pytest.raises(hooks.server_profiles.Conflict):
        hooks.forget_server(records, "stale", key)
    assert external.snapshot(url) and pending.is_file()
    hooks.forget_server(records, records.revision, key)
    assert hooks.store().entries() == []
    assert external.snapshot(url) == {} and not pending.exists()
    assert kodi.settings["backend_url"] == url and kodi.settings["engine_mode"] == "external"


def test_unclaimable_new_server_names_windows_and_docker(native, monkeypatch, tmp_path):
    # 1.4.3 (review D-26)
    hooks = importlib.import_module("resources.lib.setup_hooks")
    profiles = native[0].server_profiles
    monkeypatch.setattr(hooks, "store", lambda: profiles.LinkedServers(tmp_path))

    class Link:
        def __init__(self, url, *_):
            self.url = url

        def status(self):
            return {"initialized": False, "claimable": False}

    shown = []
    monkeypatch.setattr(hooks, "Link", Link)
    monkeypatch.setattr(hooks.xbmcgui.Dialog, "ok", lambda _self, title, text: shown.append((title, text)),
                        raising=False)
    monkeypatch.setattr(hooks.xbmcgui.Dialog, "input", lambda *_a, **_k: pytest.fail("no password prompt"),
                        raising=False)
    assert hooks.authorize_server("https://server.invalid:8787") is False
    assert shown == [("Server Setup", "Finish setup in Kodi X-Ray Server on Windows, "
                                      "or restart the Docker container to reopen setup.")]

