import os

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .kodi import gui_size, view_mode
from .layout import LayoutEngine, Rect, compute_viewport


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
        mode = view_mode()
        requested_mode = self.settings.get("display_mode", "auto")
        nonlinear = bool(mode.get("nonlinstretch", False))
        people = self.result.get("people", [])
        unknown = self.result.get("unknown_faces", 0) if self.settings.get("show_unknown") else 0
        inline_max = self.adapter.theme["layout"]["inline_max_faces"]
        # Default is one panel with everything ("side"); "auto" and "inline"
        # keep upstream's labels next to faces.
        use_side = requested_mode == "side" or nonlinear or len(people) > inline_max or bool(unknown)
        if requested_mode == "inline" and not nonlinear:
            use_side = False
        if use_side:
            self._render_side_panel(people, unknown, width, height)
            if self.settings.get("debug"):
                self._render_face_boxes(people, width, height)
            return
        self._render_crew(width, height)
        frame = self.result.get("frame", {"width": 1920, "height": 1080})
        if self.result.get("source") == "screen":
            # A screenshot already is the whole screen: bars, zoom and shifts are
            # baked in, so face boxes map straight onto the GUI.
            viewport = Rect(0.0, 0.0, float(width), float(height))
        else:
            viewport = compute_viewport(frame["width"], frame["height"], width, height, mode)
        placements = LayoutEngine().place(people, viewport, self.adapter, width, height)
        for placement in placements:
            self._render_inline(placement, width, height)
        if self.settings.get("debug"):
            self._render_debug(placements, width, height)

    def _render_inline(self, placement, gui_width, gui_height):
        theme = self.adapter.theme["label"]
        rect = placement.label
        x, y, w, h = (int(rect.x), int(rect.y), int(rect.w), int(rect.h))
        x_scale = gui_width / 1920.0
        y_scale = gui_height / 1080.0
        if theme.get("show_background") in ("always", "auto"):
            padding_x = int(theme.get("background_padding_x", 10) * x_scale)
            padding_y = int(theme.get("background_padding_y", 6) * y_scale)
            self._add(
                xbmcgui.ControlImage(
                    x - padding_x, y - padding_y, w + padding_x * 2, h + padding_y * 2,
                    self.dark_texture, colorDiffuse=theme["background_color"]
                )
            )
        actor = placement.person.get("actor", {}).get("name", "")
        roles = " / ".join(placement.person.get("roles", []))
        role_height = int(theme.get("role_height", h * 0.56) * (y_scale if "role_height" in theme else 1.0))
        actor_offset = int(theme.get("actor_offset", h * 0.62) * (y_scale if "actor_offset" in theme else 1.0))
        actor_height = int(theme.get("actor_height", h * 0.36) * (y_scale if "actor_height" in theme else 1.0))
        text_x = x
        text_width = w
        portrait = placement.person.get("portrait")
        if self.settings.get("show_portrait") and portrait:
            portrait_size = min(h, 68)
            self._add(xbmcgui.ControlImage(x, y, portrait_size, portrait_size, portrait, aspectRatio=1))
            text_x += portrait_size + 12
            text_width = max(80, text_width - portrait_size - 12)
        show_role = self.settings.get("show_character", True) and bool(roles)
        if show_role:
            self._add(
                xbmcgui.ControlLabel(
                    text_x, y, text_width, role_height, roles,
                    font=theme["role_font"], textColor=theme["role_color"]
                )
            )
        if self.settings.get("show_actor", True):
            actor_y = y + actor_offset if show_role else y
            self._add(
                xbmcgui.ControlLabel(
                    text_x, actor_y, text_width, actor_height, actor,
                    font=theme["actor_font"], textColor=theme["actor_color"]
                )
            )
    def _render_crew(self, width, height):
        """One line top-left: 'Director  A · Writer  B, C'. Names only, no plot."""
        crew = self.result.get("crew") or []
        if not crew:
            return
        addon = xbmcaddon.Addon()
        groups = []
        for job, string_id in (("Director", 32040), ("Writer", 32041)):
            names = [member.get("name", "") for member in crew if member.get("job") == job]
            names = list(dict.fromkeys(name for name in names if name))
            if names:
                shown = ", ".join(names[:3]) + (" +{}".format(len(names) - 3) if len(names) > 3 else "")
                groups.append("[COLOR {}]{}[/COLOR]  {}".format(
                    self.adapter.theme["label"]["accent_color"], addon.getLocalizedString(string_id), shown))
        if not groups:
            return
        text = "   ·   ".join(groups)
        x_scale, y_scale = width / 1920.0, height / 1080.0
        margins = self.adapter.get_safe_regions(width, height)
        x, y = int(margins["left"]), int(margins["top"])
        line_width = int(min(width * 0.62, 1180 * x_scale))
        line_height = int(40 * y_scale)
        pad_x, pad_y = int(14 * x_scale), int(6 * y_scale)
        self._add(xbmcgui.ControlImage(
            x - pad_x, y - pad_y, line_width + pad_x * 2, line_height + pad_y * 2,
            self.dark_texture, colorDiffuse=self.adapter.theme["label"]["background_color"]))
        self._add(xbmcgui.ControlLabel(
            x, y, line_width, line_height, text,
            font=self.adapter.theme["label"]["actor_font"], textColor=self.adapter.theme["label"]["role_color"]))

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

    def _render_side_panel(self, people, unknown, width, height):
        self._size = (width, height)
        self._people, self._unknown = people, unknown
        self.view = "strip"
        self._draw_strip(focus=None)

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
        items.append("{}: play".format(self.settings.get("key_name") or "Play"))
        return " · ".join(items)

    def _draw_strip(self, focus):
        c = self.PANEL
        people, unknown = self._people, self._unknown
        crew = self.merged_crew(self.result.get("crew"))[:5]
        shift = 0 if crew else 204
        X, Y, label, block, photo, selectable, finish = self._helpers(shift)
        self._backdrop(block, 520 - shift)
        label(72, 568, 160, 32, "X-RAY", "font25_title", c["brand"])
        selectable("button", -1, 0, 240, 564, 192, 36)
        label(248, 564, 176, 36, "All cast", "font14", c["primary"], self.CENTER)
        label(1112, 568, 736, 32,
              self._hint("Arrows", "Up: All cast", "Back: close"),
              "font12", c["secondary"], self.RIGHT)
        block(72, 604, 1776, 2, c["rule"])
        label(72, 610, 220, 32, "On screen", "font25_title", c["primary"])
        if unknown:
            text = "+1 unrecognised" if unknown == 1 else "+{} unrecognised".format(unknown)
            label(1552, 610, 296, 32, text, "font12", c["secondary"], self.RIGHT)
        rows = people[:6]
        if any(person.get("accepted") is False for person in rows):
            label(304, 610, 1230, 32,
                  "Score = face similarity, not probability · Possible = below the match threshold",
                  "font12", c["secondary"])
        if not rows:
            label(72, 700, 900, 40, "No one recognised in this frame", "font13", c["secondary"])
        for col, person in enumerate(rows):
            actor = person.get("actor", {})
            name = actor.get("name", "")
            x = 72 + 300 * col
            selectable("person", 0, col, x, 644, 276, 184, actor.get("id"), name)
            possible = person.get("accepted") is False
            photo(x + 104, 652, 68, 102, person.get("portrait"), dim=possible)
            similarity = person.get("similarity")
            if possible:
                label(x + 8, 652, 92, 22, "Possible", "font12", c["possible"])
            if isinstance(similarity, (int, float)):
                # Cosine similarity of the face to the actor's reference photos,
                # floored so a rejected face never shows the threshold value.
                colour = c["brand"] if similarity >= 0.50 else c["secondary"]
                if possible:
                    colour = c["possible"]
                label(x + 180, 652, 88, 22, "{}%".format(int(similarity * 100)), "font12", colour, self.RIGHT)
            label(x + 12, 755, 252, 38, name, "font30_title", c["primary"], self.CENTER)
            roles = " / ".join(person.get("roles", [])) if self.settings.get("show_character", True) else ""
            if roles:
                label(x + 12, 793, 252, 30, roles, "font12", c["secondary"], self.CENTER)
        if crew:
            label(72, 838, 220, 32, "Crew", "font25_title", c["primary"])
            for col, member in enumerate(crew):
                x = 72 + 300 * col
                selectable("person", 1, col, x, 874, 276, 158, member.get("id"), member["name"])
                photo(x + 110, 881, 56, 84, member.get("image"))
                label(x + 12, 966, 252, 33, member["name"], "font27", c["primary"], self.CENTER)
                label(x + 12, 999, 252, 28, " & ".join(member["jobs"]), "font12", c["secondary"], self.CENTER)
        if focus is None:
            # First person, or the All cast button when nobody was recognised.
            focus = 1 if rows else 0
        finish(focus)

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

    def _on_action(self, action_id, button_code=0):
        xbmc.log("Kodi X-Ray: panel action {} button {}".format(action_id, button_code), xbmc.LOGDEBUG)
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
        elif action_id == self.ACTION_STOP:
            self.close()
            xbmc.Player().stop()

    def _render_face_boxes(self, people, width, height):
        """Face outlines for the bottom panel (screen captures map 1:1 onto the GUI)."""
        color = self.PANEL["focus"]
        for person in people:
            box = person.get("bbox")
            if not box:
                continue
            x, y = int(box["x"] * width), int(box["y"] * height)
            w, h = max(4, int(box["w"] * width)), max(4, int(box["h"] * height))
            for rect in ((x, y, w, 3), (x, y + h - 3, w, 3), (x, y, 3, h), (x + w - 3, y, 3, h)):
                self._add(xbmcgui.ControlImage(*rect, self.white_texture, colorDiffuse=color))
            text = "{} {:.0f}%".format(person.get("actor", {}).get("name", ""), person.get("similarity", 0) * 100)
            self._add(xbmcgui.ControlLabel(x, max(0, y - 30), max(w, 320), 28, text, font="font12",
                                           textColor=color))

    def _render_debug(self, placements, width, height):
        for placement in placements:
            face = placement.face
            color = self.adapter.theme["label"]["accent_color"]
            x, y, w, h = int(face.x), int(face.y), int(face.w), int(face.h)
            self._add(xbmcgui.ControlImage(x, y, w, 2, self.accent_texture, colorDiffuse=color))
            self._add(xbmcgui.ControlImage(x, y + h - 2, w, 2, self.accent_texture, colorDiffuse=color))
            self._add(xbmcgui.ControlImage(x, y, 2, h, self.accent_texture, colorDiffuse=color))
            self._add(xbmcgui.ControlImage(x + w - 2, y, 2, h, self.accent_texture, colorDiffuse=color))
            text = "sim {:.3f} margin {:.3f} {}".format(
                placement.person.get("similarity", 0), placement.person.get("top2_margin", 0), placement.candidate
            )
            self._add(xbmcgui.ControlLabel(x, max(0, y - 24), 360, 24, text, font="font10", textColor="FFFFFFFF"))
        summary = "API {:.0f}ms | faces {} | unknown {}".format(
            self.result.get("latency_ms", 0), len(placements), self.result.get("unknown_faces", 0)
        )
        self._add(xbmcgui.ControlLabel(24, 18, width - 48, 28, summary, font="font10", textColor="FFFFFFFF"))


def create_overlay(result, adapter, settings):
    window = OverlayWindow()
    window.configure(result, adapter, settings)
    return window
