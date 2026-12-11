"""Render every panel style with Kodi stubs and check that no two texts overlap,
nothing is cut and the remote can reach every card (no Kodi needed)."""
import importlib
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

ADDON = Path(__file__).parents[1] / "script.kodi.xray"
FONT = os.environ.get("XRAY_TEST_FONT")  # optional NotoSans-Regular.ttf for exact widths


class Control:
    def __init__(self, x, y, w, h, *args, **kwargs):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.text = args[0] if args and isinstance(args[0], str) and not args[0].endswith(".png") else None
        self.font = kwargs.get("font")

    def setColorDiffuse(self, *_):
        pass

    def setPosition(self, x, y):
        self.x, self.y = x, y

    def setWidth(self, w):
        self.w = w

    def setHeight(self, h):
        self.h = h


class Label(Control):
    pass


class Image(Control):
    pass


class Window:
    def __init__(self, *_):
        self.controls = []

    def addControl(self, control):
        self.controls.append(control)

    def removeControls(self, controls):
        for control in controls:
            self.controls.remove(control)


@pytest.fixture
def overlay(monkeypatch):
    xbmc = ModuleType("xbmc")
    xbmc.log = lambda *a, **k: None
    xbmc.LOGDEBUG = xbmc.LOGWARNING = xbmc.LOGINFO = 0
    xbmc.getCondVisibility = lambda *_: False
    xbmc.getInfoLabel = lambda *_: ""
    xbmc.executeJSONRPC = lambda *_: "{}"
    xbmc.sleep = lambda *_: None
    xbmcgui = ModuleType("xbmcgui")
    xbmcgui.ControlLabel, xbmcgui.ControlImage, xbmcgui.Window = Label, Image, Window
    xbmcgui.WindowDialog = object
    xbmcaddon = ModuleType("xbmcaddon")

    class Addon:
        def getAddonInfo(self, _):
            return str(ADDON)

        def setSetting(self, *_):
            pass

    xbmcaddon.Addon = Addon
    xbmcvfs = ModuleType("xbmcvfs")
    xbmcvfs.translatePath = lambda p: FONT if FONT and p.endswith("NotoSans-Regular.ttf") else p
    for name, module in (("xbmc", xbmc), ("xbmcgui", xbmcgui), ("xbmcaddon", xbmcaddon), ("xbmcvfs", xbmcvfs)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.syspath_prepend(str(ADDON))
    for name in [n for n in sys.modules if n.startswith("resources")]:
        monkeypatch.delitem(sys.modules, name)
    module = importlib.import_module("resources.lib.overlay")
    module.gui_size = lambda: (1920, 1080)
    module.view_mode = lambda: {}
    module.OverlayWindow._font_file = None
    return module


def person(name, role, x, y, similarity=0.42, accepted=True):
    return {"actor": {"id": "tmdb:1", "name": name}, "roles": [role], "similarity": similarity,
            "top2_margin": 0.15, "accepted": accepted, "portrait": "p.jpg",
            "bbox": {"x": x, "y": y, "w": 0.12, "h": 0.27}}


RESULT = {
    "source": "screen", "unknown_faces": 1,
    "people": [person("Steve Martin", "Charles-Haden Savage", 0.19, 0.21),
               person("Selena Gomez", "Mabel Mora", 0.59, 0.23, 0.31, False)],
    "crew": [{"id": "tmdb:2", "name": "Cherien Dabis", "job": "Director", "image": "c.jpg"},
             {"id": "tmdb:3", "name": "Ben Philippe", "job": "Writer"},
             {"id": "tmdb:4", "name": "Jake Schnesel", "job": "Writer"}],
}


def render(overlay, style, score="percentage"):
    window = overlay.OverlayWindow()
    settings = {"panel_style": style, "match_score": score, "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": True, "person_page": "pov", "key_name": "F5"}
    window.configure(dict(RESULT), None, settings)
    return window


def labels(window):
    return [c for c in window.window.controls if isinstance(c, Label) and c.text]


def overlaps(a, b):
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


@pytest.mark.parametrize("style", ["bottom", "compact", "faces"])
@pytest.mark.parametrize("score", ["percentage", "statistics", "hidden"])
def test_texts_never_overlap_or_get_cut(overlay, style, score):
    window = render(overlay, style, score)
    assert window.style == style
    texts = labels(window)
    for i, a in enumerate(texts):
        width = window._text_width(a.text, a.font)
        assert width <= a.w + 2, "cut: {!r} ({:.0f} > {})".format(a.text, width, a.w)
        for b in texts[i + 1:]:
            assert not overlaps(a, b), "{!r} overlaps {!r}".format(a.text, b.text)


@pytest.mark.parametrize("style", ["bottom", "compact", "faces"])
def test_every_card_reachable_and_up_down_follow_the_screen(overlay, style):
    window = render(overlay, style)
    seen, todo = set(), [window.selected]
    while todo:  # every state reachable with the four arrows
        state = todo.pop()
        if state in seen:
            continue
        seen.add(state)
        for move in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            window._select(state)
            window._move(*move)
            todo.append(window.selected)
    assert seen == set(range(len(window.selectables)))
    for index, entry in enumerate(window.selectables):
        window._select(index)
        window._move(0, -1)
        assert window.selectables[window.selected]["y"] <= entry["y"]


def test_style_and_score_buttons_switch(overlay):
    window = render(overlay, "bottom")
    window._cycle_style()
    assert window.style == "compact"
    window._cycle_style()
    assert window.style == "faces"
    window._cycle_score()
    assert window.settings["match_score"] == "statistics"
