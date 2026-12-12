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



def _android(keymap, on):
    keymap.xbmc.getCondVisibility = lambda cond: on and cond == "System.Platform.Android"


def _xml(keymap, *pairs):
    body = "".join("    <{0}>\n      <{1}>{2}</{1}>\n    </{0}>\n".format(sec, tag, keymap.ACTION) for sec, tag in pairs)
    return "<keymap>\n  <global>\n" + body + "  </global>\n</keymap>\n"


def test_default_keymap_is_as_before_and_android_twin_is_separate(keymap):
    keymap.xbmc.executebuiltin = lambda *_: None
    _android(keymap, True)
    keymap.write_keymap("keyboard", "<f4>", "</f4>", also=[("remote", "<blue>", "</blue>")])
    text = open(keymap.keymap_path(), encoding="utf-8").read()
    assert text.count(keymap.ACTION) == 2 and "<keyboard>\n      <blue>" not in text
    twin = open(keymap.android_keymap_path(), encoding="utf-8").read()
    assert "<keyboard>\n      <blue>" + keymap.ACTION in twin


def test_no_android_twin_elsewhere(keymap):
    keymap.xbmc.executebuiltin = lambda *_: None
    _android(keymap, False)
    keymap.write_keymap("keyboard", "<f4>", "</f4>", also=[("remote", "<blue>", "</blue>")])
    assert not os.path.exists(keymap.android_keymap_path())


@pytest.mark.parametrize("broken", [
    [("remote", "blue"), ("keyboard", "blue")],                     # 1.0.6: F4 dropped
    [("keyboard", "f4"), ("remote", "blue"), ("keyboard", "blue")],  # 1.0.6.1
])
def test_keymaps_changed_by_1_0_6_go_back_to_f4_and_blue(keymap, broken):
    calls = []
    keymap.xbmc.executebuiltin = calls.append
    _android(keymap, False)
    open(keymap.keymap_path(), "w", encoding="utf-8").write(_xml(keymap, *broken))
    assert keymap.repair_keymap()
    text = open(keymap.keymap_path(), encoding="utf-8").read()
    assert keymap.read_mappings(text) == [("keyboard", "<f4>", "</f4>"), ("remote", "<blue>", "</blue>")]
    assert keymap.current_key() == "F4" and calls == ["Action(reloadkeymaps)"]
    assert not keymap.repair_keymap()  # once only


@pytest.mark.parametrize("chosen", [
    [("keyboard", "f7")], [("remote", "red")], [("keyboard", "f4"), ("remote", "blue")]])
def test_a_chosen_key_is_never_rewritten(keymap, chosen):
    calls = []
    keymap.xbmc.executebuiltin = calls.append
    _android(keymap, False)
    text = _xml(keymap, *chosen)
    open(keymap.keymap_path(), "w", encoding="utf-8").write(text)
    assert not keymap.repair_keymap()
    assert open(keymap.keymap_path(), encoding="utf-8").read() == text and calls == []
