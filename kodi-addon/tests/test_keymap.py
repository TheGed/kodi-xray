import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def keymap(monkeypatch, tmp_path):
    for name in ("xbmc", "xbmcgui", "xbmcvfs"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    sys.modules["xbmcgui"].WindowDialog = object
    path = Path(__file__).parents[1] / "script.kodi.xray" / "resources" / "lib" / "keymap.py"
    spec = importlib.util.spec_from_file_location("xray_addon_keymap", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.keymap_path = lambda: str(tmp_path / "xray.xml")
    return module


@pytest.mark.parametrize(
    "code, expected",
    [(0xF094, ("f5", "F5")), (0xF090, ("f1", "F1")), (0xF09B, ("f12", "F12")),
     (0xF041, ("a", "A")), (0xF035, ("five", "5")), (0xF020, (None, None)), (0x2F094, (None, None))],
)
def test_key_name(keymap, code, expected):
    assert keymap.key_name(code) == expected


@pytest.mark.parametrize(
    "section, open_tag, close_tag, expected",
    [("keyboard", '<key id="61588">', "</key>", "F5"), ("keyboard", "<f5>", "</f5>", "F5"),
     ("remote", "<red>", "</red>", "Remote red button"), ("keyboard", "<five>", "</five>", "5")],
)
def test_current_key(keymap, section, open_tag, close_tag, expected):
    with open(keymap.keymap_path(), "w", encoding="utf-8") as handle:
        handle.write(keymap.keymap_xml(section, open_tag, close_tag))
    assert keymap.current_key() == expected


def test_remote_colour_gets_its_android_keyboard_twin(keymap):
    """Kodi on Android sends a remote's colour buttons as keyboard keys."""
    keymap.xbmc.executebuiltin = lambda *_: None
    keymap.write_keymap("keyboard", "<f4>", "</f4>", also=[("remote", "<blue>", "</blue>")])
    text = open(keymap.keymap_path(), encoding="utf-8").read()
    assert "<keyboard>\n      <blue>" + keymap.ACTION in text
    assert "<remote>\n      <blue>" + keymap.ACTION in text
    assert "<keyboard>\n      <f4>" + keymap.ACTION in text


def test_old_remote_only_keymap_is_upgraded_once(keymap):
    calls = []
    keymap.xbmc.executebuiltin = calls.append
    old = ("<keymap>\n  <global>\n    <remote>\n      <blue>" + keymap.ACTION + "</blue>\n    </remote>\n"
           "  </global>\n</keymap>\n")
    open(keymap.keymap_path(), "w", encoding="utf-8").write(old)
    keymap.add_android_colour()
    text = open(keymap.keymap_path(), encoding="utf-8").read()
    assert "<keyboard>\n      <blue>" + keymap.ACTION in text and len(calls) == 1
    keymap.add_android_colour()
    assert len(calls) == 1  # already there: nothing written again


def test_panel_keymap_only_while_the_panel_is_open(keymap):
    calls = []
    keymap.xbmc.executebuiltin = calls.append
    keymap.set_panel_keys(True)
    text = open(keymap.panel_keymap_path(), encoding="utf-8").read()
    for tag in ("red", "green", "yellow", "blue"):
        assert "<{0}>{1}</{0}>".format(tag, tag.capitalize()) in text
    assert text.count("<red>Red</red>") == 2  # keyboard (Android) and remote (CEC, IR)
    keymap.set_panel_keys(False)
    assert not os.path.exists(keymap.panel_keymap_path())
    keymap.set_panel_keys(False)  # nothing left: no reload
    assert calls == ["Action(reloadkeymaps)"] * 2


def test_upgrade_keeps_f4_and_every_other_mapping(keymap):
    """1.0.6 rewrote F4 + remote blue as blue alone: F4 must stay (and come back)."""
    keymap.xbmc.executebuiltin = lambda *_: None
    keymap.write_keymap("keyboard", "<f4>", "</f4>", also=[("remote", "<blue>", "</blue>")])
    path = keymap.keymap_path()
    # as written before 1.0.6: F4 and the remote's blue only
    old = ("<keymap>\n  <global>\n    <keyboard>\n      <f4>" + keymap.ACTION + "</f4>\n    </keyboard>\n"
           "    <remote>\n      <blue>" + keymap.ACTION + "</blue>\n    </remote>\n  </global>\n</keymap>\n")
    open(path, "w", encoding="utf-8").write(old)
    keymap.add_android_colour()
    text = open(path, encoding="utf-8").read()
    assert "<f4>" + keymap.ACTION in text and "<keyboard>\n      <blue>" + keymap.ACTION in text
    assert "<remote>\n      <blue>" + keymap.ACTION in text


def test_keymap_broken_by_1_0_6_gets_f4_back(keymap):
    keymap.xbmc.executebuiltin = lambda *_: None
    broken = ("<keymap>\n  <global>\n    <remote>\n      <blue>" + keymap.ACTION + "</blue>\n    </remote>\n"
              "    <keyboard>\n      <blue>" + keymap.ACTION + "</blue>\n    </keyboard>\n  </global>\n</keymap>\n")
    open(keymap.keymap_path(), "w", encoding="utf-8").write(broken)
    keymap.add_android_colour()
    text = open(keymap.keymap_path(), encoding="utf-8").read()
    assert "<f4>" + keymap.ACTION in text and text.count(keymap.ACTION) == 3
    assert keymap.current_key() == "F4"


def test_chosen_key_is_never_touched(keymap):
    calls = []
    keymap.xbmc.executebuiltin = calls.append
    keymap.write_keymap("keyboard", "<f7>", "</f7>")
    calls.clear()
    keymap.add_android_colour()
    assert calls == [] and "<f7>" in open(keymap.keymap_path(), encoding="utf-8").read()
