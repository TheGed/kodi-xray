import itertools
import os
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .kodi import gui_size, view_mode
from .font_metrics import measure_text
from .layout import compute_viewport
from .engine import stopping


def _stopping():
    """True once the service stops; never lets a broken check block the panel."""
    try:
        return bool(stopping())
    except Exception:
        return False


PANEL_PROPERTY = "XRay.Panel"  # Home property: the token of the panel that may be seen
_ABANDONED = []                 # key dialogs Kodi could not close in time (see OverlayWindow.abort)
_TOKENS = itertools.count(1)


def _new_token():
    """Unique across add-on restarts: controls of an aborted panel stay hidden for good."""
    return "{:x}{}".format(int(time.time() * 1000), next(_TOKENS))


def _keep_forever(obj):
    """Never deallocate `obj`: freeing a still-open WindowDialog calls close(), which waits for
    Kodi's GUI thread while holding the Python lock (the add-on stop freeze)."""
    _ABANDONED.append(obj)
    try:
        import ctypes
        ctypes.pythonapi.Py_IncRef(ctypes.py_object(obj))
    except Exception:
        pass


class PanelInput(xbmcgui.WindowDialog):
    """Invisible dialog that only receives keys for the panel drawn on the
    fullscreen video window (so coordinates stay in the skin's resolution)."""

    def __init__(self, handler):
        super().__init__()
        self.handler = handler

    def onAction(self, action):
        self.handler(action.getId(), action.getButtonCode())


class OverlayWindow:
    """Non-focusable overlay surface attached to Kodi's fullscreen video window."""

    def __init__(self):
        self.window = xbmcgui.Window(12005)
        self.dynamic_controls = []
        self.closed = False
        self.selectables = []
        self.selected = 0
        self.frame = []
        self.input = None
        self.on_select = None
        self.on_closed = None
        self.cast_loader = None
        self.cast = None
        self.cast_page = 0
        self.view = "strip"
        self.token = _new_token()
        self.dialog_id = None
        self._visible = "String.IsEqual(Window(Home).Property({}),{})".format(PANEL_PROPERTY, self.token)

    def configure(self, result, adapter, settings):
        self.result = result
        self.adapter = adapter
        self.settings = settings
        addon_path = xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo("path"))
        self.dark_texture = os.path.join(addon_path, "resources", "media", "dark.png")
        self.accent_texture = os.path.join(addon_path, "resources", "media", "accent.png")
        self.white_texture = os.path.join(addon_path, "resources", "media", "white.png")
        try:
            xbmcgui.Window(10000).setProperty(PANEL_PROPERTY, self.token)  # before any control exists
        except Exception:
            pass
        self._render()

    _recording = None
    _pending = None
    _pending_focus = None

    def _add(self, control):
        if self._recording is not None:
            return control  # measuring pass: nothing is shown
        if self._pending is None:
            self._pending = []
        self._pending.append(control)  # added in one batch by _commit
        return control

    def _commit(self):
        """Attach every control of this draw in one call, then place the focus frame."""
        pending, self._pending = self._pending or [], []
        if pending:
            start = len(self.dynamic_controls)
            try:
                self.window.addControls(pending)
                self.dynamic_controls.extend(pending)
            except (AttributeError, RuntimeError, TypeError):
                for control in pending:
                    if control in self.dynamic_controls:
                        continue  # addControls got part of the way
                    try:
                        self.window.addControl(control)
                        self.dynamic_controls.append(control)
                    except RuntimeError:
                        pass
            # Shown only while the Home property holds this panel's token, so an abort can hide
            # everything with one posted ClearProperty (about 40 ms for 120 controls on CB1).
            for control in self.dynamic_controls[start:]:
                try:
                    control.setVisibleCondition(self._visible)
                except (AttributeError, RuntimeError, TypeError):
                    pass
        focus, self._pending_focus = self._pending_focus, None
        if focus is not None:
            self._select(focus)

    def show(self):
        # Controls are visible as soon as they are attached. Keeping this method
        # preserves the renderer interface without activating a focus-stealing dialog.
        return None

    def close(self):
        if self.closed:
            return
        if _stopping():
            self.abort()
            return
        self.closed = True
        dialog, self.input = self.input, None  # first, so nothing below can leave it set
        if dialog is not None:
            try:
                dialog.close()
            except BaseException:
                pass
        try:
            self._clear()
        except BaseException:
            self.dynamic_controls, self.selectables, self.frame = [], [], []
        try:
            if xbmcgui.Window(10000).getProperty(PANEL_PROPERTY) == self.token:
                xbmcgui.Window(10000).clearProperty(PANEL_PROPERTY)
        except Exception:
            pass
        self._closed_callback()

    def _closed_callback(self):
        on_closed, self.on_closed = self.on_closed, None
        if on_closed:
            try:
                on_closed(self)
            except Exception:
                pass

    def abort(self):
        """Close while Kodi stops the add-on. close() and removeControls wait for the GUI thread,
        and Kodi's stopper needs the Python lock first: that is the freeze. Here nothing waits on
        the GUI thread: two posted builtins hide the controls and close the key dialog; the
        controls stay on the video window, hidden for good (their token never comes back)."""
        if self.closed:
            return
        self.closed = True
        dialog, self.input = self.input, None
        dialog_id, self.dialog_id = self.dialog_id, None
        try:
            xbmc.executebuiltin("ClearProperty({},home)".format(PANEL_PROPERTY), False)
        except Exception:
            pass
        if dialog is not None:
            if dialog_id is not None:
                try:
                    xbmc.executebuiltin("Dialog.Close({},true)".format(dialog_id), False)
                except Exception:
                    pass
            # Never waited for, never freed: even asking whether it is gone takes the GUI lock.
            _keep_forever(dialog)
        _keep_forever(self.window)  # its Python side is never torn down either
        for control in self.dynamic_controls:  # the window owns them now; nothing is removed
            _ABANDONED.append(control)
        self.dynamic_controls, self.selectables, self.frame = [], [], []
        self._pending, self._pending_focus = [], None
        self.on_closed = None  # its Home properties: _shutdown sets them once, at the end

    def _render(self):
        width, height = gui_size()
        self._size = (width, height)
        self._view_mode = view_mode()
        people = self.result.get("people", [])
        unknown = int(self.result.get("unknown_faces", 0) or 0) if self.settings.get("show_unknown") else 0
        self._people, self._unknown = people, unknown
        self._pages = {"cast": 0, "crew": 0}
        self._sections = {}
        # Computed once per render: drawing and the Style key use the same answers.
        self._face_cards = self._place_cards()
        self._bottom_shift = self._bottom_dock_shift()
        style = self.settings.get("panel_style", "bottom")
        if style not in self.STYLES:
            style = "bottom"  # "compact" (removed) or anything unknown
        if style == "faces" and self._face_cards is None:
            style = "bottom"  # whole frame falls back, never a mix
        self.style = style
        self.view = "strip"
        self._draw_strip(focus=None)

    # -- shared text helpers --------------------------------------------
    FONT_SIZES = {"font10": (23, False), "font12": (25, False), "font13": (30, False), "font14": (33, False),
                  "font27": (27, False), "font25_title": (25, True), "font30_title": (30, True)}
    _font_file = None
    SHRINK = {"font30_title": ("font25_title", "font12", "font10"), "font27": ("font12", "font10"),
              "font25_title": ("font12", "font10"), "font14": ("font13", "font12", "font10"),
              "font13": ("font12", "font10"), "font12": ("font10",)}

    def _text_width(self, text, font):
        size, bold = self.FONT_SIZES.get(font, (25, False))
        if OverlayWindow._font_file is None:
            OverlayWindow._font_file = ""
            for name in ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf"):
                path = xbmcvfs.translatePath("special://skin/fonts/" + name)
                if os.path.isfile(path):
                    OverlayWindow._font_file = path
                    break
        width = measure_text(OverlayWindow._font_file, text, size) if OverlayWindow._font_file else None
        if width is None:
            width = len(text) * size * 0.52  # NotoSans averages 0.44-0.53 em
        return width * (1.08 if bold else 1.0)

    def fit_text(self, text, width, fonts):
        """Largest font that shows the whole text on one line, else two lines (never an ellipsis)."""
        for font in fonts:
            if self._text_width(text, font) <= width:
                return font, [text]
        words = text.split()
        if len(words) > 1:
            splits = sorted(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(text) / 2))
            for font in fonts:
                for i in splits:
                    lines = [" ".join(words[:i]), " ".join(words[i:])]
                    if all(self._text_width(line, font) <= width for line in lines):
                        return font, lines
            i = splits[0]
            return fonts[-1], [" ".join(words[:i]), " ".join(words[i:])]
        return fonts[-1], [text]

    def score(self, person):
        """(text, colour) for the match score, following the Match score setting."""
        c = self.PANEL
        possible = person.get("accepted") is False
        similarity = person.get("similarity")
        mode = self.settings.get("match_score", "percentage")
        if not isinstance(similarity, (int, float)) or mode == "hidden":
            return ("Possible", c["possible"]) if possible else ("", c["secondary"])
        if mode == "statistics":
            text = "sim {} · gap {}".format(self._short(similarity), self._short(person.get("top2_margin", 0) or 0))
        else:
            # Similarity floored, so a rejected face never shows the threshold value.
            text = "{}%".format(int(similarity * 100 + 1e-6))  # 0.58 * 100 is 57.999...: still 58
        if possible:
            return "Possible · " + text, c["possible"]
        return text, c["brand"] if similarity >= 0.50 else c["secondary"]

    @staticmethod
    def _short(value):
        """0.42 -> ".42" (statistics stay readable in small cards)."""
        text = "{:.2f}".format(value)
        return text[1:] if text.startswith("0.") else text.replace("-0.", "-.")

    def _box_rect(self, box):
        """Normalised face box -> GUI pixels, or None when it can't be mapped."""
        if not box:
            return None
        width, height = self._size
        if self.result.get("source") == "screen":
            # A screenshot is the whole screen: bars, zoom and shifts are baked in.
            vx, vy, vw, vh = 0.0, 0.0, float(width), float(height)
        else:
            frame = self.result.get("frame", {"width": 1920, "height": 1080})
            view = compute_viewport(frame["width"], frame["height"], width, height, self._view_mode)
            vx, vy, vw, vh = view.x, view.y, view.w, view.h
        return (vx + box["x"] * vw, vy + box["y"] * vh, box["w"] * vw, box["h"] * vh)

    def _face_rect(self, person):
        """Face box in GUI pixels, or None when it can't be mapped."""
        return self._box_rect(person.get("bbox"))

    def _units(self, rect):
        """GUI pixels -> 1920x1080 design units."""
        width, height = self._size
        sx, sy = width / 1920.0, height / 1080.0
        x, y, w, h = rect
        return (x / sx, y / sy, w / sx, h / sy)

    def _all_faces(self):
        """Every known face in design units: recognised people and unrecognised boxes."""
        boxes = [p.get("bbox") for p in self._people] + list(self.result.get("unknown_boxes") or [])
        rects = [self._box_rect(box) for box in boxes]
        return [self._units(r) for r in rects if r]

    # Colours of the All cast view (the strip styles use C1 below).
    PANEL = {
        "edge": "6614242E", "fade": "B314242E", "body": "E614242E",
        "card": "FF203540", "card_focus": "FF284A55", "focus": "FF8FE0D0",
        "brand": "FF8FE0D0", "primary": "FFF0F0F0", "secondary": "FFC8D0D5",
        "rule": "FF3A5362", "tile": "FF344E5B", "silhouette": "FFA0AFB6", "possible": "FFFFD08A",
    }
    CENTER, RIGHT = 0x00000002, 0x00000001  # Kodi XBFONT_* label alignment
    PAGE_SIZE = 12

    @staticmethod
    def merged_crew(crew):
        """One card per person: "Director & Writer" instead of two cards."""
        merged = {}
        for member in crew or []:
            if not member.get("name"):
                continue
            key = member.get("id") or member["name"]
            job = "Director" if member.get("job") == "Director" else "Writer"
            entry = merged.setdefault(key, dict(member, jobs=[]))
            if job not in entry["jobs"]:
                entry["jobs"].append(job)
            entry["image"] = entry.get("image") or member.get("image")
        result = list(merged.values())
        for entry in result:
            entry["jobs"].sort(key=lambda job: job != "Director")
        result.sort(key=lambda entry: "Director" not in entry["jobs"])
        return result

    # -- drawing helpers -------------------------------------------------
    def _helpers(self, shift, frame=4, frame_color=None):
        width, height = self._size
        sx, sy = width / 1920.0, height / 1080.0
        c = self.PANEL
        frame_color = frame_color or c["focus"]

        def X(value):
            return int(round(value * sx))

        def Y(value):
            return int(round((value + shift) * sy))

        def H(value):  # sizes scale but never shift
            return int(round(value * sy))

        def label(x, y, w, h, text, font, color, align=0, exact=False):
            # Never an ellipsis: step down to a smaller font when the text is too wide.
            if self._recording is not None:
                return None  # measuring pass: no Kodi controls at all
            chain = () if exact else self.SHRINK.get(font, ())
            for smaller in chain:
                if self._text_width(text, font) <= w:
                    break
                font = smaller
            self._add(xbmcgui.ControlLabel(X(x), Y(y), X(w), H(h), text, font=font,
                                           textColor=color, alignment=align | 0x00000004))

        def block(x, y, w, h, color):
            if self._recording is not None:
                return None
            return self._add(xbmcgui.ControlImage(X(x), Y(y), max(1, X(w)), max(1, H(h)),
                                                  self.white_texture, colorDiffuse=color))

        def photo(x, y, w, h, source, dim=False):
            if self._recording is not None:
                return
            if source and self.settings.get("show_portrait"):
                self._add(xbmcgui.ControlImage(X(x), Y(y), X(w), H(h), source, aspectRatio=1,
                                               colorDiffuse="B3FFFFFF" if dim else "FFFFFFFF"))
                return
            block(x, y, w, h, c["tile"])
            cx = x + w // 2
            block(cx - 9, y + 20 * h // 102, 18, 18 * h // 102, c["silhouette"])
            block(cx - 17, y + 43 * h // 102, 34, 24 * h // 102, c["silhouette"])

        def selectable(kind, row, col, x, y, w, h, person_id=None, name=None, fill=None, focus_fill=None,
                       section=None, slot=None):
            base = block(x, y, w, h, fill or c["card"])
            entry = {"kind": kind, "row": row, "col": col, "id": person_id, "fill": fill,
                     "name": name, "base": base, "x": x, "y": y, "w": w, "h": h}
            if focus_fill:
                entry["focus_fill"] = focus_fill
            if section:
                entry["section"], entry["slot"] = section, slot
            self.selectables.append(entry)

        def finish(focus_index):
            if self._recording is not None:
                return
            # One focus frame, moved between targets (per-target hidden frames
            # flashed for a frame when they were added). It is positioned by
            # _commit once the controls of this draw are on the window.
            t = frame
            self._frame_color = frame_color
            self.frame = [block(0, 0, t, t, frame_color) for _ in range(4)]
            self._frame_geometry = lambda e: [
                (X(e["x"]), Y(e["y"]), X(e["w"]), Y(t) - Y(0)),
                (X(e["x"]), Y(e["y"] + e["h"] - t), X(e["w"]), Y(t) - Y(0)),
                (X(e["x"]), Y(e["y"]), X(t), Y(e["h"]) - Y(0)),
                (X(e["x"] + e["w"] - t), Y(e["y"]), X(t), Y(e["h"]) - Y(0)),
            ]
            self.selected = 0
            self._pending_focus = focus_index

        return X, Y, label, block, photo, selectable, finish

    def _clear(self):
        if self.dynamic_controls:
            try:
                self.window.removeControls(self.dynamic_controls)
            except (AttributeError, RuntimeError):
                for control in self.dynamic_controls:
                    try:
                        self.window.removeControl(control)
                    except RuntimeError:
                        pass
        self.dynamic_controls = []
        self.selectables = []
        self.frame = []
        self._pending, self._pending_focus = [], None

    # -- strip view ------------------------------------------------------
    OPEN_LABELS = {"library": "OK: your films", "pov": "OK: open in POV", "fen": "OK: open in Fen",
                   "umbrella": "OK: open in Umbrella",
                   "tmdbhelper": "OK: open in TMDb Helper", "none": None}

    def _hint_items(self, *parts):
        """Short key hints: what OK does, Back, the style key, the resume key."""
        opener = self.OPEN_LABELS.get(self.settings.get("person_page", "library"), "OK: open")
        items = list(parts)
        if opener:
            items.insert(0, opener)
        items.append("Back: return to X-Ray" if self.view == "cast" else "Back: close")
        if self.view == "strip":
            items.append("{}: style".format(self._key_label("style", "Menu")))
        items.append("{}: play".format(self.settings.get("key_name") or "Play"))
        return items

    def _hint(self, *parts):
        return " · ".join(self._hint_items(*parts))

    def _draw_strip(self, focus):
        """Two passes: the first only collects texts so every text type gets one font size
        (all names alike), the second draws."""
        self._recording, self._group_font = {}, {}
        try:
            self._draw_style(focus)
            for group, entries in self._recording.items():
                self._group_font[group] = self._uniform(entries)
        finally:
            self._recording = None
            self.selectables, self.frame = [], []  # the measuring pass registered them too
        self._draw_style(focus)
        self._commit()

    def _uniform(self, entries):
        """Largest font in the chain that shows every text of the group whole."""
        chain, max_lines = entries[0][2], entries[0][3]
        for font in chain:
            if all(len(self._lines(text, width, font)) <= max_lines for text, width, _, _ in entries):
                return font
        return chain[-1]

    def _lines(self, text, width, font):
        """One line, or two split at a space; three items means it does not fit."""
        if self._text_width(text, font) <= width:
            return [text]
        words = text.split()
        splits = sorted(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(text) / 2))
        for i in splits:
            lines = [" ".join(words[:i]), " ".join(words[i:])]
            if all(self._text_width(line, font) <= width for line in lines):
                return lines
        return [text, "", ""]

    def _draw_style(self, focus):
        if self.style == "faces":
            self._draw_faces(focus)
            return
        if self.settings.get("face_outlines"):
            block = self._helpers(0)[3]
            top = self.B_TOP + self._bottom_shift
            band = (0, top + 1080 - self.B_TOP) if self._bottom_shift < 0 else (top, 1080)
            self._draw_frames(block, band)  # never inside the panel
        self._draw_bottom(focus)

    HEAD = 3  # header buttons come first among the selectables: All cast, Style, Score
    STYLE_NAMES = {"bottom": "Bottom", "faces": "Faces"}
    SCORE_NAMES = {"percentage": "Percent", "statistics": "Stats", "hidden": "Hidden"}

    # -- design C1 "Arctic Slate": colours and fonts of both strip styles ------
    BOTTOM = {
        "backdrop": "E6111B24",  # the only translucent colour; alpha from the Panel opacity setting
        "card": "FF1A303C", "card_focus": "FF294656",
        "crew": "FF242B41", "band": "FF303B55", "crew_focus": "FF353F60",
        "focus": "FF8AD6DA", "primary": "FFEDF3F5", "secondary": "FFBACAD2", "accent": "FF8AD6DA",
        "tag": "FF493323", "possible": "FFFFD498", "rule": "FF51616F",
        "empty": "FF172631", "empty_accent": "FF536F81",
        "portrait": "FF5A6B74", "silhouette": "FF111B24", "dark": "FF111B24",
    }
    B_TOP, B_ROW_Y, B_ROW_H = 796, 884, 184
    B_TOP_PAD = 16                    # content inset when the panel docks at the top
    B_LEFT = 72
    B_CAST_W, B_CREW_W, B_GAP = 280, 216, 8
    B_SEP, B_CREW_X = 16, 32          # separator and Crew start, after the cast area used
    B_CAST_N, B_CREW_N = 3, 4         # one row, no paging below these
    B_FRAME = 4
    B_NAME = ("font25_title", "font12", "font10")       # names: 25 bold, two lines reserved
    B_ROLE, B_SCORE, B_SMALL = "font10", "font12", "font10"
    B_DIM = "FFB3B3B3"                # dimmed portrait of a "Possible" match (opaque grey diffuse)

    def _backdrop_colour(self):
        """Panel/dock backdrop: the Panel opacity setting (50-100 %, default 90), never below 50 %."""
        try:
            percent = int(self.settings.get("panel_opacity", 90))
        except (TypeError, ValueError):
            percent = 90
        percent = min(100, max(50, percent))
        return "{:02X}{}".format(int(round(255 * percent / 100.0)), self.BOTTOM["backdrop"][2:])

    def _page(self, name, items, per):
        """Shown items of a paged section; remembers (shown, page, pages) for Left/Right."""
        pages = max(1, (len(items) + per - 1) // per)
        page = max(0, min(self._pages.get(name, 0), pages - 1))
        self._pages[name] = page
        shown = items[page * per:(page + 1) * per]
        self._sections[name] = (len(shown), page, pages)
        return shown, page, pages

    def _bottom_dock_shift(self):
        """Panel at the top of the screen when that covers less face than at the bottom."""
        height = 1080 - self.B_TOP
        faces = self._all_faces()

        def covered(top):
            return sum(max(0.0, min(fy + fh, top + height) - max(fy, top)) * max(0.0, min(fx + fw, 1920) - max(fx, 0))
                       for fx, fy, fw, fh in faces)

        low = covered(self.B_TOP)
        return self.B_TOP_PAD - self.B_TOP if low > 0 and covered(0) < low else 0

    def _draw_bottom(self, focus):
        b = self.BOTTOM
        cast, cast_page, cast_pages = self._page("cast", list(self._people), self.B_CAST_N)
        crew, crew_page, crew_pages = self._page("crew", self.merged_crew(self.result.get("crew")), self.B_CREW_N)
        X, Y, label, block, photo, selectable, finish = self._helpers(self._bottom_shift, self.B_FRAME, b["focus"])
        if self._bottom_shift < 0:  # docked at the top: the backdrop meets the screen edge, the content
            pad = self.B_TOP_PAD    # sits 16 px lower, a rule marks the edge facing the picture
            block(0, self.B_TOP - pad, 1920, 1080 - self.B_TOP + pad, self._backdrop_colour())
            block(0, 1078, 1920, 2, b["rule"])
        else:
            block(0, self.B_TOP, 1920, 1080 - self.B_TOP, self._backdrop_colour())
        self._bottom_header(label, selectable, block)
        y = self.B_ROW_Y
        slots = min(len(self._people), self.B_CAST_N)
        full = self.B_CAST_N * self.B_CAST_W + (self.B_CAST_N - 1) * self.B_GAP
        cast_end = self.B_LEFT + (slots * self.B_CAST_W + (slots - 1) * self.B_GAP if slots else full)
        self._section_title(label, self.B_LEFT, 852, 30, "On screen", cast_page, cast_pages)
        if cast:
            for col, person in enumerate(cast):
                x = self.B_LEFT + col * (self.B_CAST_W + self.B_GAP)
                self._bottom_card(X, Y, label, block, selectable, col, x, y, person)
        else:
            self._bottom_empty(label, block, self.B_LEFT, y, full, self.B_ROW_H)
        if crew:
            crew_x = cast_end + self.B_CREW_X
            block(cast_end + self.B_SEP - 1, 864, 2, 1068 - 864, b["rule"])
            self._section_title(label, crew_x, 852, 30, "Crew", crew_page, crew_pages)
            rows = max(self._crew_names(crew, self.B_CREW_W - 8))
            portrait_h = self._crew_portrait_h(rows, self.B_ROW_H, 32, 96)  # one photo size per row
            for slot, member in enumerate(crew):
                x = crew_x + slot * (self.B_CREW_W + self.B_GAP)
                selectable("person", 0, len(cast) + slot, x, y, self.B_CREW_W, self.B_ROW_H, member.get("id"),
                           member["name"], fill=b["crew"], focus_fill=b["crew_focus"], section="crew", slot=slot)
                self._crew_tile(X, Y, label, block, x, y, self.B_CREW_W, self.B_ROW_H, member, (64, 96), 32, 8,
                                portrait_h)
        if focus is None:
            focus = self.HEAD if cast else 0  # nobody matched: All cast is the next step
        finish(focus)

    def _buttons(self, label, selectable, row, y, xs):
        """All cast, Style, Score: reachable with the arrows and OK."""
        b = self.BOTTOM
        texts = ("All cast", "Style: " + self.STYLE_NAMES.get(self.style, "Bottom"),
                 "Score: " + self.SCORE_NAMES.get(self.settings.get("match_score", "percentage"), "Percent"))
        for col, ((x, w), kind, text) in enumerate(zip(xs, ("cast", "style", "score"), texts)):
            selectable(kind, row, col, x, y, w, 36, fill=b["crew"], focus_fill=b["crew_focus"])
            label(x + 4, y, w - 8, 36, text, "font12", b["primary"], self.CENTER)

    def _bottom_header(self, label, selectable, block):
        """X-RAY, the three buttons, key hints right, a thin rule below."""
        b = self.BOTTOM
        label(72, 808, 108, 36, "X-RAY", "font30_title", b["primary"], exact=True)
        self._buttons(label, selectable, -1, 808, ((184, 128), (320, 192), (520, 208)))
        label(744, 808, 1104, 36, self._hint(), self.B_SMALL, b["secondary"], self.RIGHT)
        block(72, 852, 1776, 1, b["rule"])

    def _section_title(self, label, x, y, h, text, page, pages, below=False):
        """Section title; "1/2" beside it (or below it) when the section pages."""
        b = self.BOTTOM
        width = int(self._text_width(text, "font25_title")) + 4
        label(x, y, width, h, text, "font25_title", b["primary"], exact=True)
        if pages > 1:
            where = (x, y + h + 13, 72, 30) if below else (x + width + 10, y, 72, h)
            label(*where, text="{}/{}".format(page + 1, pages), font=self.B_SMALL, color=b["secondary"], exact=True)

    def _portrait(self, X, Y, block, x, y, w, h, source, dim=False):
        """Portrait (2:3) or the silhouette placeholder."""
        if self._recording is not None:
            return
        b = self.BOTTOM
        if source and self.settings.get("show_portrait"):
            self._add(xbmcgui.ControlImage(X(x), Y(y), X(w), Y(h) - Y(0), source, aspectRatio=1,
                                           colorDiffuse=self.B_DIM if dim else "FFFFFFFF"))
            return
        block(x, y, w, h, b["portrait"])
        cx = x + w // 2
        head, body = int(round(w * 0.28)), int(round(w * 0.54))
        block(cx - head // 2, y + 20 * h // 102, head, 18 * h // 102, b["silhouette"])
        block(cx - body // 2, y + 43 * h // 102, body, 24 * h // 102, b["silhouette"])

    def _role_options(self, person):
        """Character texts to try, best first: the whole first role (+N more roles), then the
        role's part before " / " with the dropped parts counted in +N. Never part of a name."""
        if not self.settings.get("show_character", True):
            return []
        roles = [role for role in person.get("roles", []) if role]
        if not roles:
            return []
        more = len(roles) - 1
        options = [roles[0] + (" +{}".format(more) if more else "")]
        parts = [part.strip() for part in roles[0].split(" / ") if part.strip()]
        if len(parts) > 1:
            options.append("{} +{}".format(parts[0], more + len(parts) - 1))
        return options

    # Text blocks: name, character and score lines stacked with fixed gaps and centred
    # vertically by their real height (no reserved empty lines).
    GAP_ROLE, GAP_SCORE, GAP_ROWS = 6, 10, 4

    def _role_lines(self, options, column):
        """One line; else two lines; a single word wider than the column stays whole."""
        font = self.B_ROLE
        for text in options:
            if self._text_width(text, font) <= column:
                return [text]
        for text in options:
            lines = self._lines(text, column, font)
            if len(lines) == 2:
                return lines
        return self.fit_text(options[-1], column, (font,))[1][:2] if options else []

    def _score_fit(self, person, column):
        """(possible, text, font, rows): rows 0 (nothing), 1, or 2 when the score only fits
        below the Possible tag; the score never runs past the text column."""
        possible = person.get("accepted") is False
        text = self.score(person)[0].replace("Possible \u00b7 ", "").replace("Possible", "").strip()
        if not text:
            return possible, "", None, 1 if possible else 0
        options = [(option, font) for option in (text, text.split(" \u00b7 gap")[0])
                   for font in (self.B_SCORE, self.B_SMALL)]
        room = column - (112 if possible else 0)
        for option, font in options:
            if self._text_width(option, font) <= room:
                return possible, option, font, 1
        if possible:
            for option, font in options:
                if self._text_width(option, font) <= column:
                    return possible, option, font, 2
        return possible, options[-1][0], options[-1][1], 2 if possible else 1

    def _block_height(self, names, name_h, roles, role_h, score, score_h, gaps=None):
        gap_role, gap_score = gaps or (self.GAP_ROLE, self.GAP_SCORE)
        height = len(names) * name_h
        if roles:
            height += gap_role + len(roles) * role_h
        if score[3]:
            height += gap_score + score[3] * score_h + (score[3] - 1) * self.GAP_ROWS
        return height

    def _draw_block(self, label, block, x, top, column, names, name_font, name_h, roles, role_h, score, score_h,
                    score_column=None, gaps=None):
        b = self.BOTTOM
        gap_role, gap_score = gaps or (self.GAP_ROLE, self.GAP_SCORE)
        y = top
        for text in names:
            label(x, y, column, name_h, text, name_font, b["primary"], exact=True)
            y += name_h
        if roles:
            y += gap_role
            for text in roles:
                label(x, y, column, role_h, text, self.B_ROLE, b["secondary"], exact=True)
                y += role_h
        possible, text, font, rows = score
        if not rows:
            return
        y += gap_score
        sx = x
        if possible:
            tag_y = y + (score_h - 32) // 2
            block(x, tag_y, 104, 32, b["tag"])
            label(x, tag_y, 104, 32, "Possible", self.B_SMALL, b["possible"], self.CENTER, exact=True)
            if rows == 2:
                y += score_h + self.GAP_ROWS
            else:
                sx = x + 112
        if text:
            label(sx, y, x + (score_column or column) - sx, score_h, text, font, b["accent"], exact=True)

    def _bottom_card(self, X, Y, label, block, selectable, col, x, y, item):
        """Cast card: name, character and score as one block centred beside the portrait."""
        b = self.BOTTOM
        w, h = self.B_CAST_W, self.B_ROW_H
        actor = item.get("actor", {})
        name = actor.get("name", "")
        selectable("person", 0, col, x, y, w, h, actor.get("id"), name, fill=b["card"],
                   focus_fill=b["card_focus"], section="cast", slot=col)
        self._portrait(X, Y, block, x + 196, y + 38, 72, 108, item.get("portrait"), dim=item.get("accepted") is False)
        tx, tw = x + 16, 172  # text column, left of the portrait
        if self._recording is not None:
            self._recording.setdefault("b-name", []).append((name, tw, self.B_NAME, 2))
            return
        font = (self._group_font or {}).get("b-name") or self.B_NAME[0]
        names = self._lines(name, tw, font)
        if len(names) > 2:
            font, names = self.fit_text(name, tw, self.B_NAME)
        roles = self._role_lines(self._role_options(item), tw)
        score = self._score_fit(item, tw)
        score_column = tw
        # Normal spacing; tighter when the block is tall (two-line name, Possible tag above the
        # statistics); as a last resort the score row may run under the portrait.
        for name_h, role_h, gaps in ((32, 28, None), (30, 26, (4, 6))):
            height = self._block_height(names, name_h, roles, role_h, score, 30, gaps)
            if height <= h - 16:
                break
        else:
            score_column = w - 28
            score = self._score_fit(item, score_column)
            height = self._block_height(names, name_h, roles, role_h, score, 30, gaps)
        self._draw_block(label, block, tx, y + (h - height) // 2, tw, names, font, name_h, roles, role_h, score, 30,
                         score_column, gaps)

    def _crew_portrait_h(self, names_rows, tile_h, portrait_y, portrait_h, line_h=28, clear=8):
        """Portrait height that leaves the name `clear` px above and below in the space under it."""
        need = names_rows * line_h + 2 * clear
        room = tile_h - portrait_y - portrait_h
        return portrait_h - max(0, need - room)

    def _crew_names(self, crew, width):
        """Line counts of the crew names of a row (in the font their group shares)."""
        font = (self._group_font or {}).get("crew-name") or self.B_NAME[0]
        return [min(2, len(self._lines(member["name"], width, font))) for member in crew]

    def _crew_tile(self, X, Y, label, block, x, y, w, h, member, portrait, portrait_y, name_pad, portrait_h):
        """Crew tile: job band, portrait centred, the name centred in the space under the portrait."""
        b = self.BOTTOM
        ph = portrait_h
        pw = int(round(ph * 2 / 3.0))
        block(x, y, w, 28, b["band"])
        label(x + 8, y, w - 16, 28, " & ".join(member["jobs"]), self.B_SMALL, b["secondary"], self.CENTER)
        self._portrait(X, Y, block, x + (w - pw) // 2, y + portrait_y, pw, ph, member.get("image"))
        column = w - name_pad
        if self._recording is not None:
            self._recording.setdefault("crew-name", []).append((member["name"], column, self.B_NAME, 2))
            return
        font = (self._group_font or {}).get("crew-name") or self.B_NAME[0]
        lines = self._lines(member["name"], column, font)
        if len(lines) > 2:
            font, lines = self.fit_text(member["name"], column, self.B_NAME)
        space_top = y + portrait_y + ph
        top = space_top + (y + h - space_top - 28 * len(lines[:2])) // 2
        for i, line in enumerate(lines[:2]):
            label(x + name_pad // 2, top + 28 * i, column, 28, line, font, b["primary"], self.CENTER, exact=True)

    def _bottom_empty(self, label, block, x, y, w, h):
        """Where the cast cards would be: says plainly that nobody was recognised (not selectable)."""
        b = self.BOTTOM
        block(x, y, w, h, b["empty"])
        block(x, y, 4, h, b["empty_accent"])
        tx, tw = x + 40, w - 64
        top = y + (h - (34 + 7 + 30)) // 2  # the two lines centred as one block
        label(tx, top, tw, 34, "No one recognised", "font30_title", b["primary"], exact=True)
        second = "Open All cast to browse credits"
        if self._unknown:
            longer = "{} face{} found, none matched \u00b7 {}".format(
                self._unknown, "" if self._unknown == 1 else "s", second)
            if self._text_width(longer, self.B_SMALL) <= tw:
                second = longer
        label(tx, top + 41, tw, 30, second, self.B_SMALL, b["secondary"], exact=True)

    # -- faces style: design F2 "Arctic Slate / Split dock" -----------------
    F_CARD_W, F_CARD_MAX, F_CARD_H, F_WIDEN = 254, 334, 128, 16
    F_PAD, F_MARGIN = 12, 48           # around faces; screen margin
    F_SLIDES = (0, -24, 24, -48, 48, -72, 72, -96, 96, -120, 120)
    F_MAX_CARDS = 3
    F_DOCK_H, F_DOCK_H_NO_CREW = 192, 144  # crew tiles 176 high: portraits stay 48x72 with two-line names
    F_TILE_W, F_TILE_H, F_TILE_GAP, F_TILE_X = 263, 176, 12, 760
    F_HINT_W = 580

    def _faces_dock_top(self):
        crew = self.merged_crew(self.result.get("crew"))
        return 1080 - (self.F_DOCK_H if crew else self.F_DOCK_H_NO_CREW)

    F_LINE, F_WORD_MAX = 28, 420
    F_GAPS = (4, 6)  # name->character, character->score: tighter than the bottom card (F2 is 128 high)

    def _face_layout(self, person):
        """(w, h, name lines, role lines, score fit) of a face card. Name two lines at most, the
        whole first role: one line; else two lines when the name has one; else a wider card
        (16 px steps to 334); else two role lines anyway. Only a single word wider than that widens
        the card further (up to 420). The height follows the centred text block (at least 128)."""
        name = person.get("actor", {}).get("name", "")
        portrait = bool(self.settings.get("show_portrait") and person.get("portrait"))
        options = self._role_options(person)

        def fit(w, roles_max):
            column = w - 24 - (56 if portrait else 0)
            names = self._lines(name, column, "font25_title")
            roles = self._role_lines(options, column)
            if len(names) > 2 or any(self._text_width(r, self.B_ROLE) > column for r in roles):
                return None
            if len(roles) > roles_max and not (len(roles) == 2 and len(names) == 1):
                return None
            score = self._score_fit(person, column)
            height = self._block_height(names, self.F_LINE, roles, 26, score, 26, self.F_GAPS)
            return w, max(self.F_CARD_H, height + 10), names, roles, score

        steps = list(range(self.F_CARD_W, self.F_CARD_MAX + 1, self.F_WIDEN))
        wide = list(range(self.F_CARD_MAX + self.F_WIDEN, self.F_WORD_MAX, self.F_WIDEN)) + [self.F_WORD_MAX]
        for widths, roles_max in ((steps, 1), (steps, 2), (wide, 2)):
            for w in widths:
                layout = fit(w, roles_max)
                if layout:
                    return layout
        column = self.F_WORD_MAX - 24 - (56 if portrait else 0)
        names = self.fit_text(name, column, ("font25_title",))[1][:2]
        roles = self._role_lines(options, column)
        score = self._score_fit(person, column)
        height = self._block_height(names, self.F_LINE, roles, 26, score, 26, self.F_GAPS)
        return self.F_WORD_MAX, max(self.F_CARD_H, height + 10), names, roles, score

    def _place_cards(self):
        """One card spot per face, or None. Computed once per render; independent of the
        order of `people` (faces are sorted by position before every order is tried)."""
        people = self._people
        if not 0 < len(people) <= self.F_MAX_CARDS:
            return None
        rects = [self._face_rect(p) for p in people]
        if not all(rects):
            return None
        faces = [self._units(r) for r in rects]
        layouts = [self._face_layout(p) for p in people]
        pad = self.F_PAD
        guards = [(x - pad, y - pad, w + 2 * pad, h + 2 * pad) for x, y, w, h in self._all_faces()]
        bottom = self._faces_dock_top() - 16
        ids = [str(p.get("actor", {}).get("id") or p.get("actor", {}).get("name") or "") for p in people]
        sorted_faces = sorted(range(len(people)), key=lambda i: (faces[i][0], faces[i][1], ids[i]))
        for order in itertools.permutations(sorted_faces):
            spots, taken = {}, []
            for i in order:
                others = guards[:i] + guards[i + 1:]  # _all_faces() lists the people first, in order
                spot = self._card_spot(faces[i], layouts[i][:2], others, taken, bottom)
                if spot is None:
                    break
                spots[i] = spot
                taken.append(spot[1])
            else:
                placed = [(people[i], faces[i]) + spots[i] + (layouts[i],) for i in sorted_faces]
                return sorted(placed, key=lambda p: (p[3][0] + p[3][2] / 2.0, p[3][1]))
        return None

    @staticmethod
    def _hit(a, b):
        return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]

    # -- face marker M2 "Fine Frame" -------------------------------------
    FRAME_GAP, FRAME_T, FRAME_EDGE = 4, 7, 2   # clear picture, whole frame, each dark rail (colour: 3)
    MARK = {"accepted": "FF8AD6DA", "possible": "FFFFD498"}

    def _frame_box(self, face):
        """Outer edge of the frame around a face (design units, whole pixels)."""
        x, y, w, h = (int(round(v)) for v in face)
        o = self.FRAME_GAP + self.FRAME_T
        return (x - o, y - o, w + 2 * o, h + 2 * o)

    def _card_spot(self, face, size, others, cards, bottom):
        """The card meets the frame flush, like a label: right, left, below, above. Centred on that
        side first, then slid in 24 px steps while its middle stays on the frame side."""
        fx, fy, fw, fh = self._frame_box(face)
        cw, ch = size
        t = self.FRAME_T
        for side in ("right", "left", "below", "above"):
            if side in ("left", "right"):
                span = (fh - 2 * t) // 2
            else:
                span = (fw - 2 * t) // 2
            for d in self.F_SLIDES:
                if abs(d) > span:
                    continue
                if side in ("left", "right"):
                    x = fx + fw if side == "right" else fx - cw
                    y = fy + fh / 2.0 - ch / 2.0 + d
                else:
                    x = fx + fw / 2.0 - cw / 2.0 + d
                    y = fy + fh if side == "below" else fy - ch
                card = (int(round(x)), int(round(y)), cw, ch)
                if card[0] < self.F_MARGIN or card[1] < self.F_MARGIN or card[0] + cw > 1920 - self.F_MARGIN \
                        or card[1] + ch > bottom:
                    continue
                if any(self._hit(card, r) for r in others + cards):
                    continue
                return side, card
        return None

    def _frame_rects(self, face):
        """(dark rects, colour rects) of the M2 frame: a 7 px ring 4 px off the face, its middle
        3 px in colour between two 2 px dark rails. Each ring is four sides, no overlap."""

        def ring(box, t):
            x, y, w, h = box
            return [(x, y, w, t), (x, y + h - t, w, t), (x, y + t, t, h - 2 * t), (x + w - t, y + t, t, h - 2 * t)]

        outer = self._frame_box(face)
        e = self.FRAME_EDGE
        x, y, w, h = outer
        return ring(outer, self.FRAME_T), ring((x + e, y + e, w - 2 * e, h - 2 * e), self.FRAME_T - 2 * e)

    @staticmethod
    def _clip(rect, band):
        """The parts of `rect` on the picture (0..1920 x 0..1080) and outside the full-width
        band (top, bottom): off-picture rails are cut, never moved onto the face."""
        x, y, w, h = rect
        x0, y0, x1, y1 = max(0, x), max(0, y), min(1920, x + w), min(1080, y + h)
        if x1 <= x0 or y1 <= y0:
            return []
        top, bottom = band
        pieces = []
        if y0 < top:
            pieces.append((x0, y0, x1 - x0, min(y1, top) - y0))
        if y1 > bottom:
            start = max(y0, bottom)
            pieces.append((x0, start, x1 - x0, y1 - start))
        return [p for p in pieces if p[2] > 0 and p[3] > 0]

    def _draw_frames(self, block, band):
        """An M2 frame around every recognised face: dark rails first, the colour rail on top
        (cyan accepted, amber Possible). Nothing is drawn inside `band` = (top, bottom)."""
        if self._recording is not None:
            return
        dark = self.BOTTOM["dark"]
        frames = []
        for person in self._people:
            rect = self._face_rect(person)
            if not rect:
                continue
            colour = self.MARK["possible" if person.get("accepted") is False else "accepted"]
            frames.append(self._frame_rects(self._units(rect)) + (colour,))
        for rails, _, _ in frames:
            for r in rails:
                for piece in self._clip(r, band):
                    block(*piece, color=dark)
        for _, core, colour in frames:
            for r in core:
                for piece in self._clip(r, band):
                    block(*piece, color=colour)

    def _draw_faces(self, focus):
        """Cards beside their faces, never on one; buttons, hints and crew in a dock below."""
        b = self.BOTTOM
        X, Y, label, block, photo, selectable, finish = self._helpers(0, self.B_FRAME, b["focus"])
        placed = self._face_cards or []
        self._draw_frames(block, (self._faces_dock_top(), 1080))
        crew, page, pages = self._page("crew", self.merged_crew(self.result.get("crew")), self.B_CREW_N)
        top = self._faces_dock_top()
        block(0, top, 1920, 1080 - top, self._backdrop_colour())
        label(72, top + 25, 92, 36, "X-RAY", "font30_title", b["primary"], exact=True)
        self._buttons(label, selectable, 1, top + 25, ((168, 108), (284, 164), (456, 196)))
        hint_w = self.F_HINT_W if crew else 1776
        for i, line in enumerate(self._two_lines(self._hint_items(), hint_w)):
            label(72, top + 74 + 30 * i, hint_w, 30, line, self.B_SMALL, b["secondary"])
        if crew:
            block(663, top + 8, 2, self.F_TILE_H, b["rule"])
            self._section_title(label, 676, top + 25, 36, "Crew", page, pages, below=True)
            rows = max(self._crew_names(crew, self.F_TILE_W - 16))
            portrait_h = self._crew_portrait_h(rows, self.F_TILE_H, 30, 72)
            for slot, member in enumerate(crew):
                x = self.F_TILE_X + slot * (self.F_TILE_W + self.F_TILE_GAP)
                selectable("person", 1, 3 + slot, x, top + 8, self.F_TILE_W, self.F_TILE_H, member.get("id"),
                           member["name"], fill=b["crew"], focus_fill=b["crew_focus"], section="crew", slot=slot)
                self._crew_tile(X, Y, label, block, x, top + 8, self.F_TILE_W, self.F_TILE_H, member, (48, 72), 30, 16,
                                portrait_h)
        for col, (person, face, side, card, layout) in enumerate(placed):
            self._face_card(X, Y, label, block, selectable, col, card, person, layout)
            self.selectables[-1]["attach"] = side
        if focus is None:
            focus = self.HEAD + len(crew) if placed else 0
        finish(focus)

    def _two_lines(self, items, width):
        """Key hints on two lines, split where both lines fit and are most even."""
        join = " · ".join
        best = None
        for k in range(1, len(items)):
            a, b = self._text_width(join(items[:k]), self.B_SMALL), self._text_width(join(items[k:]), self.B_SMALL)
            if a <= width and b <= width and (best is None or max(a, b) < best[0]):
                best = (max(a, b), k)
        k = best[1] if best else (len(items) + 1) // 2
        return [join(items[:k]), join(items[k:])]

    def _face_card(self, X, Y, label, block, selectable, col, card, person, layout):
        """Face card: name, character and score as one block centred beside the portrait."""
        b = self.BOTTOM
        x, y, w, h = card
        _, _, names, roles, score = layout
        actor = person.get("actor", {})
        selectable("person", 0, col, x, y, w, h, actor.get("id"), actor.get("name", ""), fill=b["card"],
                   focus_fill=b["card_focus"])
        tx, tw = x + 12, w - 24
        if self.settings.get("show_portrait") and person.get("portrait"):
            self._portrait(X, Y, block, x + w - 60, y + (h - 72) // 2, 48, 72, person.get("portrait"),
                           dim=person.get("accepted") is False)
            tw -= 56
        height = self._block_height(names, self.F_LINE, roles, 26, score, 26, self.F_GAPS)
        self._draw_block(label, block, tx, y + (h - height) // 2, tw, names, "font25_title", self.F_LINE,
                         roles, 26, score, 26, gaps=self.F_GAPS)

    # -- all cast view ---------------------------------------------------
    # -- all cast view: design C1 (sol), 12 per page in a 6 x 2 grid ---------
    A_TOP, A_TILE_W, A_TILE_H, A_COL, A_ROW, A_GRID_Y = 484, 276, 240, 300, 252, 580
    A_NAME = ("font30_title", "font25_title", "font12", "font10")  # bold first; regular only for a giant word
    A_ROLE = ("font12", "font10")

    def _two_line_fit(self, options, width, fonts):
        """(font, lines) of the first option that fits on one or two lines, largest font first;
        never cut: the last resort is the shortest option wrapped by fit_text."""
        for text in options:
            for font in fonts:
                lines = self._lines(text, width, font)
                if len(lines) <= 2:
                    return font, lines
        for text in options:  # three short lines of the smallest font, word by word
            lines = self._wrap(text, width, fonts[-1])
            if len(lines) <= 3:
                return fonts[-1], lines
        return fonts[-1], self._wrap(options[-1], width, fonts[-1])

    def _wrap(self, text, width, font):
        """Greedy word wrap; a single word wider than `width` keeps a line of its own."""
        lines = []
        for word in text.split():
            if lines and self._text_width(lines[-1] + " " + word, font) <= width:
                lines[-1] += " " + word
            else:
                lines.append(word)
        return lines or [text]

    def _cast_role_options(self, person):
        roles = [role for role in person.get("roles", []) if role]
        if not roles:
            return ["\u2014"]
        options = [" / ".join(roles)]
        if len(roles) > 1:
            options.append("{} +{}".format(roles[0], len(roles) - 1))
        parts = [part.strip() for part in roles[0].split(" / ") if part.strip()]
        if len(parts) > 1:
            options.append("{} +{}".format(parts[0], len(roles) - 1 + len(parts) - 1))
        return options

    def _draw_cast(self, page, focus):
        b = self.BOTTOM
        X, Y, label, block, photo, selectable, finish = self._helpers(0, self.B_FRAME, b["focus"])
        top = self.A_TOP
        block(0, top, 1920, 1080 - top, self._backdrop_colour())
        cast = self.cast or []
        pages = max(1, (len(cast) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        self.cast_page = page
        label(72, top + 12, 108, 36, "X-RAY", "font30_title", b["primary"], exact=True)
        block(184, top + 12, 128, 36, b["crew"])  # not a button here: a label of where you are
        label(184, top + 12, 128, 36, "All cast", self.B_SCORE, b["primary"], self.CENTER, exact=True)
        hint = self._hint()
        if pages > 1:
            hint = "Left/Right: more \u00b7 " + hint
        label(330, top + 12, 1518, 36, hint, self.B_SMALL, b["secondary"], self.RIGHT)
        block(72, top + 56, 1776, 1, b["rule"])
        if not cast:
            label(72, top + 80, 1776, 36, "Cast unavailable for this title", self.B_SCORE, b["secondary"])
            self.selected = 0
            return
        first = page * self.PAGE_SIZE
        shown = cast[first:first + self.PAGE_SIZE]
        label(72, top + 62, 600, 30, "Billing order", "font25_title", b["primary"])
        label(1248, top + 62, 600, 30, "Page {} of {} \u00b7 {}\u2013{} of {}".format(
            page + 1, pages, first + 1, first + len(shown), len(cast)), self.B_SCORE, b["secondary"], self.RIGHT)
        column = self.A_TILE_W - 24
        for i, person in enumerate(shown):
            row, col = divmod(i, 6)
            x, y = 72 + self.A_COL * col, self.A_GRID_Y + self.A_ROW * row
            selectable("person", row, col, x, y, self.A_TILE_W, self.A_TILE_H, person.get("id"),
                       person.get("name", ""), fill=b["card"], focus_fill=b["card_focus"])
            self._portrait(X, Y, block, x + 110, y + 8, 56, 84, person.get("image"))
            if self._recording is not None:
                continue
            fit = column - 24  # bold text renders wider than measured: wrap before Kodi cuts it
            font, names = self._two_line_fit([person.get("name", "")], fit, self.A_NAME)
            step = 36 if len(names) <= 2 else 24
            band = y + 96 + max(0, (72 - step * len(names)) // 2)
            for k, line in enumerate(names[:3]):
                label(x + 12, band + step * k, column, step, line, font, b["primary"], self.CENTER, exact=True)
            font, roles = self._two_line_fit(self._cast_role_options(person), fit, self.A_ROLE)
            step = 32 if len(roles) <= 2 else 22  # three lines only in the smallest font
            band = y + 170 + max(0, (66 - step * len(roles)) // 2)
            for k, line in enumerate(roles[:3]):
                label(x + 12, band + step * k, column, step, line, font, b["secondary"], self.CENTER, exact=True)
        finish(min(focus, len(shown) - 1))

    def _show_view(self, view, focus=0, page=0):
        self._clear()
        self.view = view
        if view == "cast":
            self._draw_cast(page, focus)
            self._commit()
        else:
            self._draw_strip(focus)

    def _open_cast(self):
        if self.cast is None and self.cast_loader:
            try:
                self.cast = self.cast_loader() or []
            except Exception as exc:  # backend down: show "Cast unavailable"
                xbmc.log("Kodi X-Ray: cast list failed: {}".format(exc), xbmc.LOGWARNING)
                self.cast = []
        self._show_view("cast", 0, 0)

    # Kodi action ids (xbmcgui.ACTION_*), kept numeric for older Python APIs.
    ACTION_LEFT, ACTION_RIGHT, ACTION_UP, ACTION_DOWN, ACTION_SELECT = 1, 2, 3, 4, 7
    ACTION_BACK = (10, 92)
    ACTION_PLAY_PAUSE = (12, 68, 79, 229)
    ACTION_STOP = 13
    # The panel owns the keys while it is up, so each function takes keys every
    # remote/keyboard has: Menu or Fast-forward (C, F), Info or Rewind (I, R).
    ACTION_STYLE = (117,)  # ContextMenu (remote Menu, keyboard C); Kodi leaves it to the dialog
    STYLES = ("bottom", "faces")
    ACTION_SCORE = ()  # Info/FF/RW are also handled by Kodi itself: score uses the header button
    SCORES = ("percentage", "statistics", "hidden")

    def _cycle_score(self):
        """Percentage, statistics or no score, right away; remembered for next time."""
        order = list(self.SCORES)
        current = self.settings.get("match_score", "percentage")
        score = order[(order.index(current) + 1) % len(order) if current in order else 0]
        self.settings["match_score"] = score
        try:
            xbmcaddon.Addon().setSetting("match_score", score)
        except RuntimeError:
            pass
        focus = self.selected
        self._clear()
        self._draw_strip(focus=focus)

    def _cycle_style(self, focus=None):
        """Next panel style right away; remembered in the settings for next time."""
        order = list(self.STYLES)
        current = self.style if self.style in order else "bottom"
        index = order.index(current)
        for step in range(1, len(order) + 1):
            style = order[(index + step) % len(order)]
            if style != "faces" or self._face_cards is not None:
                break
        self.settings["panel_style"] = style
        try:
            xbmcaddon.Addon().setSetting("panel_style", style)
        except RuntimeError:
            pass
        self.style = style
        self._pages = {"cast": 0, "crew": 0}
        self._clear()
        self._draw_strip(focus=focus)

    def _select(self, index):
        if not self.selectables:
            return
        index = max(0, min(index, len(self.selectables) - 1))
        previous = self.selectables[self.selected] if self.selected < len(self.selectables) else None
        entry = self.selectables[index]
        if previous is not None:
            previous["base"].setColorDiffuse(previous.get("fill") or self.PANEL["card"])
        entry["base"].setColorDiffuse(entry.get("focus_fill") or self.PANEL["card_focus"])
        # A face card's edge on the face frame takes the card's fill: one outline there, not two.
        joined = self.JOINED_EDGE.get(entry.get("attach"))
        for i, (control, (x, y, w, h)) in enumerate(zip(self.frame, self._frame_geometry(entry))):
            control.setPosition(x, y)
            control.setWidth(max(1, w))
            control.setHeight(max(1, h))
            control.setColorDiffuse(entry.get("focus_fill") if i == joined and entry.get("focus_fill")
                                    else getattr(self, "_frame_color", None) or self.PANEL["focus"])
        self.selected = index

    # card side of the face -> the focus frame edge (top, bottom, left, right) that lies on the frame
    JOINED_EDGE = {"right": 2, "left": 3, "below": 0, "above": 1}

    def _move(self, d_col, d_row):
        if not self.selectables:
            return
        current = self.selectables[self.selected]
        if self.view == "strip" and current.get("section") and d_col:
            if self._section_move(current, d_col):
                return
        if d_col:
            target = [i for i, e in enumerate(self.selectables)
                      if e["row"] == current["row"] and e["col"] == current["col"] + d_col]
            if not target and self.view == "cast":
                self._turn_page(d_col, current["row"])
                return
        else:
            target = self._nearest(current, d_row)
        if target:
            self._select(target[0])

    def _nearest(self, current, direction):
        """Up/Down by what is on screen: the closest card above or below, then the closest column."""
        cx, cy = current["x"] + current["w"] / 2.0, current["y"] + current["h"] / 2.0
        best = None
        for index, entry in enumerate(self.selectables):
            ex, ey = entry["x"] + entry["w"] / 2.0, entry["y"] + entry["h"] / 2.0
            dy = (ey - cy) * direction
            if dy <= 20 or (entry["y"] - current["y"]) * direction <= 0:
                continue  # Up never lands on something whose top is lower (and Down the reverse)
            key = (round(dy / 60.0), abs(ex - cx))
            if best is None or key < best[0]:
                best = (key, index)
        return [best[1]] if best else []

    def _section_move(self, current, d_col):
        """Left/Right past a section's row end turn that section's page; focus on the entering edge.
        Without a page that way the plain move crosses to the neighbouring section."""
        name = current["section"]
        shown, page, pages = self._sections.get(name, (0, 0, 1))
        slot = current["slot"]
        if d_col > 0 and slot == shown - 1 and page + 1 < pages:
            page, first = page + 1, True
        elif d_col < 0 and slot == 0 and page > 0:
            page, first = page - 1, False
        else:
            return False
        self._pages[name] = page
        self._clear()
        self._draw_strip(None)
        target = 0 if first else self._sections[name][0] - 1
        index = next((i for i, e in enumerate(self.selectables)
                      if e.get("section") == name and e["slot"] == target), None)
        if index is not None:
            self._select(index)
        return True

    def _turn_page(self, direction, row):
        pages = max(1, (len(self.cast or []) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        page = self.cast_page + direction
        if not 0 <= page < pages:
            return
        first = page * self.PAGE_SIZE
        count = len(self.cast[first:first + self.PAGE_SIZE])
        rows = (count + 5) // 6
        row = min(row, rows - 1)
        col = 0 if direction > 0 else min(5, count - 1 - row * 6)
        self._show_view("cast", row * 6 + col, page)

    def activate(self, on_select, on_closed, cast_loader=None):
        """Take key input while the panel is up, so a row can be chosen
        straight away without pressing the X-Ray key again."""
        if self.closed or _stopping():
            return False
        self.on_select = on_select
        self.on_closed = on_closed
        self.cast_loader = cast_loader
        self.input = PanelInput(self._on_action)
        self.input.show()
        try:
            dialog_id = int(xbmcgui.getCurrentWindowDialogId())
            self.dialog_id = dialog_id if 13000 <= dialog_id < 13100 else None  # Python dialogs
        except Exception:
            self.dialog_id = None
        return True

    def _key_label(self, which, default):
        code = self.settings.get(which + "_button")
        if not code:
            return default
        from .keymap import key_name

        return key_name(int(code))[1] or default

    def _on_action(self, action_id, button_code=0):
        if self.closed or _stopping():
            return
        xbmc.log("Kodi X-Ray: panel action {} button {}".format(action_id, button_code), xbmc.LOGDEBUG)
        if button_code and self.view == "strip":
            if str(button_code) == self.settings.get("style_button"):
                self._cycle_style()
                return
            if str(button_code) == self.settings.get("score_button"):
                self._cycle_score()
                return
        if action_id == self.ACTION_LEFT:
            self._move(-1, 0)
        elif action_id == self.ACTION_RIGHT:
            self._move(1, 0)
        elif action_id == self.ACTION_UP:
            self._move(0, -1)
        elif action_id == self.ACTION_DOWN:
            self._move(0, 1)
        elif action_id == self.ACTION_SELECT:
            if not self.selectables:
                return
            entry = self.selectables[self.selected]
            if entry["kind"] == "cast":
                self._open_cast()
            elif entry["kind"] == "style":
                self._cycle_style(focus=1)
            elif entry["kind"] == "score":
                self._cycle_score()
            elif self.on_select:
                self.on_select(entry["id"], entry["name"])
        elif action_id in self.ACTION_BACK:
            if self.view == "cast":
                self._show_view("strip", 0)  # back to X-Ray, All cast focused
            else:
                self.close()
        elif action_id in self.ACTION_PLAY_PAUSE:
            self.close()
            # Kodi often handles Play itself as well; pause() toggles, so only
            # resume if playback is still paused a moment later.
            xbmc.sleep(250)
            if xbmc.getCondVisibility("Player.Paused"):
                xbmc.Player().pause()
        elif action_id in self.ACTION_SCORE:
            if self.view == "strip":
                self._cycle_score()
        elif action_id in self.ACTION_STYLE:
            if self.view == "strip":
                self._cycle_style()
        elif action_id == self.ACTION_STOP:
            self.close()
            xbmc.Player().stop()


def create_overlay(result, adapter, settings):
    window = OverlayWindow()
    window.configure(result, adapter, settings)
    return window
