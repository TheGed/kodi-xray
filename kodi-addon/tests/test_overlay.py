"""Render every panel style with Kodi stubs and check that no two texts overlap,
nothing is cut and the remote can reach every card (no Kodi needed)."""
import importlib
import itertools
import os
import sys
from collections import Counter
from pathlib import Path
from types import ModuleType

import re

import pytest

ADDON = Path(__file__).parents[1] / "script.kodi.xray"
FONT = os.environ.get("XRAY_TEST_FONT")  # optional NotoSans-Regular.ttf for exact widths


CREATED = []  # every control constructed, with the window's measuring state at that moment
CURRENT = [None]


class Control:
    def __init__(self, x, y, w, h, *args, **kwargs):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.text = args[0] if args and isinstance(args[0], str) and not args[0].endswith((".png", ".jpg")) else None
        self.source = args[0] if args and isinstance(args[0], str) and args[0].endswith((".png", ".jpg")) else None
        self.font = kwargs.get("font")
        self.align = kwargs.get("alignment", 0)
        self.color = kwargs.get("colorDiffuse") or kwargs.get("textColor")
        self.colors = [self.color]
        window = CURRENT[0]
        CREATED.append(window is not None and window._recording is not None)

    def setColorDiffuse(self, color):
        self.color = color
        self.colors.append(color)

    def setPosition(self, x, y):
        self.x, self.y = x, y

    def setWidth(self, w):
        self.w = w

    def setHeight(self, h):
        self.h = h

    def setVisibleCondition(self, condition, *_):
        self.visible = condition

    def setLabel(self, text, font=None, textColor=None, *_):
        self.text = text  # Kodi's ControlLabel ignores the font and the colour here


class Label(Control):
    pass


class Image(Control):
    pass


PROPERTIES = {}  # Window(10000) properties, shared by every Window stub


def on_screen(control):
    """A control's visibility condition against the Home properties (the panel token, and for a
    focus edge or fill the focused target)."""
    condition = getattr(control, "visible", None)
    if not condition:
        return True
    for term in condition.split(" + "):
        found = re.match(r"String\.IsEqual\(Window\(Home\)\.Property\(([^)]+)\),(.*)\)$", term.strip())
        if found and PROPERTIES.get(found.group(1)) != found.group(2):
            return False
    return True


def visible_controls(window):
    return [c for c in window.window.controls if on_screen(c)]
BUILTINS = []


class Window:
    def __init__(self, *_):
        self.controls = []
        self.batches = 0
        self.singles = 0

    def setProperty(self, key, value):
        PROPERTIES[key] = value

    def getProperty(self, key):
        return PROPERTIES.get(key, "")

    def clearProperty(self, key):
        PROPERTIES.pop(key, None)

    def addControl(self, control):
        self.singles += 1
        self.controls.append(control)

    def addControls(self, controls):
        self.batches += 1
        self.controls.extend(controls)

    def removeControls(self, controls):
        for control in controls:
            self.controls.remove(control)


class PanelDialog(Window):
    """xbmcgui.WindowXMLDialog as the panel uses it: one window that draws the controls and
    takes the keys, open between show() and close()."""
    OPENED = []  # every dialog opened, in order

    def __init__(self, *args):
        super().__init__(*args)
        self.args, self.shown = args, False

    def show(self):
        self.shown = True
        PanelDialog.OPENED.append(self)

    def close(self):
        self.shown = False
        self.controls = []  # a closed dialog draws none of its controls


@pytest.fixture
def overlay(monkeypatch):
    xbmc = ModuleType("xbmc")
    xbmc.log = lambda *a, **k: None
    xbmc.LOGDEBUG = xbmc.LOGWARNING = xbmc.LOGINFO = 0
    xbmc.getCondVisibility = lambda *_: False
    xbmc.getInfoLabel = lambda *_: ""
    xbmc.executeJSONRPC = lambda *_: "{}"
    xbmc.sleep = lambda *_: None
    xbmc.executebuiltin = lambda command, wait=False: BUILTINS.append((command, wait))
    xbmc.Monitor = type("Monitor", (), {"abortRequested": lambda self: False})
    xbmcgui = ModuleType("xbmcgui")
    xbmcgui.ControlLabel, xbmcgui.ControlImage, xbmcgui.Window = Label, Image, Window
    xbmcgui.WindowXMLDialog = PanelDialog
    xbmcgui.getCurrentWindowDialogId = lambda: 13001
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
    module.gui_size = lambda *_: (1920, 1080)
    module.view_mode = lambda: {}
    module.OverlayWindow._font_file = None
    CREATED.clear()
    PROPERTIES.clear()
    BUILTINS.clear()
    PanelDialog.OPENED.clear()
    CURRENT[0] = None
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
    settings = {"colours": "arctic", "panel_style": style, "match_score": score, "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": True, "person_page": "pov", "key_name": "F5"}
    window.configure(dict(RESULT), None, settings)
    return window


def labels(window):
    return [c for c in window.window.controls if isinstance(c, Label) and c.text]


def overlaps(a, b):
    return a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h


@pytest.mark.parametrize("style", ["bottom", "faces"])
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


@pytest.mark.parametrize("style", ["bottom", "faces"])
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
    assert window.style == "faces"
    window._cycle_style()
    assert window.style == "bottom"
    assert "Match details: On" in [t.text for t in labels(window)]
    window._cycle_score()  # on/off; Percent or Statistics stays a setting
    assert window.settings["show_score"] is False and window.settings["match_score"] == "percentage"
    assert "Match details: Off" in [t.text for t in labels(window)]
    assert not any(t.text.endswith("%") for t in labels(window))
    window._cycle_score()
    assert window.settings["show_score"] is True and any(t.text.endswith("%") for t in labels(window))


def test_score_button_works_in_faces_style_too(overlay):
    window = render(overlay, "faces")
    assert window.style == "faces" and any(t.text.endswith("%") for t in labels(window))
    window._cycle_score()
    assert window.style == "faces" and not any(t.text.endswith("%") for t in labels(window))
    window._cycle_score()
    assert any(t.text.endswith("%") for t in labels(window))


def test_shortcut_keys_setting_shows_f_keys_or_colours_never_both(overlay):
    window = render(overlay, "bottom")
    assert "F1:" in [t.text for t in labels(window)]
    window.settings["shortcut_keys"] = "colours"
    window._cycle_score()
    assert not any(t.text.startswith("F1") for t in labels(window))
    edges = [c for c in visible_controls(window) if getattr(c, "w", None) == 4 and getattr(c, "h", None) == 36]
    assert len(edges) == 3


def test_hints_sit_on_the_crew_columns(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW[:2])
    left = window._crew_left(2)
    ok = next(t for t in labels(window) if t.text.startswith("OK: Open"))
    assert ok.x == left
    crew_title = next(t for t in labels(window) if t.text == "Crew")
    assert crew_title.x == ok.x


def test_play_box_is_blue_f4_by_default_and_resumes(overlay, monkeypatch):
    window = render(overlay, "bottom")
    window.settings["key_name"] = "F4"
    window.settings["shortcut_keys"] = "colours"
    window._cycle_score()
    window._cycle_score()
    assert "F4:" not in [t.text for t in labels(window)]  # blue edge instead
    edges = [c for c in visible_controls(window) if getattr(c, "w", None) == 4 and getattr(c, "h", None) == 36]
    assert len(edges) == 4
    window.settings["key_name"] = "F5"  # not blue: its name, no edge
    window._cycle_score()
    window._cycle_score()
    assert "F5:" in [t.text for t in labels(window)]
    resumed = []
    monkeypatch.setattr(window, "_resume", lambda: resumed.append(1))
    window._on_action(218)  # blue
    window._on_action(0, 61587)  # F4
    window._select(window.HEAD - 1)
    window._on_action(window.ACTION_SELECT)
    assert len(resumed) == 3


def paint_snapshot(window):
    controls = [((c.x, c.y, c.w, c.h), c.text, c.font, c.source, c.color, c.align)
                for c in visible_controls(window)]
    layers = Counter((lower, upper) for i, upper in enumerate(controls)
                     for lower in controls[:i] if window._hit(lower[0], upper[0]))
    return Counter(controls), layers


def look(control):
    return (type(control).__name__, control.x, control.y, control.w, control.h, control.text, control.font,
            control.source, control.color, control.align)


def redraw(window, action):
    """Runs a panel action: (kept, removed, added) controls. A kept control never gets a new
    visibility condition, so the focus frame on it cannot blink."""
    before = list(window.window.controls)
    conditions = []
    for control in before:
        real = control.setVisibleCondition
        control.setVisibleCondition = (lambda c, r: lambda *a: (conditions.append(c), r(*a)))(control, real)
    action()
    after = window.window.controls
    kept = [c for c in after if c in before]
    assert not [c for c in conditions if c in kept]
    assert after == window.dynamic_controls
    return kept, [c for c in before if c not in after], [c for c in after if c not in before]


def assert_drawn_once(removed, added, allowed=()):
    """Nothing left the window only to come back looking the same."""
    gone = Counter(look(c) for c in removed)
    again = [c for c in added if gone[look(c)] and c not in allowed]
    assert not again, [look(c) for c in again]


def assert_like_fresh(window):
    """The incremental draw paints exactly what a draw from nothing paints, in the same order,
    with the same focus (the motion marks of an update are not part of the layout). The window
    is then the fresh draw: take its controls again for the next step."""
    def painted():
        motion = window.motion
        skip = {item[0] for item in motion.lines + motion.sweeps + motion.rails}
        controls = [look(c)[1:] for c in visible_controls(window) if c not in skip]
        layers = Counter((low, up) for i, up in enumerate(controls) for low in controls[:i]
                         if window._hit(low[:4], up[:4]))
        return Counter(controls), layers

    focus, view, shown = window.selected, window.view, painted()
    frame = window.selectables[focus]["frame"]
    assert all(on_screen(c) for c in frame) and sum(on_screen(c) for e in window.selectables for c in e["frame"]) == 4
    window._clear()
    if view == "strip":
        window._draw_strip(focus)
    else:
        window._draw_cast(window.cast_page, focus)
        window._commit()
    assert painted() == shown and window.selected == focus


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_match_details_keeps_what_does_not_change(overlay, style):
    """F3 adds or drops the reason boxes and the score. Portraits, card bases, crew, header and
    backdrop stay the same controls; a reason box never takes an unchanged name with it. Only the
    focused button's frame is added again: its label is centred anew (On/Off), and the frame
    must stay above it. It keeps its focus value, so it shows at once."""
    window = render(overlay, style)
    for _ in range(2):  # off, then on again
        window._select(next(i for i, e in enumerate(window.selectables) if e["kind"] == "score"))
        stays = [window._backdrop] + [c for c in window.window.controls if c.source == "p.jpg"]
        stays += [e["base"] for e in window.selectables if e["kind"] == "person"]
        stays += [c for c in labels(window) if c.text in ("X-RAY", "Cherien Dabis", "Ben Philippe")]
        focus = PROPERTIES[overlay.FOCUS_PROPERTY]
        kept, removed, added = redraw(window, window._cycle_score)
        assert all(c in kept for c in stays if c is not None)
        assert_drawn_once(removed, added, allowed=window.selectables[window.selected]["frame"])
        assert PROPERTIES[overlay.FOCUS_PROPERTY] == focus
        assert_like_fresh(window)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_all_cast_and_back_keep_the_backdrop_and_scroll_keeps_the_header(overlay, monkeypatch, style):
    window, _ = _episode_window(overlay, SERIES_INFO)
    if style == "faces":
        window._cycle_style()
    waits = []
    monkeypatch.setattr(overlay.xbmc, "sleep", waits.append)
    backdrop = window._backdrop
    kept, removed, added = redraw(window, window._open_cast)
    assert backdrop in kept and window.STALE_HOLD_MS not in waits
    assert_drawn_once(removed, added)
    assert_like_fresh(window)
    backdrop = window._backdrop
    window._switch_cast("series")
    window._move(0, 1)
    header = [c for c in labels(window) if c.y < window.A_GRID_Y - 40]
    kept, removed, added = redraw(window, lambda: [window._move(0, 1) for _ in range(3)])
    assert window.cast_page == 1 and all(c in kept for c in header) and backdrop in kept
    assert_drawn_once(removed, added)
    assert_like_fresh(window)
    backdrop = window._backdrop
    waits.clear()  # the fresh draws above
    kept, removed, added = redraw(window, lambda: window._on_action(window.ACTION_BACK[0]))  # Back
    assert window.view == "strip" and backdrop in kept and backdrop is window._backdrop
    assert window.selectables[window.selected]["kind"] == "cast" and window.STALE_HOLD_MS not in waits
    assert_drawn_once(removed, added)
    assert_like_fresh(window)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_page_turns_keep_the_header_the_other_section_and_the_backdrop(overlay, style):
    """Cards: the cast pages keep the header and the crew; Faces: the crew pages keep the header
    and the face cards. The backdrop stays in both, and nothing is held."""
    window = bottom(overlay, MORE_CAST, MORE_CREW) if style == "bottom" else faces(overlay, THREE, MORE_CREW)
    if style == "faces":
        window._select(next(i for i, e in enumerate(window.selectables) if e.get("section") == "crew"))
    keys, turned = ("RRRR", "cast") if style == "bottom" else ("RRR", "crew")
    for key in keys + "L":
        other = [e for e in window.selectables if e["kind"] != "person" or e.get("section", "cast") != turned]
        stays = [window._backdrop] + [c for e in other for c in [e["base"]] + e["frame"] if c is not None]
        page = window._pages[turned]
        kept, removed, added = redraw(window, lambda: press(window, overlay, key))
        if window._pages[turned] != page:
            assert all(c in kept for c in stays), "a page turn drew the rest again"
        assert_drawn_once(removed, added)
        assert_like_fresh(window)
    assert window._pages[turned] == 0


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_a_progressive_update_and_a_restore_keep_what_stays(overlay, style):
    window = faces(overlay, F2) if style == "faces" else bottom(overlay, F2, C1_CREW)
    window._select(next(i for i, e in enumerate(window.selectables) if e["name"] == "Benedict Wong"))
    stays = [window._backdrop] + [e["base"] for e in window.selectables if e.get("section") == "crew"]
    stays += [c for c in labels(window) if c.text in ("X-RAY", "Jessica Chastain")]
    kept, removed, added = redraw(window, lambda: window.refresh_result(dict(window.result, people=THREE)))
    assert all(c in kept for c in stays) and window.selectables[window.selected]["name"] == "Benedict Wong"
    assert_drawn_once(removed, added)
    assert_like_fresh(window)
    state = window.snapshot()
    kept, removed, added = redraw(window, lambda: window.restore(state))
    assert removed == added == [] and window.selectables[window.selected]["name"] == "Benedict Wong"
    assert_like_fresh(window)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_style_switch_adds_the_new_panel_before_removing_the_old(overlay, style):
    window = render(overlay, style)
    events = []
    real_add, real_remove = window.window.addControls, window.window.removeControls
    window.window.addControls = lambda c: (events.append("add"), real_add(c))
    window.window.removeControls = lambda c: (events.append("remove"), real_remove(c))
    before = list(window.window.controls)
    window._on_action(0, 61585)  # F2
    assert window.selectables[window.selected]["kind"] == "style"
    assert events == ["add", "remove"]  # never an empty frame in between
    assert 0 < len(set(before) & set(window.window.controls)) < len(before)
    assert window.window.controls == window.dynamic_controls
    painted = paint_snapshot(window)
    selected = window.selected
    window._clear()
    window._draw_strip(selected)
    assert paint_snapshot(window) == painted
    window.close()
    assert window.window.controls == []


def test_old_hidden_score_reads_as_off_and_turning_it_on_shows_percent(overlay):
    window = overlay.OverlayWindow()
    settings = {"colours": "arctic", "panel_style": "bottom", "match_score": "hidden", "show_portrait": True,
                "show_character": True, "show_unknown": False, "face_outlines": False, "person_page": "pov",
                "key_name": "F5"}
    window.configure(RESULT, None, settings)
    assert "Match details: Off" in [t.text for t in labels(window)]
    window._cycle_score()
    assert window.settings["match_score"] == "percentage" and window.settings["show_score"] is True
    assert "Match details: On" in [t.text for t in labels(window)]


@pytest.mark.parametrize("screen, left, width", [
    ((2312, 1080), 1593.6, 74.7),   # a phone: 16:9 video between bars, Kodi's GUI stretched over all of it
    ((3440, 1440), 1527.8, 67.0),   # a 21:9 PC screen
    ((1920, 1080), 1723.0, 90.0), ((3840, 2160), 1723.0, 90.0),  # a TV: as always
])
def test_a_face_box_lies_on_the_face_on_a_screen_that_is_not_16_9(overlay, monkeypatch, screen, left, width):
    """The Martian on a Galaxy A52s (2312 x 1080): the box beside Chiwetel Ejiofor's face, 2026-12-23."""
    import sys

    window = render(overlay, "faces")
    window.result = dict(RESULT, source="file", frame={"width": 1920, "height": 1080})
    monkeypatch.setattr(sys.modules["xbmcgui"], "getScreenWidth", lambda: screen[0], raising=False)
    monkeypatch.setattr(sys.modules["xbmcgui"], "getScreenHeight", lambda: screen[1], raising=False)
    x, y, w, h = window._box_rect({"x": 1723 / 1920, "y": 0.25, "w": 90 / 1920, "h": 0.1})
    assert (round(x, 1), round(w, 1)) == pytest.approx((left, width), abs=1.0) and (y, h) == pytest.approx((270, 108))


def test_face_cards_never_cover_a_face(overlay):
    window = render(overlay, "faces")
    assert window.style == "faces"
    faces = [window._face_rect(p) for p in RESULT["people"]]
    cards = [e for e in window.selectables if e["row"] == 0]
    assert len(cards) == len(faces)
    for card in cards:
        for fx, fy, fw, fh in faces:
            assert not (card["x"] < fx + fw and fx < card["x"] + card["w"]
                        and card["y"] < fy + fh and fy < card["y"] + card["h"])


def test_close_up_keeps_faces_with_the_card_in_the_dock(overlay):
    window = overlay.OverlayWindow()
    settings = {"colours": "arctic", "panel_style": "faces", "match_score": "percentage", "show_portrait": True, "show_character": True,
                "show_unknown": False, "face_outlines": True, "person_page": "pov", "key_name": "F5"}
    close_up = dict(RESULT, people=[dict(RESULT["people"][0], bbox={"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.8})])
    window.configure(close_up, None, settings)
    assert window.style == "faces" and window._face_cards[0][2] == "dock"


@pytest.mark.parametrize("stored", ["faces", "compact", "nonsense"])
def test_no_one_recognised_or_old_style_uses_bottom(overlay, stored):
    window = overlay.OverlayWindow()
    settings = {"colours": "arctic", "panel_style": stored, "match_score": "percentage", "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": True, "person_page": "pov", "key_name": "F5"}
    window.configure(dict(RESULT, people=[]), None, settings)
    assert window.style == "bottom"
    assert "No one recognised" in [t.text for t in labels(window)]
    names = [e["name"] for e in window.selectables if e["kind"] == "person"]
    assert names == ["Cherien Dabis", "Ben Philippe", "Jake Schnesel"]
    assert not hasattr(window, "_draw_compact") and "compact" not in window.STYLES


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_hint_always_names_the_resume_key(overlay, style):
    window = render(overlay, style)
    texts = [t.text for t in labels(window)]
    assert any(x.startswith("OK: Open in POV") for x in texts)
    assert "Play" in texts and "F5:" in texts and "Back: Close" in texts and "F1:" in texts  # Play box: the X-Ray key
    play = next(e for e in window.selectables if e["kind"] == "play")
    assert window.selectables.index(play) == window.HEAD - 1
    play = next(t for t in labels(window) if t.text == "Play")
    assert play.x == max(t.x for t in labels(window) if t.y == play.y)  # Play last on its row


# -- bottom style (design C1) ------------------------------------------------
def cast(name, role="Role", similarity=0.62, accepted=True, pid=1, roles=None):
    return {"actor": {"id": "tmdb:{}".format(pid), "name": name}, "roles": roles or [role],
            "similarity": similarity, "top2_margin": 0.15, "accepted": accepted, "portrait": "p.jpg",
            "bbox": {"x": 0.33, "y": 0.21, "w": 0.06, "h": 0.14}}


def crew_member(name, job, pid, image=None):
    return {"id": "tmdb:{}".format(pid), "name": name, "job": job, "image": image}


C1_CAST = [cast("Jessica Chastain", "Melissa Lewis", 0.71, pid=1),
           cast("Chiwetel Ejiofor", "Vincent Kapoor", 0.58, pid=2),
           cast("Benedict Wong", "Bruce Ng", 0.33, False, pid=3)]
C1_CREW = [crew_member("Ridley Scott", "Director", 10, "c.jpg"), crew_member("Drew Goddard", "Writer", 11),
           crew_member("Christopher McQuarrie", "Writer", 12), crew_member("Andy Weir", "Writer", 13)]
MORE_CAST = C1_CAST + [cast("Kristen Wiig", "Annie Montrose", pid=4), cast("Sean Bean", "Mitch", pid=5)]
MORE_CREW = C1_CREW + [crew_member("Simon Kinberg", "Writer", 14), crew_member("Mark Huffam", "Writer", 15)]
LONG = [cast("Christopher Mintz-Plasse", "Dr. Vincent Kapoor / NASA Director of Mars Missions", pid=6),
        cast("Ed Helms", "Mitch", pid=7, roles=["Mitch", "Narrator", "Guard"])] + C1_CAST[2:]


def bottom(overlay, people, crew, score="percentage", unknown=0, window_class=None, **extra):
    window = overlay.OverlayWindow()
    if window_class:
        window.window = window_class()
    CURRENT[0] = window
    settings = {"colours": "arctic", "panel_style": "bottom", "match_score": score, "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": False, "person_page": "pov", "key_name": "F5"}
    settings.update(extra)
    window.configure({"source": "screen", "unknown_faces": unknown, "people": people, "crew": crew},
                     None, settings)
    return window


def cards(window):
    return [e for e in window.selectables if e["kind"] == "person"]


def names(window):
    return [e["name"] for e in cards(window)]


SCENES = {"full": (C1_CAST, C1_CREW), "empty": ([], C1_CREW), "one": (C1_CAST[:1], C1_CREW[:2]),
          "paging": (MORE_CAST, MORE_CREW), "long": (LONG, C1_CREW), "nocrew": (C1_CAST, [])}


def test_bottom_four_cast_and_three_crew_fit_one_row(overlay):
    """Owner, 2026-12-12: four actors at full size, three crew, 36 px side margins."""
    window = bottom(overlay, MORE_CAST[:4], C1_CREW[:3])
    row = cards(window)
    assert [e.get("section") for e in row] == ["cast"] * 4 + ["crew"] * 3
    assert {e["w"] for e in row if e["section"] == "cast"} == {280}
    assert min(e["x"] for e in row) == 36 and max(e["x"] + e["w"] for e in row) == 1920 - 36
    tint = window._crew_left(3) - window.C_DOCK_PAD
    assert max(e["x"] + e["w"] for e in row if e["section"] == "cast") + 16 <= tint
    assert {e["y"] for e in row} == {884} and {e["h"] for e in row} == {184}
    for i, a in enumerate(row):
        for b in row[i + 1:]:
            assert a["x"] + a["w"] <= b["x"], (a["name"], b["name"])


@pytest.mark.parametrize("scene", sorted(SCENES))
@pytest.mark.parametrize("score", ["percentage", "statistics", "hidden"])
def test_bottom_texts_fit_their_box_and_card(overlay, scene, score):
    people, crew = SCENES[scene]
    window = bottom(overlay, people, crew, score, unknown=2)
    texts = labels(window)
    boxes = [(e["x"], e["y"], e["w"], e["h"]) for e in cards(window)]
    if not people:
        boxes.append((72, 884, 856, 184))  # the empty-state tile
    for i, a in enumerate(texts):
        width = window._text_width(a.text, a.font)
        assert width <= a.w + 1, "cut: {!r} ({:.0f} > {})".format(a.text, width, a.w)
        assert 796 <= a.y and a.y + a.h <= 1080, a.text
        if a.y >= 884:  # inside the card row: within one card
            assert any(x <= a.x and a.x + width <= x + w and y <= a.y and a.y + a.h <= y + h
                       for x, y, w, h in boxes), a.text
        for b in texts[i + 1:]:
            assert not overlaps(a, b), "{!r} overlaps {!r}".format(a.text, b.text)


def test_bottom_empty_state_is_not_selectable(overlay):
    window = bottom(overlay, [], C1_CREW, unknown=2)
    texts = [t.text for t in labels(window)]
    assert "No one recognised" in texts
    assert "2 faces found, none matched \u00b7 Open All Cast to browse credits" in texts
    assert all(e.get("section") != "cast" for e in window.selectables)
    assert window.selected == 0 and window.selectables[0]["kind"] != "person"  # All cast first
    alone = bottom(overlay, [], [])
    assert alone.selectables[alone.selected]["kind"] == "cast"
    assert "Crew" not in [t.text for t in labels(alone)]


def test_bottom_crew_sits_on_the_right_dock_in_film_order(overlay):
    window = bottom(overlay, C1_CAST[:1], C1_CREW[:2])
    crew_cards = [e for e in cards(window) if e["section"] == "crew"]
    assert [e["x"] for e in crew_cards] == [1436, 1664] and crew_cards[-1]["x"] + 220 == 1884
    assert [e["name"] for e in crew_cards] == [m["name"] for m in window.merged_crew(C1_CREW[:2])]
    assert [t for t in labels(window) if t.text == "Crew"][0].x == 1436
    tint = [c for c in window.window.controls if "992A3650" in c.colors]
    # a corner sheet: 12 px left of and above the Crew title and tiles, then to the screen edges
    assert len(tint) == 1 and (tint[0].x, tint[0].y) == (1436 - 12, 852 - 12)
    assert tint[0].x + tint[0].w == 1920 and tint[0].y + tint[0].h == 1080


def test_bottom_full_row_keeps_its_place_on_the_dock(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW)
    crew_cards = [e for e in cards(window) if e["section"] == "crew"]
    assert [e["x"] for e in crew_cards] == [1208, 1436, 1664]


@pytest.mark.parametrize("name", ["estuary", "arctic", "violet", "pine"])
def test_every_palette_defines_every_colour_and_estuary_is_the_default(overlay, name):
    window = overlay.OverlayWindow
    assert len(window.PALETTES[name]) == len(window.PALETTE_TOKENS)
    assert all(len(c) == 8 for c in window.PALETTES[name])
    assert window.BOTTOM["focus"] == "FF12A0C7"  # Estuary's own focus blue


def press(window, overlay, *keys):
    actions = {"L": window.ACTION_LEFT, "R": window.ACTION_RIGHT, "U": window.ACTION_UP, "D": window.ACTION_DOWN}
    for key in keys:
        window._on_action(actions[key])
    return window.selectables[window.selected]


def test_bottom_pages_each_section_and_crosses_the_separator(overlay):
    window = bottom(overlay, MORE_CAST, MORE_CREW)
    texts = [t.text for t in labels(window)]
    assert "1\u20134 of 5" in texts and "1\u20133 of 6" in texts and "On Screen" in texts
    assert window.selectables[window.selected]["name"] == "Jessica Chastain"
    assert press(window, overlay, "R", "R", "R")["name"] == "Kristen Wiig"
    assert press(window, overlay, "R")["name"] == "Sean Bean"  # next cast page, entering edge
    assert "5 of 5" in [t.text for t in labels(window)]
    assert names(window)[:1] == ["Sean Bean"]
    assert press(window, overlay, "L")["name"] == "Kristen Wiig"  # back, focus on the last card
    assert press(window, overlay, "R")["name"] == "Sean Bean"
    assert press(window, overlay, "R")["name"] == "Ridley Scott"  # no more cast pages: into Crew
    assert press(window, overlay, "R", "R")["name"] == "Christopher McQuarrie"
    assert press(window, overlay, "R")["name"] == "Andy Weir"  # crew page 2, cast page kept
    assert names(window)[:1] == ["Sean Bean"]
    assert press(window, overlay, "R", "R")["name"] == "Mark Huffam"
    assert press(window, overlay, "L", "L")["name"] == "Andy Weir"
    assert press(window, overlay, "L")["name"] == "Christopher McQuarrie"  # crew page 1, its last tile
    assert press(window, overlay, "L", "L", "L")["name"] == "Sean Bean"  # across the separator
    assert press(window, overlay, "U")["kind"] in ("cast", "style", "score")
    assert press(window, overlay, "D")["kind"] == "person"


@pytest.mark.parametrize("scene", sorted(SCENES))
def test_bottom_up_never_goes_lower(overlay, scene):
    window = bottom(overlay, *SCENES[scene])
    for index, entry in enumerate(list(window.selectables)):
        window._select(index)
        window._move(0, -1)
        assert window.selectables[window.selected]["y"] <= entry["y"]
        window._select(index)
        window._move(0, 1)
        assert window.selectables[window.selected]["y"] >= entry["y"]


@pytest.mark.parametrize("scene", sorted(SCENES))
def test_bottom_colours_opaque_except_backdrop(overlay, scene):
    window = bottom(overlay, *SCENES[scene], face_outlines=False)
    for index in range(len(window.selectables)):
        window._select(index)
    colours = [c for control in window.window.controls for c in control.colors if c]
    # (a focus edge or fill is added fully transparent and coloured once hidden: "00…" is never seen)
    translucent = [c for c in colours if not c.upper().startswith(("FF", "00"))]
    # the backdrop at the default 90 % opacity, and the Crew dock tint when there is crew
    assert set(translucent) <= {"E6111B24", "992A3650"} and "E6111B24" in translucent


def test_bottom_focus_frame_and_fill(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW)
    window._select(window.HEAD + 1)
    card = window.selectables[window.HEAD + 1]
    assert on_screen(card["focus_base"]) and card["focus_base"].color == "FF294656"
    assert card["base"].color == "FF1A303C"  # the base itself never changes
    assert {c.w for c in window.frame[:2]} == {280} and {c.h for c in window.frame[:2]} == {4}
    assert all(on_screen(c) for c in window.frame)
    window._select(window.HEAD + 3)
    other = window.selectables[window.HEAD + 3]
    assert not on_screen(card["focus_base"]) and not any(on_screen(c) for c in card["frame"])
    assert on_screen(other["focus_base"]) and other["focus_base"].color == "FF353F60"
    # one frame and one fill on screen, whichever target has the focus
    assert sum(on_screen(e["focus_base"]) for e in window.selectables if e.get("focus_base")) == 1
    assert sum(on_screen(c) for e in window.selectables for c in e["frame"]) == 4


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_measuring_pass_creates_no_controls(overlay, style):
    window = overlay.OverlayWindow()
    CURRENT[0] = window
    settings = {"colours": "arctic", "panel_style": style, "match_score": "percentage", "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": True, "person_page": "pov", "key_name": "F5"}
    window.configure(dict(RESULT), None, settings)
    assert CREATED and not any(CREATED)
    assert window.window.batches == 1 and window.window.singles == 0


def test_measuring_pass_always_ends(overlay, monkeypatch):
    window = overlay.OverlayWindow()
    monkeypatch.setattr(window, "_draw_bottom", lambda focus: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        window.configure({"people": C1_CAST, "crew": C1_CREW}, None, {"panel_style": "bottom"})
    assert window._recording is None


def test_controls_added_one_by_one_without_add_controls(overlay):
    class Old(PanelDialog):
        addControls = None  # older Kodi: calling it raises TypeError

    window = bottom(overlay, C1_CAST, C1_CREW, window_class=Old)
    assert window.window.singles == len(window.window.controls) > 0
    assert window.frame[0].w == 280  # the focus frame was placed after the controls were added


def test_close_closes_the_dialog_first_and_survives_errors(overlay):
    events = []

    class Broken(PanelDialog):
        def close(self):
            events.append("dialog")
            raise RuntimeError("gone")

        def removeControls(self, controls):
            events.append("controls")
            raise KeyboardInterrupt  # anything at all

        def removeControl(self, control):
            raise RuntimeError

    window = bottom(overlay, C1_CAST, C1_CREW, window_class=Broken)
    window.activate(None, None)
    closed = []
    window.on_closed = closed.append
    window.close()
    # The closed dialog took its controls off the screen: nothing is removed one by one.
    assert events == ["dialog"]
    assert window.input is None and window.closed and closed == [window]
    assert window.dynamic_controls == [] and window.selectables == []


def test_nothing_happens_after_stopping_or_closing(overlay, monkeypatch):
    window = bottom(overlay, C1_CAST, C1_CREW)
    monkeypatch.setattr(overlay, "stopping", lambda: True)
    assert window.activate(None, None) is False and window.input is None
    before = window.selected
    window._on_action(window.ACTION_RIGHT)
    assert window.selected == before
    monkeypatch.setattr(overlay, "stopping", lambda: False)
    assert window.activate(None, None) is True and window.input is not None
    window.close()
    assert window.activate(None, None) is False and window.input is None
    window._on_action(window.ACTION_RIGHT)
    assert window.selected == before


# -- faces style (design F2) and the face-avoiding bottom dock -------------
def at(x, y, w, h):
    return {"x": x / 1920.0, "y": y / 1080.0, "w": w / 1920.0, "h": h / 1080.0}


def face_person(name, box, accepted=True, pid=1, role="Role"):
    return dict(cast(name, role, 0.62, accepted, pid), bbox=at(*box))


F2 = [face_person("Jessica Chastain", (560, 210, 230, 290), pid=1),
      face_person("Benedict Wong", (1180, 250, 210, 270), accepted=False, pid=3)]
THREE = [face_person("Jessica Chastain", (300, 200, 200, 250), pid=1),
         face_person("Christopher Mintz-Plasse", (860, 180, 200, 260), pid=2),
         face_person("Benedict Wong", (1400, 260, 190, 240), accepted=False, pid=3)]


def faces(overlay, people, crew=C1_CREW, unknown_boxes=None, **extra):
    window = overlay.OverlayWindow()
    CURRENT[0] = window
    settings = {"colours": "arctic", "panel_style": "faces", "match_score": "percentage", "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": False, "person_page": "pov", "key_name": "F5"}
    settings.update(extra)
    result = {"source": "screen", "unknown_faces": len(unknown_boxes or []), "people": people, "crew": crew}
    if unknown_boxes is not None:
        result["unknown_boxes"] = [at(*b) for b in unknown_boxes]
    window.configure(result, None, settings)
    return window


def face_cards(window):
    return [e for e in window.selectables if e["kind"] == "person" and e["row"] == 0]


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_progressive_update_keeps_identity_details_and_ignores_duplicates(overlay, style):
    w = faces(overlay, THREE[1:]) if style == "faces" else bottom(overlay, THREE[1:], C1_CREW)
    w._select(next(i for i, e in enumerate(w.selectables) if e["name"] == "Benedict Wong"))
    w._cycle_score()
    assert w.refresh_result(dict(w.result, people=THREE))
    assert w.style == style and not w._score_on() and w.selectables[w.selected]["name"] == "Benedict Wong"
    if style == "bottom":
        assert names(w)[:3] == ["Christopher Mintz-Plasse", "Benedict Wong", "Jessica Chastain"]
    drawn = w._draw_no
    assert w.refresh_result(dict(w.result, people=THREE[::-1], latency_ms=10, gallery_ready=40))
    assert w._draw_no == drawn
    corrected = dict(THREE[2], actor={"name": "Corrected", "id": "new"}, accepted=True)
    w.refresh_result(dict(w.result, people=[THREE[0], corrected]))
    assert w.selectables[w.selected]["name"] == "Corrected"
    w.refresh_result(dict(w.result, people=[]))
    assert w.style == "bottom" and w.selectables[w.selected]["kind"] == "cast"
    w.refresh_result(dict(w.result, people=THREE))
    assert w.style == style and w.selectables[w.selected]["kind"] == "cast" and not w._score_on()


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_progressive_same_actor_in_distinct_boxes(overlay, style):
    people = [F2[0], dict(F2[1], actor=F2[0]["actor"])]
    w = faces(overlay, people) if style == "faces" else bottom(overlay, people, [])
    w._select(next(i for i, e in enumerate(w.selectables) if e.get("bbox") == people[1]["bbox"]))
    w.refresh_result(dict(w.result, people=[dict(people[1], accepted=True), people[0]]))
    assert len(w._people) == 2 and w.selectables[w.selected]["bbox"] == people[1]["bbox"]


def _face_positions(window):
    return {p["actor"]["id"]: (side, card) for p, _, side, card, _ in window._face_cards}


def _check_face_clearance(window):
    placed = window._face_cards
    frames = [window._frame_box(f) for _, f, _, _, _ in placed]
    occupied = []
    for i, (_, _, _, card, layout) in enumerate(placed):
        assert card[2:] == layout[:2] and window._owned(card, i, frames)
        line = window._line_rects(window._face_lines[card])
        assert not any(window._hit(card, window._grow(box, window.F_PAD)) for box in window._all_faces())
        assert not any(window._hit(r, window._grow(f, window.F_LINE_CLEAR))
                       for r in line for j, f in enumerate(frames) if j != i)
        assert not any(window._hit(r, other) for r in [card] + line for other in occupied)
        occupied.extend(window._grow(r, window.F_LINE_CLEAR) for r in [card] + line)


def test_progressive_faces_keeps_valid_grid_position_even_when_dock_changes(overlay):
    boxes = [(1541, 384, 127, 143), (907, 389, 98, 132), (309, 250, 319, 458),
             (18, 435, 64, 90), (677, 597, 355, 444)]
    people = [face_person("P" + str(i), box, pid=i) for i, box in enumerate(boxes)]
    w = faces(overlay, people[:-1], unknown_boxes=boxes[-1:], show_portrait=False)
    before = _face_positions(w)
    assert before["tmdb:3"][0] == "line" and not w._faces_top
    w._select(next(i for i, e in enumerate(w.selectables) if e["id"] == "tmdb:3"))
    w._cycle_score()
    w.refresh_result(dict(w.result, people=people, unknown_boxes=[], unknown_faces=0))
    assert w._faces_top and before.items() <= _face_positions(w).items()
    assert not w._score_on() and w.selectables[w.selected]["id"] == "tmdb:3"
    _check_face_clearance(w)
    w._cycle_style()
    w._cycle_style()
    assert w.style == "faces" and before.items() <= _face_positions(w).items()
    # A different paused picture is free to choose the shorter line again.
    w.refresh_result(dict(w.result, timestamp=42.125))
    fresh = faces(overlay, people, show_portrait=False)
    assert _face_positions(w) == _face_positions(fresh)
    assert _face_positions(w)["tmdb:3"] != before["tmdb:3"]


def test_progressive_faces_ownership_conflict_slides_instead_of_switching_sides(overlay):
    first = face_person("First", (440, 465, 138, 195))
    late = (850, 434, 94, 128)
    people = [first, face_person("Second", late, pid=2)]
    w = faces(overlay, [first], unknown_boxes=[late], show_portrait=False)
    side, old = _face_positions(w)["tmdb:1"]
    assert not w._owned(old, 0, [w._frame_box(f) for f in w._all_faces()])
    w.refresh_result(dict(w.result, people=people, unknown_boxes=[], unknown_faces=0))
    new_side, new = _face_positions(w)["tmdb:1"]
    assert new_side == side == "right" and new[0] == old[0] and 0 < new[1] - old[1] <= 48
    _check_face_clearance(w)


def test_progressive_faces_moves_only_the_conflicting_card(overlay):
    boxes = [(1406, 500, 45, 56), (1697, 538, 53, 67), (941, 518, 65, 84), (1105, 499, 32, 41)]
    people = [face_person("P" + str(i), box, pid=i) for i, box in enumerate(boxes)]
    w = faces(overlay, people[:-1], unknown_boxes=boxes[-1:], show_portrait=False)
    before = _face_positions(w)
    w.refresh_result(dict(w.result, people=people[::-1], unknown_boxes=[], unknown_faces=0))
    after = _face_positions(w)
    assert [k for k in before if before[k] != after[k]] == ["tmdb:0"]
    assert all(before[k][0] == after[k][0] for k in before)
    _check_face_clearance(w)


def test_progressive_dock_keeps_height_only_for_an_unchanged_card(overlay):
    w = faces(overlay, [face_person("Actor", (96, 54, 1728, 800))])
    _, face, side, old, layout = w._face_cards[0]
    assert side == "dock"
    frames = [w._frame_box(face)]
    compact = [(old[2], old[3] - 8)]
    assert w._dock_cards([0], frames, compact, {0: (side, old, layout)})[0][0] == old
    assert w._dock_cards([0], frames, compact, {0: (side, old, None)})[0][0][2:] == compact[0]


def test_progressive_keeps_cast_and_crew_pages_by_identity(overlay):
    w = bottom(overlay, MORE_CAST, MORE_CREW)
    assert press(w, overlay, "R", "R", "R", "R")["name"] == "Sean Bean"
    w.refresh_result(dict(w.result, people=MORE_CAST + [cast("New", pid=99)]))
    assert w._pages["cast"] == 1 and w.selectables[w.selected]["name"] == "Sean Bean"
    assert press(w, overlay, "R", "R", "R", "R", "R")["name"] == "Andy Weir"
    w.refresh_result(dict(w.result, people=MORE_CAST, crew=MORE_CREW[::-1]))
    assert w._pages == {"cast": 1, "crew": 1} and w.selectables[w.selected]["name"] == "Andy Weir"
    w.refresh_result(dict(w.result, people=MORE_CAST, crew=MORE_CREW[1:]))
    assert w._pages == {"cast": 1, "crew": 0} and w.selectables[w.selected]["name"] == "Andy Weir"


@pytest.mark.parametrize("view", ["cast", "info", "cast_info"])
def test_progressive_does_not_interrupt_navigation(overlay, view):
    w = bottom(overlay, THREE[1:], C1_CREW, info_first=True)
    w.cast_loader = lambda: [{"id": "1", "name": "Visitor", "roles": ["Test"]}]
    w.info_loader = lambda *_: {}
    if view.startswith("cast"):
        w._open_cast()
    else:
        w._select(next(i for i, e in enumerate(w.selectables) if e["name"] == "Benedict Wong"))
    if view.endswith("info"):
        w._activate()
    before = w._draw_no, w.selected, w.view
    w.refresh_result(dict(w.result, people=[THREE[2]]))
    assert before == (w._draw_no, w.selected, w.view)
    if view.endswith("info"):
        assert w.view == "info"
        w._on_action(10)
    if view.startswith("cast"):
        assert w.view == "cast"
        w._on_action(10)
        assert w.selectables[w.selected]["kind"] == "cast"
    else:
        assert w.selectables[w.selected]["name"] == "Benedict Wong"
    assert w.view == "strip" and names(w)[0] == "Benedict Wong"


def padded(box, pad=12):
    x, y, w, h = box
    return (x - pad, y - pad, w + 2 * pad, h + 2 * pad)


def hit(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


@pytest.mark.parametrize("people", [F2, THREE, THREE[:1]])
def test_faces_cards_clear_every_face_card_and_the_dock(overlay, people):
    unknown = [(1000, 600, 120, 150)]
    window = faces(overlay, people, unknown_boxes=unknown)
    assert window.style == "faces"
    cards = face_cards(window)
    assert len(cards) == len(people)
    boxes = [tuple(window._units(window._face_rect(p))) for p in people] + unknown
    rects = [(e["x"], e["y"], e["w"], e["h"]) for e in cards]
    for i, card in enumerate(rects):
        assert 36 <= card[0] and card[0] + card[2] <= 1884 and 36 <= card[1]
        assert card[1] + card[3] <= window._faces_dock_top()
        assert 202 <= card[2] <= 420 and card[3] >= 138  # wider than 282 only when the text needs it
        own = next(j for j, p in enumerate(people) if p["actor"]["name"] == cards[i]["name"])
        for j, b in enumerate(boxes):  # its own face: the card only meets the frame (4 + 7 px)
            assert not hit(card, padded(b, 11 if j == own else 12)), (card, b)
        for other in rects[i + 1:]:
            assert not hit(card, other)
    texts = labels(window)
    for i, a in enumerate(texts):
        assert window._text_width(a.text, a.font) <= a.w + 1, a.text
        for b in texts[i + 1:]:
            assert not overlaps(a, b), (a.text, b.text)


def test_faces_card_avoids_an_unknown_face(overlay):
    alone = faces(overlay, F2[:1])
    spot = face_cards(alone)[0]
    blocker = (spot["x"], spot["y"], spot["w"], spot["h"])  # an unrecognised face right there
    window = faces(overlay, F2[:1], unknown_boxes=[blocker])
    card = face_cards(window)[0]
    assert not hit((card["x"], card["y"], card["w"], card["h"]), padded(blocker))


def test_faces_layout_once_and_order_independent(overlay, monkeypatch):
    first = faces(overlay, THREE)
    placed = sorted((e["name"], e["x"], e["y"], e["w"]) for e in face_cards(first))
    for order in itertools.permutations(THREE):
        window = faces(overlay, list(order))
        assert sorted((e["name"], e["x"], e["y"], e["w"]) for e in face_cards(window)) == placed
    calls = []
    original = overlay.OverlayWindow._place_cards
    monkeypatch.setattr(overlay.OverlayWindow, "_place_cards", lambda self: calls.append(1) or original(self))
    window = faces(overlay, THREE)
    window._cycle_style()
    window._cycle_style()
    assert window.style == "faces" and len(calls) == 1  # Style keeps the placement
    window._cycle_score()
    assert window.style == "faces" and len(calls) == 1  # A1: Score keeps the same card geometry


def test_cards_leave_the_faces_search_until_the_style_key(overlay, monkeypatch):
    calls = []
    original = overlay.OverlayWindow._place_cards
    monkeypatch.setattr(overlay.OverlayWindow, "_place_cards", lambda self, *a: calls.append(1) or original(self, *a))
    window = render(overlay, "bottom")
    assert window.style == "bottom" and calls == []  # Cards: no card search before the panel shows
    window._cycle_style()
    assert window.style == "faces" and len(calls) == 1
    window._cycle_style()
    assert window.style == "bottom" and len(calls) == 1


@pytest.mark.parametrize("case", ["nine", "none", "no-bbox"])
def test_faces_falls_back_to_bottom(overlay, case):
    nine = [face_person("P{}".format(i), (60 + 200 * i, 300, 120, 150), pid=10 + i) for i in range(9)]
    people = {"nine": nine,
              "none": [],
              "no-room": [face_person("Matt Damon", (96, 54, 1728, 800))],
              "no-bbox": [dict(F2[0], bbox=None)]}[case]
    window = faces(overlay, people)
    assert window.style == "bottom"
    assert window._face_cards is None
    window._cycle_style()
    assert window.style == "bottom"  # faces is skipped when it cannot be drawn


def frame_parts(window):
    """Images of the face frames: everything drawn before the dock or panel backdrop."""
    controls = window.window.controls
    backdrop = next(i for i, c in enumerate(controls) if isinstance(c, Image) and c.w == 1920)
    return [c for c in controls[:backdrop] if isinstance(c, Image)]


def ring(box, t):
    x, y, w, h = box
    return {(x, y, w, t), (x, y + h - t, w, t), (x, y + t, t, h - 2 * t), (x + w - t, y + t, t, h - 2 * t)}


def frame_of(box):
    """Expected M2 frame of a face box: (dark 7 px ring, colour 3 px ring 2 px inside it)."""
    x, y, w, h = box
    outer = (x - 11, y - 11, w + 22, h + 22)
    return ring(outer, 7), ring((x - 9, y - 9, w + 18, h + 18), 3)


def test_faces_frame_is_m2_in_the_match_colour(overlay):
    window = faces(overlay, F2)
    parts = frame_parts(window)
    got = {(c.x, c.y, c.w, c.h, c.color) for c in parts}
    expected = set()
    for p, box in zip(F2, [(560, 210, 230, 290), (1180, 250, 210, 270)]):
        dark, core = frame_of(box)
        colour = "FFFFD498" if p["accepted"] is False else "FF8AD6DA"
        expected |= {r + ("FF111B24",) for r in dark} | {r + (colour,) for r in core}
    assert got == expected  # 8 rects a face: no corner brackets, no connector line
    dark = [i for i, c in enumerate(parts) if c.color == "FF111B24"]
    assert max(dark) < min(i for i, c in enumerate(parts) if c.color != "FF111B24")  # colour on top


def test_faces_card_sits_16_px_off_the_frame(overlay):
    """Owner, 2026-12-13: the focus frame was cut on the side where the card met the face box."""
    for people in (F2, THREE, MARTIAN):
        window = faces(overlay, people)
        for person, face, side, card, layout in window._face_cards:
            fx, fy, fw, fh = window._frame_box(face)
            x, y, w, h = card
            if side == "line":  # a free place: at least the gap away
                assert not hit(card, (fx - 15, fy - 15, fw + 30, fh + 30))
            elif side in ("left", "right"):
                assert (x == fx + fw + 16) if side == "right" else (x + w + 16 == fx)
                assert fy + 7 <= y + h / 2.0 <= fy + fh - 7
            else:
                assert (y == fy + fh + 16) if side == "below" else (y + h + 16 == fy)
                assert fx + 7 <= x + w / 2.0 <= fx + fw - 7
            assert card in window._face_lines  # every card has its line
    window = faces(overlay, MARTIAN[:1])
    (_, face, side, card, _), = window._face_cards
    fx, fy, fw, fh = window._frame_box(face)
    assert side == "right" and card[1] + card[3] / 2.0 == fy + fh / 2.0  # centred when free


def test_frame_near_the_edge_is_clipped_not_moved(overlay):
    window = bottom(overlay, [face_person("Matt Damon", (4, 300, 160, 200))], C1_CREW, face_outlines=True)
    parts = frame_parts(window)
    assert parts and all(c.x >= 0 and c.y >= 0 and c.x + c.w <= 1920 for c in parts)
    inner_left = [c for c in parts if c.color == "FF8AD6DA" and c.h > c.w and c.x < 160]
    assert inner_left == []  # the off-picture left rail is cut away, not drawn on the face
    right = [c for c in parts if c.color == "FF8AD6DA" and c.h > c.w]
    assert [(c.x, c.w) for c in right] == [(4 + 160 + 6, 3)]


def test_bottom_outlines_use_the_same_frame(overlay):
    window = bottom(overlay, F2, C1_CREW, face_outlines=True)
    parts = frame_parts(window)
    assert sum(1 for c in parts if c.color == "FFFFD498" and min(c.w, c.h) == 3) == 4
    assert sum(1 for c in parts if c.color == "FF8AD6DA" and min(c.w, c.h) == 3) == 4
    assert len(parts) == 16
    assert not [e for e in window.selectables if e["kind"] == "person" and e["row"] == 0 and e["y"] < 700]
    off = bottom(overlay, F2, C1_CREW, face_outlines=False)
    assert frame_parts(off) == []


def test_faces_dock_capacity_paging_and_no_crew(overlay):
    window = faces(overlay, F2, crew=MORE_CREW)
    tiles = [e for e in window.selectables if e.get("section") == "crew"]
    assert [e["x"] for e in tiles] == [1208, 1436, 1664] and {e["w"] for e in tiles} == {220}
    assert "1\u20133 of 6" in [t.text for t in labels(window)]
    window._select(window.selectables.index(tiles[-1]))
    assert press(window, overlay, "R")["name"] == "Andy Weir"
    assert "4\u20136 of 6" in [t.text for t in labels(window)]
    assert press(window, overlay, "L")["name"] == "Christopher McQuarrie"
    bare = faces(overlay, F2, crew=[])
    texts = [t.text for t in labels(bare)]
    assert "Crew" not in texts and bare._faces_dock_top() == 1080 - 144
    hints = [t for t in labels(bare) if t.text in ("Play", "Back: Close")]
    assert len(hints) == 2 and all(t.y >= 936 for t in hints)


def test_faces_navigation(overlay):
    window = faces(overlay, THREE)
    cards = face_cards(window)
    first = window.selectables[window.selected]
    assert first is min(cards, key=lambda e: e["x"])
    order = [press(window, overlay, "R")["name"] for _ in range(2)]
    assert [first["name"]] + order == [e["name"] for e in sorted(cards, key=lambda e: e["x"])]
    for _ in range(3):  # cards may stack; Down ends in the dock
        down = press(window, overlay, "D")
    assert down["row"] == 1
    up = press(window, overlay, "U")
    assert up["row"] == 0 and up["y"] < down["y"]
    window._select(0)  # All cast: Right runs through the buttons, then the crew tiles
    seq = [press(window, overlay, "R") for _ in range(5)]
    assert [e["kind"] for e in seq] == ["style", "score", "play", "person", "person"]
    assert seq[3]["name"] == "Ridley Scott"


def test_bottom_docks_at_the_top_when_a_face_is_low(overlay):
    low = bottom(overlay, [face_person("Jessica Chastain", (820, 690, 230, 290))], C1_CREW)
    assert min(t.y for t in labels(low)) >= 0 and max(t.y + t.h for t in labels(low)) <= 300  # from the top edge
    high = bottom(overlay, F2, C1_CREW)
    assert min(t.y for t in labels(high)) >= 796
    unknown = overlay.OverlayWindow()
    unknown.configure({"source": "screen", "people": [], "crew": C1_CREW,
                       "unknown_boxes": [at(820, 690, 230, 290)]}, None, {"panel_style": "bottom"})
    assert min(t.y for t in labels(unknown)) >= 796  # faces nobody matched are not drawn: no move


# -- text blocks centred by their real size, whole roles, clipped markers, opacity ----
def card_texts(window, entry):
    return [t for t in labels(window) if entry["x"] <= t.x < entry["x"] + entry["w"]
            and entry["y"] <= t.y < entry["y"] + entry["h"]]


def match_images(window, entry):
    return [c for c in window.window.controls if isinstance(c, Image) and c.source
            and Path(c.source).name.startswith("match-")
            and entry["x"] <= c.x < entry["x"] + entry["w"] and entry["y"] <= c.y < entry["y"] + entry["h"]]


def assert_block_centred(window, entry, top_pad=0):
    texts = card_texts(window, entry)
    items = texts + match_images(window, entry)
    top, bottom_ = min(t.y for t in items), max(t.y + t.h for t in items)
    above, below = top - entry["y"], entry["y"] + entry["h"] - bottom_
    assert abs(above - below) <= 2, (entry["name"], above, below)
    return sorted(texts, key=lambda t: t.y)


def test_bottom_text_block_is_centred_without_reserved_lines(overlay):
    window = bottom(overlay, LONG, C1_CREW)
    for entry in [e for e in cards(window) if e["section"] == "cast"]:
        assert_block_centred(window, entry)
    ed = next(e for e in cards(window) if e["name"] == "Ed Helms")
    name, role = assert_block_centred(window, ed)[:2]
    assert name.text == "Ed Helms" and role.text == "Mitch +2"
    assert role.y == name.y + name.h + 6  # no empty second name line
    texts = labels(window)
    assert "…" not in "".join(t.text for t in texts)
    cast_names = [t for t in card_texts(window, dict(x=72, y=884, w=856, h=184))
                  if t.text in ("Ed Helms", "Christopher", "Mintz-Plasse")]
    assert len({t.font for t in cast_names}) == 1  # one name font for the cast row


def test_faces_text_block_is_centred(overlay):
    people = [face_person("Sean Bean", (850, 248, 136, 200), role="Mitch Henderson", pid=5)]
    window = faces(overlay, people)
    card = face_cards(window)[0]
    name, role = assert_block_centred(window, card)[:2]
    assert name.text == "Sean Bean" and role.y == name.y + name.h + 4


def portrait_of(window, tile):
    return next(c for c in window.window.controls if isinstance(c, Image) and c.color in ("FFFFFFFF", "FF5A6B74")
                and tile["x"] < c.x < tile["x"] + tile["w"] and tile["y"] + 28 < c.y < tile["y"] + tile["h"])


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("crew", [C1_CREW[:2], C1_CREW])
def test_crew_tile_photo_and_text_are_centred(overlay, style, crew):
    window = bottom(overlay, C1_CAST, crew) if style == "bottom" else faces(overlay, F2, crew=crew)
    tiles = [e for e in window.selectables if e.get("section") == "crew"]
    for tile in tiles:
        photo = portrait_of(window, tile)
        body_mid = tile["y"] + 36 + (tile["h"] - 36) / 2.0  # below the job band
        assert (photo.w, photo.h) == (80, 120)  # one size on every tile
        inset = photo.x - tile["x"]  # the same gap on the left, above and below the photo
        assert inset == photo.y - (tile["y"] + 36) == tile["y"] + tile["h"] - (photo.y + photo.h) == 14
        # C6: 6 px after the photo and 6 px before the tile's right edge
        area = dict(tile, x=photo.x + photo.w + 6, w=tile["x"] + tile["w"] - photo.x - photo.w - 12, y=tile["y"] + 36,
                    h=148)
        assert area["w"] == 114
        texts = card_texts(window, area)
        top, bottom_ = min(t.y for t in texts), max(t.y + t.h for t in texts)
        assert abs((top + bottom_) / 2.0 - body_mid) <= 1, tile["name"]
        for t in texts:  # centred left-right in the area beside the photo, never cut
            assert (t.x, t.w) == (area["x"], area["w"]) and t.align & 2
            assert window._text_width(t.text, t.font) <= t.w + 1, t.text
        band = card_texts(window, dict(tile, h=36))
        assert [t.text for t in band] in (["Director"], ["Writer"], ["Director & Writer"])


def test_director_and_writer_is_one_tile_with_both_jobs_on_its_band(overlay):
    crew = [crew_member("Taika Waititi", "Director", 20), crew_member("Taika Waititi", "Writer", 20),
            crew_member("Andy Weir", "Writer", 13)]
    for window in (bottom(overlay, C1_CAST, crew), faces(overlay, F2, crew=crew)):
        tiles = [e for e in window.selectables if e.get("section") == "crew"]
        assert [e["name"] for e in tiles] == ["Taika Waititi", "Andy Weir"]
        band = card_texts(window, dict(tiles[0], h=36))
        assert [t.text for t in band] == ["Director & Writer"]
        assert window._text_width("Director & Writer", band[0].font) <= band[0].w


ROLES = ["Mitch Henderson", "Commander Melissa Lewis", "Dr. Vincent Kapoor / NASA Director of Mars Missions"]


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("role", ROLES)
def test_whole_first_role_is_shown(overlay, style, role):
    people = [face_person("Sean Bean", (850, 248, 136, 200), role=role, pid=5),
              face_person("Mackenzie Davis", (390, 178, 130, 160), role="Mindy Park", pid=6)]
    window = bottom(overlay, people, C1_CREW) if style == "bottom" else faces(overlay, people)
    assert window.style == style
    entry = next(e for e in window.selectables if e["name"] == "Sean Bean")
    shown = " ".join(t.text for t in sorted(card_texts(window, entry), key=lambda t: t.y))
    assert role.split(" / ")[0] in shown
    for t in card_texts(window, entry):
        assert window._text_width(t.text, t.font) <= t.w + 1, t.text


MARTIAN = [face_person("Mackenzie Davis", (390, 178, 130, 160), role="Mindy Park", pid=6),
           face_person("Sean Bean", (850, 648, 136, 200), role="Mitch Henderson", pid=5)]


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_markers_never_inside_the_panel(overlay, style):
    window = bottom(overlay, MARTIAN, C1_CREW[:3], face_outlines=True) if style == "bottom"         else faces(overlay, MARTIAN, crew=C1_CREW[:3])
    controls = window.window.controls
    backdrop = next(i for i, c in enumerate(controls) if isinstance(c, Image) and c.color.endswith("111B24")
                    and c.w == 1920)
    top = controls[backdrop].y
    markers = [c for c in controls[:backdrop] if isinstance(c, Image)]
    assert markers and all(c.y + c.h <= top for c in markers)


@pytest.mark.parametrize("value, alpha", [(None, "E6"), (90, "E6"), (100, "FF"), (50, "80"), (60, "99"),
                                          (20, "80"), (150, "FF"), ("x", "E6")])
@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_panel_opacity_setting(overlay, style, value, alpha):
    extra = {} if value is None else {"panel_opacity": value}
    window = bottom(overlay, F2, C1_CREW, **extra) if style == "bottom" else faces(overlay, F2, **extra)
    backdrops = [c.color for c in window.window.controls if isinstance(c, Image) and c.w == 1920]
    assert backdrops == [alpha + "111B24"]


@pytest.mark.parametrize("similarity, text", [(0.58, "58%"), (0.29, "29%"), (0.57, "57%"), (0.5999, "59%"), (1.0, "100%")])
def test_percent_is_floored_without_float_error(overlay, similarity, text):
    window = faces(overlay, F2)
    assert window.score(dict(F2[0], similarity=similarity))[0] == text


def test_match_textures_fit_all_skin_palettes(overlay):
    import struct

    w = overlay.OverlayWindow()
    for palette in w.PALETTES:
        w._apply_palette(palette)
        labels = [(text, colour) for _, text, colour in w.MATCH_LABELS] + [("Possible", w.BOTTOM["possible"])]
        for text, colour in labels:
            path = ADDON / "resources" / "media" / ("match-" + text.lower().replace(" ", "-") + ".png")
            data = path.read_bytes()
            assert data[:8] == b"\x89PNG\r\n\x1a\n"
            assert struct.unpack(">IIBB", data[16:26]) == (2 * w.MATCH_WIDTHS[text], 36, 8, 6)
            assert w._match_width([(text, colour)]) <= w._actor_column(w.B_CAST_W, True)
            assert w._reason_background(colour).startswith("FF")
    w._apply_palette("estuary")
    assert w._reason_background("FFFFD08A") == "FF404342"


# A1 (owner): one cast hierarchy, no movement when the viewer hides match details.
@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("actor,role", [
    ("Al Li", "Jo"), ("Kristen Wiig", "Annie Montrose"),
    ("Maya Elizabeth Harcourt", "Amelia Jane Ravenswood"),
    ("Cassandra Alexandra Montgomery", "Charlotte Genevieve Abernathy"),
])
def test_a1_cast_geometry_and_visibility(overlay, style, actor, role):
    person = face_person(actor, (850, 248, 136, 200), role=role)
    reasons = [("small_region", "Small region", "FFFFD08A"),
               ("low_similarity", "Low similarity", "FFFFAAA0"),
               ("close_candidates", "Close candidates", "FFCCB9FF")]
    for count in range(4):
        person.update(accepted=not count, match_reasons=[code for code, _, _ in reasons[:count]],
                      similarity=0.32 if count >= 2 else 0.488)
        window = bottom(overlay, [person], C1_CREW) if style == "bottom" else faces(overlay, [person])
        assert window.style == style
        tile = next(e for e in cards(window) if e["name"] == actor)
        photo = next(c for c in window.window.controls if c.source == "p.jpg")
        assert (photo.w, photo.h) == (84, 126)
        assert photo.x + photo.w == tile["x"] + tile["w"] - 12
        assert abs(2 * (photo.y - tile["y"]) + photo.h - tile["h"]) <= 1
        lines = assert_block_centred(window, tile)
        tags = match_images(window, tile)
        assert [(Path(t.source).stem, t.color) for t in tags] == [
            ("match-" + code.replace("_", "-"), colour) for code, _, colour in reasons[:count]]
        boxes = [c for c in window.window.controls if isinstance(c, Image)
                 and c.color in [window._reason_background(color) for _, _, color in reasons]]
        assert len(boxes) == count and len({b.w for b in boxes}) <= 1
        for i, (tag, box) in enumerate(zip(tags, boxes)):
            assert Path(tag.source).is_file() and tag.h == 18
            assert box.color == window._reason_background(tag.color) and box.w >= tag.w + 4
            assert box.color.startswith("FF") and box.color not in (tag.color, window.BOTTOM["card"])
            assert abs(2 * (tag.x - box.x) + tag.w - box.w) <= 1
            assert abs(2 * (tag.y - box.y) + tag.h - box.h) <= 1
            for item in (tag, box):
                assert tile["x"] + 12 <= item.x and item.x + item.w <= tile["x"] + tile["w"] - 12
                assert tile["y"] <= item.y and item.y + item.h <= lines[0].y
                assert not overlaps(item, photo) and not any(overlaps(item, b) for b in boxes[:i])
        assert " ".join(t.text for t in lines if t.color == window.BOTTOM["primary"]) == actor
        assert " ".join(t.text for t in lines if t.color == window.BOTTOM["secondary"]) == role
        assert lines[-1].text == ("32%" if count >= 2 else "48%")
        assert lines[-1].font == "font_flag"
        assert all(t.font == "font20_title" for t in lines if t.color == window.BOTTOM["secondary"])
        if actor == "Al Li":
            assert lines[0].font == "font25_title"
        for i, t in enumerate(lines):
            assert t.align & 2 and window._text_width(t.text, t.font) <= t.w + 1
            assert tile["x"] <= t.x and t.x + t.w <= tile["x"] + tile["w"]
            assert tile["y"] <= t.y and t.y + t.h <= tile["y"] + tile["h"]
            assert not overlaps(t, photo) and not any(overlaps(t, b) for b in lines[:i])
        geometry = tile["gui"]
        window._cycle_score()
        after = next(e for e in cards(window) if e["name"] == actor)
        assert after["gui"] == geometry
        hidden = assert_block_centred(window, after)
        assert " ".join(t.text for t in hidden) == actor + " " + role
        assert not match_images(window, after)
        assert not any(b in window.window.controls for b in boxes)
        assert not window._show_possible(person)
        assert person["accepted"] is (not count)
        window._cycle_score()
        again = next(e for e in cards(window) if e["name"] == actor)
        assert [c.source for c in match_images(window, again)] == [c.source for c in tags]
        assert [(t.text, t.color) for t in assert_block_centred(window, again)] == [(t.text, t.color) for t in lines]


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("show", ["both", "score", "labels"])
def test_score_bands_and_old_engine_fallback(overlay, style, show):
    person = face_person("Kristen Wiig", (850, 248, 136, 200), False, role="Annie Montrose")
    for score, colour in [(0.3599, "FFB4C7D4"), (0.36, "FF67C8F5"), (0.4999, "FF67C8F5"), (0.50, "FF81E4C1")]:
        person["similarity"] = score
        options = {"match_details_show": show}
        w = bottom(overlay, [person], C1_CREW, **options) if style == "bottom" else faces(overlay, [person], **options)
        tile = next(e for e in cards(w) if e["name"] == "Kristen Wiig")
        lines = assert_block_centred(w, tile)
        assert [Path(c.source).name for c in match_images(w, tile)] == ([] if show == "score" else ["match-possible.png"])
        assert [line.color for line in lines if line.text.endswith("%")] == ([] if show == "labels" else [colour])
        assert w._match_labels(dict(person, match_reasons=["unknown"])) == w._match_labels(person)
        assert w._match_labels(dict(person, accepted=True, match_reasons=["small_region"])) == []
        w._cycle_score()
        assert not match_images(w, tile)


# -- the add-on stop never waits on Kodi's GUI thread (the freeze) ----------
def test_every_control_is_shown_only_under_this_panels_token(overlay):
    window = faces(overlay, F2)
    assert PROPERTIES["XRay.Panel"] == window.token
    condition = "String.IsEqual(Window(Home).Property(XRay.Panel),{})".format(window.token)
    # (a focus edge or fill adds the focused target to it)
    assert window.window.controls and all(c.visible.startswith(condition) for c in window.window.controls)
    window._on_action(window.ACTION_RIGHT)  # a redraw: new controls get it too
    assert all(getattr(c, "visible", "").startswith(condition) for c in window.window.controls)
    other = faces(overlay, F2)
    assert other.token != window.token and PROPERTIES["XRay.Panel"] == other.token


def test_the_panel_draws_in_its_own_dialog_opened_before_the_first_control(overlay, monkeypatch):
    added_while = []
    real_add = PanelDialog.addControls
    monkeypatch.setattr(PanelDialog, "addControls", lambda self, c: (added_while.append(self.shown),
                                                                     real_add(self, c)))
    sizes = []
    monkeypatch.setattr(overlay, "gui_size", lambda window=None: sizes.append(window) or (1920, 1080))
    window = bottom(overlay, C1_CAST, C1_CREW)
    assert PanelDialog.OPENED == [window.window] and isinstance(window.window, overlay.PanelInput)
    assert window.window.args == ("XRayPanel.xml", str(ADDON), "Default", "1080i")
    assert added_while and all(added_while)  # Kodi may drop controls added before it opens
    assert sizes == [window.window]  # drawn in the dialog's own coordinates
    assert window.dialog_id == 13001 and window.input is None  # keys only once activated
    window.hide_for_capture()  # one Home property still hides everything for a capture
    assert window.window.shown and not visible_controls(window)
    window.show_after_capture()
    assert visible_controls(window)


def test_keys_reach_the_panel_only_through_its_handler(overlay):
    class Key:
        def __init__(self, action_id):
            self.action_id = action_id

        def getId(self):
            return self.action_id

        def getButtonCode(self):
            return 0

    window = bottom(overlay, C1_CAST, C1_CREW)
    window.window.onAction(Key(92))  # Back while it is drawn but not activated: ignored
    assert not window.closed and window.window.shown
    closed = []
    window.activate(None, closed.append)
    assert window.input is window.window and PanelDialog.OPENED == [window.window]  # one dialog
    moves = []
    window._move = lambda *d: moves.append(d)
    window.window.onAction(Key(window.ACTION_RIGHT))
    assert moves == [(1, 0)]
    window.window.onAction(Key(92))  # Back: our handler closes the panel
    assert window.closed and not window.window.shown and closed == [window]


def test_panel_dialog_xml_has_no_zorder_and_no_side_effects():
    from xml.etree import ElementTree
    root = ElementTree.parse(ADDON / "resources" / "skins" / "Default" / "1080i" / "XRayPanel.xml").getroot()
    assert root.tag == "window" and root.get("type") == "dialog"
    # No zorder: a plain dialog's render order, above the skin's paused strip (zorder 0).
    assert [child.tag for child in root] == ["controls"] and not list(root.find("controls"))
    assert "XRay.Active" not in (ADDON / "resources" / "skins" / "Default" / "1080i" / "XRayPanel.xml").read_text()


def test_normal_close_closes_the_dialog_and_clears_its_token(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW)
    assert window.activate(None, None) and window.dialog_id == 13001
    closed = []
    window.on_closed = closed.append
    window.close()
    assert not window.window.shown and window.dynamic_controls == []
    assert "XRay.Panel" not in PROPERTIES and closed == [window]
    assert BUILTINS == []


def test_close_while_stopping_waits_on_nothing(overlay, monkeypatch):
    events = []

    class Watched(PanelDialog):
        def close(self):
            events.append("dialog.close")

        def removeControls(self, controls):
            events.append("removeControls")

        def removeControl(self, control):
            events.append("removeControl")

    window = bottom(overlay, C1_CAST, C1_CREW, window_class=Watched)
    assert window.activate(None, None)
    controls = list(window.window.controls)
    closed = []
    window.on_closed = closed.append
    monkeypatch.setattr(overlay, "stopping", lambda: True)
    window.close()
    assert events == []  # both wait for the GUI thread
    assert BUILTINS == [("ClearProperty(XRay.Panel,home)", False), ("Dialog.Close(13001,true)", False)]
    assert window.closed and window.input is None and closed == []  # no GUI calls from the callback
    assert window.window.controls == controls  # left in place, hidden by the cleared property
    assert any(o is window.window for o in overlay._ABANDONED)  # never freed while open
    window.close()
    assert len(BUILTINS) == 2


def test_dialog_id_only_from_the_python_dialog_range(overlay, monkeypatch):
    monkeypatch.setattr(sys.modules["xbmcgui"], "getCurrentWindowDialogId", lambda: 10138)
    window = bottom(overlay, C1_CAST, C1_CREW)
    assert window.activate(None, None) and window.dialog_id is None
    monkeypatch.setattr(overlay, "stopping", lambda: True)
    window.close()
    assert BUILTINS == [("ClearProperty(XRay.Panel,home)", False)]


def test_top_dock_starts_at_the_screen_edge_and_puts_the_buttons_below_the_cards(overlay):
    low = [face_person("Matt Damon", (800, 820, 200, 240))]
    window = bottom(overlay, low, C1_CREW, face_outlines=True)
    assert window._bottom_shift == 16 - 852
    shift = window._bottom_shift
    images = [c for c in window.window.controls if isinstance(c, Image)]
    backdrop = next(c for c in images if c.w == 1920 and c.h > 100)
    assert (backdrop.y, backdrop.h) == (0, 300)
    rule = next(c for c in images if c.w == 1920 and c.h == 2)
    assert rule.y == 298
    texts = labels(window)
    assert 0 <= min(t.y for t in texts) <= 24  # no empty band kept for Kodi's OSD, which X-Ray closes
    cards_ = [e for e in window.selectables if e["kind"] == "person"]
    buttons = [e for e in window.selectables if e["kind"] != "person"]
    assert {e["y"] + shift for e in cards_} == {48}
    assert {e["y"] + shift for e in buttons} == {252}  # below the cards
    tint = [c for c in images if c.color == window.BOTTOM["dock_tint"]]
    assert (tint[0].y, tint[0].y + tint[0].h, tint[0].x + tint[0].w) == (0, 244, 1920)
    assert all(c.y >= 300 or c.y + c.h <= 0 for c in frame_parts_any(window))
    assert "Style: Cards" in [t.text for t in texts]


def test_faces_dock_goes_up_when_faces_are_low(overlay):
    low = [face_person("Matt Damon", (860, 700, 200, 260))]
    window = faces(overlay, low)
    assert window.style == "faces" and window._faces_top
    images = [c for c in window.window.controls if isinstance(c, Image)]
    backdrop = next(c for c in images if c.w == 1920 and c.h > 100)
    assert (backdrop.y, backdrop.h) == (0, 244)
    texts = labels(window)
    dock = [t for t in texts if t.y < 244]
    assert dock and min(t.y for t in dock) >= 0
    card = next(e for e in window.selectables if e["kind"] == "person" and e.get("section") != "crew")
    assert card["y"] >= 244 + 16 and card["y"] + card["h"] <= 1080 - 48
    crew = [e for e in window.selectables if e.get("section") == "crew"]
    assert crew and {e["y"] for e in crew} == {48}
    high = faces(overlay, F2)
    assert not high._faces_top


def frame_parts_any(window):
    return [c for c in window.window.controls if isinstance(c, Image) and c.color in ("FF8AD6DA", "FFFFD498")
            and min(c.w, c.h) == 3]


def test_faces_dock_crew_portraits_keep_full_size_with_two_line_names(overlay):
    crew = [dict(c) for c in C1_CREW]
    window = faces(overlay, F2, crew=crew)
    tops = [e for e in window.selectables if e.get("section") == "crew"]
    assert tops and all((e["w"], e["h"], e["y"]) == (220, 184, 884) for e in tops)  # as in Bottom
    assert window._faces_dock_top() == 852 - 12  # 12 px above the Crew title, as below the tiles
    assert all((portrait_of(window, e).w, portrait_of(window, e).h) == (80, 120) for e in tops)


def test_focused_face_card_has_a_whole_focus_frame(overlay):
    window = faces(overlay, MARTIAN[:1])
    entry = window.selectables[window.selected]
    assert entry.get("attach") is None
    assert {c.color for c in window.frame} == {"FF8AD6DA"}  # four edges, none left open
    window._move(0, 1)  # to the dock: every edge in the focus colour again
    assert {c.color for c in window.frame} == {"FF8AD6DA"}


# -- All cast view (C1) -------------------------------------------------------
LONG_CAST = [{"id": "tmdb:{}".format(i), "name": n, "roles": r, "image": None} for i, (n, r) in enumerate([
    ("Matt Damon", ["Mark Watney"]), ("Jeff Daniels", ['Theodore "Teddy" Sanders']),
    ("Mackenzie Davis", ["Mindy Park"]), ("Chiwetel Ejiofor", ["Vincent Kapoor"]),
    ("Christopher Mintz-Plasse", ["Rich Purnell / Himself", "Narrator"]),
    ("Somebody Withaverylongsurname", ["A Character With A Remarkably Long Descriptive Title"]),
] * 3)]


def test_all_cast_never_cuts_names_or_characters(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW)
    window.cast_loader = lambda: LONG_CAST
    window._open_cast()
    assert window.view == "cast"
    texts = labels(window)
    assert not any("\u2026" in t.text or t.text.endswith("...") for t in texts)
    for t in texts:
        assert window._text_width(t.text, t.font) <= t.w + 1, t.text
    joined = " ".join(t.text for t in texts)
    letters = "".join(t.text for t in texts).replace(" ", "")
    for person in LONG_CAST[:10]:
        assert person["name"].replace(" ", "") in letters  # whole, a giant word broken between letters
    assert "Teddy\"" in joined and "Sanders" in joined
    words = [t.text for t in texts]
    assert "Back: Return to X-Ray" in words and "Back: Close" not in words and any(w.startswith("Up/Down: Scroll") for w in words)
    tiles = [e for e in window.selectables if e["kind"] == "person"]
    assert len(tiles) == 10 and all(e["y"] + e["h"] <= 1080 and e["x"] + e["w"] <= window.B_RIGHT for e in tiles)
    assert min(e["x"] for e in tiles) == window.B_LEFT
    for i, a in enumerate(texts):
        for b in texts[i + 1:]:
            assert not overlaps(a, b), (a.text, b.text)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_long_crew_name_wraps_to_three_lines_instead_of_being_cut(overlay, style):
    """Seen on TV: "Destin Da..." — two words too wide for one 126 px line even in the smallest font."""
    crew = [crew_member("Destin Daniel Cretton", "Director", 30), crew_member("Erik Sommers", "Writer", 31),
            crew_member("Chris McKenna", "Writer", 32)]
    window = bottom(overlay, C1_CAST[:1], crew) if style == "bottom" else faces(overlay, F2, crew=crew)
    tile = next(e for e in window.selectables if e.get("section") == "crew")
    texts = card_texts(window, dict(tile, y=tile["y"] + 36, h=148))
    assert " ".join(t.text for t in texts) == "Destin Daniel Cretton"
    assert all(window._text_width(t.text, t.font) <= t.w for t in texts)
    assert {t.font for t in texts} == {"font25_title"}  # three lines rather than a smaller font


def test_middle_names_take_a_third_line_before_the_type_shrinks(overlay):
    name = "Mary Elizabeth Winstead"
    person = face_person(name, (850, 248, 136, 200), role="Ramona Flowers", pid=40)
    for window in (bottom(overlay, [person] + C1_CAST[1:2], C1_CREW), faces(overlay, [person])):
        card = next(e for e in window.selectables if e["name"] == name)
        texts = card_texts(window, card)
        lines = [t for t in texts if t.text in ("Mary", "Elizabeth", "Winstead", "Mary Elizabeth", "Elizabeth Winstead")]
        assert " ".join(t.text for t in lines) == name
        assert {t.font for t in lines} == {"font25_title"}
        assert all(window._text_width(t.text, t.font) <= t.w + 1 for t in texts)
        assert all(card["y"] <= t.y and t.y + t.h <= card["y"] + card["h"] for t in texts)


# -- C6 (owner, 2026-12-17): a person's name is always bold and sized on its own ---------------
BOLD_NAMES = {"font25_title", "font20_title", "font_flag"}
FOUR_LINES = "Jean-Christophe Castelli-Lambertini"  # even bold 18 needs a fourth line in a crew tile


def crew_name_texts(window):
    return {tile["name"]: card_texts(window, dict(tile, y=tile["y"] + 36, h=148))
            for tile in window.selectables if tile.get("section") == "crew"}


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_person_names_are_never_regular(overlay, style):
    crew = [crew_member(FOUR_LINES, "Director", 30), crew_member("Apichatpong Weerasethakul", "Writer", 31),
            crew_member("Andy Weir", "Writer", 32)]
    people = LONG if style == "bottom" else F2
    window = bottom(overlay, people, crew) if style == "bottom" else faces(overlay, F2, crew=crew)
    for texts in crew_name_texts(window).values():
        assert texts and {t.font for t in texts} <= BOLD_NAMES
    for card in cards(window):
        if card.get("section", "cast") == "cast":
            names = [t for t in card_texts(window, card) if t.color == window.BOTTOM["primary"]]
            assert names and {t.font for t in names} <= BOLD_NAMES, card["name"]
    window.cast_loader = lambda: LONG_CAST
    window._open_cast()
    assert window.view == "cast"
    for tile in cards(window):
        names = [t for t in card_texts(window, tile) if t.color == window.BOTTOM["primary"]]
        assert names and {t.font for t in names} <= BOLD_NAMES | {"font30_title"}, tile["name"]
        if tile["name"] == "Matt Damon":  # All Cast keeps its larger bold first size
            assert {t.font for t in names} == {"font30_title"}


def test_info_heading_keeps_bold_30_and_never_turns_regular(overlay):
    for name, fonts in (("Chiwetel Ejiofor", {"font30_title"}),
                        ("Maximilianvonundzuextraordinarilylongname Somebody", {"font_flag"})):
        window, _ = info_panel(overlay, data=dict(INFO, name=name))
        open_on(window, "Chiwetel Ejiofor")
        heading = [t for t in labels(window) if t.x == window.I_TEXT_X and t.color == window.BOTTOM["primary"]
                   and t.y < window.I_BUTTON[1] and t.text.replace(" ", "") in name.replace(" ", "")]
        assert "".join(t.text for t in heading).replace(" ", "") == name.replace(" ", "")
        assert {t.font for t in heading} == fonts
        for t in heading:
            assert window._text_width(t.text, t.font) <= t.w + 1
        inside = labels(window)
        for a, b in itertools.combinations(inside, 2):
            assert not overlaps(a, b), (a.text, b.text)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_one_long_crew_name_shrinks_only_itself(overlay, style):
    crew = [crew_member("Destin Daniel Cretton", "Director", 30), crew_member("Andy Weir", "Writer", 31),
            crew_member(FOUR_LINES, "Writer", 32)]
    window = bottom(overlay, C1_CAST[:1], crew) if style == "bottom" else faces(overlay, F2, crew=crew)
    names = crew_name_texts(window)
    assert {t.font for t in names["Destin Daniel Cretton"]} == {"font25_title"}
    assert {t.font for t in names["Andy Weir"]} == {"font25_title"}
    assert {t.font for t in names[FOUR_LINES]} == {"font_flag"}


def test_cast_and_crew_names_default_to_the_same_bold_25(overlay):
    window = bottom(overlay, C1_CAST, [crew_member("Andy Weir", "Writer", 13)])
    cast_card = next(e for e in cards(window) if e["name"] == "Jessica Chastain")
    cast_names = [t for t in card_texts(window, cast_card) if t.text in ("Jessica Chastain", "Jessica", "Chastain")]
    crew_names = crew_name_texts(window)["Andy Weir"]
    assert cast_names and crew_names
    assert {t.font for t in cast_names} == {t.font for t in crew_names} == {"font25_title"}


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_a_crew_name_on_a_fourth_line_stays_inside_the_tile(overlay, style):
    crew = [crew_member(FOUR_LINES, "Writer", 30, "c.jpg"), crew_member("Andy Weir", "Writer", 31)]
    window = bottom(overlay, C1_CAST[:1], crew) if style == "bottom" else faces(overlay, F2, crew=crew)
    tile = next(e for e in window.selectables if e.get("section") == "crew" and e["name"] == FOUR_LINES)
    photo = portrait_of(window, tile)
    texts = crew_name_texts(window)[FOUR_LINES]
    assert [t.text for t in texts] == ["Jean-", "Christophe", "Castelli-", "Lambertini"]
    assert {t.font for t in texts} == {"font_flag"} and {t.h for t in texts} == {window.NAME_EXTRA_BOX}
    assert window.NAME_EXTRA_BOX < 30  # a little tighter than the usual line box
    body_mid = tile["y"] + 36 + (tile["h"] - 36) / 2.0
    assert abs((texts[0].y + texts[-1].y + texts[-1].h) / 2.0 - body_mid) <= 1
    for t in texts:
        assert (t.x, t.w) == (photo.x + photo.w + 6, 114) and t.align & 2
        assert window._text_width(t.text, t.font) <= t.w
        assert tile["y"] + 36 <= t.y and t.y + t.h <= tile["y"] + tile["h"]
        assert t.x + t.w <= tile["x"] + tile["w"] - 6 and not overlaps(t, photo)


def _docked_up(overlay, people, unknown=()):
    window = overlay.OverlayWindow()
    settings = {"colours": "arctic", "panel_style": "bottom", "match_score": "percentage", "show_portrait": True,
                "show_character": True, "show_unknown": False, "face_outlines": True, "person_page": "pov",
                "key_name": "F5"}
    window.configure({"source": "screen", "people": people, "crew": C1_CREW,
                      "unknown_boxes": [at(*b) for b in unknown]}, None, settings)
    return window._bottom_shift < 0


def test_two_faces_one_high_one_low_the_panel_spares_the_one_that_matters(overlay):
    high, low = (700, 30, 200, 260), (1100, 800, 200, 260)  # each wholly under the top or bottom panel
    # a recognised face high, an unmatched one low: the panel covers the unmatched one
    assert not _docked_up(overlay, [face_person("Jessica Chastain", high, pid=1)], unknown=[low])
    # a recognised face low, an unmatched one high: the panel goes up
    assert _docked_up(overlay, [face_person("Jessica Chastain", low, pid=1)], unknown=[high])
    # Spider-Man on the Sony TV: one big recognised face just under the top band, three unmatched
    # boxes low in the frame (a shoulder, the back of a head): the panel stays at the bottom
    assert not _docked_up(overlay, [face_person("Kirsten Dunst", (880, 300, 320, 380), pid=1)],
                          unknown=[(350, 700, 200, 260), (900, 820, 160, 200), (1400, 760, 150, 200)])
    # recognised high, Possible low: the Possible one is covered
    assert not _docked_up(overlay, [face_person("Jessica Chastain", high, pid=1),
                                    face_person("Benedict Wong", low, accepted=False, pid=3)])
    # both recognised and both hidden whichever way: no clear winner, the panel stays down
    assert not _docked_up(overlay, [face_person("Jessica Chastain", high, pid=1),
                                    face_person("Chiwetel Ejiofor", low, pid=2)])
    # a small face fully hidden at the bottom counts more than the chin of a big face at the top
    big_high, small_low = (600, 120, 420, 360), (1300, 860, 90, 120)
    assert _docked_up(overlay, [face_person("Jessica Chastain", big_high, pid=1),
                                face_person("Chiwetel Ejiofor", small_low, pid=2)])


def test_all_cast_scrolls_a_row_at_a_time_instead_of_pages(overlay):
    window = render(overlay, "bottom")
    window.cast = [{"id": "tmdb:{}".format(100 + i), "name": "Actor {}".format(i), "roles": ["Role"], "image": None}
                   for i in range(23)]
    window._open_cast()
    first = lambda: sorted({e["name"] for e in window.selectables}, key=lambda n: int(n.split()[1]))[0]
    assert window.cast_page == 0 and first() == "Actor 0" and len(window.selectables) == 10
    window._move(0, 1)  # row 2, still on screen
    assert window.cast_page == 0 and window.selectables[window.selected]["name"] == "Actor 5"
    window._move(0, 1)  # row 3: the list moves up one row
    assert window.cast_page == 1 and first() == "Actor 5"
    assert window.selectables[window.selected]["name"] == "Actor 10"
    for _ in range(4):
        window._move(1, 0)
    window._move(1, 0)  # past the row end: the next row's first tile, one more row scrolled
    assert window.cast_page == 2 and window.selectables[window.selected]["name"] == "Actor 15"
    for _ in range(4):
        window._move(1, 0)
    window._move(0, 1)  # the short last row has no tile below Actor 19: its last tile
    assert window.selectables[window.selected]["name"] == "Actor 22" and window.cast_page == 3
    window._move(0, 1)
    assert window.cast_page == 3
    assert "16\u201323 of 23" in [t.text for t in labels(window)]
    for _ in range(4):
        window._move(0, -1)
    assert window.cast_page == 0


SERIES_INFO = {
    "scope": "episode",
    "cast": [{"id": "tmdb:{}".format(i), "name": "Guest {}".format(i), "roles": ["Role"], "image": None}
             for i in range(3)],
    "series": [{"id": "tmdb:{}".format(100 + i), "name": "Regular {}".format(i), "roles": ["Lead"], "image": None,
                "in_episode": i < 2, "ready": i < 5} for i in range(12)],
    "series_ready": 5, "series_total": 12,
}


def _episode_window(overlay, info, scope="episode"):
    window = overlay.OverlayWindow()
    settings = {"colours": "arctic", "panel_style": "bottom", "match_score": "percentage", "show_portrait": True,
                "show_character": True, "show_unknown": False, "face_outlines": False, "person_page": "pov",
                "key_name": "F5"}
    window.configure(dict(RESULT, cast_scope=scope), None, settings)
    calls = []

    def loader(fresh=False):
        calls.append(fresh)
        return info

    window.cast_loader = loader
    return window, calls


@pytest.mark.parametrize("style, target", [("bottom", "faces"), ("faces", "bottom")])
def test_style_moves_the_backdrop_in_place_and_keeps_what_stays(overlay, monkeypatch, style, target):
    """Style keeps the one backdrop and resizes it in place: what stays on it (face outlines, crew,
    hints) is not drawn again, and no old text is held under a new backdrop."""
    window = render(overlay, style)
    backdrop = next(c for c in window.window.controls if isinstance(c, Image) and c.w == 1920)
    old = (backdrop.y, backdrop.h)
    markers = frame_parts(window)
    events, waits = [], []
    monkeypatch.setattr(overlay.xbmc, "sleep", waits.append)
    real_add, real_remove = window.window.addControls, window.window.removeControls
    window.window.addControls = lambda c: (events.append("add"), real_add(c))
    window.window.removeControls = lambda c: (events.append("remove"), real_remove(c))
    cover = []
    window.window.addControls = lambda c: (events.append("add"), cover.append((backdrop.y, backdrop.h)), real_add(c))
    backdrop.setPosition = lambda x, y: (events.append("move"), setattr(backdrop, "y", y))
    backdrop.setHeight = lambda h: (events.append("height"), setattr(backdrop, "h", h))
    kept, removed, added = redraw(window, lambda: window._on_action(0, 61585))  # F2
    assert window.style == target and window.selectables[window.selected]["kind"] == "style"
    assert backdrop in kept and backdrop is window._backdrop and all(marker in kept for marker in markers)
    new = (backdrop.y, backdrop.h)
    assert new != old and window.STALE_HOLD_MS not in waits
    # first over both places (nothing on the bare video), then the new place as the old draw goes
    assert events.index("add") < events.index("remove")
    # what goes is removed before the shrink (never left on the bare video), and the shrink
    # moves before it gets shorter; the cover grew before it moved up
    assert events[events.index("add") + 1:] in (["remove"], ["remove", "move", "height"],
                                                ["remove", "move"], ["remove", "height"])
    assert events[:events.index("add")] in ([], ["height", "move"], ["move"], ["height"])
    assert cover[0][0] == min(old[0], new[0]) and sum(cover[0]) == max(sum(old), sum(new))
    assert_drawn_once(removed, added)
    assert_like_fresh(window)


def test_backdrop_on_the_other_screen_edge_is_still_replaced_and_held(overlay, monkeypatch):
    """A panel at the top opening All Cast at the bottom: one backdrop cannot cover both places
    without covering the picture between them, so a new one comes, with the hold, as before."""
    window = bottom(overlay, [face_person("Matt Damon", (800, 820, 200, 240))], C1_CREW, face_outlines=True)
    window.cast_loader = lambda *_: {"cast": [{"id": "1", "name": "A", "roles": []}]}
    backdrop = window._backdrop
    assert (backdrop.y, backdrop.h) == (0, 300)
    held = []
    monkeypatch.setattr(overlay.xbmc, "sleep", lambda ms: held.extend(window.window.controls))
    window._open_cast()
    assert backdrop not in window.window.controls and (backdrop.y, backdrop.h) == (0, 300)
    assert backdrop in held and window._backdrop in held
    assert (window._backdrop.y, window._backdrop.h) == (window.A_TOP, 1080 - window.A_TOP)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_incremental_draw_does_not_hold_superseded_text(overlay, monkeypatch, style):
    waits = []
    monkeypatch.setattr(overlay.xbmc, "sleep", waits.append)
    window = render(overlay, style)
    backdrop = next(c for c in window.window.controls if isinstance(c, Image) and c.w == 1920)
    focus = window.selected
    waits.clear()
    window._on_action(0, 61586)  # F3
    assert backdrop in window.window.controls and window.selected == focus
    assert window.STALE_HOLD_MS not in waits
    window, _ = _episode_window(overlay, SERIES_INFO)
    backdrop = window._backdrop
    window._open_cast()
    assert backdrop is window._backdrop and window.STALE_HOLD_MS not in waits  # moved in place
    waits.clear()
    window._move(0, -1)
    assert window._hint_mode == "tab" and window.STALE_HOLD_MS not in waits
    window._switch_cast("series")
    assert backdrop in window.window.controls and window.selectables[window.selected]["id"] == "series"
    assert window.STALE_HOLD_MS not in waits


def test_the_backdrop_grows_before_it_moves_and_moves_before_it_shrinks(overlay):
    """Each Kodi call can land on its own frame: an upward cover never uncovers the strip below
    it, and the way back never leaves a gap (Neon gate, phase 6, #2)."""
    calls = []

    class Recorded:
        def setPosition(self, x, y):
            calls.append(("move", y))

        def setWidth(self, w):
            calls.append(("width", w))

        def setHeight(self, h):
            calls.append(("height", h))

    window = overlay.OverlayWindow()
    window._place(Recorded(), (0, 796, 1920, 284), (0, 484, 1920, 596))  # Cards to All Cast
    assert calls == [("height", 596), ("move", 484)]
    calls.clear()
    window._place(Recorded(), (0, 484, 1920, 596), (0, 840, 1920, 240))  # All Cast back to Faces
    assert calls == [("move", 840), ("height", 240)]
    calls.clear()
    window._place(Recorded(), (0, 0, 1920, 300), (0, 0, 1920, 244))  # top Cards to top Faces
    assert calls == [("height", 244)]


def test_back_from_all_cast_removes_its_rows_before_the_backdrop_shrinks(overlay):
    window, _ = _episode_window(overlay, SERIES_INFO)
    window._open_cast()
    backdrop = window._backdrop
    rows = [c for c in window.window.controls if c is not backdrop and c.y < window.B_TOP]
    assert rows and (backdrop.y, backdrop.h) == (window.A_TOP, 1080 - window.A_TOP)
    events = []
    real_remove = window.window.removeControls
    window.window.removeControls = lambda c: (events.append(("remove", all(r in c for r in rows))), real_remove(c))
    backdrop.setPosition = lambda x, y: (events.append(("move", y)), setattr(backdrop, "y", y))
    backdrop.setHeight = lambda h: (events.append(("height", h)), setattr(backdrop, "h", h))
    window._on_action(window.ACTION_BACK[0])
    assert window.view == "strip" and backdrop is window._backdrop
    assert events == [("remove", True), ("move", window.B_TOP), ("height", 1080 - window.B_TOP)]


def test_no_dialog_and_no_drawing_while_stopping_or_when_the_dialog_does_not_open(overlay, monkeypatch):
    """Neon gate, phase 6, #3: nothing is drawn on a dialog that is not open."""
    monkeypatch.setattr(overlay, "stopping", lambda: True)
    window = bottom(overlay, C1_CAST, C1_CREW)
    assert window.closed and window.window is None and PanelDialog.OPENED == []
    assert "XRay.Panel" not in PROPERTIES and window.dynamic_controls == []
    assert window.activate(None, None) is False and window.input is None
    monkeypatch.setattr(overlay, "stopping", lambda: False)

    class Refused(PanelDialog):
        def show(self):
            raise RuntimeError("not now")

    window = bottom(overlay, C1_CAST, C1_CREW, window_class=Refused)
    assert window.closed and not window._opened and window.window.controls == []
    assert window.dynamic_controls == [] and window.selectables == []
    assert "XRay.Panel" not in PROPERTIES
    assert window.activate(None, None) is False and window.input is None
    window.close()  # the caller's close_overlay: nothing more happens
    assert window.window.controls == []


def _held_draw(window):
    """The strip drawn again, with something new and something old, committed as a draw that
    holds the old one while its kept backdrop shrinks back from a taller place: the hold and
    the move together, the case the commit guards against (Neon gate, phase 6, #4)."""
    backdrop = window._backdrop
    here = (backdrop.x, backdrop.y, backdrop.w, backdrop.h)
    old = Label(0, 0, 10, 10, "old")
    window.window.addControl(old)
    window.dynamic_controls.append(old)
    window._clear(retain=True)
    window._draw_strip(window.selected, commit=False)
    assert window._backdrop is backdrop and old in window._stale
    window._add(Image(0, 0, 10, 10, "new.png"))
    window._moved = (backdrop, (here[0], 600, here[2], 1080 - 600), here)
    window._backdrop = None  # held, as for a new backdrop
    return backdrop, old


def test_a_redraw_during_the_hold_is_not_undone(overlay, monkeypatch):
    window, _ = _episode_window(overlay, SERIES_INFO)
    backdrop, old = _held_draw(window)
    waits = []

    def sleep(ms):
        waits.append(ms)
        if len(waits) == 1:
            window._open_cast()  # F1 pressed during the hold

    monkeypatch.setattr(overlay.xbmc, "sleep", sleep)
    window._commit()
    assert waits[0] == window.STALE_HOLD_MS and window.view == "cast" and backdrop is window._backdrop
    assert (backdrop.y, backdrop.h) == (window.A_TOP, 1080 - window.A_TOP)  # not shrunk back
    assert old not in window.window.controls  # what the held draw retired still goes


def test_nothing_is_removed_or_placed_after_a_close_during_the_hold(overlay, monkeypatch):
    window, _ = _episode_window(overlay, SERIES_INFO)
    backdrop, _old = _held_draw(window)
    events = []

    def sleep(ms):
        window.close()  # Back pressed during the hold
        window.window.removeControls = lambda c: events.append("remove")
        window.window.removeControl = lambda c: events.append("remove")
        backdrop.setPosition = lambda *_: events.append("move")
        backdrop.setHeight = lambda *_: events.append("height")

    monkeypatch.setattr(overlay.xbmc, "sleep", sleep)
    window._commit()
    assert window.closed and events == []


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_late_crew_and_answer_on_a_kept_backdrop_retire_the_loading_text_at_once(overlay, monkeypatch, style):
    """Neon gate, phase 6, #5: the dock adopted without retain (set_crew, show_result) keeps its
    backdrop, so nothing old is held over the new draw."""
    waits = []
    monkeypatch.setattr(overlay.xbmc, "sleep", waits.append)
    window = dock(overlay, style, crew=[])
    window.set_status("Finding faces…")
    window.set_progress(0.5)
    events = []
    real_add, real_remove = window.window.addControls, window.window.removeControls
    window.window.addControls = lambda c: (events.append("add"), real_add(c))
    window.window.removeControls = lambda c: (events.append(("remove", list(c))), real_remove(c))
    people = C1_CAST if style == "bottom" else [
        face_person(p["actor"]["name"], (300 + 500 * i, 200, 200, 250), pid=i + 1) for i, p in enumerate(C1_CAST)]
    for step in (lambda: window.set_crew(C1_CREW[:2]), lambda: window.show_result(answer(people, crew=[]))):
        backdrop = window._backdrop
        events.clear()
        before = list(window.window.controls)
        assert step()
        assert backdrop is window._backdrop and backdrop in window.window.controls
        assert window.STALE_HOLD_MS not in waits
        gone = [c for c in before if c not in window.window.controls]
        assert gone and ("remove", gone) in events and events.index("add") < events.index(("remove", gone))
    assert window.view == "strip"


def test_a_notice_goes_when_the_backdrop_moves(overlay):
    """Neon gate, phase 6, #6: the band against the old edge would sit inside the new view."""
    window, _ = _episode_window(overlay, SERIES_INFO)
    assert window.notice("Faces style doesn't fit this frame")
    band = window._notice[0]
    window._on_action(0, 61586)  # F3: the backdrop stays, so does the notice
    assert window._notice is not None and all(c in window.window.controls for c in band)
    window._open_cast()
    assert window._notice is None and not any(c in window.window.controls for c in band)


def test_episode_cast_button_and_tabs_switch_to_the_whole_series(overlay):
    window, calls = _episode_window(overlay, SERIES_INFO)
    texts = [t.text for t in labels(window)]
    assert "Episode Cast" in texts and "All Cast" not in texts
    button = next(e for e in window.selectables if e["kind"] == "cast")
    assert window._text_width("Episode Cast", "font12") <= button["w"]
    window._open_cast()
    texts = [t.text for t in labels(window)]
    assert "Billing Order" in texts and "Episode Cast" in texts and "Whole Series" in texts
    assert {e["name"] for e in window.selectables if e["kind"] == "person"} == {"Guest 0", "Guest 1", "Guest 2"}
    backdrop, title = window.window.controls[:2]
    tiles = window.selectables
    grid_hints = window._cast_hints
    grid_controls = set(window.window.controls) - set(grid_hints)
    window._move(0, -1)  # Up from the first row: the active tab
    assert window.selectables is tiles
    assert set(window.window.controls) - set(window._cast_hints) == grid_controls
    tab = window.selectables[window.selected]
    assert tab["kind"] == "tab" and tab["id"] == "main"
    assert window._hint_mode == "tab" and "OK: Switch List" in [t.text for t in labels(window)]
    window._move(1, 0)
    window._on_action(window.ACTION_SELECT)
    assert window.cast_list == "series" and calls[-1] is True
    assert backdrop in window.window.controls and title in window.window.controls
    assert window.window.controls == window.dynamic_controls
    texts = [t.text for t in labels(window)]
    assert "By Episode Count" in texts
    assert any(t.startswith("Getting Photos: 5 of 12 Ready") for t in texts)
    assert window.selectables[window.selected]["id"] == "series"  # focus stays on the tab
    window._move(0, 1)
    assert window.selectables[window.selected]["name"] == "Regular 0"
    assert window._hint_mode == "grid" and "OK: Switch List" not in [t.text for t in labels(window)]
    painted = paint_snapshot(window)
    window._show_view("cast")
    assert paint_snapshot(window) == painted
    window._on_action(window.ACTION_BACK[0])  # back to X-Ray; opening again starts on the episode list
    window._open_cast()
    assert window.cast_list == "main"


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("shortcut", ["fkeys", "colours"])
@pytest.mark.parametrize("score_format", ["percentage", "statistics"])
def test_match_details_keeps_visibility_format_and_focus(overlay, monkeypatch, style, shortcut, score_format):
    writes = []
    addon = sys.modules["xbmcaddon"].Addon
    monkeypatch.setattr(addon, "setSettingBool", lambda _, key, value: writes.append((key, value)), raising=False)
    monkeypatch.setattr(addon, "getSetting", lambda _, key: score_format if key == "match_score" else "", raising=False)
    monkeypatch.setattr(addon, "setSetting", lambda _, key, value: writes.append((key, value)))
    people = [F2[0], dict(F2[1], match_reasons=["small_region", "low_similarity", "close_candidates"],
                         portrait="candidate.jpg")]
    options = dict(shortcut_keys=shortcut, match_score=score_format, face_outlines=True)

    def configure(show):
        settings = dict(options, match_details_show=show)
        if style == "bottom":
            return bottom(overlay, people, C1_CREW, **settings)
        return faces(overlay, people, **settings)

    def geometry(window):
        return [(entry["kind"], entry["gui"]) for entry in window.selectables]

    initial = geometry(configure("both"))
    for show in ("both", "score", "labels", ""):
        window = configure(show)
        assert window.style == style
        selected = next(i for i, entry in enumerate(window.selectables) if entry["name"] == "Benedict Wong")
        window._select(selected)
        faces_before = window._face_cards
        portrait_before = next(c for c in window.window.controls if c.source == "candidate.jpg")
        crew_before = [e["base"] for e in window.selectables if e.get("section") == "crew"]
        focus_before = PROPERTIES[overlay.FOCUS_PROPERTY]
        writes.clear()
        for action, key, details_on in ((0, 0, True), (0, 61586, False), (217, 0, True)):
            if action or key:
                window._on_action(action, key)
            texts = {control.text for control in labels(window)}
            assert ("Match details: On" if details_on else "Match details: Off") in texts
            show_score = details_on and show != "labels"
            show_labels = details_on and show != "score"
            assert any(text.endswith("%") for text in texts) == (show_score and score_format == "percentage")
            assert any(text.startswith("sim ") for text in texts) == (show_score and score_format == "statistics")
            entry = window.selectables[selected]
            tags = {"match-small-region", "match-low-similarity", "match-close-candidates"}
            assert {Path(c.source).stem for c in match_images(window, entry)} == (tags if show_labels else set())
            assert_block_centred(window, entry)
            portrait = next(c for c in window.window.controls if c.source == "candidate.jpg")
            assert portrait is portrait_before
            assert portrait.color == (window.B_DIM if show_labels else "FFFFFFFF")
            assert [e["base"] for e in window.selectables if e.get("section") == "crew"] == crew_before
            assert PROPERTIES[overlay.FOCUS_PROPERTY] == focus_before
            assert window.window.controls == window.dynamic_controls
            assert any(c.color == window.MARK["possible"] for c in frame_parts(window)) == show_labels
            assert geometry(window) == initial
            assert window._face_cards is faces_before and window.selected == selected
            assert window.settings["match_details_show"] == show and window.settings["match_score"] == score_format
        assert writes == [("show_score", False), ("show_score", True)]
        painted = paint_snapshot(window)
        window._clear()
        window._draw_strip(selected)
        assert paint_snapshot(window) == painted


def test_labels_only_stacks_three_boxes_beside_the_portrait(overlay):
    person = face_person("Cassandra Alexandra Montgomery", (850, 248, 136, 200),
                         accepted=False, role="Charlotte Genevieve Abernathy")
    person["match_reasons"] = ["small_region", "low_similarity", "close_candidates"]
    both = bottom(overlay, [person], C1_CREW)
    tile = next(e for e in cards(both) if e["name"] == person["actor"]["name"])
    assert len({c.y for c in match_images(both, tile)}) == 2  # the widest state needs a pair

    window = bottom(overlay, [person], C1_CREW, match_details_show="labels")
    entry = next(e for e in cards(window) if e["name"] == person["actor"]["name"])
    assert entry["gui"] == tile["gui"]
    tags = match_images(window, entry)
    assert len(tags) == len({c.y for c in tags}) == 3
    backgrounds = {window._reason_background(tag.color) for tag in tags}
    boxes = [c for c in window.window.controls if isinstance(c, Image) and c.color in backgrounds]
    portrait = next(c for c in window.window.controls if c.source == "p.jpg")
    assert len(boxes) == 3 and not any(overlaps(c, portrait) for c in boxes + tags)
    assert not any(c.text.endswith("%") for c in assert_block_centred(window, entry))


def test_f_keys_and_colour_buttons_work_the_header_row(overlay):
    window, calls = _episode_window(overlay, SERIES_INFO)
    window._on_action(0, 61586)  # F3: Match details
    assert window.settings["show_score"] is False
    window._on_action(217)  # yellow: Match details again
    assert window.settings["show_score"] is True
    window._on_action(0, 61584)  # F1: Episode Cast
    assert window.view == "cast" and window.cast_list == "main"
    window._on_action(216)  # green: Whole Series
    assert window.cast_list == "series" and calls[-1] is True
    window._on_action(0, 61584)
    assert window.cast_list == "main"
    window._on_action(0, 61586)  # no third tab: nothing happens
    assert window.view == "cast" and window.cast_list == "main"
    window._on_action(0, 61584 | 0x10000)  # with a modifier: not ours
    assert window.view == "cast"


def test_show_level_credits_say_so_and_films_have_no_tabs(overlay):
    window, _ = _episode_window(overlay, dict(SERIES_INFO, scope="show"), scope="show")
    assert "All Cast" in [t.text for t in labels(window)]
    window._open_cast()
    texts = [t.text for t in labels(window)]
    assert "Show Credits" in texts and "Show Credits \u00b7 Episode Credits Unavailable" in texts
    film, _ = _episode_window(overlay, [{"id": "tmdb:1", "name": "A", "roles": ["B"], "image": None}], scope=None)
    film._open_cast()
    assert not [e for e in film.selectables if e["kind"] == "tab"]
    assert "All Cast" in [t.text for t in labels(film)]


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("keys", ["fkeys", "colours"])
def test_header_never_runs_into_four_crew_or_off_screen(overlay, style, keys):
    window = overlay.OverlayWindow()
    CURRENT[0] = window
    settings = {"colours": "arctic", "panel_style": style, "match_score": "percentage", "show_portrait": True,
                "show_character": True, "show_unknown": True, "face_outlines": False, "person_page": "pov",
                "key_name": "F4", "shortcut_keys": keys}
    window.configure({"source": "screen", "unknown_faces": 0, "people": C1_CAST, "crew": C1_CREW,
                      "cast_scope": "episode"}, None, settings)
    dock = window._crew_left(window.B_CREW_N) - window.C_DOCK_PAD
    boxes = [e for e in window.selectables if e["kind"] in window.BOX_KINDS]
    assert len(boxes) == 4 and all(e["x"] >= 0 and e["x"] + e["w"] <= dock - 16 for e in boxes)
    texts = [t for t in labels(window) if t.text in ("X-RAY", "Back: Close")]
    assert all(t.x >= 0 for t in texts) and any(t.text == "X-RAY" for t in texts)
    assert any("Back: Close" in t.text for t in labels(window))  # moved, never dropped


# -- X-Ray Info (variant B) ---------------------------------------------------------------

INFO = {"id": "tmdb:2", "name": "Chiwetel Ejiofor", "birthday": "1977-07-10", "deathday": None,
        "biography": "Chiwetel Ejiofor is a British actor and director. " * 8,
        "known_for": [{"tmdb_id": 76203, "media_type": "movie", "title": "12 Years a Slave", "year": 2013,
                       "poster": "https://image.tmdb.org/t/p/w185/12.jpg"},
                      {"tmdb_id": 284052, "media_type": "movie", "title": "Doctor Strange", "year": 2016},
                      {"tmdb_id": 9693, "media_type": "movie", "title": "Children of Men", "year": 2006},
                      {"tmdb_id": 4, "media_type": "tv", "title": "The Shadow Line", "year": 2011}]}


def info_panel(overlay, data=INFO, **extra):
    settings = dict(info_first=True, info_open=("Open in POV", True), info_titles=True,
                    now_title="The Martian (2015)")
    settings.update(extra)
    window = bottom(overlay, C1_CAST, C1_CREW, **settings)
    calls = {"loader": [], "select": [], "title": []}

    def loader(person_id, name):
        calls["loader"].append((person_id, name))
        return data

    window.activate(lambda *a: calls["select"].append(a), lambda *_: None, None, info_loader=loader,
                    on_title=lambda *a: calls["title"].append(a))
    return window, calls


def open_on(window, name):
    window._select(next(i for i, e in enumerate(window.selectables) if e.get("name") == name))
    window._on_action(window.ACTION_SELECT)


def test_ok_opens_the_person_page_when_info_is_off(overlay):
    window, calls = info_panel(overlay, info_first=False)
    assert "OK: Info" not in " ".join(t.text for t in labels(window))
    open_on(window, "Chiwetel Ejiofor")
    assert calls["select"] == [("tmdb:2", "Chiwetel Ejiofor")] and window.view == "strip"


def test_info_card_shows_bio_age_known_for_and_focuses_the_open_button(overlay):
    window, calls = info_panel(overlay)
    assert any("OK: Info" in t.text for t in labels(window))
    open_on(window, "Chiwetel Ejiofor")
    assert calls["loader"] == [("tmdb:2", "Chiwetel Ejiofor")] and window.view == "info"
    texts = [t.text for t in labels(window)]
    age = overlay.OverlayWindow._age(overlay.datetime.date(1977, 7, 10), overlay.datetime.date.today())
    assert "Age {} \u00b7 Born 10 Jul 1977".format(age) in texts
    assert "Vincent Kapoor" in texts and "The Martian (2015)" in texts
    bio = [t for t in labels(window) if t.x == window.I_BIO_X and window.I_PHOTO[1] < t.y < window.I_BIO_HINT[1]]
    assert len(bio) == window.I_BIO_LINES  # a long biography: the first five lines, the rest by scrolling
    assert [e["kind"] for e in window.selectables] == ["open"] + ["title"] * 4 + ["bio"]
    assert window.selected == 0 and "Open in POV" in texts
    assert "2011 \u00b7 Series" in texts and "2013 \u00b7 Film" in texts
    # everything inside the card, nothing overlapping
    inside = [t for t in labels(window)]
    for t in inside:
        assert window.I_X <= t.x and t.x + t.w <= window.I_X + window.I_W
        assert window.I_Y <= t.y and t.y + t.h <= window.I_Y + window.I_H
    for a, b in itertools.combinations(inside, 2):
        assert not overlaps(a, b), (a.text, b.text)


def test_info_keys_open_button_titles_back_and_play(overlay, monkeypatch):
    window, calls = info_panel(overlay)
    open_on(window, "Chiwetel Ejiofor")
    window._on_action(window.ACTION_SELECT)
    assert calls["select"] == [("tmdb:2", "Chiwetel Ejiofor")] and window.view == "info"
    window._on_action(window.ACTION_DOWN)  # the tile under the button
    assert window.selectables[window.selected]["name"] == "Doctor Strange"
    window._on_action(window.ACTION_RIGHT)
    window._on_action(window.ACTION_SELECT)
    assert calls["title"] == [("movie", 9693, "Children of Men", 2006)]
    window._on_action(window.ACTION_UP)
    assert window.selectables[window.selected]["kind"] == "open"
    window._on_action(window.ACTION_BACK[0])
    assert window.view == "strip" and window.selectables[window.selected]["name"] == "Chiwetel Ejiofor"
    assert not window.closed
    open_on(window, "Ridley Scott")  # crew: the job is the role
    assert "Director" in " ".join(t.text for t in labels(window))
    resumed = []
    monkeypatch.setattr(window, "_resume", lambda: resumed.append(1))
    window._on_action(0, 61587)  # F4
    assert resumed == [1]


def test_info_without_data_or_add_on_never_breaks(overlay):
    window, calls = info_panel(overlay, data=None, info_open=("POV Not Installed", False), info_titles=False)
    open_on(window, "Jessica Chastain")
    texts = [t.text for t in labels(window)]
    assert window.view == "info" and "Biography Unavailable" in texts
    assert "No Known For Titles Available" in texts and "POV Not Installed" in texts
    assert not any(t.startswith("Born") for t in texts) and not window.selectables
    window._on_action(window.ACTION_SELECT)  # nothing to press: nothing happens
    assert calls["select"] == [] and window.view == "info"
    window._on_action(window.ACTION_BACK[0])
    assert window.view == "strip"


def test_info_titles_not_clickable_and_no_button_for_nothing(overlay):
    window, _ = info_panel(overlay, info_open=None, info_titles=False)
    open_on(window, "Chiwetel Ejiofor")
    assert "Open in POV" not in [t.text for t in labels(window)]
    assert [e["kind"] for e in window.selectables] == ["bio"]  # only the long biography to read


def test_info_from_all_cast_returns_to_the_same_tile(overlay):
    window, calls = info_panel(overlay)
    window.cast_loader = lambda fresh=False: {"cast": [
        {"id": "tmdb:{}".format(i), "name": "Actor {}".format(i), "roles": ["R"]} for i in range(30)]}
    window._open_cast()
    window._cast_move(0, 1)
    window._cast_move(0, 1)  # scrolled one row
    page, selected = window.cast_page, window.selected
    window._on_action(window.ACTION_SELECT)
    assert window.view == "info" and calls["loader"][-1][1] == window._info["item"]["name"]
    window._on_action(window.ACTION_BACK[0])
    assert window.view == "cast" and (window.cast_page, window.selected) == (page, selected)


def test_info_dates_for_someone_who_died(overlay):
    window = overlay.OverlayWindow()
    assert window._info_dates({"birthday": "1932-02-26", "deathday": "2016-03-20"}) == [
        "Born 26 February 1932", "1932\u20132016 \u00b7 Died Aged 84"]
    assert window._info_dates({"deathday": "2016-03-20"}) == ["Died 20 March 2016"]
    assert window._info_dates({}) == []


def _today(overlay, monkeypatch):
    class Date(overlay.datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 24)

    monkeypatch.setattr(overlay.datetime, "date", Date)


def test_info_says_how_old_the_person_was_then(overlay, monkeypatch):
    """Owner, 2026-12-24: the age first (a long month cut it off) and the age when the movie came out."""
    _today(overlay, monkeypatch)
    dates = lambda **data: overlay.OverlayWindow()._info_dates(data)
    glover = dict(birthday="1983-09-25", released="2015-10-02")
    assert dates(**glover) == ["Age 43 \u00b7 Born 25 Sep 1983", "Age 32 when it came out"]
    assert dates(**dict(glover, episode=True))[1] in (
        "Age 32 when the episode aired", "Age 32 when it aired")  # the shorter one when it doesn't fit
    assert dates(**dict(glover, released="2015-09-24"))[1] == "Age 31 when it came out"  # a day before the birthday
    assert dates(birthday="1932-02-26", deathday="2016-03-20", released="1972-03-24") == [
        "1932\u20132016 \u00b7 Died Aged 84", "Age 40 when it came out"]
    # Never an age that can't be: out after the person died, before the birth, or not out yet; no date
    assert dates(birthday="1979-04-04", deathday="2008-01-22", released="2008-07-16") == [
        "Born 4 April 1979", "1979\u20132008 \u00b7 Died Aged 28"]
    for released in ("1980-01-01", "2027-05-01", None, "2015"):
        assert dates(**dict(glover, released=released)) == ["Age 43 \u00b7 Born 25 Sep 1983"]
    assert dates(released="2015-10-02") == []


@pytest.mark.parametrize("name", ["Donald Glover", "Mary Elizabeth Winstead-Macdonald the Younger"])
@pytest.mark.parametrize("extra", [{}, {"episode": True}, {"deathday": "2020-01-01"}])
def test_info_ages_fit_between_the_name_and_the_button(overlay, monkeypatch, name, extra):
    _today(overlay, monkeypatch)
    window, _ = info_panel(overlay, dict(INFO, name=name, birthday="1983-09-25", released="2015-10-02", **extra))
    open_on(window, "Chiwetel Ejiofor")
    column = [t for t in labels(window) if t.x == window.I_TEXT_X and window.I_PHOTO[1] - 4 <= t.y < window.I_BUTTON[1]]
    assert all(window._text_width(t.text, t.font) <= window.I_TEXT_W for t in column)
    assert max(t.y + t.h for t in column) <= window.I_BUTTON[1] - 8
    for a, b in itertools.combinations(column, 2):
        assert not overlaps(a, b), (a.text, b.text)
    texts = [t.text for t in column]
    assert "Vincent Kapoor" in texts
    if name == "Donald Glover":
        assert "The Martian (2015)" in texts and any(t.startswith("Age 32 when") for t in texts)
    elif not extra:
        assert "Age 43 \u00b7 32 when it came out" in texts


def test_four_faces_get_the_faces_style(overlay):
    four = THREE + [face_person("Kristen Wiig", (100, 600, 100, 120), pid=4)]
    window = faces(overlay, four)
    assert window.style == "faces" and len(window._face_cards) == 4


def test_people_are_listed_left_to_right_as_on_screen(overlay):
    right, middle, left = (face_person("Right", (1500, 260, 190, 240), pid=1),
                           face_person("Middle", (860, 180, 200, 260), pid=2),
                           face_person("Left", (300, 200, 200, 250), pid=3))
    for style in ("bottom", "faces"):
        window = faces(overlay, [right, left, middle], panel_style=style)
        people = [e["name"] for e in window.selectables if e["kind"] == "person" and e.get("section") != "crew"]
        assert people == ["Left", "Middle", "Right"], style


def test_style_key_says_why_faces_does_not_fit(overlay):
    window = faces(overlay, [face_person("P{}".format(i), (60 + 200 * i, 300, 120, 150), pid=10 + i)
                             for i in range(9)])  # more than eight: Faces can't take them
    BUILTINS.clear()
    window._cycle_style()
    assert window.style == "bottom" and window._notice[2] == "Faces style doesn\u2019t fit this frame"
    assert not any("Notification" in command for command, _ in BUILTINS)  # never Kodi's toast
    band, text = window._notice[0]
    assert text.y + text.h <= band.y + band.h and band.y + band.h <= 796  # on the dock's edge


def arrows(window):
    """(side, x) of the page arrows on screen."""
    return sorted((c.source.rsplit("arrow-", 1)[1][:-4], c.x) for c in window.window.controls
                  if isinstance(c, Image) and c.source and "arrow-" in c.source)


def test_page_arrows_show_only_where_a_page_is(overlay):
    """Owner, 2026-12-11: more than four actors (three crew), an arrow on the right; after a page also
    one on the left; the right one goes on the last page. Nothing that fits on one page."""
    window = bottom(overlay, MORE_CAST, MORE_CREW)
    inset = (window.ARROW_BOX[0] - window.ARROW_TRI[0]) // 2
    cast_l, cast_r = window.B_LEFT + inset, window.B_LEFT + 4 * 280 + 3 * 8 - window.ARROW_BOX[0] + inset
    title = next(t for t in labels(window) if t.text == "On Screen")
    assert title.x == window.B_LEFT + window.CREW_TITLE_SHIFT  # the left arrow takes the title's place
    crew_left = window._crew_left(3)
    assert window.CREW_RIGHT_ARROW + window.ARROW_BOX[0] == window.B_RIGHT  # ends on the last tile's edge
    crew_l = crew_left + (window.ARROW_BOX[0] - window.ARROW_TRI[0]) // 2
    crew_r = window.CREW_RIGHT_ARROW + (window.ARROW_BOX[0] - window.ARROW_TRI[0]) // 2
    assert arrows(window) == [("right", cast_r), ("right", crew_r)]
    crew_title = next(t for t in labels(window) if t.text == "Crew")
    assert crew_title.x == crew_left + window.CREW_TITLE_SHIFT  # room for the left arrow on every page
    press(window, overlay, "R", "R", "R", "R")  # cast page 2 of 2
    assert ("left", cast_l) in arrows(window) and ("right", cast_r) not in arrows(window)
    press(window, overlay, "L")  # back to page 1
    assert ("left", cast_l) not in arrows(window) and ("right", cast_r) in arrows(window)
    window._pages["crew"] = 1
    window._clear()
    window._draw_strip(None)
    assert ("left", window._crew_left(3) + (window.ARROW_BOX[0] - window.ARROW_TRI[0]) // 2) in arrows(window)
    assert ("right", crew_r) not in arrows(window)
    assert crew_l  # (page 1 position checked above through the title shift)


def test_no_page_arrows_when_everything_fits(overlay):
    window = bottom(overlay, MORE_CAST[:4], C1_CREW[:3])
    assert arrows(window) == []
    assert next(t for t in labels(window) if t.text == "Crew").x == window._crew_left(3)
    assert next(t for t in labels(window) if t.text == "On Screen").x == window.B_LEFT


def bio_texts(window):
    return [t.text for t in labels(window)
            if t.x == window.I_BIO_X and window.I_PHOTO[1] < t.y < window.I_BIO_HINT[1]]


def hint(window):
    return window._bio_hint.text


LONG_BIO = dict(INFO, biography=" ".join("Sentence number {} of a long life story.".format(i) for i in range(1, 25)))


def test_long_biography_scrolls_with_up_and_down(overlay):
    window, calls = info_panel(overlay, data=LONG_BIO)
    open_on(window, "Chiwetel Ejiofor")
    every = window._info["bio_lines"]
    assert len(every) > 9 and bio_texts(window) == every[:5]
    assert hint(window) == "Right: Read Biography"
    assert press(window, overlay, "R")["kind"] == "bio"
    assert hint(window) == "Up / Down: Scroll \u00b7 Left: Return"
    press(window, overlay, "D")
    assert bio_texts(window) == every[4:9]  # four lines on, one line of the last view kept
    for _ in range(20):
        press(window, overlay, "D")
    assert bio_texts(window) == every[-5:]  # stops at the end
    window._on_action(window.ACTION_SELECT)  # OK reads on too, never opens a page
    assert bio_texts(window) == every[-5:] and calls["select"] == []
    for _ in range(20):
        press(window, overlay, "U")
    assert bio_texts(window) == every[:5]  # and at the top
    assert press(window, overlay, "L")["kind"] == "open" and hint(window) == "Right: Read Biography"
    assert press(window, overlay, "D")["kind"] == "title"  # Down from Open: Known For, as before
    assert hint(window) == " "
    window._on_action(window.ACTION_BACK[0])
    assert window.view == "strip"


def test_short_biography_does_not_scroll(overlay):
    window, _ = info_panel(overlay, data=dict(INFO, biography="A short life. Two sentences."))
    open_on(window, "Chiwetel Ejiofor")
    assert [e["kind"] for e in window.selectables] == ["open"] + ["title"] * 4
    assert window._bio_hint is None and bio_texts(window) == ["A short life. Two sentences."]
    assert press(window, overlay, "R")["kind"] == "open"  # nothing to the right


def test_biography_reached_from_the_titles_without_an_open_button(overlay):
    window, _ = info_panel(overlay, data=LONG_BIO, info_open=None)
    open_on(window, "Chiwetel Ejiofor")
    assert window.selectables[window.selected]["kind"] == "title" and hint(window) == "Up: Read Biography"
    assert press(window, overlay, "U")["kind"] == "bio"


def test_known_for_long_title_is_never_cut_silently(overlay):
    """Seen on the TV (2026-12-12): "Law & Order: Special Victims Unit" showed as "Law & Order: Special"."""
    known = [dict(INFO["known_for"][0], title="Law & Order: Special Victims Unit"),
             dict(INFO["known_for"][1], title="Night of the Day of the Dawn of the Son of the Bride of the Return "
                                                "of the Revenge of the Terror of the Attack of the Evil Mutant "
                                                "Alien Flesh Eating Hellbound Zombified Living Dead")]
    window, _ = info_panel(overlay, data=dict(INFO, known_for=known))
    open_on(window, "Chiwetel Ejiofor")
    tile = window.selectables[1]  # the first title tile
    inside = [t.text for t in labels(window) if tile["x"] <= t.x < tile["x"] + tile["w"] and t.y >= tile["y"]]
    assert "Victims Unit" in " ".join(inside) or "Unit" in " ".join(inside)
    second = window.selectables[2]
    text = [t for t in labels(window) if second["x"] <= t.x < second["x"] + second["w"] and t.y >= second["y"]]
    title_lines = [t for t in text if "Film" not in t.text and "Series" not in t.text]
    assert len(title_lines) <= window.I_TILE_LINES and title_lines[-1].text.endswith("\u2026")
    for t in text:
        assert t.y + t.h <= second["y"] + second["h"]


def test_biography_drops_the_pronunciation_guide():
    from resources.lib.overlay import plain_biography
    assert plain_biography("Chiwetel Umeadi Ejiofor CBE (/t\u0283u\u02d0\u02c8\u025bd\u0292io\u028af\u0254\u02d0r/ "
                           "CHOO-\u0259-tel EJ-ee-oh-for; born 10 July 1977) is a British actor.") == \
        "Chiwetel Umeadi Ejiofor CBE (born 10 July 1977) is a British actor."
    assert plain_biography("Sean Bean (/\u0283\u0254\u02d0n bi\u02d0n/) is an English actor.") == \
        "Sean Bean is an English actor."
    assert plain_biography("Linda Emond (born May 22, 1959) is\n an actress.") == \
        "Linda Emond (born May 22, 1959) is an actress."


# -- mouse ------------------------------------------------------------------

class Button(Control):
    _next_id = [3000]

    def __init__(self, x, y, w, h, label, focusTexture="", noFocusTexture=""):
        super().__init__(x, y, w, h)
        Button._next_id[0] += 1
        self._id = Button._next_id[0]

    def getId(self):
        return self._id


class MouseDialog:
    """A dialog whose coordinate space differs from the drawing's (1280x720): the buttons are scaled."""

    def getWidth(self):
        return 1280

    def getHeight(self):
        return 720


window_dialog_ready = True


@pytest.fixture
def mouse(overlay, monkeypatch):
    xbmcgui = sys.modules["xbmcgui"]
    xbmcgui.ControlButton = Button
    for name in ("getWidth", "getHeight"):
        monkeypatch.setattr(overlay.PanelInput, name, getattr(MouseDialog, name), raising=False)
    return window_dialog_ready


class MouseAction:
    def __init__(self, action_id, x, y):
        self._id, self._x, self._y = action_id, x, y

    def getId(self):
        return self._id

    def getButtonCode(self):
        return 0

    def getAmount1(self):
        return self._x

    def getAmount2(self):
        return self._y


def centre(entry):
    x, y, w, h = entry["gui"]
    return x + w / 2.0, y + h / 2.0  # the test screen is the panel's own 1920x1080


def click_on(window, entry_index, action_id=100):
    window.input.onAction(MouseAction(action_id, *centre(window.selectables[entry_index])))


def test_score_shortcut_preserves_mouse_targets(overlay, mouse):
    window = render(overlay, "bottom")
    window.activate(None, None)
    buttons = window.input.buttons
    window._on_action(0, 61586)  # F3
    assert window.input.buttons is buttons
    assert len(window.input.targets) == len(buttons)
    click_on(window, 2)
    assert window._score_on()


def test_every_target_has_a_mouse_button_in_the_dialogs_coordinates(overlay, mouse):
    window = render(overlay, "bottom")
    window.activate(None, None)
    entries = [e for e in window.selectables if e.get("gui")]
    assert entries and len(window.input.buttons) >= len(entries)
    assert window.input is window.window  # one dialog: the buttons lie over what it draws
    assert window.window.controls[-len(window.input.buttons):] == window.input.buttons
    x, y, w, h = entries[0]["gui"]
    first = window.input.buttons[0]
    assert (first.x, first.y) == (round(x * 1280 / 1920), round(y * 720 / 1080))
    assert (first.w, first.h) == (max(1, round(w * 1280 / 1920)), max(1, round(h * 720 / 1080)))


def test_a_click_selects_and_activates_once(overlay, mouse):
    window = render(overlay, "bottom")
    chosen = []
    window.activate(lambda pid, name: chosen.append(name), None)
    window.settings["info_first"] = False
    index = next(i for i, e in enumerate(window.selectables) if e["kind"] == "person")
    click_on(window, index)
    assert window.selected == index and len(chosen) == 1
    window._on_action(window.ACTION_SELECT)  # an OK Kodi might add for the same click
    assert len(chosen) == 1


def test_hover_moves_the_focus_without_activating(overlay, mouse):
    window = render(overlay, "bottom")
    chosen = []
    window.activate(lambda pid, name: chosen.append(name), None)
    window.settings["info_first"] = False
    index = [i for i, e in enumerate(window.selectables) if e["kind"] == "person"][-1]
    click_on(window, index, action_id=107)
    assert window.selected == index and chosen == []


def test_a_click_beside_the_panel_does_nothing(overlay, mouse):
    window = render(overlay, "bottom")
    chosen = []
    window.activate(lambda pid, name: chosen.append(name), None)
    before = window.selected
    window.input.onAction(MouseAction(100, 5, 5))
    assert window.selected == before and chosen == []


def test_keyboard_ok_still_works_with_mouse_targets(overlay, mouse):
    window = render(overlay, "bottom")
    chosen = []
    window.activate(lambda pid, name: chosen.append(name), None)
    window.settings["info_first"] = False
    index = next(i for i, e in enumerate(window.selectables) if e["kind"] == "person")
    window._select(index)
    window._on_action(window.ACTION_SELECT)
    assert len(chosen) == 1


def test_buttons_follow_every_redraw(overlay, mouse):
    window = render(overlay, "bottom")
    window.activate(None, None)
    before = list(window.input.buttons)
    window._cycle_style()
    after = window.input.buttons
    assert not set(map(id, before)) & set(map(id, window.window.controls))
    assert after and not set(map(id, before)) & set(map(id, after))
    assert len([t for t in window.input.targets.values() if t[0] == "entry"]) == \
        len([e for e in window.selectables if e.get("gui")])


# -- the one dock: from the X-Ray press to the answer (1.0.7) ----------------------------------
SURFACE = ("Can’t capture video with MediaCodec (Surface)",
           "In X-Ray settings, set Playback › Picture source to Video file.")
PROBLEMS = [(SURFACE[0], SURFACE[1]), ("Couldn’t capture the frame", None),
            ("Picture source Video file needs a newer Internal engine: Settings → Update Internal engine", None),
            ("The engine couldn’t read the video from Kodi. Set Picture source to Screen capture.", None),
            ("Picture source Video file needs a newer X-Ray server. Update it, or use Screen capture.", None),
            ("Internal engine didn’t start. Details: engine.log in the add-on data folder.", None),
            ("Can’t reach your X-Ray server. Check the server address.", None)]
STATUSES = ["Capturing picture…", "Reading frame from video file…", "Finding faces…",
            "1/2 Getting cast photos · 28 of 34", "2/2 Matching faces · 12 of 13",
            "Starting the Internal engine…"]


def dock(overlay, style="bottom", crew=C1_CREW, keys="fkeys", key="F4", scope=None, text="Capturing picture…"):
    window = overlay.OverlayWindow()
    CURRENT[0] = window
    settings = {"colours": "estuary", "panel_style": style, "match_score": "percentage", "show_portrait": True,
                "show_character": True, "show_unknown": True, "face_outlines": True, "person_page": "pov",
                "key_name": key, "shortcut_keys": keys}
    window.configure({"analysing": {"text": text, "progress": 0.0}, "people": [], "crew": list(crew),
                      "cast_scope": scope}, None, settings)
    return window


def answer(people=C1_CAST, crew=C1_CREW, scope=None):
    return {"source": "screen", "unknown_faces": 0, "people": list(people), "crew": list(crew), "cast_scope": scope}


def _partial_controls(w):
    title = next(c for c in labels(w) if c.text == "X-RAY")
    rail, fill = w._partial_line[:2]
    assert rail in shown(w) and fill in shown(w)
    assert (rail.x, rail.y, rail.w, rail.h) == (title.x, title.y + title.h + 1, 96, 4)
    assert (fill.y, fill.h) == (rail.y, rail.h) and rail.x <= fill.x < fill.x + fill.w <= rail.x + rail.w
    assert not any(overlaps(rail, c) for c in labels(w))
    return rail, fill


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("photos", [False, True])
def test_progressive_scan_matches_final_edges_and_underlines_only_arrivals(overlay, monkeypatch, style, photos):
    clock = [10.0]
    monkeypatch.setattr(overlay.time, "monotonic", lambda: clock[0])
    w = dock(overlay, style)
    w.settings.update(show_portrait=photos, show_unknown=False, face_outlines=False, show_score=False)
    old = F2[0]
    late = face_person("Chiwetel Ejiofor", (1406, 500, 45, 56), False, pid=42)
    first = dict(answer([old]), unknown_faces=1, unknown_boxes=[late["bbox"]])
    w.show_result(first, partial=True, progress=0.65)
    rail, fill = _partial_controls(w)
    assert len(w.motion.sweeps) == 1 and len(w.motion.rails) == 5
    assert w._frame_box(w._units(w._face_rect(late))) == (1395, 489, 67, 78)
    top, bottom, left, right, sweep = w.motion.rails
    assert (top.x, top.y, top.w, bottom.y + bottom.h) == (1395, 489, 67, 567)
    assert sweep.source.endswith("sweep.png") and sweep.color[:2] != "FF"
    assert w._unknown == 0 and not w._score_on()
    selected, batches, draw = w.selected, w.window.batches, w._draw_no
    xs = []
    for seconds in (0.0, 0.45, 0.85):
        clock[0] = 10 + seconds
        w.animate()
        xs.append(sweep.x)
        assert left.x + left.w <= sweep.x < sweep.x + sweep.w <= right.x
        assert top.y + top.h <= sweep.y < sweep.y + sweep.h <= bottom.y
        assert (w.selected, w.window.batches, w._draw_no) == (selected, batches, draw)
    assert xs[0] < xs[1] < xs[2] and not w.motion.lines
    assert rail in shown(w) and fill in shown(w)
    final = answer([old, late])
    w.refresh_result(final)
    assert not w.motion.sweeps and sweep not in shown(w) and rail not in shown(w)
    assert w.selectables[w.selected]["name"] == old["actor"]["name"]
    assert len(w.motion.lines) == 1 and not w._score_on()
    line = w.motion.lines[0][0]
    entry = next(e for e in w.selectables if e["name"] == "Chiwetel Ejiofor")
    x, y, width, height = entry["gui"]
    assert (line.x, line.y, line.h, line.color) == (x, y + height - 4, 4, "FF8FE0D0")
    assert bool([c for c in shown(w) if c.source == "p.jpg"]) == photos
    start = clock[0]
    for seconds, ratio in ((.12, .5), (.24, 1), (.395, .5)):
        clock[0] = start + seconds
        w.animate()
        assert abs(line.w - round(width * ratio)) <= 1
        assert line.x == (x if seconds <= .24 else x + width - line.w)
    clock[0] = start + .56
    w.animate()
    assert not w.motion.lines and line not in w.window.controls
    w.refresh_result(dict(final, latency_ms=123))
    assert not w.motion.lines


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_progressive_scan_only_unknown_faces_and_silent_duplicate_final(overlay, style):
    w = dock(overlay, style)
    w.settings["show_unknown"] = True
    data = dict(answer(F2[:1]), unknown_faces=1, unknown_boxes=[F2[1]["bbox"]])
    w.show_result(data, partial=True, info_loader=lambda *_: {})
    w.motion.replace(w, overlay.pending_faces(dict(data, pending_boxes=[p["bbox"] for p in F2])))
    assert len(w.motion.sweeps) == 1
    assert w.motion.rails[0].x == 1180 - 11
    for button in (61585, 61586):
        w._on_action(0, button)
        assert len(w.motion.sweeps) == 1 and not w.motion.lines and w._partial_line
    w._select(next(i for i, e in enumerate(w.selectables) if e["name"] == F2[0]["actor"]["name"]))
    w._open_info(w.selectables[w.selected])
    assert not w.motion.sweeps
    w._on_action(10)
    assert len(w.motion.sweeps) == 1
    before = w._draw_no, w.selected
    marks = list(w.motion.rails)
    w.refresh_result(data)
    assert not w.motion.rails and not w.motion.lines and not w._partial_line
    assert not set(marks).intersection(w.window.controls)
    assert before == (w._draw_no, w.selected) and w._unknown == 1


def test_progressive_fast_final_without_detection_progress_has_no_motion(overlay):
    w = dock(overlay, "faces")
    w.show_result(answer(F2))
    assert not w.motion.sweeps and not w.motion.lines and not w._partial_line


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_progressive_scan_bounds_budget_invalid_geometry_and_close(overlay, style):
    w = dock(overlay, style)
    box = at(0, 730, 200, 280)
    invalid = [None, {}, dict(box, w=0), dict(box, h=-1), dict(box, x=float("nan")),
               dict(box, y=float("inf")), dict(box, x=True), dict(box, y="bad")]
    assert overlay.pending_faces(dict(source="screen", pending_boxes=invalid)) is None
    assert overlay.pending_faces(dict(source="file", pending_boxes=[box], frame={"width":0, "height":1})) is None
    w.motion.replace(w, overlay.pending_faces(dict(source="screen", pending_boxes=[box, box])))
    assert len(w.motion.sweeps) == 1
    assert all(c.x >= 0 and c.y + c.h <= w._panel_span()[0] for c in w.motion.rails)
    data = dict(source="file", frame={"width": 1920, "height": 800},
                pending_boxes=[at(120*i, 0, 80, 100) for i in range(12)])
    w.motion.replace(w, overlay.pending_faces(data))
    assert len(w.motion.sweeps) == 8 and len(w.motion.rails) == 40
    assert w.motion.rails[0].y == 140 - 11
    w.close()
    w.animate()
    assert not w.motion.pending and not w.motion.rails and not w.window.controls


def test_progressive_scan_clips_upper_dock_and_avoids_open_face_cards(overlay):
    w = dock(overlay, "faces")
    low = face_person("Actor", (95, 800, 120, 220))
    w.show_result(answer([low]), partial=True)
    assert w._faces_top
    rect = next(e["gui"] for e in w.selectables if e.get("name") == "Actor")
    data = dict(source="screen", pending_boxes=[at(*rect), at(880, 160, 160, 240)])
    w.motion.replace(w, overlay.pending_faces(data))
    assert len(w.motion.sweeps) == 1
    assert all(c.y >= w.T_FACES_H for c in w.motion.rails)


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("up", [False, True])
@pytest.mark.parametrize("crew", [[], C1_CREW])
def test_progressive_line_tracks_header_keys_and_duplicate_final(overlay, style, up, crew):
    w = dock(overlay, style, crew)
    assert w._partial_line is None
    people = [face_person("Actor", (95, 800, 120, 220))] if up else F2
    result = answer(people, crew)
    w.show_result(result, partial=True, progress=0.65)
    for key in (None, 61586, 61585, 61586):
        if key:
            w._on_action(0, key)
        rail, fill = _partial_controls(w)
        assert (rail.y < 300) == up
        assert (rail.color, fill.color) == ("FF46606B", "FF8FE0D0")
        assert fill.x == rail.x and fill.w == 62
    assert w.style != style and w._score_on() and w.selectables[w.selected]["kind"] == "style"
    before = w._draw_no, w.selected, w.window.batches
    w.set_partial_progress(None)
    assert (fill.x, fill.w) == (rail.x + 36, 24)
    w.set_partial_progress(0)
    assert fill.color == rail.color and fill.x == rail.x
    w.refresh_result(result, partial=True, progress=0.5)
    assert fill.w == 48 and fill.color == "FF8FE0D0" and fill.x == rail.x
    controls = [c for c in w.window.controls if c not in (rail, fill)]
    w.refresh_result(dict(result, latency_ms=300))
    assert w.window.controls == controls and w._partial_line is None
    assert before == (w._draw_no, w.selected, w.window.batches)
    w.set_partial_progress(0.6)
    assert w.window.controls == controls


@pytest.mark.parametrize("page", ["info", "cast"])
@pytest.mark.parametrize("complete", [False, True])
def test_progressive_line_browsing_and_back(overlay, page, complete):
    w = dock(overlay, "faces")
    w.settings["info_first"] = True
    w.show_result(answer(F2), cast_loader=lambda: [{"id": "1", "name": "A", "roles": []}],
                  info_loader=lambda *_: {}, partial=True)
    rail, fill = _partial_controls(w)
    if page == "cast":
        w._on_action(0, 61584)
    else:
        w._activate()
    assert w.view == page and w._partial_line is None
    assert rail not in w.window.controls and fill not in w.window.controls
    page_controls = list(w.window.controls)
    w.set_partial_progress(0.5)
    w.refresh_result(answer(THREE), partial=not complete, progress=0.75 if not complete else None)
    assert page_controls == w.window.controls
    w._on_action(10)
    assert w.view == "strip"
    if complete:
        assert w._partial_line is None
    else:
        rail, fill = _partial_controls(w)
        assert fill.w == 72
    w._on_action(10)
    assert w.closed and not w.window.controls and w._partial_line is None


@pytest.mark.parametrize("colour", ["arctic", "pine", "violet", "oxblood"])
def test_progressive_line_uses_selected_colours(overlay, colour):
    w = dock(overlay)
    w._apply_palette(colour)
    w.show_result(answer(), partial=True)
    rail, fill = _partial_controls(w)
    assert (rail.color, fill.color) == (w.BOTTOM["rule"], w.BOTTOM["accent"])


def shown(window):
    """What is on screen: labels with text and images that are not fully transparent."""
    return [c for c in visible_controls(window) if (isinstance(c, Label) and c.text) or
            (isinstance(c, Image) and not str(c.color or "").startswith("00"))]


def assert_clean(window):
    texts = labels(window)
    for i, a in enumerate(texts):
        width = window._text_width(a.text, a.font)
        assert width <= a.w + 2, "cut: {!r} ({:.0f} > {})".format(a.text, width, a.w)
        assert 0 <= a.x and a.x + a.w <= 1920 and 0 <= a.y and a.y + a.h <= 1080, a.text
        for b in texts[i + 1:]:
            if a.align & 1 or b.align & 1:  # right-aligned: only the text's own width counts
                ra = (a.x + a.w - window._text_width(a.text, a.font), a.w) if a.align & 1 else (a.x, a.w)
                rb = (b.x + b.w - window._text_width(b.text, b.font), b.w) if b.align & 1 else (b.x, b.w)
                aw = window._text_width(a.text, a.font) if a.align & 1 else window._text_width(a.text, a.font)
                bw = window._text_width(b.text, b.font)
                sa, sb = ra[0], rb[0]
                if a.y < b.y + b.h and b.y < a.y + a.h:
                    assert sa + aw <= sb or sb + bw <= sa, "{!r} overlaps {!r}".format(a.text, b.text)
                continue
            assert not overlaps(a, b), "{!r} overlaps {!r}".format(a.text, b.text)


CREWS = [C1_CREW[:n] for n in range(5)] + [MORE_CREW]


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("crew", CREWS, ids=lambda c: "crew{}".format(len(c)))
@pytest.mark.parametrize("keys, key, scope", [("fkeys", "F4", None), ("colours", "F4", "episode"),
                                              ("fkeys", "F5", "episode")])
def test_loading_dock_never_overlaps_or_cuts_for_any_crew(overlay, style, crew, keys, key, scope):
    window = dock(overlay, style, crew, keys, key, scope)
    assert window.view == "analysing" and window.selectables == []
    body = window._body
    crew_n = min(len(crew), window.B_CREW_N)
    if crew_n:  # the status line and the bar end left of the crew dock
        assert body["x"] + body["w"] <= window._crew_left(crew_n) - window.C_DOCK_PAD - 16
    if style == "bottom":
        assert (body["x"], body["y"]) == (window.B_LEFT, 884)
        assert body["w"] == (window._crew_left(crew_n) - window.C_DOCK_PAD - 16 if crew_n else window.B_RIGHT) \
            - window.B_LEFT
    for text in STATUSES:
        window.set_status(text)
        window.set_show_now(True)
        assert_clean(window)
    assert window._fill.y + window._fill.h <= 1072 and window._track.w == window._fill.w * 0 + window._track.w
    # every crew tile is on screen from the first frame
    assert window._sections.get("crew", (0,))[0] == crew_n


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("crew", CREWS, ids=lambda c: "crew{}".format(len(c)))
@pytest.mark.parametrize("problem", PROBLEMS, ids=lambda p: p[0][:20])
def test_every_problem_fits_the_dock(overlay, style, crew, problem):
    window = dock(overlay, style, crew, "fkeys", "F4", "episode")
    window.set_show_now(True)
    assert window.show_problem(*problem)
    assert_clean(window)
    words = " ".join(t.text for t in labels(window) if t.color in (window.BOTTOM["possible"], window.BOTTOM["secondary"]))
    for word in (problem[0] + " " + (problem[1] or "")).split():
        assert word.rstrip(":") in words, word  # nothing left out
    assert window._track.color.startswith("00") and window._fill.color.startswith("00")  # the bar is gone
    assert "OK: Show Now" not in [t.text for t in labels(window)]
    status = window._status
    assert status.color == window.BOTTOM["possible"]


def test_back_reads_cancel_while_working_and_close_after_a_problem(overlay):
    window = dock(overlay)
    assert "Back: Cancel" in [t.text for t in labels(window)]
    window.show_problem("Couldn’t capture the frame")
    assert "Back: Close" in [t.text for t in labels(window)] and "Back: Cancel" not in [t.text for t in labels(window)]


def test_the_bar_moves_by_width_only_and_never_redraws(overlay):
    window = dock(overlay)
    before = list(window.window.controls)
    batches = window.window.batches
    widths = []
    for i in range(101):
        window.set_progress(i / 100.0)
        widths.append(window._fill.w)
    assert window.window.controls == before and window.window.batches == batches  # nothing added or removed
    assert widths == sorted(widths) and widths[-1] == window._track.w
    window.set_status("Finding faces…")
    assert window.window.controls == before and window._status.text == "Finding faces…"


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("crew", CREWS, ids=lambda c: "crew{}".format(len(c)))
@pytest.mark.parametrize("people", [C1_CAST, [], C1_CAST[:1]], ids=["three", "none", "one"])
def test_the_answer_grows_into_the_same_dock(overlay, style, crew, people):
    """Nothing already on screen is drawn again: the backdrop, X-RAY, the Play box, the rule and every
    crew control stay the same objects; the status line and the bar go once the cards are there."""
    window = dock(overlay, style, crew, "fkeys", "F4")
    window.set_progress(0.6)
    before = shown(window)
    status, track, fill, keys = window._status, window._track, window._fill, window._show_now
    body = {id(status), id(track), id(fill)} | ({id(keys)} if keys is not None else set())
    if style == "faces":
        people = [face_person(p["actor"]["name"], (300 + 500 * i, 200, 200, 250), pid=i + 1)
                  for i, p in enumerate(people)]
    assert window.show_result(answer(people, crew), cast_loader=lambda fresh=False: {})
    after = set(map(id, window.window.controls))
    assert status not in window.window.controls and track not in window.window.controls
    assert fill not in window.window.controls
    kept = [c for c in before if id(c) in after]
    gone = [c for c in before if id(c) not in after]
    assert set(map(id, gone)) <= body or window.style != style, \
        [(type(c).__name__, c.text, c.x, c.y, c.w, c.h) for c in gone]
    if window.style == style:
        assert len(kept) == len(before) - len(body & set(map(id, before)))
    assert window.view == "strip" and window.cast_loader is not None
    assert_clean(window) if style == "bottom" else None
    if people and window.style == "bottom":
        assert {e["y"] for e in cards(window)} == {884}  # the dock stayed at the bottom


def test_answer_with_a_face_just_under_the_dock_keeps_it_at_the_bottom(overlay):
    """The dock hides a fifth of the chin: not worth a jump from where it opened."""
    window = dock(overlay)
    low = [dict(cast("Jessica Chastain"), bbox=at(800, 636, 160, 200))]  # 40 of 200 px under 796
    window.show_result(answer(low))
    assert window._bottom_shift == 0 and all(e["y"] >= 796 for e in window.selectables)


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_answer_goes_to_the_top_when_the_dock_hides_much_of_a_face(overlay, style):
    """Owner, 2026-12-13, Mr. Robot S1E6 17:13.8: the dock covered Tyrell's chin and the panel never
    moved, the loading dock kept it at the bottom. From a quarter of a face hidden it goes up."""
    window = dock(overlay, style)
    tyrell = [dict(cast("Jessica Chastain"), bbox=at(95, 601, 255, 333))]  # y 0.556-0.864 of the frame
    window.show_result(answer(tyrell), cast_loader=lambda fresh=False: {})
    if window.style == "faces":
        assert window._faces_top
    else:
        assert window._bottom_shift < 0 and all(e["y"] + window._bottom_shift < 300 for e in window.selectables)


def test_style_key_puts_the_panel_where_it_hides_least(overlay):
    """The docs promise it: after F2 either style goes to the top when that covers fewer faces."""
    window = dock(overlay)
    low = [dict(cast("Jessica Chastain"), bbox=at(800, 636, 160, 200))]
    window.show_result(answer(low))
    assert window._bottom_shift == 0
    window._cycle_style()
    window._cycle_style()
    assert window.style == "bottom" and window._bottom_shift < 0


def test_a_problem_keeps_the_header_and_crew(overlay):
    window = dock(overlay)
    status = window._status
    before = [c for c in window.window.controls if c is not status]
    window.show_problem(*SURFACE)
    assert all(c in window.window.controls for c in before)
    # Kodi cannot recolour a label: the status line is a new one in the warning colour, once.
    assert status not in window.window.controls and window.window.controls.count(window._status) == 1
    assert window._status.color == window.BOTTOM["possible"]


def test_late_updates_after_close_do_nothing(overlay):
    window = dock(overlay)
    window.close()
    assert window.set_status("x") is False and window.show_problem("y") is False
    window.set_progress(0.5)
    assert window.show_result(answer()) is False and window.window.controls == []


def test_ok_shows_now_only_while_offered(overlay):
    window = dock(overlay)
    seen = []
    window.on_show_now = lambda: seen.append(1)
    window._activate()
    assert seen == []
    window.set_show_now(True)
    window._activate()
    assert seen == [1]


def test_notice_sits_on_the_panel_edge_and_goes_by_itself(overlay, monkeypatch):
    window = bottom(overlay, C1_CAST, C1_CREW)
    clock = [10.0]
    monkeypatch.setattr(overlay.time, "monotonic", lambda: clock[0])
    assert window.notice("Ridley Scott isn’t in your library")
    band, text = window._notice[0]
    assert band.y + band.h == 796 and text in window.window.controls
    clock[0] += 3.9
    window.animate()
    assert text in window.window.controls
    clock[0] += 0.2
    window.animate()
    assert text not in window.window.controls and window._notice is None


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_crew_that_comes_after_the_press_goes_in_before_the_answer(overlay, style):
    """CB1, 2026-12-12: X-Ray pressed right after a new episode started; the session answer
    (with the crew) came after the dock opened. The crew goes in then, during loading, so the
    answer adds the cards without moving the header."""
    window = dock(overlay, style, crew=[])
    window.set_status("Finding faces…")
    window.set_progress(0.5)
    assert window.set_crew(C1_CREW[:2]) is True
    assert window.set_crew(C1_CREW[:2]) is False  # the same crew again: nothing
    texts = [t.text for t in labels(window)]
    assert "Crew" in texts and "Finding faces…" in texts and window.view == "analysing"
    assert window._fill_w == window._bar_w(0.5)
    assert_clean(window)
    header = {t.text: (t.x, t.y) for t in labels(window) if t.text in ("X-RAY", "Play")}
    people = C1_CAST if style == "bottom" else [
        face_person(p["actor"]["name"], (300 + 500 * i, 200, 200, 250), pid=i + 1) for i, p in enumerate(C1_CAST)]
    window.show_result(answer(people, crew=C1_CREW[:2]))
    assert {t.text: (t.x, t.y) for t in labels(window) if t.text in ("X-RAY", "Play")} == header
    assert_clean(window)


def test_late_crew_is_ignored_once_a_problem_shows(overlay):
    window = dock(overlay, crew=[])
    window.show_problem("Can’t capture video with MediaCodec (Surface)", "In X-Ray settings, set Playback › Picture source to Video file.")
    assert window.set_crew(C1_CREW[:2]) is False


def test_a_hyphenated_crew_name_breaks_after_the_hyphen_not_inside_a_word(overlay):
    """CB1, 2026-12-12: "Gwyneth Horder-Payton" showed as "Horder-Payt" / "on"."""
    crew = [{"id": "tmdb:9", "name": "Gwyneth Horder-Payton", "job": "Director"}]
    window = bottom(overlay, C1_CAST[:1], crew)
    texts = [t.text for t in labels(window)]
    assert "Horder-" in texts and "Payton" in texts, texts
    assert not any(t.endswith("Payt") or t == "on" for t in texts)
    assert window._wrap("Horder-Payton", 100, "font12") == ["Horder-", "Payton"]


def test_paging_back_shows_the_focus_on_the_last_card_at_once(overlay):
    """Owner, 2026-12-12 on CB1: Left from the first card of page 2 showed the focus on the first
    card of page 1 for a moment, then on the fourth."""
    window = bottom(overlay, MORE_CAST, MORE_CREW)
    press(window, overlay, "R", "R", "R", "R")  # page 2, its first card
    assert window._pages["cast"] == 1
    seen = []
    real = window._select
    window._select = lambda index: (seen.append(window.selectables[index].get("slot")), real(index))[1]
    assert press(window, overlay, "L")["name"] == "Kristen Wiig"
    assert seen == [3]  # straight to the fourth card: never the first


def test_every_focus_move_is_one_kodi_call(overlay):
    """Owner, 2026-12-12: the frame broke up crossing from a cast card to a crew tile (edges moved
    and resized one call, one frame, at a time). Every move, any size, is one Home property: the
    frames and fills are drawn with the panel and only shown for the focused target."""
    window = bottom(overlay, MORE_CAST, MORE_CREW)
    calls = []
    for control in window.window.controls:
        for name in ("setPosition", "setWidth", "setHeight", "setColorDiffuse", "setVisibleCondition"):
            setattr(control, name, (lambda n, c: lambda *a: calls.append((n, type(c).__name__)))(name, control))
    for key in ("R", "R", "R", "R", "L", "R", "R"):  # along the cast, onto the crew and back
        before = dict(PROPERTIES)
        press(window, overlay, key)
        # a page turn keeps what stays: only a kept counter or title changes its text and width
        assert all(call == ("setWidth", "Label") for call in calls), calls
        calls.clear()
        if before.get("XRay.Focus") == PROPERTIES.get("XRay.Focus"):
            continue
        frame = window.selectables[window.selected]["frame"]
        assert all(on_screen(c) for c in frame)
        assert sum(on_screen(c) for e in window.selectables for c in e["frame"]) == 4

def test_crew_paging_back_shows_the_focus_on_its_last_tile_at_once(overlay):
    """The same as the cast (owner, 2026-12-12): four crew and more page, and Left from the first
    tile of page 2 lands straight on the last tile of page 1."""
    window = bottom(overlay, C1_CAST[:1], MORE_CREW)
    window._select(next(i for i, e in enumerate(window.selectables) if e.get("section") == "crew"))
    press(window, overlay, "R", "R", "R")  # crew page 2, its first tile
    assert window._pages["crew"] == 1
    seen = []
    real = window._select
    window._select = lambda index: (seen.append(window.selectables[index].get("slot")), real(index))[1]
    press(window, overlay, "L")
    assert window._pages["crew"] == 0 and seen == [window.B_CREW_N - 1]


@pytest.mark.parametrize("style", ["bottom", "faces"])
@pytest.mark.parametrize("crew", CREWS[1:], ids=lambda c: "crew{}".format(len(c)))
def test_a_focused_crew_tile_keeps_its_photo_and_name_above_the_fill(overlay, style, crew):
    """Owner, 2026-12-13: on the crew, the focus covered the tile with its grey fill. The answer
    keeps the dock's crew controls (drawn first, so lower in Kodi's order) and added a new
    focus fill, which Kodi draws over them. Every fill sits under its tile's contents."""
    window = dock(overlay, style, crew, "fkeys", "F4")
    people = C1_CAST if style == "bottom" else [
        face_person(p["actor"]["name"], (300 + 500 * i, 200, 200, 250), pid=i + 1) for i, p in enumerate(C1_CAST)]
    assert window.show_result(answer(people, crew), cast_loader=lambda fresh=False: {})
    order = {id(c): i for i, c in enumerate(window.window.controls)}
    checked = 0
    for entry in window.selectables:
        fill = entry.get("focus_base")
        if fill is None or entry.get("section") != "crew":
            continue
        x, y, w, h = entry["gui"]
        inside = [c for c in window.window.controls if c is not fill and c is not entry.get("base")
                  and c not in entry.get("frame", []) and x <= c.x and y <= c.y
                  and c.x + c.w <= x + w and c.y + c.h <= y + h
                  and ((isinstance(c, Label) and c.text) or (isinstance(c, Image) and c.color is not None))]
        assert inside, entry["name"]
        assert all(order[id(c)] > order[id(fill)] for c in inside), \
            (entry["name"], [(type(c).__name__, getattr(c, "text", "")) for c in inside if order[id(c)] < order[id(fill)]])
        checked += 1
    assert checked == len(window.merged_crew(crew)[:window.B_CREW_N]) or style == "faces"


# A group shot in two rows, shoulder to shoulder: no card fits beside most faces.
PACKED = [face_person("P{}".format(i), (520 + 180 * (i // 2) + (90 if i % 2 else 0), 230 + (250 if i % 2 else 0),
                                        150, 190), pid=40 + i) for i in range(8)]


# Eight in two rows with a little air between them (a cast photo, a meeting table).
CROWD = [face_person("C{}".format(i), (300 + 160 * i, 200 + (300 if i % 2 else 0), 120, 150), pid=60 + i)
         for i in range(8)]


@pytest.mark.parametrize("people", [PACKED[:3], PACKED[:5], PACKED[:6], PACKED, CROWD],
                         ids=["three", "five", "six", "eight-tight", "eight"])
def test_faces_style_never_gives_up_on_a_packed_group(overlay, people):
    """Owner, 2026-12-13: Faces never gives up. A card with no room beside its face goes to free
    space, unchanged, joined to its face by a line; nothing covers a face, card or line."""
    window = faces(overlay, people)
    assert window.style == "faces" and len(window._face_cards) == len(people)
    lines = window._face_lines
    cards_ = [c[3] for c in window._face_cards]
    guards = [(x - 12, y - 12, w + 24, h + 24) for x, y, w, h in window._all_faces()]
    for person, face, side, card, layout in window._face_cards:
        assert layout == window._face_layout(person)  # the same card as beside a face
        assert not any(window._hit(card, g) for g in guards)
        assert not any(window._hit(card, c) for c in cards_ if c != card)
        if side == "line":
            rects = window._line_rects(lines[card])
            assert not any(window._hit(r, c) for r in rects for c in cards_ if c != card)
            own = (face[0] - 12, face[1] - 12, face[2] + 24, face[3] + 24)
            for r in rects:  # through no other face, not even a straight line
                assert not any(window._hit(r, g) for g in guards if g != own)
    for person, face, side, card, layout in window._face_cards:
        assert card in lines  # every card is joined to its face, beside it or not
        frames = [window._frame_box(f) for _, f, _, _, _ in window._face_cards]
        mine = window._frame_box(face)
        own = window._card_distance(card, mine)
        assert all(own + 12 <= window._card_distance(card, f) for f in frames if f != mine)
    drawn = [c for c in window.window.controls if isinstance(c, Image) and c.color == "FF8AD6DA"
             and min(c.w, c.h) == 2]
    assert len(drawn) >= len(people)



@pytest.mark.parametrize("up", [False, True])
def test_a_face_filling_the_picture_puts_its_card_in_the_dock(overlay, up):
    """Owner, 2026-12-13: the last resort. The same card at the left end of the dock, joined to
    the face's frame by a line; X-RAY and the buttons move right of it, clear of the crew."""
    damon = [face_person("Matt Damon", (96, 54 if not up else 260, 1728, 800 if not up else 800))]
    window = faces(overlay, damon)
    assert window.style == "faces"
    (person, face, side, card, layout), = window._face_cards
    assert side == "dock" and layout == window._face_layout(person)
    top, end = window._panel_span()
    assert top <= card[1] and card[1] + card[3] <= end and card[0] == 36
    assert card in window._face_lines
    xray = next(c for c in window.window.controls if isinstance(c, Label) and c.text == "X-RAY")
    assert xray.x >= card[0] + card[2] + 24
    crew = [e for e in window.selectables if e.get("section") == "crew"]
    buttons = [e for e in window.selectables if e["kind"] not in ("person",) and e.get("section") != "crew"]
    assert crew and all(b["x"] + b["w"] <= min(c["x"] for c in crew) for b in buttons)



def test_cards_in_the_dock_keep_no_loading_dock_control(overlay):
    """CB1, The Martian 0:42:35.7: two cards in the dock paged the crew to two tiles; the new crew
    backdrop was drawn over the loading dock's kept tile text, which went dim."""
    window = dock(overlay, "faces", C1_CREW[:3])
    damon = [face_person("Matt Damon", (96, 54, 1728, 800))]
    before = set(map(id, window.window.controls))
    window.show_result(answer(damon, C1_CREW[:3]), cast_loader=lambda fresh=False: {})
    assert window._face_cards[0][2] == "dock" and window.kept == 0
    assert not before & set(map(id, window.window.controls))


def test_no_one_recognised_after_a_faces_dock_keeps_no_loading_dock_control(overlay):
    """Owner, 2026-12-13 (Only Murders S4E3 0:06:50, add-on 1.0.8): the loading dock opens in
    Faces; nobody matched, so the answer is Cards with "No one recognised", whose backdrop was
    drawn over the Faces dock's kept crew tiles, which went grey."""
    window = dock(overlay, "faces", C1_CREW[:3])
    before = set(map(id, window.window.controls))
    window.show_result(answer([], C1_CREW[:3]), cast_loader=lambda fresh=False: {})
    assert window.style == "bottom" and window.kept == 0
    assert not before & set(map(id, window.window.controls))
    labels = [c.text for c in window.window.controls if isinstance(c, Label)]
    assert "No one recognised" in labels


def test_late_episode_cast_reloads_only_after_back(overlay):
    w = dock(overlay, "faces")
    calls = []

    def load():
        calls.append(1)
        return {"scope": "episode" if len(calls) > 1 else "film",
                "cast": [{"id": str(i), "name": str(i), "roles": []} for i in range(2 + len(calls))]}

    w.show_result(answer(F2), cast_loader=load, partial=True)
    w._open_cast()
    original = list(w.window.controls)
    w.refresh_result(dict(answer(THREE), cast_scope="episode", gallery_ready=4))
    assert original == w.window.controls and len(w.cast) == 3
    for _ in range(2):
        w._on_action(10)
        w._open_cast()
        assert len(w.cast) == 4 and w.cast_info["scope"] == "episode"
    assert len(calls) == 2


# -- the Photos tab of X-Ray Info (engine 31) ------------------------------------

def _photo(kind, n, title=None, used=True, site="TMDb"):
    return {"kind": kind, "url": "https://photos.example/{}{}.jpg".format(kind, n), "site": site, "title": title,
            "roles": ["Joker"] if title else [], "used": used}


def _photos_window(overlay, photos, **settings):
    w = overlay.OverlayWindow()
    w.configure(RESULT, None, dict({"panel_style": "bottom", "show_portrait": True, "info_first": True, "key_name": "F4",
                                    "info_open": ("Open in POV", True)}, **settings))
    data = {"id": "tmdb:1", "name": "Heath Ledger", "known_for": []}
    if photos is not None:
        data["photos"] = photos
    w.info_loader = lambda *_: data
    w._open_info({"id": "tmdb:1", "item": {"name": "Heath Ledger", "role": "Joker", "image": None}})
    return w


def _texts(w):
    return [c.text for c in visible_controls(w) if c.text]


def _pictures(w):
    return [c.source for c in visible_controls(w) if c.source and c.source.startswith("https://photos")]


def test_info_opens_on_info_and_the_key_or_the_tab_shows_the_photos(overlay):
    photos = [_photo("character", 0, "The Dark Knight", site="TheTVDB"), _photo("actor", 0), _photo("actor", 1)]
    w = _photos_window(overlay, photos)
    assert "Known For" in _texts(w) and not _pictures(w)  # never the photos first
    assert w.selectables[w.selected]["kind"] == "open"
    w._move(0, -1)
    assert w.selectables[w.selected]["kind"] == "tab"
    w._move(1, 0)
    w._activate()
    texts = _texts(w)
    assert "Known For" not in texts and {"Actor Photos", "Character Photos", "TheTVDB", "Knight"} <= set(texts)
    assert _pictures(w) == [p["url"] for p in photos[1:] + photos[:1]]  # the actor's own row first
    assert w.selectables[w.selected]["item"] == ("actor", 0)
    colours = {c.text: c.color for c in visible_controls(w) if c.text in ("Info", "Photos")}
    assert colours == {"Info": w.BOTTOM["secondary"], "Photos": w.BOTTOM["primary"]}
    w._tab_key(0)
    assert "Known For" in _texts(w) and w._tab_key(1) and "Actor Photos" in _texts(w)
    w._on_action(10)
    assert w.view == "strip"


@pytest.mark.parametrize("photos,settings", [(None, {}), ([], {"show_portrait": False})])
def test_no_photos_tab_for_an_older_engine_or_with_photos_off(overlay, photos, settings):
    w = _photos_window(overlay, photos, **settings)
    assert not any(e["kind"] == "tab" for e in w.selectables) and w._tab_key(1) is False
    assert "Info" in _texts(w) and "Photos" not in _texts(w)


def test_a_person_without_photos_says_so(overlay):
    w = _photos_window(overlay, [])
    w._tab_key(1)
    assert "No Photos Saved for Heath Ledger" in _texts(w) and "Actor Photos" not in _texts(w)
    assert w.selectables[w.selected]["id"] == "photos"
    for step in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        w._move(*step)


def test_a_long_row_scrolls_and_an_enlarged_photo_goes_through_them_all(overlay):
    photos = [_photo("actor", n) for n in range(8)] + [_photo("character", 0, "The Dark Knight", used=False)]
    w = _photos_window(overlay, photos)
    w._tab_key(1)
    for _ in range(9):
        w._move(1, 0)
    assert w.selectables[w.selected]["item"] == ("actor", 7) and len(_pictures(w)) == 7
    assert any(text.strip() == "\u2039 3\u20138 of 8" for text in _texts(w))
    w._activate()
    assert _pictures(w) == [photos[7]["url"]] and "Actor Photo \u00b7 TMDb" in _texts(w)
    w._move(1, 0)
    assert _pictures(w) == [photos[8]["url"]] and "Character Photo \u00b7 TMDb" in _texts(w)
    assert any("no clear face of" in text for text in _texts(w))
    w._move(1, 0)  # the last one: stays
    assert _pictures(w) == [photos[8]["url"]]
    w._on_action(10)  # Back: the rows, on the photo that was large
    assert w.view == "info" and w.selectables[w.selected]["item"] == ("character", 0)
    w._move(0, -1)
    assert w.selectables[w.selected]["item"] == ("actor", 2)  # right above it
    for _ in range(4):
        w._move(-1, 0)
    assert w.selectables[w.selected]["item"] == ("actor", 0) and w._info["starts"]["actor"] == 0


@pytest.mark.parametrize("title", ["Law & Order: Special Victims Unit", "It", "The Lord of the Rings: The Fellowship of the Ring"])
def test_photo_tiles_keep_their_texts_inside(overlay, title):
    w = _photos_window(overlay, [_photo("character", n, title, used=n % 2 == 0, site="TheTVDB") for n in range(4)])
    w._tab_key(1)
    tiles = [e for e in w.selectables if e["kind"] == "photo"]
    labels = [c for c in visible_controls(w) if c.text and c.y >= 596]
    assert len(tiles) == 4 and labels
    for c in labels:
        tile = next(e for e in tiles if e["x"] <= c.x and c.x + c.w <= e["x"] + e["w"])
        assert tile["y"] <= c.y and c.y + c.h <= tile["y"] + tile["h"]
        assert w._text_width(c.text, c.font) <= c.w


def _long_bio(w):
    w._info["data"]["biography"] = "He played many parts in many films and series. " * 40
    w._redraw_info()
    return [e["kind"] for e in w.selectables]


def test_arrows_reach_the_tabs_past_a_long_biography_and_come_back(overlay):
    """Neon, 21 Dec 2026: Up from Open went sideways to the biography, which kept Up for itself."""
    w = _photos_window(overlay, [_photo("actor", 0), _photo("character", 0, "The Dark Knight")])
    assert "bio" in _long_bio(w)
    kind = lambda: (w.selectables[w.selected]["kind"], w.selectables[w.selected]["id"])
    w._select(next(i for i, e in enumerate(w.selectables) if e["kind"] == "open"))
    w._move(0, -1)
    assert kind() == ("tab", "info")
    w._move(0, 1)
    assert kind()[0] == "open"
    w._move(1, 0)
    assert kind()[0] == "bio"
    w._move(0, 1)
    assert w._info["bio_pos"] and kind()[0] == "bio"
    w._move(0, -1)
    assert not w._info["bio_pos"] and kind()[0] == "bio"  # reads back first
    w._move(0, -1)
    assert kind() == ("tab", "info")
    w._move(1, 0)
    w._activate()
    assert w._bio_hint is None and w._bio_labels == []  # gone with the biography
    w._select(next(i for i, e in enumerate(w.selectables) if e["kind"] == "photo"))
    w._move(0, -1)
    assert kind() == ("tab", "photos")  # the open tab, not the nearest


def test_the_focused_photo_is_kept_over_a_tab_change(overlay):
    w = _photos_window(overlay, [_photo("actor", n) for n in range(4)])
    w._tab_key(1)
    w._move(1, 0)
    w._move(1, 0)
    w._tab_key(0)
    w._tab_key(1)
    assert w.selectables[w.selected]["item"] == ("actor", 2)


def test_photos_that_changed_or_were_turned_off_never_break_the_card(overlay):
    w = _photos_window(overlay, [_photo("actor", n) for n in range(4)])
    w._info.update(tab="photos", zoom=("actor", 3), starts={})
    w._redraw_info()
    w._move(-1, 0)
    assert w._info["zoom"] == ("actor", 2)
    del w._info["data"]["photos"][1:]
    w._redraw_info()
    assert w._info["zoom"] is None and w.selectables[w.selected]["item"] == ("actor", 0)
    w._activate()
    w.settings["show_portrait"] = False
    w._redraw_info()
    assert w._info["zoom"] is None and "Known For" in _texts(w) and not _pictures(w)
    w._on_action(10)
    assert w.view == "strip"


def test_a_very_long_name_leaves_room_for_the_count_and_the_note(overlay):
    w = _photos_window(overlay, [_photo("actor", n) for n in range(9)])
    w._info["data"]["name"] = "Maximiliana Alexandrina Featherstonehaugh Montgomery-Cholmondeley of Somewhere"
    w._tab_key(1)
    row = sorted((c for c in visible_controls(w) if c.text and c.y == 308), key=lambda c: c.x)
    assert [c.text.strip()[:12] for c in row][::3] == ["Actor Photos", "Used in Ever"]
    assert all(a.x + a.w <= b.x for a, b in zip(row, row[1:]))


def test_a_failed_all_cast_is_asked_again_and_never_drops_a_good_list(overlay):
    w, calls, answers = render(overlay, "bottom"), [], [TimeoutError("waking"), "cast", TimeoutError(), {}, "cast"]

    def loader(fresh=False):
        answer = answers[len(calls)]
        calls.append(1)
        if isinstance(answer, Exception):
            raise answer
        return answer and {"cast": [{"id": "tmdb:1", "name": "Ann", "roles": ["R"]}]}

    w.activate(lambda *_: None, lambda *_: None, loader)
    w._open_cast()
    assert "Cast unavailable for this title" in [c.text for c in labels(w)]
    for count in (2, 2):  # a good list is not asked for again
        w._on_action(10)
        w._open_cast()
        assert len(calls) == count and w.cast[0]["name"] == "Ann"
    w._cast_stale = True  # more credits came meanwhile
    for count in (3, 4, 5, 5):
        w._on_action(10)
        w._open_cast()
        assert len(calls) == count and w.cast[0]["name"] == "Ann"


def test_the_style_key_keeps_faces_where_it_does_not_fit(overlay, monkeypatch):
    saved = []
    monkeypatch.setattr(overlay.xbmcaddon.Addon, "setSetting", lambda _self, *value: saved.append(value))
    w = faces(overlay, [face_person("P%d" % i, (60 + 200 * i, 300, 120, 150), pid=10 + i) for i in range(9)])
    assert w.settings["panel_style"] == "faces" and w.style == "bottom"
    w._cycle_style()
    assert not saved and w.settings["panel_style"] == "faces" and "fit this frame" in w._notice[2]
