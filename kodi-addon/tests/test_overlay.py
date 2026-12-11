"""Render every panel style with Kodi stubs and check that no two texts overlap,
nothing is cut and the remote can reach every card (no Kodi needed)."""
import importlib
import itertools
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

ADDON = Path(__file__).parents[1] / "script.kodi.xray"
FONT = os.environ.get("XRAY_TEST_FONT")  # optional NotoSans-Regular.ttf for exact widths


CREATED = []  # every control constructed, with the window's measuring state at that moment
CURRENT = [None]


class Control:
    def __init__(self, x, y, w, h, *args, **kwargs):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.text = args[0] if args and isinstance(args[0], str) and not args[0].endswith((".png", ".jpg")) else None
        self.font = kwargs.get("font")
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


class Label(Control):
    pass


class Image(Control):
    pass


class Window:
    def __init__(self, *_):
        self.controls = []
        self.batches = 0
        self.singles = 0

    def addControl(self, control):
        self.singles += 1
        self.controls.append(control)

    def addControls(self, controls):
        self.batches += 1
        self.controls.extend(controls)

    def removeControls(self, controls):
        for control in controls:
            self.controls.remove(control)


class Dialog:
    def show(self):
        pass

    def close(self):
        pass


@pytest.fixture
def overlay(monkeypatch):
    xbmc = ModuleType("xbmc")
    xbmc.log = lambda *a, **k: None
    xbmc.LOGDEBUG = xbmc.LOGWARNING = xbmc.LOGINFO = 0
    xbmc.getCondVisibility = lambda *_: False
    xbmc.getInfoLabel = lambda *_: ""
    xbmc.executeJSONRPC = lambda *_: "{}"
    xbmc.sleep = lambda *_: None
    xbmc.Monitor = type("Monitor", (), {"abortRequested": lambda self: False})
    xbmcgui = ModuleType("xbmcgui")
    xbmcgui.ControlLabel, xbmcgui.ControlImage, xbmcgui.Window = Label, Image, Window
    xbmcgui.WindowDialog = Dialog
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
    CREATED.clear()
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
    settings = {"panel_style": style, "match_score": score, "show_portrait": True, "show_character": True,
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
    window._cycle_score()
    assert window.settings["match_score"] == "statistics"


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


def test_close_up_falls_back_to_bottom(overlay):
    window = overlay.OverlayWindow()
    settings = {"panel_style": "faces", "match_score": "percentage", "show_portrait": True, "show_character": True,
                "show_unknown": False, "face_outlines": True, "person_page": "pov", "key_name": "F5"}
    close_up = dict(RESULT, people=[dict(RESULT["people"][0], bbox={"x": 0.05, "y": 0.05, "w": 0.9, "h": 0.8})])
    window.configure(close_up, None, settings)
    assert window.style == "bottom"


@pytest.mark.parametrize("stored", ["faces", "compact", "nonsense"])
def test_no_one_recognised_or_old_style_uses_bottom(overlay, stored):
    window = overlay.OverlayWindow()
    settings = {"panel_style": stored, "match_score": "percentage", "show_portrait": True, "show_character": True,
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
    assert any("F5: play" in t.text for t in labels(window))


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
    settings = {"panel_style": "bottom", "match_score": score, "show_portrait": True, "show_character": True,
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


def test_bottom_three_cast_and_four_crew_fit_one_row(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW)
    row = cards(window)
    assert [e.get("section") for e in row] == ["cast"] * 3 + ["crew"] * 4
    assert min(e["x"] for e in row) == 72 and max(e["x"] + e["w"] for e in row) == 1848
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
    assert "2 faces found, none matched \u00b7 Open All cast to browse credits" in texts
    assert all(e.get("section") != "cast" for e in window.selectables)
    assert window.selectables[window.selected]["name"] == "Ridley Scott"
    alone = bottom(overlay, [], [])
    assert alone.selectables[alone.selected]["kind"] == "cast"
    assert "Crew" not in [t.text for t in labels(alone)]


def test_bottom_fewer_people_crew_follows_the_cast_used(overlay):
    window = bottom(overlay, C1_CAST[:1], C1_CREW[:2])
    crew_cards = [e for e in cards(window) if e["section"] == "crew"]
    assert crew_cards[0]["x"] == 72 + 280 + 32
    assert [t for t in labels(window) if t.text == "Crew"][0].x == 72 + 280 + 32


def press(window, overlay, *keys):
    actions = {"L": window.ACTION_LEFT, "R": window.ACTION_RIGHT, "U": window.ACTION_UP, "D": window.ACTION_DOWN}
    for key in keys:
        window._on_action(actions[key])
    return window.selectables[window.selected]


def test_bottom_pages_each_section_and_crosses_the_separator(overlay):
    window = bottom(overlay, MORE_CAST, MORE_CREW)
    assert [t.text for t in labels(window)].count("1/2") == 2
    assert window.selectables[window.selected]["name"] == "Jessica Chastain"
    assert press(window, overlay, "R", "R")["name"] == "Benedict Wong"
    assert press(window, overlay, "R")["name"] == "Kristen Wiig"  # next cast page, entering edge
    assert "2/2" in [t.text for t in labels(window)]
    assert names(window)[:2] == ["Kristen Wiig", "Sean Bean"]
    assert press(window, overlay, "L")["name"] == "Benedict Wong"  # back, focus on the last card
    assert press(window, overlay, "R", "R")["name"] == "Sean Bean"
    assert press(window, overlay, "R")["name"] == "Ridley Scott"  # no more cast pages: into Crew
    assert press(window, overlay, "R", "R", "R")["name"] == "Andy Weir"
    assert press(window, overlay, "R")["name"] == "Simon Kinberg"  # crew page 2, cast page kept
    assert names(window)[:2] == ["Kristen Wiig", "Sean Bean"]
    assert press(window, overlay, "R", "R")["name"] == "Mark Huffam"
    assert press(window, overlay, "L", "L")["name"] == "Andy Weir"
    assert press(window, overlay, "L", "L", "L", "L")["name"] == "Sean Bean"  # across the separator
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
    translucent = [c for c in colours if not c.upper().startswith("FF")]
    assert translucent == ["E6111B24"]  # the backdrop at the default 90 % opacity


def test_bottom_focus_frame_and_fill(overlay):
    window = bottom(overlay, C1_CAST, C1_CREW)
    window._select(window.HEAD + 1)
    assert window.selectables[window.HEAD + 1]["base"].color == "FF294656"
    assert {c.w for c in window.frame[:2]} == {280} and {c.h for c in window.frame[:2]} == {4}
    window._select(window.HEAD + 3)
    assert window.selectables[window.HEAD + 1]["base"].color == "FF1A303C"
    assert window.selectables[window.HEAD + 3]["base"].color == "FF353F60"


@pytest.mark.parametrize("style", ["bottom", "faces"])
def test_measuring_pass_creates_no_controls(overlay, style):
    window = overlay.OverlayWindow()
    CURRENT[0] = window
    settings = {"panel_style": style, "match_score": "percentage", "show_portrait": True, "show_character": True,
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
    class Old(Window):
        addControls = None  # older Kodi: calling it raises TypeError

    window = bottom(overlay, C1_CAST, C1_CREW, window_class=Old)
    assert window.window.singles == len(window.window.controls) > 0
    assert window.frame[0].w == 280  # the focus frame was placed after the controls were added


def test_close_closes_the_input_first_and_survives_errors(overlay):
    events = []

    class Input:
        def close(self):
            events.append("input")
            raise RuntimeError("gone")

    class Broken(Window):
        def removeControls(self, controls):
            events.append("controls")
            raise KeyboardInterrupt  # anything at all

        def removeControl(self, control):
            raise RuntimeError

    window = bottom(overlay, C1_CAST, C1_CREW, window_class=Broken)
    window.input = Input()
    closed = []
    window.on_closed = closed.append
    window.close()
    assert events == ["input", "controls"]
    assert window.input is None and window.closed and closed == [window]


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
    settings = {"panel_style": "faces", "match_score": "percentage", "show_portrait": True, "show_character": True,
                "show_unknown": True, "face_outlines": False, "person_page": "pov", "key_name": "F5"}
    settings.update(extra)
    result = {"source": "screen", "unknown_faces": len(unknown_boxes or []), "people": people, "crew": crew}
    if unknown_boxes is not None:
        result["unknown_boxes"] = [at(*b) for b in unknown_boxes]
    window.configure(result, None, settings)
    return window


def face_cards(window):
    return [e for e in window.selectables if e["kind"] == "person" and e["row"] == 0]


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
        assert 48 <= card[0] and card[0] + card[2] <= 1872 and 48 <= card[1]
        assert card[1] + card[3] <= window._faces_dock_top()
        assert 254 <= card[2] <= 334 and card[3] == 128
        for b in boxes:
            assert not hit(card, padded(b)), (card, b)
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
    window._cycle_score()
    assert window.style == "faces" and len(calls) == 1


@pytest.mark.parametrize("case", ["four", "none", "no-room", "no-bbox"])
def test_faces_falls_back_to_bottom(overlay, case):
    people = {"four": THREE + [face_person("Kristen Wiig", (100, 600, 100, 120), pid=4)],
              "none": [],
              "no-room": [face_person("Matt Damon", (96, 54, 1728, 800))],
              "no-bbox": [dict(F2[0], bbox=None)]}[case]
    window = faces(overlay, people)
    assert window.style == "bottom"
    assert window._face_cards is None
    window._cycle_style()
    assert window.style == "bottom"  # faces is skipped when it cannot be drawn


def test_faces_markers_and_connectors_use_the_match_colour(overlay):
    window = faces(overlay, F2)
    images = [c for c in window.window.controls if isinstance(c, Image)]
    arms = [(c.w, c.h, c.color) for c in images if {c.w, c.h} == {40, 8}]
    assert arms.count((40, 8, "FF8AD6DA")) == 4 and arms.count((40, 8, "FFFFD498")) == 4
    dark = [c for c in images if {c.w, c.h} == {48, 16}]
    assert len(dark) == 16 and {c.color for c in dark} == {"FF111B24"}
    small = faces(overlay, [face_person("Jessica Chastain", (560, 210, 36, 45))])
    arms = [c for c in small.window.controls if isinstance(c, Image) and c.color == "FF8AD6DA" and 8 in (c.w, c.h)]
    assert {max(c.w, c.h) for c in arms} >= {16}
    assert all(max(c.w, c.h) == 16 for c in arms if min(c.w, c.h) == 8 and max(c.w, c.h) < 40)


def test_bottom_outlines_use_the_same_marker(overlay):
    window = bottom(overlay, F2, C1_CREW, face_outlines=True)
    images = [c for c in window.window.controls if isinstance(c, Image)]
    assert sum(1 for c in images if {c.w, c.h} == {40, 8} and c.color == "FFFFD498") == 8  # 4 Ls
    assert window.window.controls.index(images[0]) < window.window.controls.index(
        next(c for c in images if c.color == "E6111B24"))  # markers under the panel


def test_faces_dock_capacity_paging_and_no_crew(overlay):
    window = faces(overlay, F2, crew=MORE_CREW)
    tiles = [e for e in window.selectables if e.get("section") == "crew"]
    assert [e["x"] for e in tiles] == [760, 1035, 1310, 1585] and {e["w"] for e in tiles} == {263}
    assert "1/2" in [t.text for t in labels(window)]
    window._select(window.selectables.index(tiles[-1]))
    assert press(window, overlay, "R")["name"] == "Simon Kinberg"
    assert "2/2" in [t.text for t in labels(window)]
    assert press(window, overlay, "L")["name"] == "Andy Weir"
    bare = faces(overlay, F2, crew=[])
    texts = [t.text for t in labels(bare)]
    assert "Crew" not in texts and bare._faces_dock_top() == 1080 - 144
    hints = [t for t in labels(bare) if "play" in t.text or "Back" in t.text]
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
    seq = [press(window, overlay, "R") for _ in range(4)]
    assert [e["kind"] for e in seq] == ["style", "score", "person", "person"]
    assert seq[2]["name"] == "Ridley Scott"


def test_bottom_docks_at_the_top_when_a_face_is_low(overlay):
    low = bottom(overlay, [face_person("Jessica Chastain", (820, 690, 230, 290))], C1_CREW)
    assert min(t.y for t in labels(low)) < 40 and max(t.y + t.h for t in labels(low)) <= 284
    high = bottom(overlay, F2, C1_CREW)
    assert min(t.y for t in labels(high)) >= 796
    unknown = overlay.OverlayWindow()
    unknown.configure({"source": "screen", "people": [], "crew": C1_CREW,
                       "unknown_boxes": [at(820, 690, 230, 290)]}, None, {"panel_style": "bottom"})
    assert min(t.y for t in labels(unknown)) < 40


# -- text blocks centred by their real size, whole roles, clipped markers, opacity ----
def card_texts(window, entry):
    return [t for t in labels(window) if entry["x"] <= t.x < entry["x"] + entry["w"]
            and entry["y"] <= t.y < entry["y"] + entry["h"]]


def assert_block_centred(window, entry, top_pad=0):
    texts = card_texts(window, entry)
    top, bottom_ = min(t.y for t in texts), max(t.y + t.h for t in texts)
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
    assert {t.font for t in texts if t.text in ("Ed Helms", "Christopher", "Mintz-Plasse")} == {"font25_title"}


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
def test_crew_name_centred_under_the_portrait(overlay, style, crew):
    window = bottom(overlay, C1_CAST, crew) if style == "bottom" else faces(overlay, F2, crew=crew)
    tiles = [e for e in window.selectables if e.get("section") == "crew"]
    sizes = set()
    for tile in tiles:
        photo = portrait_of(window, tile)
        sizes.add((photo.w, photo.h))
        space_top, space_bottom = photo.y + photo.h, tile["y"] + tile["h"]
        texts = card_texts(window, dict(tile, y=space_top, h=space_bottom - space_top))
        top, bottom_ = min(t.y for t in texts), max(t.y + t.h for t in texts)
        assert abs((top + bottom_) / 2.0 - (space_top + space_bottom) / 2.0) <= 2, tile["name"]
        assert top - space_top >= 8, tile["name"]
    assert len(sizes) == 1  # one photo size per row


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
