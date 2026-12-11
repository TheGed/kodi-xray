import importlib.util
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
