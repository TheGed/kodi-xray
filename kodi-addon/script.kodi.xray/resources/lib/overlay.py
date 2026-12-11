import os

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .kodi import gui_size, view_mode
from .font_metrics import measure_text
from .layout import compute_viewport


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

    def configure(self, result, adapter, settings):
        self.result = result
        self.adapter = adapter
        self.settings = settings
        addon_path = xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo("path"))
        self.dark_texture = os.path.join(addon_path, "resources", "media", "dark.png")
        self.accent_texture = os.path.join(addon_path, "resources", "media", "accent.png")
        self.white_texture = os.path.join(addon_path, "resources", "media", "white.png")
        self._render()

    _recording = None

    def _add(self, control):
        if self._recording is not None:
            return control  # measuring pass: nothing is shown
        self.window.addControl(control)
        self.dynamic_controls.append(control)
        return control

    def show(self):
        # Controls are visible as soon as they are attached. Keeping this method
        # preserves the renderer interface without activating a focus-stealing dialog.
        return None

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.input is not None:
            try:
                self.input.close()
            except RuntimeError:
                pass
            self.input = None
        self._clear()
        on_closed, self.on_closed = self.on_closed, None
        if on_closed:
            on_closed(self)

    def _render(self):
        width, height = gui_size()
        self._size = (width, height)
        self._view_mode = view_mode()
        people = self.result.get("people", [])
        unknown = int(self.result.get("unknown_faces", 0) or 0) if self.settings.get("show_unknown") else 0
        self._people, self._unknown = people, unknown
        style = self.settings.get("panel_style", "bottom")
        if style == "faces" and not self._faces_fit(people):
            style = "compact"  # whole frame falls back, never a mix
        self.style = style
        self._compact_page = 0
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
            text = "{}%".format(int(similarity * 100))
        if possible:
            return "Possible · " + text, c["possible"]
        return text, c["brand"] if similarity >= 0.50 else c["secondary"]

    @staticmethod
    def _short(value):
        """0.42 -> ".42" (statistics stay readable in small cards)."""
        text = "{:.2f}".format(value)
        return text[1:] if text.startswith("0.") else text.replace("-0.", "-.")

    def _face_rect(self, person):
        """Face box in GUI pixels, or None when it can't be mapped."""
        box = person.get("bbox")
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

    # Bottom-strip spec (1920x1080 GUI units), designed with a UI/UX pass
    # (OpenCode gpt-6.2-sol): "On screen" and "Crew" card rows, an "All cast"
    # button in the header that opens a paged 6x2 grid of the whole cast.
    PANEL = {
        "edge": "6614242E", "fade": "B314242E", "body": "E614242E",
        "card": "FF203540", "card_focus": "FF284A55", "focus": "FF8FE0D0",
        "brand": "FF8FE0D0", "primary": "FFF0F0F0", "secondary": "FFC8D0D5",
        "rule": "FF3A5362", "tile": "FF344E5B", "silhouette": "FFA0AFB6",
        "possible": "FFFFD08A",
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
    def _helpers(self, shift):
        width, height = self._size
        sx, sy = width / 1920.0, height / 1080.0
        c = self.PANEL

        def X(value):
            return int(round(value * sx))

        def Y(value):
            return int(round((value + shift) * sy))

        def H(value):  # sizes scale but never shift
            return int(round(value * sy))

        def label(x, y, w, h, text, font, color, align=0, exact=False):
            # Never an ellipsis: step down to a smaller font when the text is too wide
            # (texts drawn by _name already share a size that fits).
            chain = () if exact else self.SHRINK.get(font, ())
            for smaller in chain:
                if self._text_width(text, font) <= w:
                    break
                font = smaller
            self._add(xbmcgui.ControlLabel(X(x), Y(y), X(w), H(h), text, font=font,
                                           textColor=color, alignment=align | 0x00000004))

        def block(x, y, w, h, color):
            return self._add(xbmcgui.ControlImage(X(x), Y(y), max(1, X(w)), max(1, H(h)),
                                                  self.white_texture, colorDiffuse=color))

        def photo(x, y, w, h, source, dim=False):
            if source and self.settings.get("show_portrait"):
                self._add(xbmcgui.ControlImage(X(x), Y(y), X(w), H(h), source, aspectRatio=1,
                                               colorDiffuse="B3FFFFFF" if dim else "FFFFFFFF"))
                return
            block(x, y, w, h, c["tile"])
            cx = x + w // 2
            block(cx - 9, y + 20 * h // 102, 18, 18 * h // 102, c["silhouette"])
            block(cx - 17, y + 43 * h // 102, 34, 24 * h // 102, c["silhouette"])

        def selectable(kind, row, col, x, y, w, h, person_id=None, name=None):
            base = block(x, y, w, h, c["card"])
            self.selectables.append({"kind": kind, "row": row, "col": col, "id": person_id,
                                     "name": name, "base": base, "x": x, "y": y, "w": w, "h": h})

        def finish(focus_index):
            if self._recording is not None:
                return
            # One focus frame, moved between targets (per-target hidden frames
            # flashed for a frame when they were added).
            self.frame = [block(0, 0, 4, 4, c["focus"]) for _ in range(4)]
            self._frame_geometry = lambda e: [
                (X(e["x"]), Y(e["y"]), X(e["w"]), Y(4) - Y(0)),
                (X(e["x"]), Y(e["y"] + e["h"] - 4), X(e["w"]), Y(4) - Y(0)),
                (X(e["x"]), Y(e["y"]), X(4), Y(e["h"]) - Y(0)),
                (X(e["x"] + e["w"] - 4), Y(e["y"]), X(4), Y(e["h"]) - Y(0)),
            ]
            self.selected = 0
            self._select(focus_index)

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

    def _backdrop(self, block, body_h):
        c = self.PANEL
        block(0, 540, 1920, 8, c["edge"])
        block(0, 548, 1920, 12, c["fade"])
        block(0, 560, 1920, body_h, c["body"])

    # -- strip view ------------------------------------------------------
    OPEN_LABELS = {"library": "OK: your films", "pov": "OK: open in POV", "fen": "OK: open in Fen",
                   "umbrella": "OK: open in Umbrella",
                   "tmdbhelper": "OK: open in TMDb Helper", "none": None}

    def _hint(self, *parts):
        """Short key hint: what OK does, Back, the style key (and paging when there is more)."""
        opener = self.OPEN_LABELS.get(self.settings.get("person_page", "library"), "OK: open")
        items = list(parts)
        if opener:
            items.insert(0, opener)
        items.append("Back: close")
        if self.view == "strip":
            items.append("{}: style".format(self._key_label("style", "Menu")))
        return " \u00b7 ".join(items)

    def _draw_strip(self, focus):
        """Two passes: the first only collects texts so every text type gets one font size
        (all names alike, all roles alike, all buttons alike), the second draws."""
        self._recording, self._group_font = {}, {}
        self._draw_style(focus)
        for group, entries in self._recording.items():
            self._group_font[group] = self._uniform(entries)
        self._recording = None
        self.selectables, self.frame = [], []  # the measuring pass registered them too
        self._draw_style(focus)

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
        if self.style == "compact":
            self._draw_compact(focus)
        elif self.style == "faces":
            self._draw_faces(focus)
        else:
            self._draw_bottom(focus)
        if self.settings.get("face_outlines"):
            self._draw_outlines()

    HEAD = 3  # header buttons come first among the selectables: All cast, Style, Score
    STYLE_NAMES = {"bottom": "Bottom", "compact": "Compact", "faces": "Faces"}
    SCORE_NAMES = {"percentage": "Percent", "statistics": "Stats", "hidden": "Hidden"}

    def _header(self, label, selectable, block, y, hint_parts=()):
        """X-RAY, then buttons any remote reaches with arrows + OK: All cast, Style, Score."""
        c = self.PANEL
        label(72, y + 6, 160, 40, "X-RAY", self.F_BRAND, c["brand"], exact=True)
        buttons = (("cast", 240, 192, "All cast"),
                   ("style", 448, 232, "Style: " + self.STYLE_NAMES.get(self.style, "Bottom")),
                   ("score", 696, 232, "Score: " + self.SCORE_NAMES.get(
                       self.settings.get("match_score", "percentage"), "Percent")))
        for col, (kind, x, w, text) in enumerate(buttons):
            selectable(kind, -1, col, x, y + 4, w, 40)
            label(x + 8, y + 4, w - 16, 40, text, self.F_BUTTON, c["primary"], self.CENTER, exact=True)
        parts = list(hint_parts)
        while parts and self._text_width(self._hint(*parts), self.F_HINT) > 896:
            parts.pop()
        label(952, y + 8, 896, 36, self._hint(*parts), self.F_HINT, c["secondary"], self.RIGHT)
        block(72, y + 50, 1776, 2, c["rule"])

    def _score_hint(self, rows):
        if self.settings.get("match_score", "percentage") == "hidden":
            return "Possible = not confirmed" if any(p.get("accepted") is False for p in rows) else ""
        parts = ["Similarity, not probability"]
        if any(p.get("accepted") is False for p in rows):
            parts.append("Possible = not confirmed")
        return " \u00b7 ".join(parts)

    def _name(self, label, x, y, w, h, text, fonts, color, align=None, group=None, max_lines=2):
        """Whole text, never cut: one or two lines in the font its group shares."""
        align = self.CENTER if align is None else align
        group = group or fonts
        if self._recording is not None:
            self._recording.setdefault(group, []).append((text, w, fonts, max_lines))
        font = self._group_font.get(group) if self._group_font else None
        if font is None:
            font, lines = self.fit_text(text, w, fonts)
        else:
            lines = self._lines(text, w, font)[:2]
        if len(lines) == 1 or not lines[1]:
            label(x, y, w, h, text, font, color, align, exact=True)
        else:
            half = h // 2
            label(x, y, w, half, lines[0], font, color, align, exact=True)
            label(x, y + half, w, h - half, lines[1], font, color, align, exact=True)

    def _roles(self, person):
        if not self.settings.get("show_character", True):
            return ""
        return " / ".join(person.get("roles", []))

    # -- layout constants (1920x1080 units, sol UI pass 2) ------------------
    CARD_W, GAP, SPLIT = 336, 20, 36   # five cards a row; wider gap + rule between On screen and Crew
    PER_ROW = 5
    # One font per text type, in every style.
    F_BRAND, F_SECTION, F_BUTTON, F_HINT = "font30_title", "font25_title", "font12", "font10"
    NAME = ("font27", "font12")        # second size only if a name fits nowhere in two lines
    ROLE = ("font12", "font10")
    F_SCORE = "font10"

    def _row_x(self, count_first, count_second):
        """x of every card in a row of two groups, plus the x of the rule between them."""
        xs, x = [], 72
        for i in range(count_first + count_second):
            if i == count_first and count_first:
                rule = x - self.GAP + self.SPLIT / 2.0 - 1
                x += self.SPLIT - self.GAP
            xs.append(x)
            x += self.CARD_W + self.GAP
        rule = None if not (count_first and count_second) else 72 + count_first * (self.CARD_W + self.GAP) \
            - self.GAP + self.SPLIT // 2 - 1
        return xs, rule

    # -- bottom panel ----------------------------------------------------
    BIG_H = 206

    def _draw_bottom(self, focus):
        c = self.PANEL
        people, unknown = self._people, self._unknown
        crew = self.merged_crew(self.result.get("crew"))[:self.PER_ROW]
        rows = people[:self.PER_ROW]
        one_row = bool(rows) and len(rows) + len(crew) <= self.PER_ROW
        two_rows = bool(rows) and bool(crew) and not one_row
        shift = 0 if two_rows else 196
        X, Y, label, block, photo, selectable, finish = self._helpers(shift)
        self._backdrop(block, 520 - shift)
        self._header(label, selectable, block, 560)
        if one_row and crew:
            xs, rule = self._row_x(len(rows), len(crew))
        else:
            xs, rule = self._row_x(len(rows), 0)
        label(72, 618, 220, 32, "On screen", self.F_SECTION, c["primary"], exact=True)
        notes = [part for part in (self._score_hint(rows) if rows else "").split(" \u00b7 ") if part]
        if unknown:
            notes.append("+1 unrecognised" if unknown == 1 else "+{} unrecognised".format(unknown))
        end = (xs[len(rows)] - self.SPLIT) if one_row and crew else 1848
        room = end - 16 - 296
        while notes and self._text_width(" \u00b7 ".join(notes), self.F_HINT) > room:
            notes.pop(0)
        if notes:
            label(296, 620, room, 30, " \u00b7 ".join(notes), self.F_HINT, c["secondary"], exact=True)
        if not rows:
            label(72, 700, 900, 40, "No one recognised in this frame", self.F_BUTTON, c["secondary"])
        for col, person in enumerate(rows):
            self._big_card(label, photo, selectable, 0, col, xs[col], 656, person)
        if crew and one_row:
            label(xs[len(rows)], 618, 220, 32, "Crew", self.F_SECTION, c["primary"], exact=True)
            block(rule, 618, 2, 656 + self.BIG_H - 618, c["rule"])
            for offset, member in enumerate(crew):
                self._big_card(label, photo, selectable, 0, len(rows) + offset, xs[len(rows) + offset], 656,
                               member, crew=True)
        elif crew:
            block(72, 874, 1776, 2, c["rule"])
            label(72, 882, 220, 32, "Crew", self.F_SECTION, c["primary"], exact=True)
            cx, _ = self._row_x(len(crew), 0)
            for col, member in enumerate(crew):
                y = 918 if rows else 656
                self._card(label, photo, selectable, "person", 1 if rows else 0, col, cx[col], y, self.CARD_W,
                           member, crew=True, height=self.CREW_H)
        if focus is None:
            focus = self.HEAD if rows or crew else 0
        finish(focus)

    def _big_card(self, label, photo, selectable, row, col, x, y, item, crew=False):
        """Bottom-panel card: portrait centred, score top-right, then name and role on their own lines."""
        c = self.PANEL
        w = self.CARD_W
        if crew:
            person_id, name, image = item.get("id"), item["name"], item.get("image")
            sub, text, colour, possible = " & ".join(item["jobs"]), "", c["secondary"], False
        else:
            actor = item.get("actor", {})
            person_id, name, image = actor.get("id"), actor.get("name", ""), item.get("portrait")
            sub = self._roles(item)
            text, colour = self.score(item)
            possible = item.get("accepted") is False
        selectable("person", row, col, x, y, w, self.BIG_H, person_id, name)
        photo(x + (w - 60) // 2, y + 8, 60, 90, image, dim=possible)
        if possible:
            label(x + 10, y + 8, 120, 26, "Possible", self.F_SCORE, c["possible"], exact=True)
            text = text.replace("Possible \u00b7 ", "").replace("Possible", "")
        for line, part in enumerate(text.split(" \u00b7 ") if text else []):
            label(x + w - 122, y + 8 + 26 * line, 112, 26, part, self.F_SCORE, colour, self.RIGHT, exact=True)
        self._name(label, x + 12, y + 102, w - 24, 64, name, self.NAME, c["primary"], group="name")
        if sub:
            self._name(label, x + 12, y + 168, w - 24, 32, sub, self.ROLE, c["secondary"], group="role",
                       max_lines=1)

    # -- compact cards (strip, next to faces, bottom-panel crew row) ------
    CARD_H = 140
    CREW_H = 140

    def _card(self, label, photo, selectable, kind, row, col, x, y, w, item, crew=False, height=None):
        """Small portrait left; name (one or two lines), role or job, then the score: separate bands."""
        c = self.PANEL
        h = height or self.CARD_H
        if crew:
            person_id, name, image = item.get("id"), item["name"], item.get("image")
            sub, score, colour, possible = " & ".join(item["jobs"]), "", c["secondary"], False
        else:
            actor = item.get("actor", {})
            person_id, name, image = actor.get("id"), actor.get("name", ""), item.get("portrait")
            sub = self._roles(item)
            score, colour = self.score(item)
            possible = item.get("accepted") is False
        selectable(kind, row, col, x, y, w, h, person_id, name)
        text_x, text_w = x + 12, w - 24
        if self.settings.get("show_portrait") and image:
            photo(x + 10, y + 12, 64, 96, image, dim=possible)
            text_x, text_w = x + 86, w - 98
        self._name(label, text_x, y + 6, text_w, 64, name, self.NAME, c["primary"], align=0, group="card-name")
        if sub:
            self._name(label, text_x, y + 72, text_w, 30, sub, self.ROLE, c["secondary"], align=0,
                       group="card-sub", max_lines=1)
        if score:
            # Amber already says "possible"; the gap goes last when even that is too wide.
            for option in (score, score.replace("Possible · ", ""), score.split(" · gap")[0]):
                if self._text_width(option, self.F_SCORE) <= text_w:
                    break
            label(text_x, y + 104, text_w, 28, option, self.F_SCORE, colour, exact=True)

    def _items(self):
        people = self._people[:self.PER_ROW * 2]
        crew = self.merged_crew(self.result.get("crew"))
        return people, crew

    def _draw_compact(self, focus):
        """One dock above the subtitle lane: On screen then Crew, a rule between; pages of five."""
        c = self.PANEL
        people, crew = self._items()
        entries = [("person", p) for p in people] + [("crew", m) for m in crew]
        size = self.PER_ROW
        page = getattr(self, "_compact_page", 0)
        pages = max(1, (len(entries) + size - 1) // size)
        page = max(0, min(page, pages - 1))
        self._compact_page, self._compact_entries = page, entries
        X, Y, label, block, photo, selectable, finish = self._helpers(0)
        top = 684
        block(0, top - 8, 1920, 8, c["edge"])
        block(0, top, 1920, 1080 - 120 - top, c["body"])
        self._header(label, selectable, block, top, ("\u2190\u2192 more",) if pages > 1 else ())
        shown = entries[page * size:(page + 1) * size]
        cast_n = sum(1 for kind, _ in shown if kind == "person")
        xs, rule = self._row_x(cast_n, len(shown) - cast_n)
        if cast_n:
            label(72, top + 58, 220, 30, "On screen", self.F_SECTION, c["primary"], exact=True)
        if len(shown) > cast_n:
            label(xs[cast_n], top + 58, 220, 30, "Crew", self.F_SECTION, c["primary"], exact=True)
        if rule is not None:
            block(rule, top + 58, 2, 32 + 4 + self.CARD_H, c["rule"])
        status = []
        if pages > 1:
            status.append("{}/{}".format(page + 1, pages))
        if self._unknown:
            status.append("+1 unrecognised" if self._unknown == 1 else "+{} unrecognised".format(self._unknown))
        if status:
            label(1248, top + 60, 600, 28, " \u00b7 ".join(status), self.F_HINT, c["secondary"], self.RIGHT)
        if not entries:
            label(72, top + 100, 900, 40, "No one recognised in this frame", self.F_BUTTON, c["secondary"])
        for col, (kind, item) in enumerate(shown):
            self._card(label, photo, selectable, "person", 0, col, xs[col], top + 94, self.CARD_W, item,
                       crew=kind == "crew")
        if focus is None:
            focus = self.HEAD if shown else 0
        finish(focus)

    # -- next to faces -----------------------------------------------------
    MAX_FACE_CARDS = 3
    FACE_W = 376

    def _faces_fit(self, people):
        rects = [self._face_rect(p) for p in people]
        if not (0 < len(people) <= self.MAX_FACE_CARDS and all(rects)):
            return False
        return self._face_layout(people) is not None

    def _dock_top(self):
        return 1080 - 58 - (self.CARD_H + 24 if self.merged_crew(self.result.get("crew")) else 0)

    def _face_layout(self, people):
        """Card spot per face, or None: a card never covers any face, another card or the dock."""
        width, height = self._size
        sx, sy = width / 1920.0, height / 1080.0
        faces = []
        for person in people:
            fx, fy, fw, fh = self._face_rect(person)
            faces.append((fx / sx, fy / sy, fw / sx, fh / sy))
        pad = 12
        guards = [(x - pad, y - pad, w + 2 * pad, h + 2 * pad) for x, y, w, h in faces]
        bottom = self._dock_top() - 16
        cw, ch, gap = self.FACE_W, self.CARD_H, 24

        def clear(r, taken):
            x, y, w, h = r
            if x < 48 or y < 48 or x + w > 1872 or y + h > bottom:
                return False
            for gx, gy, gw, gh in guards + taken:
                if x < gx + gw and gx < x + w and y < gy + gh and gy < y + h:
                    return False
            return True

        spots, taken = [], []
        for fx, fy, fw, fh in faces:
            mid_y, mid_x = fy + fh / 2 - ch / 2, fx + fw / 2 - cw / 2
            options = []
            for side in ("right", "left"):
                x = fx + fw + pad + gap if side == "right" else fx - pad - gap - cw
                for dy in (0, -40, 40, -80, 80):
                    options.append((side, (x, mid_y + dy, cw, ch)))
            for side, y in (("above", fy - pad - gap - ch), ("below", fy + fh + pad + gap)):
                for dx in (0, -80, 80):
                    options.append((side, (mid_x + dx, y, cw, ch)))
            spot = next(((side, r) for side, r in options if clear(r, taken)), None)
            if spot is None:
                return None
            spots.append(spot)
            taken.append(spot[1])
        return list(zip(faces, spots))

    def _draw_faces(self, focus):
        """Cards beside their faces, never on one; crew and the buttons in a dock below."""
        c = self.PANEL
        people = sorted(self._people, key=lambda p: self._face_rect(p)[0])
        crew = self.merged_crew(self.result.get("crew"))[:self.PER_ROW]
        X, Y, label, block, photo, selectable, finish = self._helpers(0)
        dock_top = self._dock_top()
        block(0, dock_top - 8, 1920, 8, c["edge"])
        block(0, dock_top, 1920, 1080 - dock_top, c["body"])
        self._header(label, selectable, block, dock_top)
        xs, _ = self._row_x(len(crew), 0)
        for col, member in enumerate(crew):
            self._card(label, photo, selectable, "person", 1, col, xs[col], dock_top + 58, self.CARD_W, member,
                       crew=True)
        for col, ((fx, fy, fw, fh), (side, (x, y, w, h))) in enumerate(self._face_layout(people) or []):
            x, y = int(x), int(y)
            if side in ("right", "left"):
                line_y = int(min(max(fy + fh / 2, y + 12), y + h - 12))
                x0, x1 = (fx + fw, x) if side == "right" else (x + w, fx)
                block(int(x0), line_y - 1, max(1, int(x1 - x0)), 3, c["focus"])
            else:
                line_x = int(min(max(fx + fw / 2, x + 12), x + w - 12))
                y0, y1 = (y + h, fy) if side == "above" else (fy + fh, y)
                block(line_x - 1, int(y0), 3, max(1, int(y1 - y0)), c["focus"])
            self._card(label, photo, selectable, "person", 0, col, x, y, w, people[col])
        if focus is None:
            focus = self.HEAD + len(crew) if people else 0
        finish(focus)

    def _draw_outlines(self):
        """Thin corner marks on matched faces: mint when accepted, amber when possible. No text."""
        for person in self._people:
            rect = self._face_rect(person)
            if not rect:
                continue
            x, y, w, h = (int(v) for v in rect)
            color = "CC8FE0D0" if person.get("accepted") is not False else "CCFFD08A"
            arm, t = max(8, min(w, h) // 4), 3
            for rx, ry, rw, rh in ((x, y, arm, t), (x, y, t, arm), (x + w - arm, y, arm, t), (x + w - t, y, t, arm),
                                   (x, y + h - t, arm, t), (x, y + h - arm, t, arm),
                                   (x + w - arm, y + h - t, arm, t), (x + w - t, y + h - arm, t, arm)):
                self._add(xbmcgui.ControlImage(rx, ry, rw, rh, self.white_texture, colorDiffuse=color))

    # -- all cast view ---------------------------------------------------
    def _draw_cast(self, page, focus):
        c = self.PANEL
        X, Y, label, block, photo, selectable, finish = self._helpers(0)
        self._backdrop(block, 520)
        cast = self.cast or []
        pages = max(1, (len(cast) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        self.cast_page = page
        label(72, 568, 920, 32, "ALL CAST", "font25_title", c["brand"])
        hint = self._hint("Back: X-Ray")
        if pages > 1:
            hint = "Left/Right: more \u00b7 " + hint
        label(1112, 568, 736, 32, hint, "font12", c["secondary"], self.RIGHT)
        block(72, 604, 1776, 2, c["rule"])
        if not cast:
            label(72, 644, 1776, 30, "Cast unavailable", "font14", c["secondary"])
            self.selected = 0
            return
        first = page * self.PAGE_SIZE
        shown = cast[first:first + self.PAGE_SIZE]
        label(72, 610, 900, 26, "Billing order", "font12", c["secondary"])
        label(1296, 610, 552, 26, "Page {} of {} \u00b7 {}\u2013{} of {}".format(
            page + 1, pages, first + 1, first + len(shown), len(cast)), "font12", c["secondary"], self.RIGHT)
        for i, person in enumerate(shown):
            row, col = divmod(i, 6)
            x, y = 72 + 300 * col, 644 + 200 * row
            selectable("person", row, col, x, y, 276, 184, person.get("id"), person.get("name", ""))
            photo(x + 104, y + 10, 68, 102, person.get("image"))
            label(x + 12, y + 118, 252, 34, person.get("name", ""), "font30_title", c["primary"], self.CENTER)
            roles = " / ".join(person.get("roles", [])) or "\u2014"
            label(x + 12, y + 152, 252, 24, roles, "font12", c["secondary"], self.CENTER)
        finish(min(focus, len(shown) - 1))

    def _show_view(self, view, focus=0, page=0):
        self._clear()
        self.view = view
        if view == "cast":
            self._draw_cast(page, focus)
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
    STYLES = ("bottom", "compact", "faces")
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
            if style != "faces" or self._faces_fit(self._people):
                break
        self.settings["panel_style"] = style
        try:
            xbmcaddon.Addon().setSetting("panel_style", style)
        except RuntimeError:
            pass
        self.style, self._compact_page = style, 0
        self._clear()
        self._draw_strip(focus=focus)

    def _select(self, index):
        if not self.selectables:
            return
        index = max(0, min(index, len(self.selectables) - 1))
        previous = self.selectables[self.selected] if self.selected < len(self.selectables) else None
        entry = self.selectables[index]
        if previous is not None:
            previous["base"].setColorDiffuse(self.PANEL["card"])
        entry["base"].setColorDiffuse(self.PANEL["card_focus"])
        for control, (x, y, w, h) in zip(self.frame, self._frame_geometry(entry)):
            control.setPosition(x, y)
            control.setWidth(max(1, w))
            control.setHeight(max(1, h))
        self.selected = index

    def _move(self, d_col, d_row):
        if not self.selectables:
            return
        current = self.selectables[self.selected]
        if self.view == "strip" and self.style == "compact" and current["kind"] == "person":
            if self._compact_move(current, d_col, d_row):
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
            if dy <= 20:
                continue
            key = (round(dy / 60.0), abs(ex - cx))
            if best is None or key < best[0]:
                best = (key, index)
        return [best[1]] if best else []

    def _compact_move(self, current, d_col, d_row):
        """Compact strip: Left/Right page past the row ends; Up/Down follow the screen."""
        if not d_col:
            return False
        entries, page, size = self._compact_entries, self._compact_page, self.PER_ROW
        target = page * size + current["col"] + d_col
        if current["col"] + d_col in (-1, size) and 0 <= target < len(entries):
            self._clear()
            self._compact_page = target // size
            self._draw_strip(target % size + self.HEAD)
            return True
        return False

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
        self.on_select = on_select
        self.on_closed = on_closed
        self.cast_loader = cast_loader
        self.input = PanelInput(self._on_action)
        self.input.show()
        return True

    def _key_label(self, which, default):
        code = self.settings.get(which + "_button")
        if not code:
            return default
        from .keymap import key_name

        return key_name(int(code))[1] or default

    def _on_action(self, action_id, button_code=0):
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
