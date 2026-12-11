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

    def _add(self, control):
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
            width = len(text) * size * 0.56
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
            text = "sim {:.2f} · gap {:.2f}".format(similarity, person.get("top2_margin", 0) or 0)
        else:
            # Similarity floored, so a rejected face never shows the threshold value.
            text = "{}%".format(int(similarity * 100))
        if possible:
            return "Possible · " + text, c["possible"]
        return text, c["brand"] if similarity >= 0.50 else c["secondary"]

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

        def label(x, y, w, h, text, font, color, align=0):
            self._add(xbmcgui.ControlLabel(X(x), Y(y), X(w), Y(h), text, font=font,
                                           textColor=color, alignment=align | 0x00000004))

        def block(x, y, w, h, color):
            return self._add(xbmcgui.ControlImage(X(x), Y(y), max(1, X(w)), max(1, Y(h)),
                                                  self.white_texture, colorDiffuse=color))

        def photo(x, y, w, h, source, dim=False):
            if source and self.settings.get("show_portrait"):
                self._add(xbmcgui.ControlImage(X(x), Y(y), X(w), Y(h), source, aspectRatio=1,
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
        """Key hint line that matches the person-page setting and the assigned X-Ray button."""
        opener = self.OPEN_LABELS.get(self.settings.get("person_page", "library"), "OK: open")
        items = [part for part in parts if part == "Arrows"]
        if opener:
            items.append(opener)
        items += [part for part in parts if part != "Arrows"]
        if self.view == "strip":
            items += ["{}: style".format(self._key_label("style", "Menu/FF")),
                      "{}: score".format(self._key_label("score", "Info/RW"))]
        items.append("{}: play".format(self.settings.get("key_name") or "Play"))
        return " · ".join(items)

    def _draw_strip(self, focus):
        if self.style == "compact":
            self._draw_compact(focus)
        elif self.style == "faces":
            self._draw_faces(focus)
        else:
            self._draw_bottom(focus)
        if self.settings.get("face_outlines"):
            self._draw_outlines()

    def _header(self, label, selectable, block, y, hint_parts):
        c = self.PANEL
        label(72, y + 8, 160, 32, "X-RAY", "font25_title", c["brand"])
        selectable("button", -1, 0, 240, y + 4, 192, 36)
        label(248, y + 4, 176, 36, "All cast", "font14", c["primary"], self.CENTER)
        hint = self._hint(*hint_parts)
        font, _ = self.fit_text(hint, 1392, ("font12", "font10"))
        label(456, y + 8, 1392, 32, hint, font, c["secondary"], self.RIGHT)
        block(72, y + 44, 1776, 2, c["rule"])

    def _score_hint(self, rows):
        if self.settings.get("match_score", "percentage") == "hidden":
            return "Possible = not confirmed" if any(p.get("accepted") is False for p in rows) else ""
        parts = ["Similarity, not probability"]
        if any(p.get("accepted") is False for p in rows):
            parts.append("Possible = not confirmed")
        return " \u00b7 ".join(parts)

    def _name(self, label, x, y, w, h, text, fonts, color, align=None):
        """Whole name: one line in the largest font that fits, else two lines."""
        align = self.CENTER if align is None else align
        font, lines = self.fit_text(text, w, fonts)
        if len(lines) == 1:
            label(x, y, w, h, text, font, color, align)
        else:
            half = h // 2
            label(x, y, w, half, lines[0], font, color, align)
            label(x, y + half, w, h - half, lines[1], font, color, align)

    def _roles(self, person):
        if not self.settings.get("show_character", True):
            return ""
        return " / ".join(person.get("roles", []))

    # -- bottom panel ----------------------------------------------------
    def _draw_bottom(self, focus):
        c = self.PANEL
        people, unknown = self._people, self._unknown
        crew = self.merged_crew(self.result.get("crew"))[:5]
        shift = 0 if crew else 204
        X, Y, label, block, photo, selectable, finish = self._helpers(shift)
        self._backdrop(block, 520 - shift)
        self._header(label, selectable, block, 560, ("Arrows", "Up: All cast", "Back: close"))
        label(72, 610, 220, 32, "On screen", "font25_title", c["primary"])
        if unknown:
            text = "+1 unrecognised" if unknown == 1 else "+{} unrecognised".format(unknown)
            label(1552, 610, 296, 32, text, "font12", c["secondary"], self.RIGHT)
        rows = people[:6]
        hint = self._score_hint(rows) if rows else ""
        if hint:
            label(304, 610, 1230, 32, hint, "font12", c["secondary"])
        if not rows:
            label(72, 700, 900, 40, "No one recognised in this frame", "font13", c["secondary"])
        for col, person in enumerate(rows):
            actor = person.get("actor", {})
            name = actor.get("name", "")
            x = 72 + 300 * col
            selectable("person", 0, col, x, 644, 276, 184, actor.get("id"), name)
            possible = person.get("accepted") is False
            photo(x + 104, 652, 68, 102, person.get("portrait"), dim=possible)
            text, colour = self.score(person)
            if possible:
                label(x + 8, 652, 92, 22, "Possible", "font12", c["possible"])
                text = text.replace("Possible \u00b7 ", "").replace("Possible", "")
            if text and " \u00b7 " in text:  # statistics: two short lines beside the photo
                sim, gap = text.split(" \u00b7 ")
                label(x + 176, 652, 96, 22, sim, "font10", colour, self.RIGHT)
                label(x + 176, 676, 96, 22, gap, "font10", colour, self.RIGHT)
            elif text:
                label(x + 180, 652, 88, 22, text, "font12", colour, self.RIGHT)
            self._name(label, x + 8, 745, 260, 50, name, ("font30_title", "font25_title", "font12"), c["primary"])
            roles = self._roles(person)
            if roles:
                self._name(label, x + 8, 795, 260, 30, roles, ("font12", "font10"), c["secondary"])
        if crew:
            label(72, 838, 220, 32, "Crew", "font25_title", c["primary"])
            for col, member in enumerate(crew):
                x = 72 + 300 * col
                selectable("person", 1, col, x, 874, 276, 158, member.get("id"), member["name"])
                photo(x + 110, 881, 56, 84, member.get("image"))
                self._name(label, x + 8, 964, 260, 40, member["name"], ("font27", "font12", "font10"), c["primary"])
                label(x + 12, 1003, 252, 26, " & ".join(member["jobs"]), "font12", c["secondary"], self.CENTER)
        if focus is None:
            # First person, or the All cast button when nobody was recognised.
            focus = 1 if rows else 0
        finish(focus)

    # -- compact cards (strip and next-to-faces) ---------------------------
    def _card(self, label, photo, selectable, kind, row, col, x, y, w, item, crew=False):
        """A 98-104 px tall card: small portrait left, name, role or job, score."""
        c = self.PANEL
        h = 98 if w == 276 else 104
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
            photo(x + 8, y + 7, 56, h - 14, image, dim=possible)
            text_x, text_w = x + 72, w - 80
        self._name(label, text_x, y + 4, text_w, 48, name, ("font27", "font12", "font10"), c["primary"],
                   align=0)
        if sub:
            self._name(label, text_x, y + 52, text_w, 22, sub, ("font10",), c["secondary"], align=0)
        if score:
            label(text_x, y + h - 26, text_w, 22, score, "font10", colour)

    def _items(self):
        people = self._people[:6]
        crew = self.merged_crew(self.result.get("crew"))
        return people, crew

    def _draw_compact(self, focus):
        """One 164 px dock above the subtitle area: On screen cards, then crew; pages of six."""
        c = self.PANEL
        people, crew = self._items()
        entries = [("person", p) for p in people] + [("crew", m) for m in crew]
        page_size = 6
        page = getattr(self, "_compact_page", 0)
        pages = max(1, (len(entries) + page_size - 1) // page_size)
        page = max(0, min(page, pages - 1))
        self._compact_page, self._compact_entries = page, entries
        X, Y, label, block, photo, selectable, finish = self._helpers(0)
        block(0, 724, 1920, 8, c["edge"])
        block(0, 732, 1920, 172, c["body"])
        self._header(label, selectable, block, 732, ("Arrows", "Down: crew", "Up: All cast", "Back: close"))
        shown = entries[page * page_size:(page + 1) * page_size]
        group = "On screen" if shown and shown[0][0] == "person" else "Crew"
        status = []
        if pages > 1:
            status.append("{} · page {} of {}".format(group, page + 1, pages))
        if self._unknown:
            status.append("+1 unrecognised" if self._unknown == 1 else "+{} unrecognised".format(self._unknown))
        label(1112, 776, 736, 24, " · ".join(status), "font10", c["secondary"], self.RIGHT)
        if not entries:
            label(72, 800, 900, 40, "No one recognised in this frame", "font13", c["secondary"])
        for col, (kind, item) in enumerate(shown):
            self._card(label, photo, selectable, "person", 0, col, 72 + 300 * col, 800, 276, item,
                       crew=kind == "crew")
        if focus is None:
            focus = 1 if shown else 0
        finish(focus)

    # -- next to faces -----------------------------------------------------
    MAX_FACE_CARDS = 3

    def _faces_fit(self, people):
        rects = [self._face_rect(p) for p in people]
        return 0 < len(people) <= self.MAX_FACE_CARDS and all(rects)

    def _draw_faces(self, focus):
        """Cards beside their faces with a short connector; crew and All cast in a dock below."""
        c = self.PANEL
        width, height = self._size
        sx, sy = width / 1920.0, height / 1080.0
        people = sorted(self._people, key=lambda p: self._face_rect(p)[0])
        crew = self.merged_crew(self.result.get("crew"))[:6]
        X, Y, label, block, photo, selectable, finish = self._helpers(0)
        # Dock with All cast and crew (same look as the compact strip).
        dock_top = 856 if crew else 960
        block(0, dock_top - 8, 1920, 8, c["edge"])
        block(0, dock_top, 1920, 1080 - dock_top, c["body"])
        self._header(label, selectable, block, dock_top, ("Arrows", "Down: crew", "Up: All cast", "Back: close"))
        for col, member in enumerate(crew):
            self._card(label, photo, selectable, "person", 1, col, 72 + 300 * col, dock_top + 52, 276, member,
                       crew=True)
        placed = []
        for col, person in enumerate(people):
            fx, fy, fw, fh = self._face_rect(person)
            fx, fy, fw, fh = fx / sx, fy / sy, fw / sx, fh / sy  # back to 1920x1080 units
            cw, ch = 300, 104
            right = fx + fw + 24 + cw <= 1872
            cx = fx + fw + 24 if right else max(48, fx - 24 - cw)
            cy = min(max(64, fy + fh / 2 - ch / 2), dock_top - 24 - ch)
            for other in placed:  # push down past cards already placed in the same column band
                if abs(other[0] - cx) < cw and abs(other[1] - cy) < ch + 12:
                    cy = other[1] + ch + 12
            placed.append((cx, cy))
            line_y = min(max(fy + fh / 2, cy + 12), cy + ch - 12)
            x0, x1 = (fx + fw, cx) if right else (cx + cw, fx)
            block(int(min(x0, x1)), int(line_y) - 1, int(abs(x1 - x0)) or 1, 3, c["focus"])
            self._card(label, photo, selectable, "person", 0, col, int(cx), int(cy), cw, person)
        if focus is None:
            # Selectables: All cast button, crew cards, then the face cards.
            focus = 1 + len(crew) if people else 0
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
    ACTION_STYLE = (117, 77, 14)  # ContextMenu, FastForward, NextItem
    STYLES = ("bottom", "compact", "faces")
    ACTION_SCORE = (11, 78, 15)  # ShowInfo, Rewind, PreviousItem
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

    def _cycle_style(self):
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
        self._draw_strip(focus=None)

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
            rows = sorted({e["row"] for e in self.selectables})
            later = [r for r in rows if (r - current["row"]) * d_row > 0]
            if not later:
                return
            next_row = min(later, key=lambda r: abs(r - current["row"]))
            same_row = [(i, e) for i, e in enumerate(self.selectables) if e["row"] == next_row]
            # Same column on the other row, or its last card.
            target = [i for i, e in same_row if e["col"] == current["col"]] or [i for i, _ in same_row[-1:]]
        if target:
            self._select(target[0])

    def _compact_move(self, current, d_col, d_row):
        """Compact strip: Left/Right page past the ends, Down jumps between On screen and Crew."""
        entries, page = self._compact_entries, self._compact_page
        index = page * 6 + current["col"]
        if d_row > 0:
            kinds = [kind for kind, _ in entries]
            if kinds[index] == "person" and "crew" in kinds:
                target = kinds.index("crew")
            elif kinds[index] == "crew" and "person" in kinds:
                target = 0
            else:
                return True
        elif d_col:
            target = index + d_col
            if not 0 <= target < len(entries):
                return True
        else:
            return False  # Up: All cast, handled by the row logic
        self._clear()
        self._compact_page = target // 6
        self._draw_compact(target % 6 + 1)  # +1: the All cast button is selectable 0
        if self.settings.get("face_outlines"):
            self._draw_outlines()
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
            if entry["kind"] == "button":
                self._open_cast()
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
