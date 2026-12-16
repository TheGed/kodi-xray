"""Offline checks for the Kodi profile snapshot and First Setup progress."""
import importlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from test_service import kodi, service  # noqa: F401


@pytest.fixture
def setup(kodi):
    return importlib.import_module("resources.lib.first_run")


@pytest.fixture
def snapshot(setup, monkeypatch, tmp_path):
    """Like Kodi, each instance loads a snapshot and each setSetting writes all its values."""
    schema = {"face_outlines": "false", "info_first": "off", "frame_source": "auto",
              "engine_mode": "internal", "panel_style": "bottom", "style_migrated": "false"}
    path = tmp_path / "settings.xml"
    writes = []
    fault = {"before": "", "after": ""}

    def store(values, explicit):
        root = ElementTree.Element("settings", version="2")
        for name, value in values.items():
            entry = ElementTree.SubElement(root, "setting", id=name)
            entry.text = value
            if name not in explicit and name in schema:
                entry.set("default", "true")
        ElementTree.ElementTree(root).write(path, encoding="utf-8")

    class Addon:
        def __init__(self):
            self.values = schema.copy()
            self.explicit = set()
            if path.exists():
                for entry in ElementTree.parse(path).getroot():
                    name = entry.attrib["id"]
                    if entry.get("default") != "true":
                        self.explicit.add(name)
                        self.values[name] = entry.text or ""

        def getSetting(self, setting):
            return self.values.get(setting, "")

        def setSetting(self, setting, value):
            if fault["before"] == setting:
                raise OSError("interrupted before save")
            self.values[setting] = value
            self.explicit.add(setting)
            store(self.values, self.explicit)
            writes.append((setting, value))
            if fault["after"] == setting:
                raise OSError("interrupted after save")

    monkeypatch.setattr(setup.xbmcaddon, "Addon", Addon)
    monkeypatch.setattr(setup, "internal_usable", lambda _: False)
    return Addon, writes, fault, store


@pytest.mark.parametrize("service_first", [False, True])
def test_fresh_home_and_service_seed_before_migration(setup, snapshot, service_first):
    addon, writes, _, _ = snapshot
    controller = importlib.import_module("resources.lib.controller")

    def migrate():
        current = addon()
        assert current.getSetting("face_outlines") == "true"
        assert current.getSetting("info_first") == "always"
        controller.migrate_settings(current)

    if service_first:
        profile = setup.apply_defaults(service_setup=migrate)
        setup.apply_defaults()
    else:
        profile = setup.apply_defaults()
        setup.apply_defaults(service_setup=migrate)
    assert profile.setup_action == "start"
    assert writes == [("face_outlines", "true"), ("info_first", "always"),
                      ("engine_mode", "external"), ("style_migrated", "true")]
    assert addon().getSetting("frame_source") == "auto"


def test_service_entry_point_classifies_before_migration_and_default_key(setup, snapshot, monkeypatch):
    addon, _, _, _ = snapshot
    controller = importlib.import_module("resources.lib.controller")
    maintenance = importlib.import_module("resources.lib.maintenance")
    seen = []

    def install_key(settings):
        assert settings.getSetting("style_migrated") == "true"
        assert settings.getSetting("face_outlines") == "true"
        assert settings.getSetting("info_first") == "always"
        seen.append("key")

    monkeypatch.setattr(controller, "install_default_key", install_key)
    monkeypatch.setattr(controller, "sync_key_name", lambda: None)
    monkeypatch.setattr(controller, "Controller", lambda: SimpleNamespace(
        start_engine=lambda: seen.append("engine"), sync_file_server=lambda: None))
    monkeypatch.setattr(controller, "XRayMonitor", lambda _: SimpleNamespace(abortRequested=lambda: True))
    monkeypatch.setattr(controller, "XRayPlayer", lambda _: None)
    monkeypatch.setattr(controller, "active_video_player_id", lambda: None)
    monkeypatch.setattr(controller, "_shutdown", lambda _: None)
    monkeypatch.setattr(maintenance, "drop_saved_analyses_once", lambda: None)
    controller.run_service()
    assert seen == ["key", "engine"]
    assert setup.apply_defaults().setup_action == "start"
    assert addon().getSetting("engine_mode") == "external"


@pytest.mark.parametrize("explicit", [False, True])
def test_upgrade_preserves_preferences_and_picture_source_default_flag(setup, snapshot, tmp_path, explicit):
    addon, writes, _, store = snapshot
    values = {"face_outlines": "false", "info_first": "local" if explicit else "off", "frame_source": "file",
              "engine_mode": "external", "panel_style": "faces", "api_token": "synthetic-fixture-only"}
    store(values, set(values) - ({"frame_source"} if explicit else {"face_outlines", "info_first", "frame_source"}))
    profile = setup.apply_defaults()
    assert profile.stage == setup.setup_profile.Stage.PENDING
    assert profile.setup_action == "start"
    assert addon().values == {"style_migrated": "false", **values, "api_token": ""}
    assert writes == [("frame_source", "file"), ("api_token", "")]
    assert values["api_token"] not in (tmp_path / setup.setup_profile.STATE_FILE).read_text(encoding="utf-8")


@pytest.mark.parametrize("evidence", ["settings.xml", ".analyses-dropped-1.0.7.4", "xray.xml", "engine"])
def test_prior_use_evidence_is_conservative(setup, tmp_path, evidence):
    module = setup.setup_profile
    folder = tmp_path / "addon_data"
    folder.mkdir()
    target = (tmp_path if evidence == "xray.xml" else folder) / evidence
    if evidence == "engine":
        target.mkdir()
    else:
        target.write_text("<settings />" if evidence == "settings.xml" else "", encoding="utf-8")
    assert module.read_profile(folder, [tmp_path / "xray.xml"]).stage == module.Stage.UPGRADED


def test_malformed_settings_never_trigger_startup_writes(setup, snapshot, tmp_path):
    path = tmp_path / "settings.xml"
    path.write_text("<settings", encoding="utf-8")
    visited = []
    assert setup.apply_defaults(service_setup=lambda: visited.append(True)) == setup.setup_profile.UNKNOWN
    assert path.read_text(encoding="utf-8") == "<settings"
    assert not visited and not snapshot[1]


@pytest.mark.parametrize("record", ['{', 'null', '{"version":2}', '{"version":1,"stage":"in-progress",'
                                     '"defaults_done":true,"attempted_at":[]}'])
def test_invalid_marker_leaves_profile_untouched(setup, snapshot, tmp_path, record):
    marker = tmp_path / setup.setup_profile.STATE_FILE
    marker.write_text(record, encoding="utf-8")
    assert setup.apply_defaults() == setup.setup_profile.UNKNOWN
    assert record == marker.read_text(encoding="utf-8") and not snapshot[1]


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("setting", ["face_outlines", "info_first"])
def test_interrupted_seeding_retries_without_duplicate_defaults(setup, snapshot, tmp_path, when, setting):
    addon, writes, fault, _ = snapshot
    fault[when] = setting
    assert setup.apply_defaults() == setup.setup_profile.UNKNOWN
    progress = setup.setup_profile.read_profile(tmp_path)
    assert progress.stage == setup.setup_profile.Stage.FRESH and progress.attempted_at
    fault[when] = ""
    assert setup.apply_defaults().setup_action == "start"
    assert addon().getSetting("face_outlines") == "true"
    assert addon().getSetting("info_first") == "always"
    assert writes.count(("face_outlines", "true")) == writes.count(("info_first", "always")) == 1


def test_a_change_after_an_interrupted_write_is_kept(setup, snapshot):
    addon, writes, fault, _ = snapshot
    fault["after"] = "face_outlines"
    assert setup.apply_defaults() == setup.setup_profile.UNKNOWN
    fault["after"] = ""
    addon().setSetting("face_outlines", "false")
    assert setup.apply_defaults().setup_action == "start"
    assert addon().getSetting("face_outlines") == "false"
    assert addon().getSetting("info_first") == "always"
    assert writes.count(("face_outlines", "true")) == 1


def test_in_progress_and_verified_completion_survive_reopen(setup, snapshot, tmp_path):
    addon, _, _, _ = snapshot
    module = setup.setup_profile
    fresh = setup.apply_defaults()
    assert fresh.finish(verified=True) == fresh
    with module.profile_lock(tmp_path):
        module.write_profile(tmp_path, module.read_profile(tmp_path).start())
    resumed = setup.apply_defaults()
    assert resumed.setup_action == "resume"
    assert resumed.finish(verified=False) == resumed
    assert resumed.start() == resumed
    addon().setSetting("face_outlines", "false")
    addon().setSetting("info_first", "off")
    with module.profile_lock(tmp_path):
        module.write_profile(tmp_path, module.read_profile(tmp_path).finish(verified=True))
    finished = setup.apply_defaults()
    assert finished.stage == module.Stage.COMPLETE
    assert finished.setup_action is None
    assert finished.finish(verified=False) == finished
    assert addon().getSetting("face_outlines") == "false"
    assert addon().getSetting("info_first") == "off"


def test_lock_is_shared_and_released_after_process_exit(setup, tmp_path):
    module = setup.setup_profile
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "from setup_profile import profile_lock; "
            "lock = profile_lock(sys.argv[2], timeout=0); lock.__enter__()")
    command = [sys.executable, "-B", "-c", code, str(Path(module.__file__).parent), str(tmp_path)]
    with module.profile_lock(tmp_path):
        blocked = subprocess.run(command, capture_output=True, text=True, timeout=5)
        assert blocked.returncode != 0 and "X-Ray profile lock unavailable" in blocked.stderr
    assert subprocess.run(command, capture_output=True, timeout=5).returncode == 0
    with module.profile_lock(tmp_path, timeout=0):
        assert module.read_profile(tmp_path).stage == module.Stage.FRESH


def test_device_check_separates_platform_install_and_space(setup, monkeypatch, tmp_path):
    addon = setup.xbmcaddon.Addon()
    binary = tmp_path / "test-engine"
    monkeypatch.setattr(setup.engine, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(setup.engine, "internal_supported", lambda: False)
    assert setup.device_check(addon)["internal"] == "unsupported"
    monkeypatch.setattr(setup.engine, "internal_supported", lambda: True)
    monkeypatch.setattr(setup.engine, "engine_asset", lambda: None)
    assert setup.device_check(addon)["internal"] == "unsupported"
    monkeypatch.setattr(setup.engine, "engine_asset", lambda: "engine.tar.gz")
    monkeypatch.setattr(setup.space, "free", lambda _: None)
    assert setup.device_check(addon, 123)["internal"] == "unknown_space"
    need = setup.space.engine_need(123)
    monkeypatch.setattr(setup.space, "free", lambda _: need - 1)
    assert setup.device_check(addon)["internal"] == "unknown_space"
    assert setup.device_check(addon, 123) == {
        "internal": "insufficient_space", "available": need - 1, "needed": need, "shortfall": 1}
    monkeypatch.setattr(setup.space, "free", lambda _: need)
    assert setup.device_check(addon, 123)["internal"] == "download"
    monkeypatch.setattr(setup.space, "free", lambda _: pytest.fail("already installed"))
    binary.touch()
    assert setup.device_check(addon, 123) == {"internal": "installed"}
    addon.setSetting("engine_path", str(tmp_path / "missing"))
    assert setup.device_check(addon)["internal"] == "missing_path"


def test_embedded_lock_fallback_preserves_fresh_classification(setup, tmp_path, monkeypatch):
    module = setup.setup_profile
    with monkeypatch.context() as patch:
        patch.setattr(module, "os", SimpleNamespace(name="posix"))
        patch.setitem(sys.modules, "fcntl", None)
        with module.profile_lock(tmp_path):
            with pytest.raises(OSError, match="profile lock unavailable"):
                with module.profile_lock(tmp_path, timeout=0):
                    pytest.fail("simultaneous writers")
        with module.profile_lock(tmp_path, timeout=0):
            pass
    assert module.read_profile(tmp_path).stage == module.Stage.FRESH


@pytest.mark.parametrize("mode", ["internal", "external"])
def test_hard_reset_requires_new_setup_exactly_once(setup, snapshot, tmp_path, monkeypatch, mode):
    addon, writes, _, store = snapshot
    p = setup.setup_profile
    monkeypatch.setattr(setup, "internal_usable", lambda _: True)
    existing = {"engine_mode": mode, "api_token": "shared-old-fixture", "tmdb_token": "keep-tmdb",
                "face_outlines": "false", "info_first": "off", "frame_source": "screen", "key_name": "F7",
                "panel_style": "faces", "colours": "pine", "backend_url": "https://server.invalid"}
    store(existing, set(existing))
    (tmp_path / p.STATE_FILE).write_text(
        '{"version":1,"stage":"complete","defaults_done":2,"attempted_at":[]}')
    (tmp_path / "trust").mkdir()
    legacy = tmp_path / "trust" / "manual.json"
    legacy.write_text("old-fixture")
    stale = tmp_path / "external-engine.json"
    stale.write_text('{"connection":"connected"}')
    assert setup.apply_defaults().setup_action == "start"
    assert not legacy.exists() and not stale.exists()
    assert addon().getSetting("api_token") == ""
    for k, value in existing.items():
        if k != "api_token":
            assert addon().getSetting(k) == value
    assert setup.setup_progress(verified=True).stage == p.Stage.PENDING
    assert setup.setup_progress().setup_action == "resume"
    assert setup.apply_defaults().setup_action == "resume"
    assert setup.setup_progress(verified=False).setup_action == "resume"
    assert setup.setup_progress(verified=True).stage == p.Stage.COMPLETE
    stale.write_text("new status")
    assert setup.apply_defaults().stage == p.Stage.COMPLETE
    assert stale.read_text() == "new status" and writes == [("api_token", "")]


def test_failed_legacy_clear_never_unlocks_setup(setup, snapshot, tmp_path):
    _, _, fault, store = snapshot
    store({"api_token": "old"}, {"api_token"})
    fault["before"] = "api_token"
    assert setup.apply_defaults() == setup.setup_profile.UNKNOWN
    assert setup.setup_progress(verified=True) == setup.setup_profile.UNKNOWN
    fault["before"] = ""
    assert setup.apply_defaults().setup_action == "start"


def test_setup_gate_does_not_pause_or_send_until_verified(setup, service, snapshot, monkeypatch):
    setup.apply_defaults()
    service.setup_required = True
    service.playback_started()
    service.pause(manual=True)
    commands = []
    controller = importlib.import_module("resources.lib.controller")
    monkeypatch.setattr(controller.xbmc, "executebuiltin", commands.append)
    service.manual_trigger()
    assert commands == ["RunScript(script.kodi.xray,setup)"]
    service.session_start()
    assert not service._can_send() and not service._playing and service.due_at is None
    service.home.setProperty("XRay.SetupChanged", "true")
    service.tick()
    assert service.setup_required
    setup.setup_progress()
    setup.setup_progress(verified=True)
    service.home.setProperty("XRay.SetupChanged", "true")
    service.tick()
    assert not service.setup_required
