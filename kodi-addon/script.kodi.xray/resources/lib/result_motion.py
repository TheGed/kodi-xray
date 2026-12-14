"""Form 1: transient, picture-local face sweeps and one-shot card underlines."""
import os
import time

import xbmcgui


MAX_SWEEPS = 8


def valid_box(box):
    if not isinstance(box, dict):
        return False
    values = [box.get(k) for k in ("x", "y", "w", "h")]
    return (all(type(v) in (int, float) and 0 <= v <= 1 for v in values)
            and values[0] < 1 and values[1] < 1 and min(values[2:]) > 0)


def pending_faces(data, key="pending_boxes"):
    """Copy only bounded coordinates and the data needed to map them to the viewport."""
    boxes = data.get(key)
    source = data.get("source")
    if not isinstance(boxes, list) or not boxes or source not in ("screen", "video", "file"):
        return None
    frame = data.get("frame")
    if source == "screen":
        frame = None  # screen coordinates already include letterboxing
    elif not isinstance(frame, dict) or not all(type(frame.get(k)) is int and 0 < frame[k] <= 65536
                                                for k in ("width", "height")):
        return None
    else:
        frame = {"width": frame["width"], "height": frame["height"]}
    selected = []
    for box in boxes[:MAX_SWEEPS]:
        if valid_box(box):
            rect = {k: box[k] for k in ("x", "y", "w", "h")}
            if rect not in selected:
                selected.append(rect)
    if selected:
        return {"source": source, "frame": frame, "boxes": selected}
    return None


class ResultMotion:
    """All Kodi calls run on the UI side. The normal panel token and lifecycle
    own these controls too. Ticks reposition or resize existing images."""
    SWEEP_SECONDS = 0.9
    GROW_SECONDS, LINE_SECONDS = 0.24, 0.55

    def __init__(self):
        self.pending = None
        self.reset_draw()

    def reset_draw(self):
        # The panel retires the old batch on a page or style change.
        self.rails, self.sweeps, self.lines = [], [], []

    @staticmethod
    def _attach(panel, controls):
        if not controls:
            return
        try:
            panel.window.addControls(controls)
        except (AttributeError, RuntimeError, TypeError):
            return
        panel.dynamic_controls.extend(controls)
        for control in controls:
            try:
                control.setVisibleCondition(panel._visible)
            except (AttributeError, RuntimeError, TypeError):
                pass

    @staticmethod
    def _remove(panel, controls):
        attached = [c for c in controls if c in panel.dynamic_controls]
        panel._remove(attached)
        for control in attached:
            panel.dynamic_controls.remove(control)

    def replace(self, panel, pending):
        if panel.closed or self.pending == pending:
            return
        self._remove(panel, self.rails)
        self.rails, self.sweeps = [], []
        self.pending = pending
        self.draw_pending(panel)

    def draw_pending(self, panel):
        if not self.pending or self.rails or panel.view not in ("analysing", "strip"):
            return
        # Clip in GUI pixels so even a zoomed or vertically shifted video
        # never paints the moving mask outside the picture or over the dock.
        width, height = panel._size
        X, Y = panel._helpers(0)[:2]
        top, bottom = panel._panel_span()
        lo, hi = (round(bottom * height / 1080), height) if top == 0 else (0, round(top * height / 1080))
        known = [panel._face_rect(p) for p in panel._people]
        cards = [e["gui"] for e in panel.selectables if e["kind"] == "person"]
        texture = os.path.join(os.path.dirname(panel.white_texture), "sweep.png")
        t = max(1, panel._x(2))
        for box in self.pending["boxes"]:
            # Exactly the matched frame's outer edges, including its 11 px
            # allowance, so a successful match never enlarges the outline.
            raw = panel._box_rect(box, self.pending)
            if not raw or not panel._hit(raw, (0, lo, width, hi - lo)):
                continue
            face = panel._units(raw)
            x, y, w, h = panel._frame_box(face)
            rect = X(x), Y(y), X(w), Y(h)
            if any(r and panel._hit(rect, r) for r in known + cards):
                continue
            x, y, w, h = rect
            x0, x1 = max(0, x), min(width, x + w)
            y0, y1 = max(lo, y), min(hi, y + h)
            w, h = x1 - x0, y1 - y0
            if min(w, h) < 4 * t:
                continue
            for rail in ((x0, y0, w, t), (x0, y1 - t, w, t),
                         (x0, y0 + t, t, h - 2 * t), (x1 - t, y0 + t, t, h - 2 * t)):
                self.rails.append(xbmcgui.ControlImage(*rail, panel.white_texture, colorDiffuse="779FB5BD"))
            band = max(2, (w - 2 * t) // 3)
            sweep = xbmcgui.ControlImage(x0 + t, y0 + t, band, h - 2 * t, texture, colorDiffuse="709FEFE2")
            self.rails.append(sweep)
            self.sweeps.append([sweep, x0 + t, y0 + t, w - 2 * t - band, x0 + t])
        self._attach(panel, self.rails)
        self.scan_start = time.monotonic()

    def underline(self, panel, arrivals):
        if panel.view != "strip" or not arrivals:
            return
        # A new actor at an old box is a correction. A second box for the
        # same actor is a distinct arrival. Never mark Crew or a hidden page.
        thick = max(1, round(4 * panel._size[1] / 1080))
        for entry in panel.selectables:
            if entry["kind"] != "person" or entry.get("section") == "crew":
                continue
            if not any(entry.get("bbox") == p.get("bbox") and (entry["id"] or entry["name"]) ==
                       (p.get("actor", {}).get("id") or p.get("actor", {}).get("name")) for p in arrivals):
                continue
            x, y, w, h = entry["gui"]
            top = y + h - thick
            if top < 0 or top + thick > panel._size[1]:
                continue
            line = xbmcgui.ControlImage(x, top, 1, thick, panel.white_texture, colorDiffuse="FF8FE0D0")
            self.lines.append([line, x, top, w, 1])
        self._attach(panel, [item[0] for item in self.lines])
        self.line_start = time.monotonic()

    @staticmethod
    def _move(items, fraction):
        for item in items:
            control, left, top, span, previous = item
            x = left + round(span * fraction)
            if x != previous:
                try:
                    control.setPosition(x, top)
                    item[4] = x
                except (AttributeError, RuntimeError):
                    pass

    def animate(self, panel, now):
        if self.sweeps:
            self._move(self.sweeps, ((now - self.scan_start) / self.SWEEP_SECONDS) % 1)
        if self.lines:
            elapsed = now - self.line_start
            if elapsed >= self.LINE_SECONDS:
                self._remove(panel, [item[0] for item in self.lines])
                self.lines = []
            else:
                growing = elapsed <= self.GROW_SECONDS
                fraction = elapsed / self.GROW_SECONDS if growing else \
                    (self.LINE_SECONDS - elapsed) / (self.LINE_SECONDS - self.GROW_SECONDS)
                for item in self.lines:
                    line, left, top, width, previous = item
                    size = max(1, round(width * fraction))
                    if size != previous:
                        try:
                            line.setWidth(size)
                            if not growing:
                                line.setPosition(left + width - size, top)
                            item[4] = size
                        except (AttributeError, RuntimeError):
                            pass
