import datetime
import itertools
import os
import re
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from .kodi import gui_size, play_pause, stop_playback, view_mode
from .font_metrics import measure_text
from .layout import compute_viewport
from .result_motion import ResultMotion, pending_faces, valid_box
from .engine import stopping


def _stopping():
    """True once the service stops; never lets a broken check block the panel."""
    try:
        return bool(stopping())
    except Exception:
        return False


PANEL_XML = "XRayPanel.xml"     # the panel's own dialog (resources/skins/Default/1080i)
PANEL_PROPERTY = "XRay.Panel"  # Home property: the token of the panel that may be seen
FOCUS_PROPERTY = "XRay.Focus"  # Home property: which target's focus frame and fill show
_ABANDONED = []                 # panel dialogs Kodi could not close in time (see OverlayWindow.abort)
_TOKENS = itertools.count(1)


def _new_token():
    """Unique across add-on restarts: controls of an aborted panel stay hidden for good."""
    return "{:x}{}".format(int(time.time() * 1000), next(_TOKENS))


def _keep_forever(obj):
    """Never deallocate `obj`: freeing a still-open dialog calls close(), which waits for
    Kodi's GUI thread while holding the Python lock (the add-on stop freeze)."""
    _ABANDONED.append(obj)
    try:
        import ctypes
        ctypes.pythonapi.Py_IncRef(ctypes.py_object(obj))
    except Exception:
        pass



# A pronunciation in the opening brackets, as Wikipedia writes it: "(/tʃuːˈɛdʒioʊfɔːr/
# CHOO-ə-tel EJ-ee-oh-for; born 10 July 1977)". Up to the semicolon, or the whole bracket.
_PRONUNCIATION = re.compile(r"\(\s*/[^/()]+/[^;()]*(?:;\s*|(?=\)))")


def plain_biography(text):
    """The biography as one paragraph, without the pronunciation guide that TMDb copies
    from Wikipedia (seen on the TV, 2026-12-12: Chiwetel Ejiofor's opened with it)."""
    text = _PRONUNCIATION.sub("(", text).replace("()", "")
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([,.;])", r"\1", text)

class PanelInput(xbmcgui.WindowXMLDialog):
    """The panel's own dialog (XRayPanel.xml): it draws the panel and receives its keys, in
    one window, so the panel lies above the skin's paused strip and the keys have one order.
    Kodi's own Back handling never closes it: only onAction below sees Back.
    The mouse: a transparent button lies over every card and button of the panel; the click
    itself is read from the mouse action's position (onControl also fires for a keyboard OK
    while the pointer rests on a button, so it can't tell the two apart).
    Keys and the mouse reach the panel once activate() has set handler and clicker."""

    MOUSE_MOVE, MOUSE_LEFT_CLICK = 107, 100

    def __init__(self, *args):
        super().__init__(*args)
        self.handler = None
        self.clicker = None
        self.buttons = []
        self.targets = {}
        self._target_layout = None

    def onAction(self, action):
        if self.handler is None:
            return  # drawn, not yet activated: nothing to do, and Back must not close it
        action_id = action.getId()
        if action_id in (self.MOUSE_MOVE, self.MOUSE_LEFT_CLICK) and self.clicker:
            try:
                x, y = float(action.getAmount1()), float(action.getAmount2())
            except (AttributeError, RuntimeError, TypeError, ValueError):
                return
            self.clicker(x, y, action_id == self.MOUSE_LEFT_CLICK)
            return
        self.handler(action_id, action.getButtonCode())

    def onControl(self, control):
        pass  # clicks come from onAction (see the class note)

    def set_targets(self, targets, gui_width, gui_height, texture):
        """targets: [((x, y, w, h) in the panel's drawing coordinates, target)], scaled to this
        dialog's coordinate space (getWidth/getHeight) should the two ever differ."""
        try:
            sx, sy = self.getWidth() / float(gui_width), self.getHeight() / float(gui_height)
        except (AttributeError, RuntimeError, TypeError, ZeroDivisionError):
            sx = sy = 1.0
        layout = (targets, sx, sy, texture)
        if layout == self._target_layout or not hasattr(xbmcgui, "ControlButton"):
            return
        buttons, chosen = [], []
        for (x, y, w, h), target in targets:
            buttons.append(xbmcgui.ControlButton(int(round(x * sx)), int(round(y * sy)), max(1, int(round(w * sx))),
                                                 max(1, int(round(h * sy))), "", focusTexture=texture,
                                                 noFocusTexture=texture))
            chosen.append(target)
        old, self.buttons, self.targets = self.buttons, [], {}
        self._target_layout = None
        try:
            if old:
                self.removeControls(old)
            if buttons:
                self.addControls(buttons)
            self.buttons = buttons
            self.targets = {button.getId(): target for button, target in zip(buttons, chosen)}
            self._target_layout = layout
        except (AttributeError, RuntimeError, TypeError):
            pass  # no mouse targets this time: the keys still work


class OverlayWindow:
    """The panel, drawn in its own dialog over the fullscreen video (PanelInput)."""

    def __init__(self):
        self.window = None   # the dialog, made by configure
        self._opened = False  # the dialog is open
        self.dynamic_controls = []
        self._backdrop = None
        self.closed = False
        self.selectables = []
        self.click_extras = []  # mouse targets that are not focus targets (page arrows)
        self.selected = 0
        self.frame = []
        self.input = None
        self.on_select = None
        self.on_closed = None
        self.cast_loader = None
        self.cast = None
        self.cast_page = 0
        self.view = "strip"
        self._partial = False
        self._partial_fraction = self._partial_line = None
        self.motion = ResultMotion()
        self.token = _new_token()
        self.dialog_id = None
        self._visible = "String.IsEqual(Window(Home).Property({}),{})".format(PANEL_PROPERTY, self.token)

    def configure(self, result, adapter, settings):
        self.result = result
        self.adapter = adapter
        self.settings = settings
        self._apply_palette(settings.get("colours", "estuary"))
        addon_path = xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo("path"))
        self.dark_texture = os.path.join(addon_path, "resources", "media", "dark.png")
        self.accent_texture = os.path.join(addon_path, "resources", "media", "accent.png")
        self.white_texture = os.path.join(addon_path, "resources", "media", "white.png")
        if _stopping():
            self.closed = True  # never a dialog or a GUI call while Kodi stops the service
            return
        if self.window is None:
            self.window = PanelInput(PANEL_XML, addon_path, "Default", "1080i")
        try:
            xbmcgui.Window(10000).setProperty(PANEL_PROPERTY, self.token)  # before any control exists
        except Exception:
            pass
        self._open_dialog()
        if not self._opened:
            # Nothing is drawn on a dialog that did not open: the panel is closed, as after Back.
            self.closed = True
            try:
                if xbmcgui.Window(10000).getProperty(PANEL_PROPERTY) == self.token:
                    xbmcgui.Window(10000).clearProperty(PANEL_PROPERTY)
            except Exception:
                pass
            return
        self._render()

    def _open_dialog(self):
        """Open the dialog empty, before anything is drawn on it: Kodi loads a window's XML when it
        opens it, and controls added before that may not be kept. XRayPanel.xml has no zorder, so
        the panel draws above Kodi's paused strip and seek bar (zorder 0) and below notifications
        and the volume bar. Nothing of Kodi's is closed. show() returns once the dialog is open."""
        try:
            self.window.show()
        except (AttributeError, RuntimeError, TypeError):
            return
        self._opened = True
        try:
            dialog_id = int(xbmcgui.getCurrentWindowDialogId())
            self.dialog_id = dialog_id if 13000 <= dialog_id < 13100 else None  # Python dialogs
        except Exception:
            self.dialog_id = None

    _recording = None
    _pending = None
    _pending_focus = None
    _draw_no = 0
    _conditions = None   # control -> its own visibility condition (focus frames and fills)
    _reveal = None       # (control, colour): hidden focus controls get their colour once hidden

    _focus_parts = None  # (control, target index, kept state) of this draw's focus controls
    _focus_serial = 0
    _value_of = None     # focus control -> the Home property value that shows it

    def _focus_condition(self, value):
        return "{} + String.IsEqual(Window(Home).Property({}),{})".format(
            self._visible, FOCUS_PROPERTY, value)

    def _focus_control(self, x, y, w, h, color, index):
        """A focus edge or fill of target `index`, drawn with the rest and shown only while that
        target has the focus: a move is one Home property, every control of both targets changes
        in the same frame (owner, 2026-12-12: the frame broke up crossing to the crew, as the four
        edges moved and resized one Kodi call, one frame, at a time). Added transparent, coloured
        once its condition hides it: never a flash of every frame at once. The property value of
        each target is chosen by _focus_values when the draw is committed."""
        bounds = (x, y, max(1, w), max(1, h))
        key = ("focus", *bounds)
        taken = self._take(key, bounds) if self._recording is None else None
        if self._focus_parts is None:
            self._focus_parts = []
        if taken is not None:
            # Kept from the loading dock with the tile it belongs to, so it stays under that tile's
            # photo and name: a new one would be added over the kept controls, and Kodi draws the
            # last added on top (owner, 2026-12-13: the crew tile went grey under the focus).
            control, state = taken
            try:
                if state["color"] != color:
                    control.setColorDiffuse(color)
            except (AttributeError, RuntimeError, TypeError):
                pass
            state = {"value": state.get("value"), "color": color}
            self._keep(key, control, state)
            self._focus_parts.append((control, index, state, bounds))
            return control
        control = xbmcgui.ControlImage(x, y, max(1, w), max(1, h), self.white_texture, colorDiffuse="00FFFFFF")
        if self._reveal is None:
            self._reveal = []
        self._reveal.append((control, color))
        state = {"value": None, "color": color}
        if self._recording is None:
            self._keep(key, control, state)
        self._focus_parts.append((control, index, state, bounds))
        return self._add(control)

    def _focus_values(self):
        """One Home property value per focus target of this draw. A target whose kept focus
        controls all carry one old value keeps it when every old control of that value that
        goes sits where one of the target's own does: what is kept needs no new visibility
        condition, so the focus never blinks on a redraw. Every other target gets a value never
        used before (an old one could show a frame that is about to go somewhere else).
        Returns the kept controls whose condition must still change."""
        parts, self._focus_parts = self._focus_parts or [], []
        if not parts:
            return []
        going = {}
        for control in getattr(self, "_stale", None) or []:
            value, bounds = (self._value_of or {}).get(control, (None, None))
            going.setdefault(value, set()).add(bounds)
        old, places = {}, {}
        for _control, index, state, bounds in parts:
            if state["value"] is not None:
                old.setdefault(index, set()).add(state["value"])
            places.setdefault(index, set()).add(bounds)
        values, claimed = {}, set()
        for index in sorted(places):
            value = next(iter(old[index])) if len(old.get(index, ())) == 1 else None
            if value is None or value in claimed or not going.get(value, set()) <= places[index]:
                OverlayWindow._focus_serial += 1
                value = "{}-{}".format(self.token, OverlayWindow._focus_serial)
            claimed.add(value)
            values[index] = value
        changed, self._value_of = [], {}
        for control, index, state, bounds in parts:
            value = values[index]
            if state["value"] is None:
                self._conditions[control] = self._focus_condition(value)
            elif state["value"] != value:
                changed.append((control, self._focus_condition(value)))
            state["value"] = value
            self._value_of[control] = (value, bounds)
        for index, entry in enumerate(self.selectables):
            if index in values:
                entry["focus_value"] = values[index]
        return changed

    def _add(self, control):
        if self._recording is not None:
            return control  # measuring pass: nothing is shown
        if self._pending is None:
            self._pending = []
        self._pending.append(control)  # added in one batch by _commit
        return control

    # -- one dock from the X-Ray press to the answer (owner, 2026-12-12): every control of a draw
    # is kept under its place; the answer's draw takes over the loading dock's controls that sit
    # in the same place (text, colour and width changed in place), so nothing on screen is drawn
    # again. Only new things are added and only what the answer has no use for goes.
    _keyed = None
    _adopt = None
    _draw_layers = None               # (screen rectangle, attachment rank) in the new draw
    _old_layers = None                # control -> actual Kodi attachment rank
    kept = 0                          # controls taken over by the most recent reuse pass
    _dock_style = None                # the style the loading dock was drawn in

    def _keep(self, key, control, state):
        if self._keyed is None:
            self._keyed = {}
        self._keyed.setdefault(key, []).append((control, state))

    def _take(self, key, bounds):
        found = (self._adopt or {}).get(key, [])
        stale = getattr(self, "_stale", None) or []
        control = None
        if found:
            candidate, state = found.pop(0)
            if candidate in stale:
                control = candidate
        if self._draw_layers is not None:
            rank = self._old_layers.get(control, len(self._old_layers))
            # Kodi draws new controls above everything still attached. Only keep a control
            # if it can stay above every intersecting control drawn before it, including
            # focus fills under portraits and text. Disjoint controls can keep either order.
            if control is not None and (state.get("bounds", bounds) != bounds or any(
                    earlier > rank and self._hit(rect, bounds) for rect, earlier in self._draw_layers)):
                control, rank = None, len(self._old_layers)
            self._draw_layers.append((bounds, rank))
        if control is None:
            return None
        stale.remove(control)
        self.dynamic_controls.append(control)
        self.kept += 1
        return control, state

    def _label_control(self, x, y, w, h, text, font, color, align):
        # Kodi's ControlLabel.setLabel changes the text only (it ignores the font and the colour).
        key = ("label", x, y, h, align, font, color)
        taken = self._take(key, (x, y, w, h))
        if taken is not None:
            control, state = taken
            try:
                if state["text"] != text:
                    control.setLabel(text)
                if state["w"] != w:
                    control.setWidth(w)
            except (AttributeError, RuntimeError, TypeError):
                pass
            self._keep(key, control, {"text": text, "w": w})
            return control
        control = xbmcgui.ControlLabel(x, y, w, h, text, font=font, textColor=color, alignment=align)
        self._keep(key, control, {"text": text, "w": w})
        return self._add(control)

    _moved = None  # (backdrop, old place, new place): resized in place by _commit

    def _image_control(self, x, y, w, h, source, color, aspect=0, backdrop=False):
        bounds = (x, y, w, h)
        key = ("image", *bounds, source, aspect)
        if backdrop:
            # The panel's backdrop is one control under its own key: a new height (Style, All
            # Cast and Back) moves it in place, so what stays on it is kept and nothing old shows
            # under a new backdrop. Only a jump to the other screen edge takes a new one.
            key = ("backdrop", source)
            found = (self._adopt or {}).get(key)
            if found and not self._same_band(found[0][1]["rect"], bounds):
                found.pop(0)
        taken = self._take(key, bounds)
        if taken is not None:
            control, state = taken
            if state["color"] != color:
                try:
                    control.setColorDiffuse(color)
                except (AttributeError, RuntimeError):
                    pass
            if backdrop and state["rect"] != bounds:
                self._moved = (control, state["rect"], bounds)
            self._keep(key, control, {"color": color, "rect": bounds})
            return control
        if aspect:
            control = xbmcgui.ControlImage(x, y, w, h, source, aspectRatio=aspect, colorDiffuse=color)
        else:
            control = xbmcgui.ControlImage(x, y, w, h, source, colorDiffuse=color)
        self._keep(key, control, {"color": color, "rect": bounds})
        return self._add(control)

    @staticmethod
    def _same_band(a, b):
        """Two full-width places that meet: one backdrop can cover both while it moves."""
        return a[0] == b[0] and a[2] == b[2] and a[1] <= b[1] + b[3] and b[1] <= a[1] + a[3]

    def _place(self, control, old, new):
        # Each call can land on its own frame: grow first, then move, then shrink, so the
        # control never uncovers on the way what it covers at both ends.
        try:
            if new[2] > old[2]:
                control.setWidth(new[2])
            if new[3] > old[3]:
                control.setHeight(new[3])
            if new[:2] != old[:2]:
                control.setPosition(new[0], new[1])
            if new[2] < old[2]:
                control.setWidth(new[2])
            if new[3] < old[3]:
                control.setHeight(new[3])
        except (AttributeError, RuntimeError, TypeError):
            pass

    def _remove(self, controls):
        if not controls:
            return
        try:
            self.window.removeControls(controls)
        except (AttributeError, RuntimeError):
            for control in controls:
                try:
                    self.window.removeControl(control)
                except RuntimeError:
                    pass

    def _commit(self, hints_only=False):
        """Attach every control of this draw in one call, then place the focus frame;
        the previous draw's controls go only after that."""
        self._commit_serial = serial = self._commit_serial + 1  # a redraw during the hold below
        pending, self._pending = self._pending or [], []
        # 1.3.1 follow-up (Neon): keep the old draw through backdrop replacement even
        # when face outlines were adopted. With a shared backdrop, retire outgoing
        # text immediately so it cannot show through underneath the new text. A kept
        # backdrop is in dynamic_controls before this draw's new controls are added,
        # also when the loading dock was adopted without retain (set_crew, show_result).
        retained = hints_only or self._backdrop in self.dynamic_controls
        if self._old_layers:
            # Kept controls are collected in drawing order, but Kodi leaves them where
            # they were attached. Remember that order for the next incremental draw.
            self.dynamic_controls.sort(key=self._old_layers.__getitem__)
        self._old_layers = None
        if self._draw_layers is not None:
            self._draw_layers = self._adopt = None
        if self._conditions is None:
            self._conditions = {}
        refocus = self._focus_values()
        moved, self._moved = self._moved, None
        if moved:
            # A notice sits against the old edge: it would stay inside the new view.
            self._drop_notice()
            # The kept backdrop takes the new place in two steps: first over both places, so
            # nothing old or new is ever on the bare video, then, as the old draw goes, the new one.
            control, old, new = moved
            top, bottom = min(old[1], new[1]), max(old[1] + old[3], new[1] + new[3])
            self._place(control, old, (new[0], top, new[2], bottom - top))
            old = (new[0], top, new[2], bottom - top)
        began = time.monotonic()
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
            added = time.monotonic()
            conditions = self._conditions or {}
            for control in self.dynamic_controls[start:]:
                try:
                    control.setVisibleCondition(conditions.get(control, self._visible))
                except (AttributeError, RuntimeError, TypeError):
                    pass
            for control, color in self._reveal or []:
                try:
                    control.setColorDiffuse(color)
                except (AttributeError, RuntimeError, TypeError):
                    pass
            xbmc.log("Kodi X-Ray: drew {} controls: add {:.0f} ms, visibility {:.0f} ms".format(
                len(pending), (added - began) * 1000, (time.monotonic() - added) * 1000), xbmc.LOGDEBUG)
        self._conditions, self._reveal = {}, []
        for control, condition in refocus:  # only where a kept target could not keep its value
            try:
                control.setVisibleCondition(condition)
            except (AttributeError, RuntimeError, TypeError):
                pass
        focus, self._pending_focus = self._pending_focus, None
        if focus is not None:
            self._select(focus)
        stale, self._stale = getattr(self, "_stale", None) or [], []
        held = bool(stale and pending and not retained and not _stopping())
        if held:
            # The new controls take a frame or two to show under their visibility condition: the
            # old ones stay that long, so a page turn never shows the video without a backdrop
            # (owner, 2026-12-11: "the background goes and comes back").
            xbmc.sleep(self.STALE_HOLD_MS)
        # Keys are handled during the hold: the panel may be closed now, or a newer draw may
        # have taken the backdrop (it is placed by that draw, never undone here).
        if not held or not (self.closed or _stopping()):
            self._remove(stale)  # first: what goes never stays on the bare video
            if moved and serial == self._commit_serial:
                self._place(moved[0], old, moved[2])
        self._update_click_targets()
        if self.motion.pending and not self.closed and not _stopping():
            self.motion.draw_pending(self)

    STALE_HOLD_MS = 80  # about two frames at 25 fps
    _commit_serial = 0

    def show(self):
        # The dialog opens in configure, before the first draw. Keeping this method
        # preserves the renderer interface.
        return None

    def close(self):
        if self.closed:
            return
        if _stopping():
            self.abort()
            return
        self.closed = True
        self.input = None
        opened, self._opened = self._opened, False  # first, so nothing below can leave it set
        if opened:
            try:
                self.window.close()
            except BaseException:
                pass
        # The closed dialog took every control off the screen in one frame and still owns them:
        # nothing is removed from it (that would only be more waits on Kodi's GUI thread).
        self._notice = None
        try:
            self._clear(now=True)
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
        the GUI thread: two posted builtins hide the controls and close the panel's dialog; the
        controls stay on it, hidden for good (their token never comes back)."""
        if self.closed:
            return
        self.closed = True
        self.motion = ResultMotion()
        self.input = None
        opened, self._opened = self._opened, False
        dialog_id, self.dialog_id = self.dialog_id, None
        try:
            xbmc.executebuiltin("ClearProperty({},home)".format(PANEL_PROPERTY), False)
        except Exception:
            pass
        if opened and dialog_id is not None:
            try:
                xbmc.executebuiltin("Dialog.Close({},true)".format(dialog_id), False)
            except Exception:
                pass
        if self.window is not None:
            # Never waited for, never freed: even asking whether it is gone takes the GUI lock.
            _keep_forever(self.window)
        for control in self.dynamic_controls:  # the dialog owns them now; nothing is removed
            _ABANDONED.append(control)
        self.dynamic_controls, self.selectables, self.frame = [], [], []
        self._pending, self._pending_focus = [], None
        self.on_closed = None  # its Home properties: _shutdown sets them once, at the end

    def _render(self):
        width, height = gui_size(self.window)
        self._size = (width, height)
        self._view_mode = view_mode()
        people = self._screen_order(self.result.get("people", []))
        unknown = int(self.result.get("unknown_faces", 0) or 0) if self.settings.get("show_unknown") else 0
        self._people, self._unknown = people, unknown
        self._pages = {"cast": 0, "crew": 0}
        self._sections = {}
        # Computed once per render: drawing and the Style key use the same answers. A panel that
        # opened as the loading dock stays at the bottom, where that dock was, unless it would hide
        # a good part of a face (owner, 2026-12-13: Tyrell's chin under the dock in Mr. Robot).
        self._faces_top = None  # a new answer: the cards are placed again
        self._place_dock(getattr(self, "_stay_down", False))
        style = self.settings.get("panel_style", "bottom")
        if style not in self.STYLES:
            style = "bottom"  # "compact" (removed) or anything unknown
        if style == "faces" and self._face_cards is None:
            style = "bottom"  # whole frame falls back, never a mix
        self.style = style
        if self.result.get("analysing"):
            self.view = "analysing"
            self._draw_analysing()
            return
        if self._dock_style not in (None, style):
            # The loading dock was drawn for another style (Faces, and nobody matched: Cards with
            # "No one recognised"): nothing of it is kept, or the new backdrop would be drawn over
            # its kept crew tiles, which went grey (owner, 2026-12-13).
            self._adopt = None
        self._dock_style = None
        self.view = "strip"
        self._draw_strip(focus=None)

    def _screen_order(self, people):
        """Faces left to right as they are on screen (owner, 2026-12-11), in every style; a face
        that can't be placed keeps its place after them."""
        def key(person):
            rect = self._face_rect(person)
            return (0, rect[0] + rect[2] / 2.0, rect[1]) if rect else (1, 0, 0)
        return sorted(people, key=key)

    # -- the dock while X-Ray works, from the press until the answer (owner, 2026-12-12) --------
    # Drawn at once in the place and shape the answer will have: the backdrop, X-RAY, Back, the
    # Play box where it will stay, the rule and the crew (from the session start). The body holds
    # one status line and one bar; the answer's cards are then added into the same dock.
    cancelled = False
    _prelim = False
    STATUS_FONT, ADVICE_FONT, SHOW_NOW_FONT = "font12", "font10", "font10"
    BAR_H = 8
    SHOW_NOW = "OK: Show Now"

    def _draw_analysing(self):
        style = self.settings.get("panel_style", "bottom")
        self.style = style if style in self.STYLES else "bottom"
        self._prelim, self._back_label = True, None
        self._dock_style = self.style
        try:
            self._draw_strip(focus=None, commit=False)
        finally:
            self._prelim = False
        self.selectables, self.click_extras, self.frame = [], [], []  # keys only: Back, OK, Play
        self._pending_focus = None
        self._draw_body()
        self._commit()

    def _draw_body(self):
        b = self.BOTTOM
        label, block = self._helpers(0)[2], self._helpers(0)[3]
        body = self._body
        state = self.result["analysing"]
        x, y, w = body["x"], body["y"], body["w"]
        self._status = label(x, y, w, 36, state.get("text") or "", self.STATUS_FONT, b["primary"], exact=True)
        self._status_state = (state.get("text") or "", self.STATUS_FONT, b["primary"])
        self._track = block(x, y + body["bar"], w, self.BAR_H, b["card"])
        self._fill_w = self._bar_w(state.get("progress", 0.0))
        self._fill = block(x, y + body["bar"], self._fill_w, self.BAR_H, b["focus"])
        self._show_now = None  # the keys label at the right end of the status line
        self._advice = []
        self._update_keys(commit=False)

    def _bar_w(self, fraction):
        return max(self.BAR_H, int(self._body["w"] * min(1.0, max(0.0, fraction))))

    def _x(self, value):
        return int(round(value * self._size[0] / 1920.0))

    def _analysing_open(self):
        return not self.closed and self.view == "analysing" and not _stopping()

    def set_progress(self, fraction):
        """Moves the bar: one control gets a new width, only when it changes by a pixel."""
        if not self._analysing_open() or self.result["analysing"].get("error"):
            return
        self.result["analysing"]["progress"] = fraction
        width = self._bar_w(fraction)
        if width == self._fill_w or self._x(width) == self._x(self._fill_w):
            return
        self._fill_w = width
        try:
            self._fill.setWidth(max(1, self._x(width)))
        except (AttributeError, RuntimeError):
            pass

    def set_status(self, text):
        """A new step: the status line's text, nothing else."""
        if not self._analysing_open() or self.result["analysing"].get("error"):
            return False
        self.result["analysing"]["text"] = text
        self._set_label(self._status, text, self.STATUS_FONT, self.BOTTOM["primary"], "_status_state")
        return True

    def _set_label(self, control, text, font, color, attr):
        if control is None or getattr(self, attr, None) == (text, font, color):
            return
        setattr(self, attr, (text, font, color))
        self._restate(control, text=text)
        try:
            control.setLabel(text)
        except (AttributeError, RuntimeError, TypeError):
            pass

    def _restate(self, control, **changes):
        """A control changed in place: what the answer's draw compares against changes too."""
        for entries in (self._keyed or {}).values():
            for kept, state in entries:
                if kept is control:
                    state.update(changes)
                    return

    def set_crew(self, crew):
        """The crew came after the dock opened (a new title, X-Ray pressed right after the start;
        CB1, 2026-12-12): it goes in now, once, while the dock has only its status line and bar,
        so the answer later adds to it without a move. What stays in place is kept."""
        if not self._analysing_open() or self.result["analysing"].get("error"):
            return False
        names = [member.get("name") for member in crew or []]
        if names == [member.get("name") for member in self.result.get("crew") or []]:
            return False
        adopt = self._keyed
        self._clear()
        self._adopt, self.kept = adopt, 0
        self.result["crew"] = list(crew or [])
        try:
            self._draw_analysing()
        finally:
            self._adopt = None
        return True

    def set_show_now(self, on):
        """OK: Show Now at the right end of the status line while a usable answer waits."""
        if not self._analysing_open() or self.result["analysing"].get("error"):
            return
        self.show_now = bool(on)
        self._update_keys()

    show_now = False

    def _keys_text(self):
        """The status line's right end: OK: Show Now while offered, and Back when the header
        has no room for it (Faces style beside four crew)."""
        parts = [self.SHOW_NOW] if self.show_now else []
        if getattr(self, "_back_label", None) is None:
            parts.append("{}: {}".format(self._back_key(), "Close" if self.result["analysing"].get("error")
                                         else "Cancel"))
        return self.HINT_SEP.join(parts)

    def _update_keys(self, commit=True):
        text = self._keys_text()
        if self._show_now is None:
            if not text:
                return
            body = self._body
            label = self._helpers(0)[2]
            self._show_now = label(body["x"], body["y"], body["w"], 36, text, self.SHOW_NOW_FONT,
                                   self.BOTTOM["secondary"], self.RIGHT, exact=True)
            self._show_now_state = (text, self.SHOW_NOW_FONT, self.BOTTOM["secondary"])
            if commit:
                self._commit()
            return
        self._set_label(self._show_now, text, self.SHOW_NOW_FONT, self.BOTTOM["secondary"], "_show_now_state")

    def show_problem(self, message, advice=None):
        """What went wrong, in the dock: the status line in the warning colour, the bar gone, the
        advice below on up to two lines. Back now closes."""
        if not self._analysing_open():
            return False
        state = self.result["analysing"]
        state["error"] = message
        b = self.BOTTOM
        head, font, lines, advice_font = self._problem_layout(message, advice)
        body, label = self._body, self._helpers(0)[2]
        old = self._status  # another font and colour: a new label, the old one goes once it is there
        for entries in (self._keyed or {}).values():
            entries[:] = [entry for entry in entries if entry[0] is not old]
        self._status = label(body["x"], body["y"], body["w"], 36, head, font, b["possible"], exact=True)
        self._status_state = (head, font, b["possible"])
        if lines and body["advice"] < 36:  # the advice right below: the status line a little shorter
            try:
                self._status.setHeight(max(1, int(round(body["advice"] * self._size[1] / 1080.0))))
            except (AttributeError, RuntimeError):
                pass
        for bar in (self._track, self._fill):
            self._restate(bar, color="00FFFFFF")
            try:
                bar.setColorDiffuse("00FFFFFF")
            except (AttributeError, RuntimeError):
                pass
        self.show_now = False
        self._update_keys(commit=False)
        back = getattr(self, "_back_label", None)
        if back is not None:
            text = "{}: Close".format(self._back_key())
            self._set_label(back, text, self.B_SMALL, b["secondary"], "_back_state")
            width = max(1, self._x(int(self._text_width(text, self.B_SMALL)) + 2))
            self._restate(back, w=width)
            try:
                back.setWidth(width)
            except (AttributeError, RuntimeError):
                pass
        top = body["y"] + body["advice"]
        step = self._advice_step(len(lines))
        for i, line in enumerate(lines):
            self._advice.append(label(body["x"], top + i * step, body["w"], step, line, advice_font,
                                      b["secondary"], exact=True))
        self._commit()
        if old in self.dynamic_controls:
            self.dynamic_controls.remove(old)
            self._remove([old])
        return True

    ADVICE_STEPS = (26,)               # the tightest advice line (font10 needs 23 px)

    def _advice_step(self, lines):
        """Advice line height: the body's own, tighter when that runs past the dock's bottom."""
        body = self._body
        room = body["bottom"] - (body["y"] + body["advice"])
        for step in (body["line"], 28) + self.ADVICE_STEPS:
            if lines * step <= room:
                return step
        return self.ADVICE_STEPS[-1]

    def _problem_layout(self, message, advice):
        """(status text, its font, advice lines, their font): never cut, never past the body."""
        body = self._body
        w = body["w"]
        rows = max(1, (body["bottom"] - (body["y"] + body["advice"])) // self.ADVICE_STEPS[-1])
        room = w  # the status line: what Back: Close at its right end leaves
        if getattr(self, "_back_label", None) is None:
            room -= int(self._text_width("{}: Close".format(self._back_key()), self.SHOW_NOW_FONT)) + 24
        if advice is None and self._text_width(message, self.STATUS_FONT) > room:
            for sep, keep in ((". ", "."), (": ", ""), (", ", "")):
                head, found, rest = message.partition(sep)
                if found and self._text_width(head + keep, self.STATUS_FONT) <= room:
                    message, advice = head + keep, rest[:1].upper() + rest[1:]
                    break
        font = self.STATUS_FONT
        if self._text_width(message, font) > room:
            font = self.ADVICE_FONT
        if not advice:
            return message, font, [], self.ADVICE_FONT
        for advice_font in (self.ADVICE_FONT, "font20_title"):
            lines = self._wrap(advice, w, advice_font)
            if len(lines) == 2:  # two even lines, never one word alone on the second
                even = self._lines(advice, w, advice_font)
                lines = even if len(even) == 2 else lines
            if len(lines) <= rows:
                return message, font, lines, advice_font
        return message, font, lines[:rows], advice_font

    def show_result(self, result, cast_loader=None, info_loader=None, on_title=None, partial=False, progress=None):
        """The answer into the same dock: what is already on screen in the same place stays (text,
        colour and width changed in place), the cards and buttons are added, the status line and
        the bar go once the new controls show."""
        if self.closed or _stopping():
            return False
        had_scan = bool(self.motion.sweeps)
        self.motion.pending = pending_faces(result, "unknown_boxes") if partial else None
        self.cast_loader, self.info_loader, self.on_title = cast_loader, info_loader, on_title
        adopt = self._keyed
        self._clear()
        self._adopt, self.kept = adopt, 0
        self._stay_down = True  # the dock stays where it was opened: no jump to the top
        self._partial, self._partial_fraction = partial, progress
        self.result = result
        try:
            self._render()
        finally:
            self._adopt = None
        if (partial or had_scan) and not self.closed and not _stopping():
            self.motion.underline(self, self._people)
        xbmc.log("Kodi X-Ray: answer drawn into the dock ({} controls kept)".format(self.kept), xbmc.LOGDEBUG)
        return True

    def refresh_result(self, result, partial=False, progress=None):
        """Form 1: update the existing strip, leaving an open cast or person page alone."""
        if self.closed or _stopping():
            return False
        self._partial = partial
        if partial:
            self.set_partial_progress(progress)
        elif self._partial_line:
            # The final snapshot can be identical. Retire just the two images
            # before the unchanged-result fast path, leaving focus untouched.
            controls = [c for c in self._partial_line[:2] if c in self.dynamic_controls]
            self._remove(controls)
            for control in controls:
                self.dynamic_controls.remove(control)
            self._partial_line = None
        previous, self.result = self.result, result
        if any(previous.get(k) != result.get(k) for k in ("media_key", "cast_scope", "gallery_ready")):
            self._cast_stale = True
        pending = pending_faces(result, "unknown_boxes") if partial else None
        # Keep established Cards slots, append arrivals in screen order. The
        # same actor can occur twice, and an uncertain name can be corrected.
        remaining = self._screen_order(result.get("people", []))
        people = []
        for old in self._people:
            actor = old.get("actor", {})
            identity = actor.get("id") or actor.get("name")
            index = self._person_index(remaining, identity, old.get("bbox"))
            if index is not None:
                people.append(remaining.pop(index))
        people.extend(remaining)
        unknown = int(result.get("unknown_faces") or 0) if self.settings.get("show_unknown") else 0
        same_picture = all(previous.get(k) == result.get(k) for k in ("media_key", "timestamp", "source", "frame"))
        if same_picture and people == self._people and unknown == self._unknown and all(
                previous.get(k) == result.get(k) for k in ("crew", "cast_scope", "unknown_boxes")):
            self.motion.replace(self, pending)
            return True  # only counters, timings or engine order changed
        self.motion.pending = pending
        arrivals = [p for p in people if not any(
            p.get("bbox") == old.get("bbox") and
            (p.get("actor", {}).get("id") or p.get("actor", {}).get("name")) ==
            (old.get("actor", {}).get("id") or old.get("actor", {}).get("name"))
            for old in self._people)] if same_picture else []
        self._people, self._unknown = people, unknown
        # Form 1: only a refresh of this paused picture can prefer its visible
        # card positions. A new render (or switching from Cards) starts fresh.
        prior = self._face_cards if self.style == "faces" and same_picture else None
        self._faces_top = None
        self._place_dock(getattr(self, "_stay_down", False), prior)
        if self.settings.get("panel_style") == "faces":
            self.style = "faces" if self._face_cards is not None else "bottom"
        if self.view == "strip":
            focus = self._strip_focus()
            self._clear(retain=True)  # cards, crew and header that stay in place are kept
            self._draw_strip(focus)
            if not self.closed and not _stopping():
                self.motion.underline(self, arrivals)
        return True

    # Form 1 A (owner): a small line under X-RAY while more results are pending.
    # A stationary centre mark means activity with no known fraction.
    PARTIAL_W, PARTIAL_H = 96, 4

    def _partial_segment(self):
        fraction = self._partial_fraction
        if fraction is None or not 0 <= fraction < 1:
            return 36, 24
        return 0, min(self.PARTIAL_W - 1, round(self.PARTIAL_W * fraction))

    def _draw_partial(self, block, Y, left, y):
        if self._prelim or not self._partial or self._recording is not None:
            return
        b = self.BOTTOM
        track, ink = ("FF46606B", "FF8FE0D0") if b == OverlayWindow.BOTTOM else (b["rule"], b["accent"])
        offset, width = self._partial_segment()
        rail = block(left, y + 37, self.PARTIAL_W, self.PARTIAL_H, track)
        fill = block(left + offset, y + 37, width, self.PARTIAL_H, ink if width else track)
        self._partial_line = (rail, fill, left, Y(y + 37), track, ink)

    def set_partial_progress(self, fraction):
        """Keep the latest value while browsing. Update live controls only on a pixel change."""
        if self.closed or not self._partial or fraction == self._partial_fraction:
            return
        old_offset, old_width = self._partial_segment()
        self._partial_fraction = fraction
        if not self._partial_line or _stopping():
            return
        _, fill, left, top, track, ink = self._partial_line
        offset, width = self._partial_segment()
        try:
            if offset != old_offset:
                fill.setPosition(self._x(left + offset), top)
            if width != old_width:
                fill.setWidth(max(1, self._x(width)))
            if bool(width) != bool(old_width):
                fill.setColorDiffuse(ink if width else track)
            self._restate(fill, bounds=(self._x(left + offset), top, max(1, self._x(width)),
                                        max(1, round(self.PARTIAL_H * self._size[1] / 1080.0))),
                          color=ink if width else track)
        except (AttributeError, RuntimeError):
            pass

    @staticmethod
    def _person_index(items, identity, box=None):
        same_person = same_box = None
        for i, item in enumerate(items):
            actor = item.get("actor") or item
            same = identity and identity == (actor.get("id") or actor.get("name"))
            if box and item.get("bbox") == box:
                if same:
                    return i
                same_box = i
            if same and same_person is None:
                same_person = i
        return same_person if same_person is not None else same_box

    def _strip_focus(self):
        entry = self.selectables[self.selected]
        if entry["kind"] != "person":
            return self.selected
        return {"section": entry.get("section", "cast"), "slot": entry.get("slot", entry["col"]),
                "identity": entry["id"] or entry["name"], "box": entry.get("bbox")}

    # -- a short message on the panel, never Kodi's toast (owner, 2026-12-12) -----------------
    NOTICE_H = 52
    _notice = None

    def _panel_span(self):
        """(top, bottom) of what the panel covers now, in design units."""
        if self.view == "cast":
            return self.A_TOP, 1080
        if self.view == "info":
            return self.I_Y, self.I_Y + self.I_H
        if self.style == "faces" and self.view != "analysing" or (self.view == "analysing" and self.style == "faces"):
            if getattr(self, "_faces_top", False) and self.view != "analysing":
                crew = self.merged_crew(self.result.get("crew"))
                return 0, self.T_FACES_H if crew else self.T_FACES_H_NO_CREW
            return self._faces_dock_top(), 1080
        if getattr(self, "_bottom_shift", 0) < 0:
            return 0, self.T_CARDS_H
        return self.B_TOP, 1080

    def hide_for_capture(self):
        """Hidden while the video picture is taken: on LibreELEC (CB1, Kodi 22) RenderCapture
        returns the picture with Kodi's GUI on it, and the dock's crew photos were found as faces
        on screen (owner, 2026-12-13). One Home property hides every control, as abort does.
        True when it was shown (show_after_capture brings it back)."""
        try:
            home = xbmcgui.Window(10000)
            if self.closed or home.getProperty(PANEL_PROPERTY) != self.token:
                return False
            home.clearProperty(PANEL_PROPERTY)
            return True
        except Exception:
            return False

    def show_after_capture(self):
        try:
            if not self.closed:
                xbmcgui.Window(10000).setProperty(PANEL_PROPERTY, self.token)
        except Exception:
            pass

    def notice(self, text, seconds=4.0):
        """A one-line message on a band against the panel's edge, gone after `seconds`."""
        if self.closed or _stopping() or not text:
            return False
        self._drop_notice()
        top, bottom = self._panel_span()
        y = top - self.NOTICE_H if top >= self.NOTICE_H else bottom
        X, Y = self._helpers(0)[0], self._helpers(0)[1]
        b = self.BOTTOM
        font = self.STATUS_FONT
        for smaller in ("font12", "font10"):
            font = smaller
            if self._text_width(text, font) <= self.B_RIGHT - self.B_LEFT:
                break
        controls = [xbmcgui.ControlImage(X(0), Y(y), X(1920), Y(self.NOTICE_H) - Y(0), self.white_texture,
                                         colorDiffuse=self._backdrop_colour()),
                    xbmcgui.ControlLabel(X(self.B_LEFT), Y(y + 8), X(self.B_RIGHT - self.B_LEFT), Y(36) - Y(0),
                                         text, font=font,
                                         textColor=b["possible"], alignment=0x00000004)]
        try:
            self.window.addControls(controls)
        except (AttributeError, RuntimeError, TypeError):
            return False
        for control in controls:
            try:
                control.setVisibleCondition(self._visible)
            except (AttributeError, RuntimeError, TypeError):
                pass
        self._notice = (controls, time.monotonic() + seconds, text)
        xbmc.log("Kodi X-Ray: panel says: {}".format(text), xbmc.LOGINFO)
        return True

    def _drop_notice(self):
        notice, self._notice = self._notice, None
        if notice:
            self._remove(notice[0])

    def animate(self):
        """Use existing service ticks for the transient marks and notice expiry."""
        if not self.closed and (self.motion.sweeps or self.motion.lines) and not _stopping():
            self.motion.animate(self, time.monotonic())
        notice = self._notice
        if notice and time.monotonic() >= notice[1] and not self.closed:
            self._drop_notice()

    # -- shared text helpers --------------------------------------------
    FONT_SIZES = {"font_flag": (18, True), "font10": (23, False), "font12": (25, False), "font13": (30, False), "font14": (33, False),
                  "font27": (27, False), "font20_title": (20, True), "font25_title": (25, True),
                  "font30_title": (30, True)}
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

    # A1 (owner, after 1.2.1): an independent colour scale for the displayed
    # percentage. Only the engine knows which acceptance checks failed.
    SCORE_BANDS = ((50, "FF81E4C1"), (36, "FF67C8F5"), (0, "FFB4C7D4"))
    MATCH_LABELS = (("small_region", "Small region", "FFFFD08A"),
                    ("low_similarity", "Low similarity", "FFFFAAA0"),
                    ("close_candidates", "Close candidates", "FFCCB9FF"))

    # A1 / C (owner): Estuary has no 16 px text style. The four static
    # labels are white masks at 2x resolution, like the tinted paging arrows.
    MATCH_WIDTHS = {"Small region": 96, "Low similarity": 106, "Close candidates": 128, "Possible": 64}
    MATCH_PAD = 7

    def _match_width(self, reasons):
        return max((self.MATCH_WIDTHS[text] + 2 * self.MATCH_PAD for text, _ in reasons), default=0)

    def _show_possible(self, person):
        return (self._score_on() and self.settings.get("match_details_show") != "score"
                and person.get("accepted") is False)

    def _match_labels(self, person):
        if person.get("accepted") is not False:
            return []
        reasons = person.get("match_reasons")
        if isinstance(reasons, list):
            labels = [(text, colour) for code, text, colour in self.MATCH_LABELS if code in reasons]
            if labels:
                return labels
        return [("Possible", self.BOTTOM["possible"])]  # older engines and saved results

    def score(self, person):
        if not self._show_match_score():
            return "", self.BOTTOM["secondary"]
        return self._score_value(person)

    def _score_value(self, person):
        similarity = person.get("similarity")
        if not isinstance(similarity, (int, float)):
            return "", self.BOTTOM["secondary"]
        if self.settings.get("match_score") == "statistics":
            text = "sim {} · gap {}".format(self._short(similarity), self._short(person.get("top2_margin", 0) or 0))
            return text, self.BOTTOM["accent"]
        percent = max(0, min(100, int(similarity * 100 + 1e-6)))
        return "{}%".format(percent), next(colour for start, colour in self.SCORE_BANDS if percent >= start)

    @staticmethod
    def _short(value):
        """0.42 -> ".42" (statistics stay readable in small cards)."""
        text = "{:.2f}".format(value)
        return text[1:] if text.startswith("0.") else text.replace("-0.", "-.")

    def _box_rect(self, box, picture=None):
        """Normalised face box -> GUI pixels, or None when it can't be mapped."""
        if not valid_box(box):
            return None
        picture = self.result if picture is None else picture
        width, height = self._size
        if picture.get("source") == "screen":
            # A screenshot is the whole screen: bars, zoom and shifts are baked in.
            vx, vy, vw, vh = 0.0, 0.0, float(width), float(height)
        else:
            frame = picture.get("frame", {"width": 1920, "height": 1080})
            # Kodi stretches its GUI over the whole screen, never the video: on a phone (or any screen
            # that isn't 16:9) the picture is placed in the screen's own pixels first.
            screen_w, screen_h = self._screen_size()
            view = compute_viewport(frame["width"], frame["height"], screen_w, screen_h, self._view_mode)
            sx, sy = width / float(screen_w), height / float(screen_h)
            vx, vy, vw, vh = view.x * sx, view.y * sy, view.w * sx, view.h * sy
        return (vx + box["x"] * vw, vy + box["y"] * vh, box["w"] * vw, box["h"] * vh)

    def _screen_size(self):
        """The screen in real pixels; the GUI's own size when Kodi doesn't tell."""
        try:
            size = int(xbmcgui.getScreenWidth()), int(xbmcgui.getScreenHeight())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            size = (0, 0)
        return size if min(size) > 0 else getattr(self, "_size", (1920, 1080))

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
    A_COLS = 5                        # All cast: 5 a row, two rows on screen, scrolls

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
            return self._label_control(X(x), Y(y), X(w), H(h), text, font, color, align | 0x00000004)

        def block(x, y, w, h, color, backdrop=False):
            if self._recording is not None:
                return None
            return self._image_control(X(x), Y(y), max(1, X(w)), max(1, H(h)), self.white_texture, color,
                                       backdrop=backdrop)

        def photo(x, y, w, h, source, dim=False):
            if self._recording is not None:
                return
            if source and self.settings.get("show_portrait"):
                self._image_control(X(x), Y(y), X(w), H(h), source, "B3FFFFFF" if dim else "FFFFFFFF", 1)
                return
            block(x, y, w, h, c["tile"])
            cx = x + w // 2
            block(cx - 9, y + 20 * h // 102, 18, 18 * h // 102, c["silhouette"])
            block(cx - 17, y + 43 * h // 102, 34, 24 * h // 102, c["silhouette"])

        def selectable(kind, row, col, x, y, w, h, person_id=None, name=None, fill=None, focus_fill=None,
                       section=None, slot=None, item=None, base=True):
            base = block(x, y, w, h, fill or c["card"]) if base else None  # None: only the focus frame
            entry = {"kind": kind, "row": row, "col": col, "id": person_id, "fill": fill,
                     "name": name, "base": base, "x": x, "y": y, "w": w, "h": h,
                     "gui": (X(x), Y(y), X(w), H(h))}  # where a mouse click lands on it
            if base is not None and self._recording is None:  # the focused fill, under the texts
                entry["focus_base"] = self._focus_control(X(x), Y(y), X(w), H(h),
                                                          focus_fill or c["card_focus"], len(self.selectables))
            if item is not None:
                entry["item"] = item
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
            self._frame_geometry = lambda e: [
                (X(e["x"]), Y(e["y"]), X(e["w"]), Y(t) - Y(0)),
                (X(e["x"]), Y(e["y"] + e["h"] - t), X(e["w"]), Y(t) - Y(0)),
                (X(e["x"]), Y(e["y"]), X(t), Y(e["h"]) - Y(0)),
                (X(e["x"] + e["w"] - t), Y(e["y"]), X(t), Y(e["h"]) - Y(0)),
            ]
            for index, entry in enumerate(self.selectables):
                # A face card's edge on the face frame takes the card's fill: one outline there.
                joined = self.JOINED_EDGE.get(entry.get("attach"))
                entry["frame"] = [
                    self._focus_control(x, y, w, h, entry.get("focus_fill") if edge == joined and entry.get(
                        "focus_fill") else frame_color, index)
                    for edge, (x, y, w, h) in enumerate(self._frame_geometry(entry))]
            self.frame = []
            self.selected = 0
            self._pending_focus = focus_index

        return X, Y, label, block, photo, selectable, finish

    def _clear(self, now=False, retain=False, keep_focus=False):
        """Start a new draw. The old controls stay on screen until _commit has put the new
        ones over them (no empty frame between the two: that was the flicker on Style);
        now=True (closing) only forgets them: the closed dialog took them off the screen."""
        self._partial_line = None
        self.motion.reset_draw()
        if now:
            self.motion.pending = None
        stale = list(getattr(self, "_stale", None) or []) + list(self.dynamic_controls)
        self._old_layers = None if now else {control: i for i, control in enumerate(stale)}
        self._draw_layers = [] if retain else None
        self._adopt = self._keyed if retain else None
        if retain:
            self.kept = 0
        self._stale = [] if now else stale
        self.dynamic_controls = []
        self._backdrop = None
        self.selectables = []
        self.click_extras = []
        self.frame = []
        self._pending, self._pending_focus = [], None
        self._keyed = {}
        if not keep_focus:
            self._draw_no += 1  # old target indices may now refer to different people
        self._conditions, self._reveal = {}, []
        self._focus_parts, self._moved = [], None

    # -- strip view ------------------------------------------------------
    # Key hints in Title Case (the owner's choice, 2026-12-11)
    OPEN_LABELS = {"library": "OK: Your Films", "pov": "OK: Open in POV", "fen": "OK: Open in Fen",
                   "umbrella": "OK: Open in Umbrella",
                   "tmdbhelper": "OK: Open in TMDb Helper", "none": None}

    def _hint_items(self, *parts):
        """Short key hints: what OK does, Back, the style key, the resume key."""
        opener = self._opener()
        items = list(parts)
        if opener:
            items.insert(0, opener)
        items.append("Back: Return to X-Ray" if self.view == "cast" else "Back: Close")
        items.append("{}: Play".format(self.settings.get("key_name") or "Play"))
        return items

    def _opener(self):
        if self.settings.get("info_first"):
            return "OK: Info"
        return self.OPEN_LABELS.get(self.settings.get("person_page", "library"), "OK: Open")

    def _hint(self, *parts):
        return " · ".join(self._hint_items(*parts))

    # Key hints as plain text (sol, 2026-12-11): "Esc: Close" right after X-RAY; the rest right-aligned,
    # "OK: Open in POV · F5: Play", only "Play" stands out (brand colour, as the score).
    HINT_SEP = " \u00b7 "

    def _back_key(self):
        return "Back"  # Esc/Backspace on a keyboard are mapped to Back by Kodi or the user (owner, 2026-12-11)

    def _key_pairs(self, mode="strip"):
        """(left pair, right pairs): (key, action, play?)."""
        opener = self._opener()
        ok = [("OK", opener.split(": ", 1)[1], False)] if opener else []
        play = [(self._play_key() or "Play", "Play", True)]
        if mode == "tab":
            return (self._back_key(), "Return to X-Ray", False), [("OK", "Switch List", False)]
        if mode == "grid":
            scroll = [("Up/Down", "Scroll", False)] if self._cast_scrolls else []  # arrows draw tiny in Kodi
            return (self._back_key(), "Return to X-Ray", False), scroll + ok + play
        return (self._back_key(), "Close", False), ok  # Play is the fourth box

    def _hint_parts(self, pairs):
        """(text, font, colour) runs of a hint line."""
        b = self.BOTTOM
        runs = []
        for i, (key, action, play) in enumerate(pairs):
            sep = self.HINT_SEP if i else ""
            if play:
                runs.append((sep + key + ": ", self.B_SMALL, b["secondary"]))
                runs.append((action, "font12", self.PANEL["brand"]))
            else:
                runs.append((sep + key + ": " + action, self.B_SMALL, b["secondary"]))
        return runs

    def _pairs_width(self, pairs):
        return sum(int(self._text_width(t, f)) + 2 for t, f, _ in self._hint_parts(pairs))

    def _key_hints(self, label, block, pairs, x, y, controls=None):
        """Draws the hint line from x on a 36 px row; returns the right end. Everything before
        "Play" is one right-aligned label, so Kodi's narrower text never leaves a gap before it.
        In the loading dock only Back is shown, as Back: Cancel, where the answer's Back will be."""
        if self._prelim:
            back = self._back_key()
            pairs = [(key, "Cancel", False) for key, _action, _play in pairs if key == back]
            if not pairs:
                return x
        runs = self._hint_parts(pairs)
        play = runs.pop() if pairs and pairs[-1][2] else None
        if runs:
            text = "".join(t for t, _, _ in runs)
            w = sum(int(self._text_width(t, f)) + 2 for t, f, _ in runs)
            control = label(x, y, w, 36, text, self.B_SMALL, runs[0][2], self.RIGHT if play else 0, exact=True)
            if self._prelim:
                self._back_label = control
                self._back_state = (text, self.B_SMALL, runs[0][2])
            if controls is not None:
                controls.append(control)
            x += w
        if play:
            w = int(self._text_width(play[0], play[1])) + 2
            control = label(x, y, w, 36, play[0], play[1], play[2], exact=True)
            if controls is not None:
                controls.append(control)
            x += w
        return x

    def _draw_strip(self, focus, commit=True):
        """Two passes: the first only collects texts so every grouped text type gets one font
        size, the second draws. Person names are not grouped: each one fits on its own (C6)."""
        # Resolve a progressive update before committing, so focus never flashes
        # on a different person. Crew page size can change in crowded Faces.
        anchor = focus if isinstance(focus, dict) else None
        self._page_anchor = anchor
        if anchor:
            focus = 0
        self._recording, self._group_font = {}, {}
        try:
            self._draw_style(focus)
            for group, entries in self._recording.items():
                self._group_font[group] = self._uniform(entries)
        finally:
            self._recording = None
            self.selectables, self.frame = [], []  # the measuring pass registered them too
        self._draw_style(focus)
        self._page_anchor = None
        if anchor:
            entries = [(i, e) for i, e in enumerate(self.selectables) if e["kind"] == "person"
                       and e.get("section", "cast") == anchor["section"]]
            if entries:
                slot = self._person_index([e for _, e in entries], anchor["identity"], anchor["box"])
                if slot is None:
                    slot = min(anchor["slot"], len(entries) - 1)
                self._pending_focus = entries[slot][0]
        if commit:
            self._commit()

    def _uniform(self, entries):
        """Largest font in the chain that shows every text of the group whole."""
        chain, max_lines = entries[0][2], entries[0][3]
        for font in chain:
            if all(self._fit_lines(text, width, font, max_lines) for text, width, _, _ in entries):
                return font
        return chain[-1]

    def _fit_lines(self, text, width, font, max_lines):
        """Lines of `text` in `font` within `width` and `max_lines`, words never broken; None if
        it cannot. Beyond two lines (a crew name such as "Destin Daniel Cretton") it wraps word by word."""
        lines = self._lines(text, width, font)
        if len(lines) <= 2:
            return lines
        pieces = [piece for word in text.split() for piece in self._hyphen_parts(word)]
        if max_lines >= 3 and all(self._text_width(piece, font) <= width for piece in pieces):
            lines = self._wrap(text, width, font)
            if len(lines) <= max_lines:
                return lines
        return None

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
            band = (0, self.T_CARDS_H) if self._bottom_shift < 0 else (self.B_TOP, 1080)
            self._draw_frames(block, band)  # never inside the panel
        self._draw_bottom(focus)

    HEAD = 4  # header buttons come first among the selectables: All cast, Style, Score, Play
    STYLE_NAMES = {"bottom": "Cards", "faces": "Faces"}  # "bottom" stays the setting value
    def _score_on(self):
        return self.settings.get("show_score", True) and self.settings.get("match_score") != "hidden"

    def _show_match_score(self):
        return self._score_on() and self.settings.get("match_details_show") != "labels"

    # -- design C1 "Arctic Slate": colours and fonts of both strip styles ------
    # Colours setting (sol, 2026-12-11). Every colour is opaque except backdrop (alpha from
    # the Panel opacity setting) and dock_tint (the Crew dock, drawn over the backdrop).
    PALETTE_TOKENS = ("backdrop", "card", "card_focus", "crew", "band", "crew_focus", "focus", "primary",
                      "secondary", "accent", "tag", "possible", "rule", "empty", "empty_accent", "portrait",
                      "silhouette", "dark", "dock_tint")
    PALETTES = {
        "estuary": ("E6141C26", "FF202B36", "FF203747", "FF222D3B", "FF303D4D", "FF263949", "FF12A0C7",
                    "FFFFFFFF", "FFB8BDC4", "FF63C9E5", "FF48331D", "FFFFD18A", "FF526273", "FF1B2530",
                    "FF8C9FB2", "FF586979", "FF141C26", "FF0C1118", "8C29384B"),
        # the former C1 colours: tests and design previews only (not in Settings)
        "arctic": ("E6111B24", "FF1A303C", "FF294656", "FF242B41", "FF303B55", "FF353F60", "FF8AD6DA",
                   "FFEDF3F5", "FFBACAD2", "FF8AD6DA", "FF493323", "FFFFD498", "FF51616F", "FF172631",
                   "FF536F81", "FF5A6B74", "FF111B24", "FF111B24", "992A3650"),
        "oxblood": ("E6231018", "FF3A1C25", "FF512632", "FF42202A", "FF522A34", "FF582933", "FFFF687A",
                    "FFFFF3F5", "FFE5BCC4", "FFFF9DA9", "FF57351C", "FFFFD18A", "FF82505B", "FF2B151D",
                    "FFC37A88", "FF8C5662", "FF341922", "FF170A0E", "9951212D"),
        "violet": ("E619171F", "FF272530", "FF373047", "FF2D2738", "FF3D334B", "FF3C304C", "FFC2AAF7",
                   "FFF6F2FA", "FFC5BACD", "FFCDBAF9", "FF48331E", "FFFFD38C", "FF665B73", "FF221E2A",
                   "FFA698B9", "FF685D74", "FF19171F", "FF100D16", "993B304C"),
        "pine": ("E6121D1B", "FF1E302B", "FF274038", "FF23352E", "FF30443A", "FF2D4439", "FF84E0B1",
                 "FFF1F7F3", "FFB9CEC3", "FF9CE7C0", "FF46341E", "FFFFD38D", "FF526D60", "FF192923",
                 "FF8EA99A", "FF546D61", "FF121D1B", "FF0B1511", "992C423A"),
    }
    BOTTOM = dict(zip(PALETTE_TOKENS, PALETTES["estuary"]))

    def _apply_palette(self, name):
        """The Colours setting: the panel's colours for this panel (class defaults stay Estuary)."""
        b = dict(zip(self.PALETTE_TOKENS, self.PALETTES.get(name) or self.PALETTES["estuary"]))
        self.BOTTOM = b
        self.MARK = {"accepted": b["focus"], "possible": b["possible"]}
        self.PANEL = dict(OverlayWindow.PANEL, card=b["card"], card_focus=b["card_focus"], focus=b["focus"],
                          brand=b["accent"], primary=b["primary"], secondary=b["secondary"], rule=b["rule"],
                          tile=b["portrait"], silhouette=b["silhouette"], possible=b["possible"])

    B_TOP, B_ROW_Y, B_ROW_H = 796, 884, 184
    # Docked at the top: titles start at 16, cards 48..232, and the buttons and hints move below
    # the cards. Everything else keeps the bottom layout's coordinates, drawn 836 px higher.
    # X-Ray closes Kodi's OSD when it opens, so no room is kept for it (owner, 2026-12-12: the
    # empty 76 px band Kodi's Paused line used to own looked wrong).
    T_OSD, T_SHIFT = 0, 16 - 852
    T_CARDS_H, T_ROW_Y = 300, 252     # Cards: backdrop 0..300, buttons at 252
    T_FACES_H, T_FACES_H_NO_CREW = 244, 144
    # Side margins (owner, 2026-12-12: the panel had too much room at the left and right): 36 px,
    # so four cast cards and three crew tiles fit one row with the cards at their full size.
    B_LEFT, B_RIGHT = 36, 1884
    B_CAST_W, B_CREW_W, B_GAP = 280, 216, 8
    B_SEP, B_CREW_X = 16, 32          # separator and Crew start, after the cast area used
    B_CAST_N, B_CREW_N = 4, 3         # one row each; more page with Left/Right and the arrows
    B_FRAME = 4
    B_NAME = ("font25_title", "font12", "font10")       # names: 25 bold, two lines reserved
    B_SCORE, B_SMALL = "font12", "font10"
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
        anchor = getattr(self, "_page_anchor", None)
        if anchor and anchor["section"] == name:
            index = self._person_index(items, anchor["identity"], anchor["box"])
            if index is not None:
                page = index // per
        self._pages[name] = page
        shown = items[page * per:(page + 1) * per]
        self._sections[name] = (len(shown), page, pages)
        return shown, page, pages

    # Which faces matter when the panel must cover one: a recognised person most, a Possible
    # match less. Faces nobody matched are never drawn, so they never move the panel (owner,
    # 2026-12-12: unseen boxes low in the frame sent the panel up onto a recognised face).
    COVER_WEIGHT = {"accepted": 1.0, "possible": 0.7}
    COVER_MARGIN = 0.1  # the top must be clearly better: on a tie the panel stays at the bottom

    def _weighted_faces(self):
        weighted = []
        for person in self._people:
            rect = self._face_rect(person)
            if rect:
                kind = "possible" if person.get("accepted") is False else "accepted"
                weighted.append((self._units(rect), self.COVER_WEIGHT[kind]))
        return weighted

    def _covered(self, top, bottom):
        """How much of the faces the full-width band top..bottom hides: the hidden share of each
        face (0..1, so a small face counts as much as a big one) times its weight."""
        cost = 0.0
        for (fx, fy, fw, fh), weight in self._weighted_faces():
            if fw <= 0 or fh <= 0:
                continue
            hidden = max(0.0, min(fy + fh, bottom) - max(fy, top)) / fh
            cost += weight * hidden
        return cost

    def _goes_up(self, low_band, high_band):
        """True when the panel at the top hides clearly less than at the bottom."""
        low = self._covered(*low_band)
        return low > 0 and self._covered(*high_band) + self.COVER_MARGIN < low

    JUMP_HIDDEN = 0.25  # from the loading dock to the top only when it hides this much of a face

    def _hides_much(self, top, bottom):
        """True when the band top..bottom hides at least JUMP_HIDDEN of one face."""
        return any(max(0.0, min(fy + fh, bottom) - max(fy, top)) / fh >= self.JUMP_HIDDEN
                   for (fx, fy, fw, fh), _ in self._weighted_faces() if fw > 0 and fh > 0)

    def _place_dock(self, down, prior=None):
        """Top or bottom for both styles. `down`: the panel opened as the loading dock at the
        bottom, so it moves only when that dock hides much of a face (a jump is worth it then)."""
        faces_top = self._faces_dock_goes_up()
        if down and faces_top and not self._hides_much(self._faces_dock_top(), 1080):
            faces_top = False
        wanted = self._faces_wanted()
        if faces_top != getattr(self, "_faces_top", None) or not hasattr(self, "_face_cards") \
                or (wanted and getattr(self, "_faces_pending", False)):
            self._faces_top = faces_top
            # 1.4.6: the card search (up to 500 ms on a crowded frame, CB1) only for Faces; Cards
            # works it out when the Style key asks for Faces.
            self._faces_pending = not wanted
            self._face_cards = None if not wanted else self._place_cards(prior) if prior else self._place_cards()
        shift = self._bottom_dock_shift()
        if down and shift and not self._hides_much(self.B_TOP, 1080):
            shift = 0
        self._bottom_shift = shift

    def _bottom_dock_shift(self):
        """Panel at the top of the screen when that hides less of the faces than at the bottom."""
        return self.T_SHIFT if self._goes_up((self.B_TOP, 1080), (0, self.T_CARDS_H)) else 0

    def _faces_dock_goes_up(self):
        crew = self.merged_crew(self.result.get("crew"))
        high = self.T_FACES_H if crew else self.T_FACES_H_NO_CREW
        return self._goes_up((self._faces_dock_top(), 1080), (0, high))

    def _draw_bottom(self, focus):
        b = self.BOTTOM
        cast, cast_page, cast_pages = self._page("cast", list(self._people), self.B_CAST_N)
        crew, crew_page, crew_pages = self._page("crew", self.merged_crew(self.result.get("crew")), self.B_CREW_N)
        self._crew_per = self.B_CREW_N
        X, Y, label, block, photo, selectable, finish = self._helpers(self._bottom_shift, self.B_FRAME, b["focus"])
        up = self._bottom_shift < 0
        if up:  # at the top (drawn 760 px higher): backdrop from the screen edge, OSD zone kept clear,
            top = -self.T_SHIFT  # buttons below the cards, a rule on the edge facing the picture
            self._backdrop = block(0, top, 1920, self.T_CARDS_H, self._backdrop_colour(), backdrop=True)
            block(0, top + self.T_CARDS_H - 2, 1920, 2, b["rule"])
            self._bottom_header(label, selectable, block, Y, None, top + self.T_ROW_Y, crew=len(crew))
        else:
            self._backdrop = block(0, self.B_TOP, 1920, 1080 - self.B_TOP, self._backdrop_colour(), backdrop=True)
            rule_end = self._crew_left(len(crew)) - self.C_DOCK_PAD - 16 if crew else self.B_RIGHT
            self._bottom_header(label, selectable, block, Y, rule_end, crew=len(crew))
        if self._prelim:
            # The loading dock: the body left of the crew holds the status line and the bar
            # (they end where the rule does: 16 px before the crew dock).
            self._body = {"x": self.B_LEFT, "y": self.B_ROW_Y, "w": rule_end - self.B_LEFT, "bar": 64,
                          "advice": 44, "line": 32, "bottom": 1068}
            if crew:
                self._crew_dock(X, Y, label, block, selectable, crew, crew_page, crew_pages, 0, 0)
            return
        y = self.B_ROW_Y
        slots = min(len(self._people), self.B_CAST_N)
        full = self.B_CAST_N * self.B_CAST_W + (self.B_CAST_N - 1) * self.B_GAP
        cast_end = self.B_LEFT + (slots * self.B_CAST_W + (slots - 1) * self.B_GAP if slots else full)
        # Paged like the crew: the left arrow takes the title's place, the right one ends on the
        # last card's edge (the margin is too narrow for an arrow beside the title).
        title_x = self.B_LEFT + self.CREW_TITLE_SHIFT if cast_pages > 1 else self.B_LEFT
        self._section_title(label, title_x, 852, 30, "On Screen", cast_page, cast_pages,
                            total=len(self._people), per=self.B_CAST_N)
        self._page_arrows(X, Y, block, 852, cast_page, cast_pages, self.B_LEFT,
                          self.B_LEFT + full - self.ARROW_BOX[0], section="cast")
        if cast:
            for col, person in enumerate(cast):
                x = self.B_LEFT + col * (self.B_CAST_W + self.B_GAP)
                self._bottom_card(X, Y, label, block, selectable, col, x, y, person)
        else:
            self._bottom_empty(label, block, self.B_LEFT, y, full, self.B_ROW_H)
        if crew:
            tint = (-self.T_SHIFT, self.T_FACES_H) if up else None
            self._crew_dock(X, Y, label, block, selectable, crew, crew_page, crew_pages, 0, len(cast), tint=tint)
        if focus is None:
            focus = self.HEAD if cast else 0  # nobody matched: All cast is the next step
        finish(focus)

    # F1-F3 / red, green, yellow on the header boxes, in the panel's own language (sol, 2026-12-11):
    # a 4 px left edge in the remote colour (like the empty card's edge), "F1:" in small secondary
    # text before the label, the two centred as one line. No chips.
    KEY_EDGES = ("FFE5484D", "FF46A758", "FFF5C542", "FF3E8EDE")  # red, green, yellow, blue (F1-F4)

    def _play_key(self):
        """The X-Ray key's short name: "F4", "F5", "Blue"... (it also closes and resumes)."""
        name = self.settings.get("key_name") or ""
        if name.startswith("Remote ") and name.endswith(" button"):
            return name[7:-7].capitalize()
        return name

    def _play_is_blue(self):
        return self._play_key() in ("F4", "Blue")
    KEY_FONT = "font10"

    # Settings > Shortcut keys (owner, 2026-12-11): one of the two, never both.
    def _key_style(self):
        return "colours" if self.settings.get("shortcut_keys") == "colours" else "fkeys"

    def _key_prefix(self, index):
        if index == 3:  # Play: the X-Ray key, whatever it is; no colour edge unless it is blue
            key = self._play_key()
            if not key or (self._key_style() == "colours" and self._play_is_blue()):
                return ""
            return key + ":"
        return "F{}:".format(index + 1) if self._key_style() == "fkeys" else ""

    def _has_edge(self, index):
        return self._key_style() == "colours" and (index < 3 or self._play_is_blue())

    DETAILS_BUTTON = ("Match details: Off", "Match details: On")

    def _box_width(self, index, text):
        key = self._key_prefix(index)
        kw = int(self._text_width(key, self.KEY_FONT)) + 6 if key else 0
        edge = 4 if self._has_edge(index) else 0
        pad = self.BOX_STEPS[self._box_step()][0]
        # Match details keeps its width when F3 switches between On and Off.
        choices = self.DETAILS_BUTTON if text in self.DETAILS_BUTTON else (text,)
        return edge + pad + kw + int(max(self._text_width(choice, "font12") for choice in choices))

    # (padding inside a box, gap between boxes): normal, then two squeezes for a long header row
    BOX_STEPS = ((32, 8), (22, 8), (16, 4))

    def _box_step(self):
        return getattr(self, "_tight_boxes", 0) or 0

    def _fit_boxes(self, room):
        """The first box step whose row fits in `room` (the last one if none does)."""
        for step in range(len(self.BOX_STEPS)):
            self._tight_boxes = step
            if self._buttons_width() <= room:
                return step
        return step

    def _key_box_text(self, label, block, index, x, y, w, text, colour):
        """F keys: "F1:" before the label; colour buttons: the coloured left edge. Centred."""
        b = self.BOTTOM
        edge = 0
        if self._has_edge(index):
            block(x, y, 4, 36, self.KEY_EDGES[index % len(self.KEY_EDGES)])
            edge = 4
        key = self._key_prefix(index)
        kw = int(self._text_width(key, self.KEY_FONT)) + 6 if key else 0
        tw = int(self._text_width(text, "font12"))
        start = x + edge + max(8, (w - edge - (kw + tw)) // 2)
        if key:
            label(start, y + 1, kw, 36, key, self.KEY_FONT, b["secondary"], exact=True)
        label(start + kw, y, tw + 4, 36, text, "font12", colour, exact=True)

    BOX_KINDS = ("cast", "style", "score", "play")

    def _button_texts(self):
        return (self._cast_button_text(), "Style: " + self.STYLE_NAMES.get(self.style, "Bottom"),
                self.DETAILS_BUTTON[1 if self._score_on() else 0], "Play")

    def _buttons_width(self):
        gap = self.BOX_STEPS[self._box_step()][1]
        return sum(self._box_width(i, t) for i, t in enumerate(self._button_texts())) + gap * 3

    def _buttons(self, label, selectable, row, y, x, block):
        """All cast, Style, Match details, Play: reachable with the arrows and OK, or F1-F4 / the colour
        buttons (Play is the X-Ray key: blue F4 by default). Returns the right end."""
        b = self.BOTTOM
        for col, (kind, text) in enumerate(zip(self.BOX_KINDS, self._button_texts())):
            w = self._box_width(col, text)
            if self._prelim and kind != "play":  # the loading dock: only Play, where it will stay
                x += w + self.BOX_STEPS[self._box_step()][1]
                continue
            selectable(kind, row, col, x, y, w, 36, fill=b["crew"], focus_fill=b["crew_focus"])
            self._key_box_text(label, block, col, x, y, w, text, self.PANEL["brand"] if kind == "play" else b["primary"])
            x += w + self.BOX_STEPS[self._box_step()][1]
        return x - self.BOX_STEPS[self._box_step()][1]

    def _bottom_header(self, label, selectable, block, Y, rule_end=B_RIGHT, y=808, crew=0):
        """X-RAY, Back, the three buttons, key hints right, a thin rule below (it stops before the
        Crew dock; none when rule_end is None)."""
        b = self.BOTTOM
        left = self.B_LEFT
        label(left, y, 108, 36, "X-RAY", "font30_title", b["primary"], exact=True)
        self._draw_partial(block, Y, left, y)
        back, right = self._key_pairs()
        # The row stops 16 px before the Crew dock. Too long for that (four crew, F4: Play, Episode
        # Cast), Back: Close joins the hints over the dock and the buttons follow X-RAY.
        limit = self._crew_left(crew) - self.C_DOCK_PAD - 16 if crew else self.B_RIGHT
        self._tight_boxes = 0
        if left + 112 + self._pairs_width([back]) + 24 + self._buttons_width() <= limit:
            self._key_hints(label, block, [back], left + 112, y)
            x = left + 112 + self._pairs_width([back]) + 24  # where the answer's buttons start
        else:
            x, right = left + 116, [back] + right
            self._fit_boxes(limit - x)  # then less padding in each box
        end = self._buttons(label, selectable, -1, y, x, block)
        # Over the Crew dock the hints sit in the strip between the panel's top and the dock's tint,
        # centred in it (equal space above and below; owner, 2026-12-11). At the top dock (no rule)
        # they stay on the button row.
        dock_y = (self.B_TOP + 852 - self.C_DOCK_PAD) // 2 - 18 if crew and rule_end is not None else y
        self._dock_hints(label, block, right, y, crew, end + 24, dock_y)
        if rule_end is not None:
            block(left, 852, rule_end - left, 1, b["rule"])

    def _dock_hints(self, label, block, pairs, y, crew, min_x, dock_y=None):
        """Over the Crew dock the hints sit on its columns (owner, 2026-12-11): each starts where a
        crew tile does ("Crew" and the first tile when there is room), from the first column clear
        of the buttons. Without a dock, or when they do not fit, right-aligned to the panel edge."""
        pitch = self.C_W + self.B_GAP
        columns = [self._crew_left(crew) + i * pitch for i in range(crew)] if crew else []
        widths = [self._pairs_width([p]) for p in pairs]
        for first, start in enumerate(columns):
            if start < min_x:
                continue
            xs, x = [], start
            for i, w in enumerate(widths):
                column = columns[first + i] if first + i < len(columns) else None
                x = column if column is not None and (not xs or x + 16 <= column) else (x + 16 if xs else x)
                xs.append(x)
                x += w
            if x <= self.B_RIGHT:
                for pair, x in zip(pairs, xs):
                    self._key_hints(label, block, [pair], x, y if dock_y is None else dock_y)
                return
        self._key_hints(label, block, pairs, self.B_RIGHT - self._pairs_width(pairs), y)

    # Page arrows (owner, 2026-12-11; sol): a slate box with a triangle beside a paged section's
    # title, only where a page exists that way. Pure indicators: Right/Left past the row end turn
    # the page as before. A PNG, not a glyph: the skin fonts have no \u25c0 \u25b6.
    ARROW_BOX, ARROW_TRI = (40, 30), (14, 20)
    CREW_RIGHT_ARROW, CREW_TITLE_SHIFT = 1844, 52  # ends on the last tile's edge; left arrow takes the title's place

    def _page_arrows(self, X, Y, block, y, page, pages, left_x, right_x, section=None):
        if pages <= 1 or self._recording is not None:
            return
        b = self.BOTTOM
        bw, bh = self.ARROW_BOX
        tw, th = self.ARROW_TRI
        for x, shown, name in ((left_x, page > 0, "arrow-left"), (right_x, page + 1 < pages, "arrow-right")):
            if not shown:
                continue
            block(x, y, bw, bh, b["card"])
            if section:  # a mouse click turns the page; the keys go past the row end as before
                self.click_extras.append(((X(x), Y(y), X(bw), Y(bh) - Y(0)),
                                          ("page", section, -1 if name == "arrow-left" else 1)))
            source = os.path.join(os.path.dirname(self.white_texture), name + ".png")
            self._image_control(X(x + (bw - tw) // 2), Y(y + (bh - th) // 2), X(tw), Y(th) - Y(0), source,
                                b["primary"])

    def _section_title(self, label, x, y, h, text, page, pages, below=False, total=None, per=None):
        """Section title; when the section pages, which of how many are shown beside it (or below):
        "1\u20133 of 4", as the All Cast counter (owner, 2026-12-11: "1/2" said nothing)."""
        b = self.BOTTOM
        width = int(self._text_width(text, "font25_title")) + 4
        label(x, y, width, h, text, "font25_title", b["primary"], exact=True)
        if pages > 1:
            if total and per:
                first, last = page * per + 1, min(total, (page + 1) * per)
                count = "{} of {}".format(first, total) if first == last else \
                    "{}\u2013{} of {}".format(first, last, total)
            else:
                count = "{}/{}".format(page + 1, pages)
            w = int(self._text_width(count, self.B_SMALL)) + 4
            where = (x, y + h + 13, w, 30) if below else (x + width + 10, y, w, h)
            label(*where, text=count, font=self.B_SMALL, color=b["secondary"], exact=True)

    def _portrait(self, X, Y, block, x, y, w, h, source, dim=False):
        """Portrait (2:3) or the silhouette placeholder."""
        if self._recording is not None:
            return
        b = self.BOTTOM
        if source and self.settings.get("show_portrait"):
            self._image_control(X(x), Y(y), X(w), Y(h) - Y(0), source, self.B_DIM if dim else "FFFFFFFF", 1)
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
    GAP_ROLE, GAP_SCORE = 6, 8
    # One text rhythm everywhere (sol): each line in a box of this height, text centred in it.
    LINE_BOX = {"font10": 28, "font12": 30, "font25_title": 30, "font27": 34, "font13": 36,
                "font30_title": 36, "font14": 40}

    def _stack(self, label, x, y, w, h, groups, gaps=None, align=None):
        """Groups of lines [(lines, font, colour[, line box]), ...] as one block centred in
        (x, y, w, h); each line centred in its box; GAP_ROLE before the second group, GAP_SCORE after."""
        gaps = list(gaps or (self.GAP_ROLE, self.GAP_SCORE))
        groups = [(g[0], g[1], g[2], g[3] if len(g) > 3 else self.LINE_BOX.get(g[1], 30)) for g in groups if g[0]]
        height = sum(len(lines) * box for lines, _, _, box in groups)
        height += sum(gaps[min(i, len(gaps) - 1)] for i in range(len(groups) - 1))
        top = y + (h - height) // 2
        for i, (lines, font, colour, box) in enumerate(groups):
            if i:
                top += gaps[min(i - 1, len(gaps) - 1)]
            for line in lines:
                label(x, top, w, box, line, font, colour, self.CENTER if align is None else align, exact=True)
                top += box
        return height

    # A1: one type scale and one centred stack for both Cards and Faces.
    # Estuary's smallest native title is font_flag (18 px at 1080p).
    CAST_INSET, CAST_GAP = 12, 8
    CAST_PHOTO = (84, 126)
    CAST_ROLE, CAST_PERCENT = "font20_title", "font_flag"
    # C6 (owner, 2026-12-17): a person's name is always bold, 25 by default. Only a name that
    # does not fit shrinks, on its own, to bold 20 and then bold 18; other names never follow it.
    NAME_FONTS = ("font25_title", "font20_title", "font_flag")
    NAME_EXTRA_BOX = 26  # the extra line of a name even bold 18 cannot show in its lines: tighter rows
    # Name and role fonts, line heights, then role gap, group gap and detail height.
    # Preserve the name size when only the number of reasons changes.
    CAST_STEPS = (
        ("font25_title", CAST_ROLE, 30, 24, 6, 8, 22),
        ("font25_title", CAST_ROLE, 27, 22, 4, 5, 20),
        ("font25_title", CAST_ROLE, 26, 21, 2, 3, 19),
        ("font20_title", CAST_ROLE, 23, 22, 3, 4, 20),
        ("font20_title", CAST_ROLE, 20, 20, 2, 3, 19),
        ("font20_title", CAST_ROLE, 19, 19, 2, 1, 18),
        ("font_flag", CAST_ROLE, 23, 22, 3, 4, 20),
        ("font_flag", CAST_ROLE, 20, 20, 2, 3, 19),
        ("font_flag", CAST_ROLE, 19, 19, 2, 1, 18),
    )

    def _actor_column(self, width, portrait):
        return width - 2 * self.CAST_INSET - (self.CAST_PHOTO[0] + self.CAST_GAP if portrait else 0)

    def _actor_layout(self, person, column, faces=False):
        """Fit once with all details present. Visibility re-centres the remaining lines
        without resizing the photo or moving any Faces card."""
        name = person.get("actor", {}).get("name", "")
        options = self._role_options(person)
        reasons = self._match_labels(person)
        value, ink = self._score_value(person)
        score_font = self.CAST_PERCENT
        if self._text_width(value, score_font) > column:
            value = value.split(" · gap")[0]
        # A short name should look the same in both styles. Tighten gaps before
        # reducing type, and allow a third line for a middle name.
        for step in self.CAST_STEPS:
            nf, rf, nh, rh, role_gap, gap, detail_h = step
            names = self._fit_lines(name, column, nf, 3)
            roles = []
            for option in options:
                roles = self._fit_lines(option, column, rf, 3)
                if roles:
                    break
            if step == self.CAST_STEPS[-1]:
                names = names or self._wrap(name, column, nf)
                if options and not roles:
                    roles = self._wrap(options[-1], column, rf)
            if not names or (options and not roles):
                continue
            # Prefer the concise role when the first option includes a second job.
            if options and len(roles) > 2 and len(options) > 1:
                roles = self._fit_lines(options[-1], column, rf, 2) or roles
            if faces:
                role_gap = min(role_gap, 4)
            score_h = 21 if gap >= 4 else 18
            height = len(names) * nh + (role_gap + len(roles) * rh if roles else 0)
            height += len(reasons) * detail_h + (gap if reasons else 0) + (gap + score_h if value else 0)
            # A long identity may use the whole Cards height in either style.
            limit = self.B_ROW_H - 16 if len(names) + len(roles) > 2 else self.F_CARD_H - 14
            if faces and len(self._people) > self.B_CAST_N:
                limit = 126
            if height <= limit:
                break
        # With six identity lines, fit two short reasons in the strip above
        # the portrait. This keeps all three reasons and the complete names.
        pair = height > self.B_ROW_H - 12 and len(reasons) == 3 and not faces
        if pair:
            height -= detail_h
        if not faces and height > self.B_ROW_H - 12:
            # Pathological metadata beyond six lines: mark a continued name or
            # role instead of silently dropping its ending. Info keeps the full text.
            while height > self.B_ROW_H - 12 and (len(roles) > 1 or len(names) > 1):
                lines, step = (roles, rh) if len(roles) > 1 else (names, nh)
                lines.pop()
                font = rf if lines is roles else nf
                last = lines[-1]
                while last and self._text_width(last + "…", font) > column:
                    last = last[:-1]
                lines[-1] = last.rstrip() + "…"
                height -= step
        identity = [(text, nf, self.BOTTOM["primary"], nh, 0) for text in names]
        identity.extend((text, rf, self.BOTTOM["secondary"], rh, role_gap if i == 0 else 0)
                        for i, text in enumerate(roles))
        details = (reasons, detail_h, pair, gap, (value, score_font, ink, score_h))
        return height, identity, details

    def _reason_background(self, colour):
        # Mix the preview tint over the opaque card, independent of focus and
        # panel opacity. 37/255 is the box alpha used in the approved design.
        card = bytes.fromhex(self.BOTTOM["card"][2:])
        ink = bytes.fromhex(colour[2:])
        return "FF" + "".join("{:02X}".format((218 * bg + 37 * fg + 127) // 255) for bg, fg in zip(card, ink))

    def _reason_box(self, X, Y, block, x, top, width, line_h, text, colour):
        # Keep a two-pixel gap between adjacent tinted backgrounds.
        box_h = min(21, line_h - 2)
        block(x, top + (line_h - box_h) // 2, width, box_h, self._reason_background(colour))
        ink = min(self.MATCH_WIDTHS[text], width - 4)
        filename = "match-" + text.lower().replace(" ", "-") + ".png"
        source = os.path.join(os.path.dirname(self.white_texture), filename)
        self._image_control(X(x + (width - ink) // 2), Y(top + (line_h - 17) // 2),
                            X(ink), Y(18) - Y(0), source, colour)

    def _actor_content(self, X, Y, label, block, card, person, layout, portrait):
        if self._recording is not None:
            return
        x, y, w, h = card
        show_labels = self._show_possible(person)
        if portrait:
            pw, ph = self.CAST_PHOTO
            self._portrait(X, Y, block, x + w - self.CAST_INSET - pw, y + (h - ph) // 2,
                           pw, ph, person.get("portrait"), dim=show_labels)
        column = self._actor_column(w, portrait)
        left = x + self.CAST_INSET
        height, identity, details = layout
        reasons, detail_h, pair, gap, (value, score_font, ink, score_h) = details
        if reasons and not show_labels:
            height -= (len(reasons) - int(pair)) * detail_h + gap
            reasons = []
        if value and not self._show_match_score():
            height -= gap + score_h
            value = ""
            if pair and reasons and height + detail_h <= h - 12:
                # The freed score row fits the third box beside the portrait.
                height += detail_h
                pair = False
        top = y + (h - height) // 2
        if reasons:
            width = min(column, self._match_width(reasons))
            if pair:
                # The extra-long Cards layout fits two boxes above the portrait.
                width = min(width, (w - 2 * self.CAST_INSET - self.CAST_GAP) // 2)
                cx = x + (w - 2 * width - self.CAST_GAP) // 2
                for text, colour in reasons[:2]:
                    self._reason_box(X, Y, block, cx, top, width, detail_h, text, colour)
                    cx += width + self.CAST_GAP
                top += detail_h
                reasons = reasons[2:]
            for text, colour in reasons:
                self._reason_box(X, Y, block, left + (column - width) // 2, top, width, detail_h, text, colour)
                top += detail_h
            top += gap
        for text, font, colour, line_h, before in identity:
            top += before
            label(left, top, column, line_h, text, font, colour, self.CENTER, exact=True)
            top += line_h
        if value:
            label(left, top + gap, column, score_h, value, score_font, ink, self.CENTER, exact=True)

    def _bottom_card(self, X, Y, label, block, selectable, col, x, y, item):
        b = self.BOTTOM
        w, h = self.B_CAST_W, self.B_ROW_H
        actor = item.get("actor", {})
        name = actor.get("name", "")
        selectable("person", 0, col, x, y, w, h, actor.get("id"), name, fill=b["card"],
                   focus_fill=b["card_focus"], section="cast", slot=col,
                   item=self._info_item(name, item.get("roles"), item.get("portrait")))
        self.selectables[-1]["bbox"] = item.get("bbox")
        if self._recording is None:
            layout = self._actor_layout(item, self._actor_column(w, True))
            self._actor_content(X, Y, label, block, (x, y, w, h), item, layout, True)

    C_W, C_H = 220, 184               # one crew tile for both styles (sol)
    C_BAND, C_INSET = 36, 14          # job band; the portrait's inset on the left, top and bottom
    C_PHOTO = (80, 120)               # (184 - 36 - 2 * 14) = 120 tall
    C_GAP = 6                         # C6: after the portrait and before the tile's right edge
    C_TEXT = 220 - 14 - 80 - 2 * C_GAP  # 114: the area right of the portrait, name centred in it

    def _crew_tile(self, X, Y, label, block, x, y, member):
        """Crew tile, unlike a cast card: the job on a band across the top, the portrait on the
        left and the name left-aligned beside it (sol). One 72x108 portrait on every tile."""
        b = self.BOTTOM
        block(x, y, self.C_W, self.C_BAND, b["band"])
        label(x + 8, y + 4, self.C_W - 16, 28, " & ".join(member["jobs"]), "font10", b["primary"], self.CENTER,
              exact=True)
        pw, ph = self.C_PHOTO
        self._portrait(X, Y, block, x + self.C_INSET, y + self.C_BAND + self.C_INSET, pw, ph, member.get("image"))
        if self._recording is not None:
            return
        font, lines = self._name_fit(member["name"], self.C_TEXT, self.NAME_FONTS)
        area = self.C_H - self.C_BAND
        box = self.LINE_BOX.get(font, 30) if len(lines) <= 3 else self.NAME_EXTRA_BOX
        self._stack(label, x + self.C_INSET + pw + self.C_GAP, y + self.C_BAND, self.C_TEXT, area,
                    [(lines, font, b["primary"], min(box, area // len(lines)))])

    def _crew_dock(self, X, Y, label, block, selectable, crew, page, pages, row, first_col, dy=0, tint=None):
        """Credits dock (sol V2), the same in both styles: crew flush with the right margin in
        film order, on a tint that runs to the screen edge. Returns its left edge (T)."""
        b = self.BOTTOM
        left = self._crew_left(len(crew))
        pad = self.C_DOCK_PAD  # an edge-anchored corner (sol): 12 px left of and above the title and
        ty, th = tint or (852 - pad, 1080 - (852 - pad))  # tiles, then to the right and bottom (top
        block(left - pad, ty, 1920 - (left - pad), th, b["dock_tint"])  # when docked up) screen edges
        title_x = left + self.CREW_TITLE_SHIFT if pages > 1 else left  # same place on every page
        self._section_title(label, title_x, 852 + dy, 30, "Crew", page, pages,
                            total=len(self.merged_crew(self.result.get("crew"))), per=self._crew_per)
        self._page_arrows(X, Y, block, 852 + dy, page, pages, left, self.CREW_RIGHT_ARROW, section="crew")
        for slot, member in enumerate(crew):
            x = left + slot * (self.C_W + self.B_GAP)
            selectable("person", row, first_col + slot, x, 884 + dy, self.C_W, self.C_H, member.get("id"),
                       member["name"], fill=b["crew"], focus_fill=b["crew_focus"], section="crew", slot=slot,
                       item=self._info_item(member["name"], [" & ".join(member["jobs"])], member.get("image")))
            self._crew_tile(X, Y, label, block, x, 884 + dy, member)
        return left - pad

    C_DOCK_PAD = 12                   # Crew dock: 12 px left of and above its title and tiles

    def _crew_left(self, count):
        return self.B_RIGHT + self.B_GAP - (self.C_W + self.B_GAP) * count

    def _bottom_empty(self, label, block, x, y, w, h):
        """Where the cast cards would be: says plainly that nobody was recognised (not selectable)."""
        b = self.BOTTOM
        block(x, y, w, h, b["empty"])
        block(x, y, 4, h, b["empty_accent"])
        tx, tw = x + 40, w - 64
        top = y + (h - (34 + 7 + 30)) // 2  # the two lines centred as one block
        label(tx, top, tw, 34, "No one recognised", "font30_title", b["primary"], exact=True)
        second = "Open {} to browse credits".format(self._cast_button_text())
        if self._unknown:
            longer = "{} face{} found, none matched \u00b7 {}".format(
                self._unknown, "" if self._unknown == 1 else "s", second)
            if self._text_width(longer, self.B_SMALL) <= tw:
                second = longer
        label(tx, top + 41, tw, 30, second, self.B_SMALL, b["secondary"], exact=True)

    # -- faces style: design F2 "Arctic Slate / Split dock" -----------------
    F_CARD_W, F_CARD_MAX, F_CARD_H, F_WIDEN = 202, 282, 146, 16  # compact; the 84x126 photo is the anchor
    F_PAD, F_MARGIN = 12, 36           # around faces; screen margin (the panel's B_LEFT)
    F_MAX_CARDS = 8                    # owner, 2026-12-13: Faces never gives up on a crowd
    F_CARD_GAP = 16                    # card off the frame: the focus frame is whole on four sides
    F_LINE_T, F_LINE_EDGE = 2, 1       # a card away from its face: a line in the frame's colours
    F_LINE_CLEAR = 8                   # a line's distance from other frames and cards
    F_DOCK_H, F_DOCK_H_NO_CREW = 240, 144  # with crew: 12 px above the Crew title as below the tiles

    def _faces_dock_top(self):
        crew = self.merged_crew(self.result.get("crew"))
        return 1080 - (self.F_DOCK_H if crew else self.F_DOCK_H_NO_CREW)

    F_WORD_MAX = 420

    def _face_layout(self, person):
        """Size the text column independently of the Score toggle. Keep the narrow
        placements for short names, widen for longer words and active reasons."""
        name = person.get("actor", {}).get("name", "")
        portrait = self.settings.get("show_portrait") and person.get("portrait")
        options = self._role_options(person)
        required = self._match_width(self._match_labels(person))
        if self.settings.get("match_score") == "statistics":
            required = max(required, self._text_width(self._score_value(person)[0], self.CAST_PERCENT))
        steps = list(range(self.F_CARD_W, self.F_CARD_MAX + 1, self.F_WIDEN))
        wide = list(range(self.F_CARD_MAX + self.F_WIDEN, self.F_WORD_MAX, self.F_WIDEN)) + [self.F_WORD_MAX]
        name_width = self._text_width(name, self.B_NAME[0])
        for width in steps + wide:
            column = self._actor_column(width, portrait)
            if column < required or not self._fit_lines(name, column, self.B_NAME[0], 3):
                continue
            if not options or any(self._text_width(text, self.CAST_ROLE) <= column for text in options):
                break
            if width >= self.F_CARD_MAX or name_width <= column:
                if any(self._fit_lines(text, column, self.CAST_ROLE, 2) for text in options):
                    break
        layout = self._actor_layout(person, column, faces=True)
        # Keep the compact 1.2.1 footprint for crowds and narrow cards.
        compact = not portrait or width == self.F_CARD_W or len(self._people) > self.B_CAST_N
        minimum = 138 if compact else self.F_CARD_H
        return width, max(minimum, layout[0] + 12), layout

    def _faces_wanted(self):
        return self.settings.get("panel_style") == "faces" or getattr(self, "style", None) == "faces"

    def _ensure_face_cards(self):
        """Faces placement left out for Cards: worked out now (the Style key)."""
        if getattr(self, "_faces_pending", False):
            self._faces_pending = False
            self._face_cards = self._place_cards()

    def _place_cards(self, prior=None):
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
        ids = [str(p.get("actor", {}).get("id") or p.get("actor", {}).get("name") or "") for p in people]
        anchors = {}
        for old, face, side, card, old_layout in prior or ():
            actor = old.get("actor", {})
            identity = str(actor.get("id") or actor.get("name") or "")
            for i, box in enumerate(faces):
                if identity and ids[i] == identity and box == face:
                    anchors[i] = (side, card, old_layout if old == people[i] else None)
                    break

        def placement(i, side, card):
            layout = layouts[i]
            if i in anchors and card == anchors[i][1] and anchors[i][2] is not None:
                layout = anchors[i][2]  # preserve the original type and spacing on an unchanged tile
            return people[i], faces[i], side, card, layout

        sorted_faces = sorted(range(len(people)), key=lambda i: (faces[i][0], faces[i][1], ids[i]))
        frames = [self._frame_box(f) for f in faces]
        sizes = [l[:2] for l in layouts]
        dock = self._faces_band()
        # The 16 px off the dock first, then up to the dock itself.
        bands = [dock, (dock[0] - 16 if getattr(self, "_faces_top", False) else dock[0],
                        dock[1] if getattr(self, "_faces_top", False) else dock[1] + 16)]
        self._face_lines, self._dock_cards_end = {}, 0
        for band in bands:
            found = self._search_cards(sorted_faces, faces, frames, sizes, guards, band, anchors)
            if found:
                self._face_lines = {card: path for _, (side, card, path, _) in found.items()}
                placed = [placement(i, found[i][0], found[i][1]) for i in sorted_faces]
                return sorted(placed, key=lambda p: (p[3][0] + p[3][2] / 2.0, p[3][1]))
        # The last resort (owner, 2026-12-13): a face with no place on the picture (one filling it,
        # or a small face in a crowd where every place reads as a neighbour's) gets its card at the
        # left end of the dock, still joined by a line; the others are placed as usual.
        band = bands[-1]
        stuck = [i for i in sorted_faces
                 if not self._card_options(i, frames, sizes[i], guards, band, True, anchors)] or list(sorted_faces)
        docked = self._dock_cards(stuck, frames, sizes, anchors)
        if docked is None:
            return None
        rest = [i for i in sorted_faces if i not in docked]
        found = {}
        if rest:
            m = self.F_LINE_CLEAR
            walls = [self._grow(r, m) for card, path in docked.values()
                     for r in [card] + self._line_rects(path)]
            found = self._search_cards(rest, faces, frames, sizes, guards + walls, band, anchors)
            if not found:
                self._dock_cards_end = 0
                return None
        self._face_lines = {card: path for card, path in docked.values()}
        self._face_lines.update({card: path for _, (side, card, path, _) in found.items()})
        placed = [placement(i, "dock", docked[i][0]) for i in docked] + \
                 [placement(i, found[i][0], found[i][1]) for i in rest]
        return sorted(placed, key=lambda p: (p[3][0] + p[3][2] / 2.0, p[3][1]))

    F_DOCK_CARDS, F_DOCK_CARDS_W = 2, 700
    _crew_per = 3  # crew tiles a page (fewer when face cards stand in the dock)

    def _dock_cards(self, order, frames, sizes, anchors):
        """{face: (card, line points)}: the same cards standing at the left end of the dock, left to
        right as the faces are; X-RAY and the buttons move right of them. The line leaves the card
        toward the picture, runs 24 px off the dock to under (or over) the face and into its frame.
        None when they don't fit there or a line would touch another face."""
        if len(order) > self.F_DOCK_CARDS or \
                sum(sizes[i][0] for i in order) + 8 * (len(order) - 1) > self.F_DOCK_CARDS_W:
            return None
        up = getattr(self, "_faces_top", False)
        crew = self.merged_crew(self.result.get("crew"))
        top, end = (0, self.T_FACES_H if crew else self.T_FACES_H_NO_CREW) if up else (self._faces_dock_top(), 1080)
        x, found, taken = self.F_MARGIN, {}, []
        m, inset = self.F_LINE_CLEAR, 2 * self.FRAME_T
        ordered = sorted(order, key=lambda k: frames[k][0])
        for k, i in enumerate(ordered):
            # Each line on its own lane, the leftmost card's farthest from the dock: lines never cross.
            step = 16 * (len(ordered) - 1 - k)
            cw, ch = sizes[i]
            # A fifth person can trigger the compact layout. Keep an
            # unchanged dock card centred at its original height if it fits.
            if i in anchors:
                side, old, layout = anchors[i]
                if side == "dock" and layout and old[2] == cw and ch < old[3] <= end - top - 16 \
                        and old[:2] == (x, top + (end - top - old[3]) // 2):
                    ch = old[3]
            if ch > end - top - 16:
                return None
            card = (x, top + (end - top - ch) // 2, cw, ch)
            fx, fy, fw, fh = frames[i]
            cx = x + cw // 2
            ex = int(min(max(fx + inset, cx), fx + fw - inset))
            if up:
                port, edge, lane = card[1] + ch, max(fy, end), end + 24 + step
                lane = min(lane, edge)
            else:
                port, edge, lane = card[1], min(fy + fh, top), top - 24 - step
                lane = max(lane, edge)
            path = [(cx, port), (cx, lane), (ex, lane), (ex, edge)] if ex != cx else [(cx, port), (cx, edge)]
            path = [p for k, p in enumerate(path) if k == 0 or p != path[k - 1]]
            rects = self._line_rects(path)
            foreign = [self._grow(f, m) for j, f in enumerate(frames) if j != i]
            if any(self._hit(r, f) for r in rects for f in foreign + taken):
                return None
            found[i] = (card, path)
            taken += [self._grow(card, m)] + [self._grow(r, m) for r in rects]
            x += cw + 8
        self._dock_cards_end = x - 8 + 24  # X-RAY and the buttons start 24 px after the cards
        return found

    # -- card placement (owner and Sol, 2026-12-13) ------------------------------------------------
    # Every card is joined to its face by a line, a short one across the gap when it sits beside it.
    # A card never reads as someone else's: its own frame is clearly the nearest. Lines run only
    # horizontally and vertically and keep 8 px off every other frame, card and line.
    F_OWN_MARGIN, F_NEAR_EDGE = 12, 32
    F_GRID, F_GRID_MAX, F_KEEP = 24, 384, 8
    F_BEND, F_SHIFT_COST, F_ORDER_COST, F_SIDE_COST = 48, 0.25, 64, 8
    F_BUDGET, F_CHECKS, F_HARD_LIMIT = 0.06, 2048, 0.5

    @staticmethod
    def _point_rect(px, py, r):
        dx = max(r[0] - px, 0, px - (r[0] + r[2]))
        dy = max(r[1] - py, 0, py - (r[1] + r[3]))
        return (dx * dx + dy * dy) ** 0.5

    def _card_distance(self, card, frame):
        """Nearest of the card's four edge middles to the frame (a wide card's corner may reach
        toward a neighbour without making it look like theirs)."""
        x, y, w, h = card
        return min(self._point_rect(px, py, frame) for px, py in
                   ((x + w / 2.0, y), (x + w / 2.0, y + h), (x, y + h / 2.0), (x + w, y + h / 2.0)))

    @staticmethod
    def _gap(a, b):
        dx = max(b[0] - (a[0] + a[2]), 0, a[0] - (b[0] + b[2]))
        dy = max(b[1] - (a[1] + a[3]), 0, a[1] - (b[1] + b[3]))
        return (dx * dx + dy * dy) ** 0.5

    def _owned(self, card, i, frames):
        """True when nobody would read the card as another face's: the gap to its own frame is
        clearly smaller than to any other (CB1, The Martian 0:42:30: a face at the screen edge)."""
        own = self._gap(card, frames[i])
        x, y, w, h = card
        for j, f in enumerate(frames):
            if j == i:
                continue
            if own + self.F_OWN_MARGIN > self._card_distance(card, f):
                return False
            fx, fy, fw, fh = f
            near = self.F_NEAR_EDGE
            # A foreign frame close across one edge, facing that edge's middle half.
            if fx < x + w * 0.75 and fx + fw > x + w * 0.25 and (0 <= fy - (y + h) <= near or 0 <= y - (fy + fh) <= near):
                return False
            if fy < y + h * 0.75 and fy + fh > y + h * 0.25 and (0 <= fx - (x + w) <= near or 0 <= x - (fx + fw) <= near):
                return False
        return True

    def _routes(self, frame, card):
        """Candidate lines from the card to the frame: straight, one bend, two bends."""
        fx, fy, fw, fh = frame
        x, y, w, h = card
        inset = 2 * self.FRAME_T
        routes = []
        # Straight across a shared span.
        lo, hi = max(y, fy + inset), min(y + h, fy + fh - inset)
        if hi - lo >= 8:
            m = int((lo + hi) // 2)
            if x >= fx + fw:
                routes.append([(x, m), (fx + fw, m)])
            elif x + w <= fx:
                routes.append([(x + w, m), (fx, m)])
        lo, hi = max(x, fx + inset), min(x + w, fx + fw - inset)
        if hi - lo >= 8:
            m = int((lo + hi) // 2)
            if y >= fy + fh:
                routes.append([(m, y), (m, fy + fh)])
            elif y + h <= fy:
                routes.append([(m, y + h), (m, fy)])
        if routes:
            return routes
        ports = (0.25, 0.5, 0.75)
        # One bend: out of the card's side across to above/below the frame, then into it.
        if y + h <= fy or y >= fy + fh:
            ey = fy if y + h <= fy else fy + fh
            for t in ports:
                py = int(y + h * t)
                ex = int(min(max(fx + inset, fx + fw * t), fx + fw - inset))
                if x >= fx + fw or x + w <= fx:
                    sx = x if x >= fx + fw else x + w
                    routes.append([(sx, py), (ex, py), (ex, ey)])
            for t in ports:  # two bends through the halfway channel
                px = int(x + w * t)
                ex = int(min(max(fx + inset, fx + fw * t), fx + fw - inset))
                sy = y + h if y + h <= fy else y
                mid = (sy + ey) // 2
                routes.append([(px, sy), (px, mid), (ex, mid), (ex, ey)])
        if x + w <= fx or x >= fx + fw:
            ex = fx if x + w <= fx else fx + fw
            for t in ports:
                px = int(x + w * t)
                ey = int(min(max(fy + inset, fy + fh * t), fy + fh - inset))
                if y >= fy + fh or y + h <= fy:
                    sy = y if y >= fy + fh else y + h
                    routes.append([(px, sy), (px, ey), (ex, ey)])
            for t in ports:
                py = int(y + h * t)
                ey = int(min(max(fy + inset, fy + fh * t), fy + fh - inset))
                sx = x + w if x + w <= fx else x
                mid = (sx + ex) // 2
                routes.append([(sx, py), (mid, py), (mid, ey), (ex, ey)])
        return routes

    def _route_cost(self, path):
        length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(path, path[1:]))
        return length + self.F_BEND * (len(path) - 2)

    def _card_options(self, i, frames, size, guards, band, free=False, anchors=None):
        """[(score, side, card, path, rects)]: places for face i, best first, at most F_KEEP a kind."""
        frame = frames[i]
        fx, fy, fw, fh = frame
        cw, ch = size
        m, g = self.F_LINE_CLEAR, self.F_CARD_GAP
        foreign = [self._grow(r, m) for j, r in enumerate(frames) if j != i] + \
                  [self._grow(r, m) for r in guards[len(frames):]]  # unknown faces too
        blocked = [r for j, r in enumerate(guards) if j != i]
        own = self._grow(frame, g - 1)

        def ok_card(card):
            x, y, w, h = card
            if x < self.F_MARGIN or y < band[0] or x + w > 1920 - self.F_MARGIN or y + h > band[1]:
                return False
            return not self._hit(card, own) and not any(self._hit(card, r) for r in blocked) \
                and self._owned(card, i, frames)

        def option(side, card, extra):
            best = None
            for path in self._routes(frame, card):
                rects = self._line_rects(path)
                if any(self._hit(r, f) for r in rects for f in foreign):
                    continue
                if any(r[1] < band[0] or r[1] + r[3] > band[1] + 16 for r in rects):
                    continue
                cost = self._route_cost(path)
                if best is None or cost < best[0]:
                    best = (cost, path, rects)
            if best is None:
                return None
            return (best[0] + extra, side, card, best[1], best[2])

        options = []
        # A previous grid position may no longer be in the shortlist. Even
        # when it is, the new frame can change ownership or block its line.
        # Keep a taller tile if a larger crowd would only have shrunk it.
        anchor = anchors.get(i) if anchors else None
        kept_option = None
        if anchor:
            side, card, old_layout = anchor
            fits = card[2:] == size or (old_layout and card[2] == cw and card[3] > ch)
            if side != "dock" and fits and ok_card(card):
                kept_option = option(side, card, 0)
                if kept_option:
                    options.append(kept_option)
        for rank, side in enumerate(("right", "left", "below", "above")):
            kept = int(bool(kept_option and kept_option[1] == side))
            span = (fh if side in ("left", "right") else fw) // 2
            offsets = range(0, span + 1, 16)
            if anchors and (not anchor or side == anchor[0]):
                # If the old spot is blocked, slide along the old side up
                # to the card edge. If the spot itself is valid, the edge
                # alternative can still make room for a neighbour's card.
                edge = (ch if side in ("left", "right") else cw) // 2
                if edge > span:
                    offsets = list(offsets if kept_option or not anchor else range(0, edge, 16)) + [edge]
            for d in offsets:
                if kept >= self.F_KEEP:
                    break
                for s in ((d, -d) if d else (0,)):
                    if side in ("left", "right"):
                        x = fx + fw + g if side == "right" else fx - cw - g
                        y = fy + fh / 2.0 - ch / 2.0 + s
                    else:
                        x = fx + fw / 2.0 - cw / 2.0 + s
                        y = fy + fh + g if side == "below" else fy - ch - g
                    card = (int(round(x)), int(round(y)), cw, ch)
                    if kept_option and kept_option[2] == card:
                        continue
                    if kept < self.F_KEEP and ok_card(card):
                        # Right first, as always; a slide costs a little, so centred wins a tie.
                        o = option(side, card, self.F_SIDE_COST * rank + self.F_SHIFT_COST * abs(s))
                        if o:
                            options.append(o)
                            kept += 1
        if len(options) >= 4 and not free:
            options.sort(key=lambda o: (o[0], o[2][1], o[2][0]))
            return options  # room beside the face: free places only when it is short of them
        cx, cy = fx + fw / 2.0, fy + fh / 2.0
        grid = []
        for y in range(int(band[0]), int(band[1]) - ch + 1, self.F_GRID):
            for x in range(self.F_MARGIN, 1920 - self.F_MARGIN - cw + 1, self.F_GRID):
                grid.append(((x + cw / 2.0 - cx) ** 2 + (y + ch / 2.0 - cy) ** 2, x, y))
        grid.sort()
        kept = int(bool(kept_option and kept_option[1] == "line"))
        for _, x, y in grid[:self.F_GRID_MAX]:
            if kept >= self.F_KEEP:
                break
            card = (x, y, cw, ch)
            if kept_option and kept_option[2] == card:
                continue
            if ok_card(card):
                o = option("line", card, self.F_SIDE_COST * 4 +
                           self.F_SHIFT_COST * abs(x + cw / 2.0 - (fx + fw / 2.0)))
                if o:
                    options.append(o)
                    kept += 1
        options.sort(key=lambda o: (o[0], o[2][1], o[2][0]))
        return options

    def _search_cards(self, order, faces, frames, sizes, guards, band, anchors):
        """The search with the places beside the faces; again with free places for every face
        when that finds nothing (a crowd where the places beside the faces block each other)."""
        for free in (False, True):
            found = self._search_once(order, faces, frames, sizes, guards, band, free, anchors)
            if found:
                return found
        return None

    def _search_once(self, order, faces, frames, sizes, guards, band, free, anchors):
        """{face: (side, card, path, rects)} with the lowest cost found within the budget, or None.
        Backtracking, the face with the fewest places first; a card or line never comes within 8 px
        of another card or line."""
        options = {i: self._card_options(i, frames, sizes[i], guards, band, free, anchors) for i in order}
        if not all(options.values()):
            return None
        began = time.monotonic()
        m = self.F_LINE_CLEAR
        rank = {i: k for k, i in enumerate(order)}
        # In the same bounded search prefer fewer changes, then the least
        # displacement, then the normal connector and ordering costs.
        movement = {}
        for i in order:
            if i in anchors:
                old = anchors[i][1]
                for _, _, rect, _, _ in options[i]:
                    movement[i, rect] = (rect != old, sum(abs(a - b) for a, b in zip(old, rect)))
                options[i].sort(key=lambda o: movement[i, o[2]])
        best = [None, (float("inf"), 0, 0) if movement else float("inf")]
        checks = [0]

        def clash(a, b):
            (_, _, ca, _, ra), (_, _, cb, _, rb) = a, b
            ga = [self._grow(ca, m)] + [self._grow(r, m) for r in ra]
            return any(self._hit(p, q) for p in ga for q in [cb] + rb)

        def inversions(i, o, placed):
            cost = 0
            for j, p in placed.items():
                if abs(faces[i][1] - faces[j][1]) < 64 and p[1] == o[1]:
                    if (rank[i] - rank[j]) * (o[2][0] - p[2][0]) < 0:
                        cost += self.F_ORDER_COST
            return cost

        def search(domains, placed, cost):
            checks[0] += 1
            spent = time.monotonic() - began
            # The budget ends the search for a better layout, never the search for a first one
            # (CB1 runs Python about three times slower than a PC), up to a hard limit.
            if cost >= best[1] or spent > self.F_HARD_LIMIT or \
                    best[0] is not None and (checks[0] > self.F_CHECKS or spent > self.F_BUDGET):
                return
            if not domains:
                best[0], best[1] = dict(placed), cost
                return
            i = min(domains, key=lambda k: (len(domains[k]), rank[k]))
            rest = {k: v for k, v in domains.items() if k != i}
            for o in domains[i]:
                if movement:
                    moved, distance = movement.get((i, o[2]), (0, 0))
                    score = (cost[0] + moved, cost[1] + distance, cost[2] + o[0] + inversions(i, o, placed))
                    if score >= best[1]:
                        continue
                narrowed = {k: [p for p in v if not clash(o, p)] for k, v in rest.items()}
                if not all(narrowed.values()):
                    continue
                if not movement:
                    score = cost + o[0] + inversions(i, o, placed)
                placed[i] = o
                search(narrowed, placed, score)
                del placed[i]

        search(options, {}, (0, 0, 0.0) if movement else 0.0)
        if best[0] is None:
            return None
        return {i: (o[1], o[2], o[3], o[4]) for i, o in best[0].items()}

    def _line_rects(self, path):
        """The rectangles of an elbow line through `path` (points), F_LINE_T + 2 rails wide."""
        t = self.F_LINE_T + 2 * self.F_LINE_EDGE
        rects = []
        for (x0, y0), (x1, y1) in zip(path, path[1:]):
            if y0 == y1:
                rects.append((min(x0, x1) - t // 2, y0 - t // 2, abs(x1 - x0) + t, t))
            else:
                rects.append((x0 - t // 2, min(y0, y1) - t // 2, t, abs(y1 - y0) + t))
        return rects

    @staticmethod
    def _grow(r, m):
        return (r[0] - m, r[1] - m, r[2] + 2 * m, r[3] + 2 * m)

    @staticmethod
    def _hit(a, b):
        return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]

    # -- face marker M2 "Fine Frame" -------------------------------------
    FRAME_GAP, FRAME_T, FRAME_EDGE = 4, 7, 2   # clear picture, whole frame, each dark rail (colour: 3)
    MARK = {"accepted": "FF8AD6DA", "possible": "FFFFD498"}  # Arctic; the Colours setting replaces it

    def _frame_box(self, face):
        """Outer edge of the frame around a face (design units, whole pixels)."""
        x, y, w, h = (int(round(v)) for v in face)
        o = self.FRAME_GAP + self.FRAME_T
        return (x - o, y - o, w + 2 * o, h + 2 * o)

    def _faces_band(self):
        """(top, bottom) the face cards may use: clear of the dock and 16 px off it."""
        if getattr(self, "_faces_top", False):
            crew = self.merged_crew(self.result.get("crew"))
            return (self.T_FACES_H if crew else self.T_FACES_H_NO_CREW) + 16, 1080 - self.F_MARGIN
        return self.F_MARGIN, self._faces_dock_top() - 16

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
            colour = self.MARK["possible" if self._show_possible(person) else "accepted"]
            frames.append(self._frame_rects(self._units(rect)) + (colour,))
        for rails, _, _ in frames:
            for r in rails:
                for piece in self._clip(r, band):
                    block(*piece, color=dark)
        for _, core, colour in frames:
            for r in core:
                for piece in self._clip(r, band):
                    block(*piece, color=colour)

    def _draw_lines(self, block, placed):
        """A card away from its face: an elbow line in the face frame's own colours (dark rails,
        the colour on top), so every scene keeps one look (owner, 2026-12-13)."""
        lines = getattr(self, "_face_lines", None) or {}
        dark = self.BOTTOM["dark"]
        drawn = []
        for person, face, side, card, layout in placed:
            path = lines.get(card)
            if not path:
                continue
            colour = self.MARK["possible" if self._show_possible(person) else "accepted"]
            drawn.append((self._line_rects(path), path, colour))
        for rects, _, _ in drawn:
            for r in rects:
                block(*r, color=dark)
        e = self.F_LINE_EDGE
        for rects, _, colour in drawn:
            for x, y, w, h in rects:
                block(x + e, y + e, w - 2 * e, h - 2 * e, color=colour)

    def _draw_faces(self, focus):
        """Cards beside their faces, never on one; buttons, hints and crew in a dock below."""
        b = self.BOTTOM
        X, Y, label, block, photo, selectable, finish = self._helpers(0, self.B_FRAME, b["focus"])
        placed = self._face_cards or []
        everyone = self.merged_crew(self.result.get("crew"))
        per_page = self.B_CREW_N
        start = getattr(self, "_dock_cards_end", 0) if not self._prelim else 0  # cards in the dock
        if start and self._draw_layers is None:
            # Cards in the dock move X-RAY, the buttons and maybe the crew: nothing of the loading
            # dock is kept, or a new backdrop would be drawn over kept text (CB1, 2026-12-13).
            self._adopt = None
        if start and everyone:
            # Cards in the dock: the crew shows fewer tiles a page, so the buttons keep their row.
            self._tight_boxes = 0
            need = start + self._buttons_width() + 2 * self.F_MARGIN
            while per_page > 1 and need > self._crew_left(min(per_page, len(everyone))) - self.C_DOCK_PAD:
                per_page -= 1
        crew, page, pages = self._page("crew", everyone, per_page)
        self._crew_per = per_page
        up = getattr(self, "_faces_top", False)
        if up:  # at the top: from the screen edge, Kodi's OSD zone kept clear, a rule facing the picture
            top, end = 0, (self.T_FACES_H if crew else self.T_FACES_H_NO_CREW)
            area = self.T_OSD
        else:
            top, end = self._faces_dock_top(), 1080
            area = top
        self._draw_frames(block, (top, end))
        self._backdrop = block(0, top, 1920, end - top, self._backdrop_colour(), backdrop=True)
        if up:
            block(0, end - 2, 1920, 2, b["rule"])
        # X-RAY, the buttons and two hint lines centred in the space left of the crew dock
        right = self._crew_left(len(crew)) - self.C_DOCK_PAD if crew else 1920
        group = 52 + 36  # X-RAY row, then one row of key hints
        back, pairs = self._key_pairs()
        back_w = self._pairs_width([back]) + 24
        room = right - start - 2 * self.F_MARGIN  # a margin to the screen edge and to the dock
        # Use the existing compact button padding before moving Back. In the loading
        # dock the next row belongs to the status and error advice.
        self._fit_boxes(room - 116 - back_w)
        buttons_w = self._buttons_width()
        stacked = False
        if 116 + back_w + buttons_w > room:
            pairs, back_w = [back] + pairs, 0
            self._fit_boxes(room - 116)
            buttons_w = self._buttons_width()
            if 116 + buttons_w > room:  # the buttons get a row of their own
                stacked, group = True, 52 + 52 + 36
        width = max(116 + back_w, buttons_w) if stacked else 116 + back_w + buttons_w
        left, y0 = start + (right - start) // 2 - width // 2, area + (end - area - group) // 2  # centred
        label(left, y0, 108, 36, "X-RAY", "font30_title", b["primary"], 0 if stacked else self.CENTER, exact=True)
        self._draw_partial(block, Y, left, y0)
        if back_w:
            self._key_hints(label, block, [back], left + 116, y0)
        if stacked:
            self._buttons(label, selectable, 1, y0 + 52, left, block)
            y0 += 52
        else:
            self._buttons(label, selectable, 1, y0, left + 116 + back_w, block)
        if self._prelim:
            # The loading dock: the status line on the hint row, the bar below it, as wide as the
            # X-RAY row above; problem advice below the status line, as far as the dock goes.
            y = y0 + 52
            self._body = {"x": left, "y": y, "w": width, "bar": 44, "advice": 32, "line": 30, "bottom": end - 2}
        else:
            self._key_hints(label, block, pairs, left + (width - self._pairs_width(pairs)) // 2, y0 + 52)
        if crew:
            if up:
                self._crew_dock(X, Y, label, block, selectable, crew, page, pages, 1, self.HEAD, dy=self.T_SHIFT,
                                tint=(0, self.T_FACES_H))
            else:
                self._crew_dock(X, Y, label, block, selectable, crew, page, pages, 1, self.HEAD)
        if self._prelim:
            return
        self._draw_lines(block, placed)
        for col, (person, face, side, card, layout) in enumerate(placed):
            self._face_card(X, Y, label, block, selectable, col, card, person, layout)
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
        actor = person.get("actor", {})
        selectable("person", 0, col, x, y, w, h, actor.get("id"), actor.get("name", ""), fill=b["card"],
                   focus_fill=b["card_focus"],
                   item=self._info_item(actor.get("name", ""), person.get("roles"), person.get("portrait")))
        self.selectables[-1]["bbox"] = person.get("bbox")
        portrait = self.settings.get("show_portrait") and person.get("portrait")
        self._actor_content(X, Y, label, block, card, person, layout[2], portrait)

    # -- all cast view: design C1 (sol), 12 per page in a 6 x 2 grid ---------
    A_TOP, A_TILE_W, A_TILE_H, A_COL, A_ROW, A_GRID_Y = 484, 352, 240, 366, 252, 580  # 36..1852, bar at 1868
    A_ROLE = ("font12", "font10")

    def _name_fit(self, name, width, fonts):
        """(font, lines): the largest font that shows the name whole in up to three lines (a
        middle name gets its own line before the type shrinks). A name even the last font cannot
        show so takes a fourth line; only a giant word is broken between letters."""
        for font in fonts:
            lines = self._fit_lines(name, width, font, 3)
            if lines:
                return font, lines
        font = fonts[-1]
        return font, self._fit_lines(name, width, font, 4) or self._wrap(name, width, font)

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

    @staticmethod
    def _hyphen_parts(word):
        """"Horder-Payton" as "Horder-" and "Payton": where a long name may break (CB1, 2026-12-12)."""
        parts = re.findall(r"[^-]+-*|-+", word)
        return parts or [word]

    def _wrap(self, text, width, font):
        """Greedy word wrap; a word wider than `width` breaks after a hyphen, and only a part
        still too wide is broken between letters."""
        lines = []
        pieces = []  # (text, joined to the one before without a space)
        for word in text.split():
            parts = self._hyphen_parts(word) if self._text_width(word, font) > width else [word]
            for index, part in enumerate(parts):
                glued = index > 0
                while self._text_width(part, font) > width and len(part) > 1:
                    cut = len(part) - 1
                    while cut > 1 and self._text_width(part[:cut], font) > width:
                        cut -= 1
                    pieces.append((part[:cut], glued))
                    part, glued = part[cut:], True
                pieces.append((part, glued))
        for piece, glued in pieces:
            joined = lines[-1] + ("" if glued else " ") + piece if lines else None
            if joined is not None and self._text_width(joined, font) <= width:
                lines[-1] = joined
            else:
                lines.append(piece)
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

    A_VISIBLE_ROWS = 2

    def _cast_rows(self):
        return max(1, (len(self.cast or []) + self.A_COLS - 1) // self.A_COLS)

    # -- All cast: this episode's list or the whole series' (owner + sol, 2026-12-11) ------
    def _cast_button_text(self):
        """Episode cast when the list is surely this episode's own (TMDb episode credits)."""
        return "Episode Cast" if self.result.get("cast_scope") == "episode" else "All Cast"

    def _cast_scope(self):
        return (self.cast_info or {}).get("scope") or self.result.get("cast_scope") or "film"

    def _cast_tabs(self):
        """[(list, text)] when there is a whole-series list to switch to, else []."""
        info = self.cast_info or {}
        if not info.get("series"):
            return []
        first = "Episode Cast" if self._cast_scope() == "episode" else "Show Credits"
        return [("main", first), ("series", "Whole Series")]

    def _cast_heading(self):
        if self.cast_list == "series":
            return "By Episode Count"
        if self._cast_scope() == "show":
            return "Show Credits \u00b7 Episode Credits Unavailable"
        return "Billing Order"

    def _switch_cast(self, which):
        """Show the other list; the whole series is asked again, so its photo count is current."""
        if which == "series":
            try:
                fresh = self.cast_loader(True) if self.cast_loader else None
            except TypeError:
                fresh = None
            except Exception as exc:
                xbmc.log("Kodi X-Ray: series cast failed: {}".format(exc), xbmc.LOGWARNING)
                fresh = None
            if isinstance(fresh, dict) and fresh.get("series"):
                self.cast_info = fresh
            self.cast = list((self.cast_info or {}).get("series") or [])
        else:
            self.cast = list((self.cast_info or {}).get("cast") or [])
        self.cast_list = which
        self._focus_tab = [t for t, _ in self._cast_tabs()].index(which)
        self._clear(retain=True)
        self._draw_cast(0, 0)
        self._commit()

    cast_info = None
    cast_list = "main"
    _focus_tab = None
    _cast_scrolls = False

    def _draw_cast_hints(self, mode):
        self._hint_mode = mode
        self._cast_hints = []
        _, _, label, block, _, _, _ = self._helpers(0)
        _, pairs = self._key_pairs(mode)
        x = self.B_RIGHT - self._pairs_width(pairs)
        self._key_hints(label, block, pairs, x, self.A_TOP + 12, controls=self._cast_hints)

    def _update_cast_hints(self, mode):
        old = set(self._cast_hints)
        for key, entries in list(self._keyed.items()):
            remaining = [entry for entry in entries if entry[0] not in old]
            if remaining:
                self._keyed[key] = remaining
            else:
                del self._keyed[key]
        self._stale.extend(control for control in self.dynamic_controls if control in old)
        self.dynamic_controls = [control for control in self.dynamic_controls if control not in old]
        self._draw_cast_hints(mode)
        self._commit(hints_only=True)

    def _draw_cast(self, page, focus):
        """All cast as one list that scrolls a row at a time (owner, 2026-12-11: down, seamless,
        not in pages). `page` is the first row on screen; `focus` counts from its first tile."""
        b = self.BOTTOM
        X, Y, label, block, photo, selectable, finish = self._helpers(0, self.B_FRAME, b["focus"])
        top = self.A_TOP
        self._backdrop = block(0, top, 1920, 1080 - top, self._backdrop_colour(), backdrop=True)
        cast = self.cast or []
        rows = self._cast_rows()
        page = max(0, min(page, rows - self.A_VISIBLE_ROWS))
        self.cast_page = page
        left, right, width = self.B_LEFT, self.B_RIGHT, self.B_RIGHT - self.B_LEFT
        label(left, top + 12, 108, 36, "X-RAY", "font30_title", b["primary"], exact=True)
        tabs = self._cast_tabs()
        self._cast_scrolls = rows > self.A_VISIBLE_ROWS
        mode = "tab" if tabs and (self._focus_tab is not None or not cast) else "grid"
        back, _ = self._key_pairs(mode)
        tab_x, tab_boxes = self._key_hints(label, block, [back], left + 112, top + 12) + 24, []
        if tabs:  # two tabs, focusable: Up from the first row; the active one is underlined
            for which, text in tabs:
                w = self._box_width(len(tab_boxes), text)
                active = which == self.cast_list
                tab_boxes.append((which, tab_x, w, active, text))
                tab_x += w + 8
        else:  # not a button here: a label of where you are
            text = "Episode Cast" if self._cast_scope() == "episode" else "All Cast"
            w = max(128, int(self._text_width(text, self.B_SCORE)) + 32)
            block(tab_x, top + 12, w, 36, b["crew"])
            label(tab_x, top + 12, w, 36, text, self.B_SCORE, b["primary"], self.CENTER, exact=True)
            tab_x += w + 8
        self._draw_cast_hints(mode)
        block(left, top + 56, width, 1, b["rule"])
        if not cast:
            label(left, top + 80, width, 36, "Cast unavailable for this title", self.B_SCORE, b["secondary"])
            self.selected = 0
            if tab_boxes:
                self._draw_tabs(label, block, selectable, tab_boxes, top)
                self._focus_tab = None
                finish(next(i for i, t in enumerate(tab_boxes) if t[3]))
            return
        first = page * self.A_COLS
        shown = cast[first:first + self.A_COLS * self.A_VISIBLE_ROWS]
        label(left, top + 62, 900, 30, self._cast_heading(), "font25_title", b["primary"])
        counter = "{}\u2013{} of {}".format(first + 1, first + len(shown), len(cast))
        info = self.cast_info or {}
        if self.cast_list == "series" and info.get("series_ready", 0) < info.get("series_total", 0):
            # photos for recognising the rest of the show still coming (sol: no per-tile badge)
            counter = "Getting Photos: {} of {} Ready \u00b7 {}".format(
                info.get("series_ready", 0), info.get("series_total", 0), counter)
        label(980, top + 62, right - 980, 30, counter, self.B_SCORE, b["secondary"], self.RIGHT)
        if rows > self.A_VISIBLE_ROWS:  # where in the list: a thin bar right of the grid
            track_top, track_h = self.A_GRID_Y, self.A_ROW * (self.A_VISIBLE_ROWS - 1) + self.A_TILE_H
            block(right - 16, track_top, 6, track_h, b["card"])
            thumb = max(24, int(track_h * self.A_VISIBLE_ROWS / float(rows)))
            block(right - 16, track_top + int((track_h - thumb) * page / float(rows - self.A_VISIBLE_ROWS)), 6, thumb,
                  b["focus"])
        column = self.A_TILE_W - 140  # text left of the portrait (sol: photo and text side by side, both centred)
        for i, person in enumerate(shown):
            row, col = divmod(i, self.A_COLS)
            x, y = left + self.A_COL * col, self.A_GRID_Y + self.A_ROW * row
            selectable("person", row, col, x, y, self.A_TILE_W, self.A_TILE_H, person.get("id"),
                       person.get("name", ""), fill=b["card"], focus_fill=b["card_focus"],
                       item=self._info_item(person.get("name", ""), person.get("roles"), person.get("image")))
            self._portrait(X, Y, block, x + self.A_TILE_W - 116, y + 42, 104, 156, person.get("image"))
            if self._recording is not None:
                continue
            fit = column - 12  # bold text renders wider than measured: wrap before Kodi cuts it
            name_font, names = self._name_fit(person.get("name", ""), fit, self.A_NAME)
            role_font, roles = self._two_line_fit(self._cast_role_options(person), fit, self.A_ROLE)
            name_box = self.LINE_BOX.get(name_font, 30) if len(names) <= 3 else self.NAME_EXTRA_BOX
            self._stack(label, x + 12, y + 12, column, 216,
                        [(names[:4], name_font, b["primary"], name_box), (roles[:3], role_font, b["secondary"])])
        self._draw_tabs(label, block, selectable, tab_boxes, top)
        focus_tab, self._focus_tab = self._focus_tab, None
        finish(len(shown) + focus_tab if focus_tab is not None and tab_boxes else min(focus, len(shown) - 1))

    def _draw_tabs(self, label, block, selectable, tab_boxes, top):
        """After the tiles, so tile i is still selectable i."""
        b = self.BOTTOM
        for col, (which, x, w, active, text) in enumerate(tab_boxes):
            selectable("tab", -1, col, x, top + 12, w, 36, which, text,
                       fill=b["crew"] if active else b["card"], focus_fill=b["crew_focus"])
            self._key_box_text(label, block, col, x, top + 12, w, text,
                               b["primary"] if active else b["secondary"])
            if active:
                block(x + 12, top + 44, w - 24, 3, b["focus"])

    # -- X-Ray Info (variant B, owner + sol, 2026-12-11): a centred card over the paused video ------
    # OK on a person opens it when "Show X-Ray Info first" applies; Back returns to the same person.
    I_X, I_Y, I_W, I_H = 360, 232, 1200, 565
    I_PAD = 24
    I_PHOTO = (384, 320, 144, 216)
    I_TEXT_X, I_TEXT_W = 552, 368            # name, role, dates and the Open button
    I_NAME = ("font30_title",) + NAME_FONTS  # the heading keeps its larger bold first size
    # All Cast keeps its larger bold first size too (owner's C6 rule changes the fallback only:
    # never a regular weight).
    A_NAME = ("font30_title",) + NAME_FONTS
    I_BUTTON = (552, 488, 368, 48)          # bottom on the photo's bottom (sol)
    I_BIO_X, I_BIO_W, I_BIO_LINES = 944, 592, 5
    I_BIO_FOCUS = (936, 350, 608, 200)  # the focus frame round the text when it scrolls
    I_BIO_HINT = (944, 516, 592, 28)
    I_BIO_STEP = 4                      # lines per Up/Down: one line of the last view stays
    I_TILE_Y, I_TILE_W, I_TILE_H, I_TILE_STEP = 600, 280, 174, 292
    I_POSTER = (12, 12, 100, 150)           # inside a tile
    MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December")

    @staticmethod
    def _info_item(name, roles, image):
        roles = [role for role in roles or [] if role]
        return {"name": name or "", "role": " / ".join(roles), "image": image}

    def _open_info(self, entry):
        item = dict(entry.get("item") or {"name": entry.get("name") or "", "role": "", "image": None})
        data = None
        try:
            data = self.info_loader(entry.get("id"), item["name"])
        except Exception as exc:  # engine down: the card shows what the panel already knows
            xbmc.log("Kodi X-Ray: person info failed: {}".format(exc), xbmc.LOGWARNING)
        if self.closed:
            return
        self._info = {"id": (data or {}).get("id") or entry.get("id"), "item": item, "data": data or {},
                      "back": (self.view, self._strip_focus() if self.view == "strip" else self.selected, self.cast_page)}
        self._show_view("info", 0)

    def snapshot(self):
        """Where the panel is (view, focus, pages, the open person), to rebuild it later."""
        return {"view": self.view, "selected": self.selected, "cast_page": self.cast_page,
                "pages": dict(getattr(self, "_pages", None) or {}), "info": getattr(self, "_info", None),
                "cast": self.cast, "cast_info": getattr(self, "cast_info", None),
                "cast_list": getattr(self, "cast_list", "main")}

    def restore(self, state):
        """Back where snapshot() was taken, on a panel freshly drawn for the same result."""
        if self.closed or not state:
            return
        self._pages = dict(state.get("pages") or {}) or getattr(self, "_pages", {})
        self.cast, self.cast_info = state.get("cast"), state.get("cast_info")
        self.cast_list = state.get("cast_list") or "main"
        view = state.get("view")
        if view == "info" and state.get("info"):
            self._info = state["info"]
            self._show_view("info", 0)
        elif view == "cast" and self.cast is not None:
            self._show_view("cast", state.get("selected", 0), state.get("cast_page", 0))
        else:
            self._clear(retain=True)  # the panel was just drawn for this result: keep what matches
            self.view = "strip"
            self._draw_strip(focus=state.get("selected", 0))

    def _close_info(self):
        view, selected, page = (getattr(self, "_info", None) or {}).get("back", ("strip", 0, 0))
        self._info = None
        if view == "cast":
            self._show_view("cast", selected, page)
        else:
            self._clear()
            self.view = "strip"
            self._draw_strip(focus=selected)

    def _date(self, text):
        try:
            return datetime.date(int(text[:4]), int(text[5:7]), int(text[8:10]))
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _age(born, until):
        return until.year - born.year - ((until.month, until.day) < (born.month, born.day))

    def _age_then(self, data):
        """How old the person was when the movie or episode came out, None when that can't be told:
        no dates, or it came out before their birth or after their death."""
        born, died = self._date(data.get("birthday")), self._date(data.get("deathday"))
        released = self._date(data.get("released"))
        if not born or not released or not born <= released <= (died or datetime.date.today()):
            return None
        return self._age(born, released)

    def _info_dates(self, data):
        """"Age 49 · Born 10 Jul 1977" and "Age 38 when it came out" (owner, 2026-12-24: the age first, so
        a long month never cuts it off); for someone who has died "1932–2016 · Died Aged 83" first.
        Never an age without a birth date."""
        born, died = self._date(data.get("birthday")), self._date(data.get("deathday"))
        day = lambda d: "{} {} {}".format(d.day, self.MONTHS[d.month - 1], d.year)
        then = self._age_then(data)
        if then is not None:
            when = ["Age {} when {}".format(then, what) for what in
                    (("the episode aired", "it aired") if data.get("episode") else ("it came out",))]
            when = next((text for text in when if self._text_width(text, "font12") <= self.I_TEXT_W), when[-1])
            life = "{}\u2013{} \u00b7 Died Aged {}".format(born.year, died.year, self._age(born, died)) if died \
                else self._age_now(born)
            return [life, when]
        if born and died:
            return ["Born " + day(born), "{}\u2013{} \u00b7 Died Aged {}".format(born.year, died.year,
                                                                                 self._age(born, died))]
        if died:
            return ["Died " + day(died)]
        if born:
            return [self._age_now(born)]
        return []

    def _age_now(self, born):
        return "Age {} \u00b7 Born {} {} {}".format(self._age(born, datetime.date.today()), born.day,
                                                  self.MONTHS[born.month - 1][:3], born.year)

    def _info_dates_short(self, data):
        """The dates in one line, for a name or role that needs the room."""
        lines, then = self._info_dates(data), self._age_then(data)
        if then is None:
            return lines[-1:]
        if data.get("deathday"):
            return lines[:1]
        return ["Age {} \u00b7 {} when it {}".format(
            self._age(self._date(data["birthday"]), datetime.date.today()), then,
            "aired" if data.get("episode") else "came out")]

    def _bio_lines(self, text, width, font, max_lines):
        """The opening of the biography: whole sentences when they fill most of the box, else cut at
        the last whole word with one ellipsis (sol)."""
        text = re.sub(r"\s+", " ", text or "").strip()
        lines = self._wrap(text, width, font)
        if len(lines) <= max_lines:
            return lines
        room = " ".join(lines[:max_lines])
        end = max(room.rfind(". "), room.rfind("! "), room.rfind("? "))
        if end >= 0.75 * len(room):
            return self._wrap(room[:end + 1], width, font)[:max_lines]
        cut = lines[:max_lines]
        last = cut[-1]
        while last and self._text_width(last + "\u2026", font) > width:
            last = last.rsplit(" ", 1)[0] if " " in last else ""
        cut[-1] = last.rstrip(",;:") + "\u2026"
        return cut

    I_TILE_FONTS = ("font25_title", "font12", "font10")

    I_TILE_LINES = 3  # a long title ("Law & Order: Special Victims Unit") takes a third line

    def _tiles_font(self, titles, width):
        """One font for every Known For title: the largest that shows each whole in two lines,
        else in three (seen on the TV, 2026-12-12: the third line used to be dropped)."""
        for lines in (2, self.I_TILE_LINES):
            for font in self.I_TILE_FONTS:
                if all(len(self._wrap(t, width, font)) <= lines and
                       all(self._text_width(word, font) <= width for word in t.split()) for t in titles):
                    return font
        return self.I_TILE_FONTS[-1]

    def _tile_lines(self, title, width, font):
        """The title in at most three lines; a longer one ends with an ellipsis, never just stops."""
        lines = self._wrap(title, width, font)
        if len(lines) <= self.I_TILE_LINES:
            return lines
        last = " ".join(lines[self.I_TILE_LINES - 1:])
        while last and self._text_width(last + "\u2026", font) > width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        return lines[:self.I_TILE_LINES - 1] + [last.rstrip(",;:") + "\u2026"]

    def _draw_info(self, focus):
        b = self.BOTTOM
        info = self._info or {}
        item, data = info.get("item") or {}, info.get("data") or {}
        X, Y, label, block, photo, selectable, finish = self._helpers(0, self.B_FRAME, b["focus"])
        x0, y0 = self.I_X, self.I_Y
        left, right = x0 + self.I_PAD, x0 + self.I_W - self.I_PAD
        self._backdrop = block(x0, y0, self.I_W, self.I_H, self._backdrop_colour())
        # Header: the All Cast pattern, Play on the right
        top = y0 + 20
        label(left, top, 108, 36, "X-RAY", "font30_title", b["primary"], exact=True)
        self._bio_labels, self._bio_hint = [], None
        tabs = self._info_tabs()
        on_photos = bool(tabs) and info.get("tab") == "photos"
        info.setdefault("starts", {})
        zoom = info.get("zoom")
        if zoom and not (on_photos and zoom[1] < len(self._photos(zoom[0]))):
            info["zoom"] = None
        back = "All Photos" if on_photos and info.get("zoom") else "Return to X-Ray"
        tab_x, tab_boxes = self._key_hints(label, block, [(self._back_key(), back, False)], left + 112, top) + 24, []
        for which, text in tabs:  # as All Cast's two lists
            w = self._box_width(len(tab_boxes), text)
            tab_boxes.append((which, tab_x, w, which == ("photos" if on_photos else "info"), text))
            tab_x += w + 8
        if not tabs:
            w = max(96, int(self._text_width("Info", self.B_SCORE)) + 32)
            block(tab_x, top, w, 36, b["crew"])
            label(tab_x, top, w, 36, "Info", self.B_SCORE, b["primary"], self.CENTER, exact=True)
        play = [(self._play_key() or "Play", "Play", True)]
        if on_photos and self._photos():
            play.insert(0, ("Left/Right", "Browse", False) if info.get("zoom") else ("OK", "Enlarge", False))
        self._key_hints(label, block, play, right - self._pairs_width(play), top)
        block(left, y0 + 68, right - left, 1, b["rule"])
        if on_photos:
            self._draw_photos(X, Y, label, block, selectable)
            self._draw_tabs(label, block, selectable, tab_boxes, top - 12)
            at = info.get("zoom") or info.get("at")  # nowhere yet: the first photo, without any this tab
            finish(next((i for i, e in enumerate(self.selectables) if at and e.get("item") == at),
                        0 if self._photos() else 1))
            return
        # Identity: photo, name, role in this title, dates
        px, py, pw, ph = self.I_PHOTO
        self._portrait(X, Y, block, px, py, pw, ph, item.get("image") or data.get("image"))
        tx, tw = self.I_TEXT_X, self.I_TEXT_W
        name = data.get("name") or item.get("name", "")
        name_font, names = self.fit_text(name, tw, self.I_NAME)
        name_h = 40
        if any(self._text_width(line, name_font) > tw for line in names):  # even bold 18 needs a third line
            name_font, name_h = self.I_NAME[-1], 30
            names = self._fit_lines(name, tw, name_font, 3) or self._wrap(name, tw, name_font)
        y = py - 4
        for line in names[:3]:
            label(tx, y, tw, name_h, line, name_font, b["primary"], exact=True)
            y += name_h
        role = item.get("role") or ""
        title = self.settings.get("now_title") or ""
        joined = " \u00b7 ".join(part for part in (role, title) if part)
        room = self.I_BUTTON[1] - 8 - y
        if self._text_width(joined, "font12") <= tw:
            role_lines = [joined] if joined else []
        else:  # the role, then the title on a line of its own (never split mid-title when it fits)
            role_lines = [line for part in (role, title) if part for line in self._wrap(part, tw, "font12")]
        full, short = self._info_dates(data), self._info_dates_short(data)
        for count, dates, gap, line_h in ((2, full, 6, 32), (2, full, 3, 29),  # four lines: closer together
                                          (2, short, 6, 32), (2, short, 3, 29),  # a long name: one line of dates
                                          (1, short, 6, 32), (1, short, 3, 29)):
            if 2 * gap + line_h * (len(role_lines[:count]) + len(dates)) <= room:
                break
        for lines in (role_lines[:count], dates):
            y += gap
            for line in lines:
                label(tx, y, tw, line_h, line, "font12", b["secondary"], exact=True)
                y += line_h
        # The Open button: the person page chosen in the settings
        open_button = self.settings.get("info_open")
        bx, by, bw, bh = self.I_BUTTON
        selectables_before = len(self.selectables)
        if open_button and open_button[1]:
            selectable("open", 0, 0, bx, by, bw, bh, info.get("id"), data.get("name") or item.get("name"),
                       fill=b["card"], focus_fill=b["card_focus"])
            label(bx, by, bw, bh, open_button[0], "font12", b["primary"], self.CENTER, exact=True)
        elif open_button:
            label(bx, by, bw, bh, open_button[0], "font12", b["secondary"], self.CENTER, exact=True)
        # Biography: the opening; a long one scrolls (Right from Open, then Up/Down)
        label(self.I_BIO_X, py - 4, self.I_BIO_W, 36, "Biography", "font25_title", b["primary"], exact=True)
        bio = plain_biography(data.get("biography") or "")
        every = self._wrap(bio, self.I_BIO_W, "font12") if bio else []
        scrolls = len(every) > self.I_BIO_LINES
        info["bio_lines"] = every if scrolls else []
        if scrolls:
            info["bio_pos"] = max(0, min(info.get("bio_pos", 0), len(every) - self.I_BIO_LINES))
            lines = every[info["bio_pos"]:info["bio_pos"] + self.I_BIO_LINES]
        else:
            lines = every
        self._bio_labels = []
        y = py + 36
        for line in lines or ["Biography Unavailable"]:
            self._bio_labels.append(label(self.I_BIO_X, y, self.I_BIO_W, 32, line, "font12",
                                          b["primary"] if lines else b["secondary"], exact=True))
            y += 32
        self._bio_hint = None
        if scrolls:
            hx, hy, hw, hh = self.I_BIO_HINT
            self._bio_hint = label(hx, hy, hw, hh, " ", self.B_SMALL, b["secondary"], self.CENTER, exact=True)
        # Known For: films and series, posters; OK opens the title in the chosen person page
        label(left, self.I_TILE_Y - 44, 600, 36, "Known For", "font25_title", b["primary"], exact=True)
        known = (data.get("known_for") or [])[:4]
        if not known:
            label(left, self.I_TILE_Y, right - left, 36, "No Known For Titles Available", "font12",
                  b["secondary"], exact=True)
        clickable = bool(self.settings.get("info_titles"))
        ox, oy, ow, oh = self.I_POSTER
        text_w = self.I_TILE_W - (ox + ow + 8) - 8
        tile_font = self._tiles_font([t.get("title") or "" for t in known], text_w)
        for i, title in enumerate(known):
            x = left + i * self.I_TILE_STEP
            if clickable:
                selectable("title", 1, i, x, self.I_TILE_Y, self.I_TILE_W, self.I_TILE_H, title.get("tmdb_id"),
                           title.get("title"), fill=b["card"], focus_fill=b["card_focus"], item=title)
            else:
                block(x, self.I_TILE_Y, self.I_TILE_W, self.I_TILE_H, b["card"])
            if title.get("poster"):
                self._add(xbmcgui.ControlImage(X(x + ox), Y(self.I_TILE_Y + oy), X(ow), Y(oh) - Y(0),
                                               title["poster"], aspectRatio=1))
            else:
                block(x + ox, self.I_TILE_Y + oy, ow, oh, b["portrait"])
            text_x, font = x + ox + ow + 8, tile_font
            names = self._tile_lines(title.get("title") or "", text_w, font)
            kind = "Series" if title.get("media_type") == "tv" else "Film"
            sub = "{} \u00b7 {}".format(title["year"], kind) if title.get("year") else kind
            block_h = 32 * len(names) + 4 + 30
            y = self.I_TILE_Y + (self.I_TILE_H - block_h) // 2
            for line in names:
                label(text_x, y, text_w, 32, line, font, b["primary"], self.CENTER, exact=True)
                y += 32
            label(text_x, y + 4, text_w, 30, sub, "font10", b["secondary"], self.CENTER, exact=True)
        if scrolls:  # after Open and the titles, so it is never the first focus
            selectable("bio", 0, 1, *self.I_BIO_FOCUS, base=False)
        self._draw_tabs(label, block, selectable, tab_boxes, top - 12)
        if len(self.selectables) > selectables_before:
            finish(min(focus, len(self.selectables) - 1))

    # -- the Photos tab: every photo saved for this person (engine 31; owner, 2026-12-21). It is never
    # what opens first. The actor's own photos and the characters' stay in two rows: a character's
    # photo is not a photo of the actor, and counts only in the title it belongs to.
    P_BIG = (304, 456)
    P_KINDS = (("actor", "Actor Photos", "Used in Every Title", "No Actor Photos Saved"),
               ("character", "Character Photos", "Used Only in the Title Shown", "No Character Photos Saved"))
    # tiles in a row, their step and size, the heading's top; a character's tile is Known For's
    P_ROWS = {"actor": (6, 194, 182, 200, 308), "character": (4, I_TILE_STEP, I_TILE_W, I_TILE_H, 560)}

    def _info_tabs(self):
        """Two tabs when the engine tells the person's photos (nobody's photos: in no cast)."""
        known = ((self._info or {}).get("data") or {}).get("photos") is not None
        return [("info", "Info"), ("photos", "Photos")] if known and self.settings.get("show_portrait") else []

    def _photos(self, kind=None):
        photos = ((self._info or {}).get("data") or {}).get("photos") or []
        return [photo for wanted, *_ in self.P_KINDS if kind in (None, wanted)
                for photo in photos if photo.get("kind") == wanted]

    def _draw_photos(self, X, Y, label, block, selectable):
        info, b = self._info, self.BOTTOM
        left, right = self.I_X + self.I_PAD, self.I_X + self.I_W - self.I_PAD
        if info.get("zoom"):
            self._draw_photo(X, Y, label, selectable, left, right)
            return
        starts = info["starts"]
        name = (info.get("data") or {}).get("name") or (info.get("item") or {}).get("name") or ""
        if not self._photos():
            label(left, 494, right - left, 32, "No Photos Saved for {}".format(name) if name else "No Photos Saved",
                  "font12", b["secondary"], self.CENTER, exact=True)
            return
        for row, (kind, heading, note, none) in enumerate(self.P_KINDS):
            cols, step, w, h, top = self.P_ROWS[kind]
            photos = self._photos(kind)
            first = starts[kind] = max(0, min(starts.get(kind, 0), len(photos) - cols))
            count = "   {}{}\u2013{} of {}{}".format(  # an arrow on the side that has more
                "\u2039 " if first else "", first + 1, first + cols, len(photos),
                " \u203a" if first + cols < len(photos) else "") if len(photos) > cols else ""
            line = [(heading, "font25_title", b["primary"])]
            if kind == "actor" and name:  # whose they are: the name is not on this tab otherwise
                room = right - left - 32 - self._text_width(heading, "font25_title") \
                    - self._text_width(count, self.B_SMALL) - self._text_width(note, "font12")
                whose = " \u00b7 " + name
                while self._text_width(whose, "font12") > room and " " in whose[3:]:
                    whose = whose.rsplit(" ", 1)[0]  # a very long name: its first words
                line.append((whose, "font12", b["primary"]))
            if count:
                line.append((count, self.B_SMALL, b["secondary"]))
            x = left
            for text, text_font, colour in line:
                text_w = int(self._text_width(text, text_font)) + 2
                label(x, top, text_w, 32, text, text_font, colour, exact=True)
                x += text_w
            if photos:
                note_w = int(self._text_width(note, "font12")) + 2
                label(right - note_w, top, note_w, 32, note, "font12", b["secondary"], self.RIGHT, exact=True)
            else:
                label(left, top + 36, right - left, 36, none, "font12", b["secondary"], exact=True)
            shown = photos[first:first + cols]
            ox, oy, ow, oh = self.I_POSTER if kind == "character" else ((w - 100) // 2, 8, 100, 150)
            text_x, text_w = ox + ow + 8, w - (ox + ow + 8) - 8
            font = self._tiles_font([p.get("title") or "" for p in shown], text_w) if kind == "character" else None
            for i, photo in enumerate(shown):
                x, y, used = left + i * step, top + 36, photo.get("used", True)
                selectable("photo", row, first + i, x, y, w, h, fill=b["card"], focus_fill=b["card_focus"],
                           item=(kind, first + i))
                self._image_control(X(x + ox), Y(y + oy), X(ow), Y(oh) - Y(0), photo["url"],
                                    "FFFFFFFF" if used else self.B_DIM, 1)
                site = photo.get("site") or ""
                if kind == "actor":
                    label(x, y + 162, w, 34, site, self.B_SMALL, b["secondary"], self.CENTER, exact=True)
                    continue
                names = self._tile_lines(photo.get("title") or "", text_w, font)
                notes = [site] if used else [site, "Not Used"]
                line_y = y + (h - 32 * len(names) - 4 - 26 * len(notes)) // 2
                for line in names:
                    label(x + text_x, line_y, text_w, 32, line, font, b["primary"], self.CENTER, exact=True)
                    line_y += 32
                for line in notes:
                    label(x + text_x, line_y + 4, text_w, 26, line, self.B_SMALL, b["secondary"], self.CENTER, exact=True)
                    line_y += 26

    def _draw_photo(self, X, Y, label, selectable, left, right):
        """One photo, whole and large, with where it came from and what it counts for."""
        b = self.BOTTOM
        kind, index = self._info["zoom"]
        photos, (w, h) = self._photos(), self.P_BIG
        photo = self._photos(kind)[index]
        y = self.P_ROWS["actor"][-1] + 8
        selectable("zoom", 0, 0, left, y, w, h, fill=b["card"], focus_fill=b["card"], item=(kind, index))
        self._image_control(X(left + 4), Y(y + 4), X(w - 8), Y(h - 8) - Y(0), photo["url"], "FFFFFFFF", 2)
        x, width, y = left + w + 56, right - left - w - 56, 390
        name = (self._info.get("data") or {}).get("name") or (self._info.get("item") or {}).get("name") or ""
        title, roles = photo.get("title") or "", " / ".join(photo.get("roles") or [])
        origin = " \u00b7 ".join(filter(None, ("Actor Photo" if kind == "actor" else "Character Photo", photo.get("site"))))
        if not photo.get("used", True):
            use = "Not used: X-Ray found no clear face of {} in this photo.".format(name or "this person")
        elif kind == "actor":
            use = "X-Ray uses this photo to recognise {} in every title.".format(name or "this person")
        else:
            use = "X-Ray uses this photo only in {}.".format(title or "the title it belongs to")
        heading, second = (name, "") if kind == "actor" else (roles or title, title if roles else "")
        for text, font, colour in ((heading, "font30_title", b["primary"]), (second, "font12", b["primary"]),
                                   (origin, "font12", b["secondary"]), (use, "font12", b["secondary"]),
                                   ("{} of {}".format(photos.index(photo) + 1, len(photos)), self.B_SMALL, b["secondary"])):
            lines = self._wrap(text, width, font)[:2] if text else []
            for line in lines:
                label(x, y, width, 36, line, font, colour, exact=True)
                y += 36
            y += 12 if lines else 0

    def _redraw_info(self):
        """Another tab, photo or row position of the open card: what stays in place is kept."""
        self._clear(retain=True)
        self._draw_info(0)
        self._commit()

    def _switch_info(self, tab):
        info = self._info
        if tab == (info.get("tab") or "info") and not info.get("zoom"):
            return
        info.update(tab=tab, zoom=None)
        self._redraw_info()

    def _photo_move(self, entry, step):
        """Left/Right: the neighbour in the row, which scrolls at its end; enlarged, through them all."""
        info, (kind, index) = self._info, entry["item"]
        if entry["kind"] == "zoom":
            every = [(k, i) for k, *_ in self.P_KINDS for i in range(len(self._photos(k)))]
            target = every.index((kind, index)) + step
            if 0 <= target < len(every):
                info["zoom"] = info["at"] = every[target]
                kind, index = info["at"]
                info["starts"][kind] = max(index - self.P_ROWS[kind][0] + 1, min(info["starts"].get(kind, 0), index))
                self._redraw_info()
            return
        index += step
        if not 0 <= index < len(self._photos(kind)):
            return
        shown = next((i for i, e in enumerate(self.selectables) if e.get("item") == (kind, index)), None)
        if shown is not None:
            self._select(shown)
            return
        info["at"], info["starts"][kind] = (kind, index), info["starts"][kind] + step
        self._redraw_info()

    def _bio_hint_for(self, entry):
        """The line under a long biography says how to read it from where the focus is."""
        hint = getattr(self, "_bio_hint", None)
        if hint is None:
            return
        if entry["kind"] == "bio":
            text = "Up / Down: Scroll \u00b7 Left: Return"
        elif entry["kind"] == "open":
            text = "Right: Read Biography"
        elif not any(e["kind"] == "open" for e in self.selectables):
            text = "Up: Read Biography"
        else:
            text = " "
        hint.setLabel(text)

    def _scroll_bio(self, direction):
        """Up/Down on the biography: four lines at a time, stopping at the first and last views.
        The five labels change their text in place: nothing is redrawn, nothing flickers."""
        info = self._info or {}
        every = info.get("bio_lines") or []
        last = max(0, len(every) - self.I_BIO_LINES)
        pos = max(0, min(info.get("bio_pos", 0) + direction * self.I_BIO_STEP, last))
        if pos == info.get("bio_pos", 0):
            return
        info["bio_pos"] = pos
        for control, line in zip(self._bio_labels, every[pos:pos + self.I_BIO_LINES]):
            if control is not None:
                control.setLabel(line)

    def _show_view(self, view, focus=0, page=0):
        # All Cast, its scrolling and the way back keep what stays in place (the backdrop moves
        # in place); the X-Ray Info card shares nothing with the panel and is drawn whole.
        self._clear(retain=view != "info")
        self.view = view
        if view == "cast":
            self._draw_cast(page, focus)
            self._commit()
        elif view == "info":
            self._draw_info(focus)
            self._commit()
        else:
            self._draw_strip(focus)

    def _open_cast(self):
        if (self.cast is None or getattr(self, "_cast_stale", False)) and self.cast_loader:
            # Defer replacement until the viewer leaves the active page and reopens it.
            try:
                loaded = self.cast_loader() or []
            except Exception as exc:  # backend down: show "Cast unavailable"
                xbmc.log("Kodi X-Ray: cast list failed: {}".format(exc), xbmc.LOGWARNING)
                loaded = []
            # engine-v8 answers {"cast", "scope", "series", ...}; older engines a bare list
            info = loaded if isinstance(loaded, dict) else {"cast": loaded}
            self._cast_stale = not info.get("cast")  # nothing came: asked again at the next opening
            if self._cast_stale and self.cast:
                info = self.cast_info  # the list it had stays
            self.cast_info = info
            self.cast = list(info.get("cast") or [])
            self.cast_list = "main"
        elif self.cast_list == "series" and self.cast_info:
            self.cast_list = "main"  # opening All cast again starts on the default list
            self.cast = list(self.cast_info.get("cast") or [])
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
    def _cycle_score(self):
        """Toggle Match details without changing Show or the score format."""
        on = not self._score_on()
        self.settings["show_score"] = on
        if self.settings.get("match_score") == "hidden":  # the old third choice
            self.settings["match_score"] = "percentage"
        try:
            addon = xbmcaddon.Addon()
            addon.setSettingBool("show_score", on)
            if addon.getSetting("match_score") == "hidden":
                addon.setSetting("match_score", "percentage")
        except (RuntimeError, AttributeError, TypeError):
            pass
        focus = self.selected
        # A1: hiding details leaves the measured card sizes intact. Reuse the
        # placement and focus instead of searching the whole frame again.
        self._clear(retain=True, keep_focus=True)
        self._draw_strip(focus=focus)

    def _cycle_style(self, focus=None):
        """Next panel style right away; remembered in the settings for next time."""
        if getattr(self, "_faces_pending", False):
            # Placed once, where Faces will stand after the key (the key moves the panel anyway)
            self._faces_top = self._faces_dock_goes_up()
            self._ensure_face_cards()
        order = list(self.STYLES)
        current = self.style if self.style in order else "bottom"
        index = order.index(current)
        for step in range(1, len(order) + 1):
            style = order[(index + step) % len(order)]
            if style != "faces" or self._face_cards is not None:
                break
            # The key did something: say why the style stays (cards beside every face don't fit).
            self.notice("Faces style doesn\u2019t fit this frame")
        if style == current:  # Faces doesn't fit here: it stays the choice for the next frame
            if focus is not None:
                self._select(focus)
            return
        self.settings["panel_style"] = style
        try:
            xbmcaddon.Addon().setSetting("panel_style", style)
        except RuntimeError:
            pass
        self.style = style
        self._pages = {"cast": 0, "crew": 0}
        # The key moves the panel anyway: each style takes its own best place, top or bottom.
        self._place_dock(False)
        if self.style == "faces" and self._face_cards is None:
            self.style = "bottom"
        self._clear(retain=True)
        self._draw_strip(focus=focus)

    def _select(self, index):
        if not self.selectables:
            return
        index = max(0, min(index, len(self.selectables) - 1))
        began = time.monotonic()
        entry = self.selectables[index]
        # One Kodi call for every move, of any size: the old target's frame and fill hide and the
        # new one's show in the same frame (each Kodi call waits for the frame being drawn).
        try:
            xbmcgui.Window(10000).setProperty(FOCUS_PROPERTY, entry.get("focus_value") or "")
        except Exception:
            pass
        self.frame = entry.get("frame") or []
        self.selected = index
        xbmc.log("Kodi X-Ray: focus moved in {:.0f} ms".format((time.monotonic() - began) * 1000), xbmc.LOGDEBUG)
        if self.view == "info":
            self._bio_hint_for(entry)
            if entry["kind"] == "photo":
                self._info["at"] = entry["item"]  # where another tab, or the panel drawn again, comes back to
        if self.view == "cast":
            mode = "tab" if entry["kind"] == "tab" else "grid"
            if mode != self._hint_mode:
                self._update_cast_hints(mode)

    # card side of the face -> the focus frame edge (top, bottom, left, right) that lies on the frame
    JOINED_EDGE = {"right": 2, "left": 3, "below": 0, "above": 1}

    def _move(self, d_col, d_row):
        if not self.selectables:
            return
        current = self.selectables[self.selected]
        if self.view == "info" and d_row and self._info_tab_move(current, d_row):
            return
        if self.view == "info" and current["kind"] == "bio" and d_row:
            self._scroll_bio(d_row)
            return
        if current["kind"] in ("photo", "zoom") and d_col:
            self._photo_move(current, d_col)
            return
        if self.view == "strip" and current.get("section") and d_col:
            if self._section_move(current, d_col):
                return
        if self.view == "cast":
            self._cast_move(d_col, d_row)
            return
        if d_col:
            target = [i for i, e in enumerate(self.selectables)
                      if e["row"] == current["row"] and e["col"] == current["col"] + d_col]
        else:
            target = self._nearest(current, d_row)
        if target:
            self._select(target[0])

    def _info_tab_move(self, current, d_row):
        """Up from the card's first row (a biography at its start) to the open tab, Down back to it."""
        tabs = [i for i, e in enumerate(self.selectables) if e["kind"] == "tab"]
        if not tabs:
            return False
        if d_row > 0:
            to = [i for i, e in enumerate(self.selectables) if e["kind"] == "open"] if current["kind"] == "tab" else []
        elif current["kind"] == "bio" and self._info.get("bio_pos"):
            to = []  # reads back first
        elif current["kind"] in ("open", "bio") or self._nearest(current, d_row)[:1] in [[i] for i in tabs]:
            to = [i for i in tabs if self.selectables[i]["fill"] == self.BOTTOM["crew"]]
        else:
            to = []
        if to:
            self._select(to[0])
        return bool(to)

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
        self._clear(retain=True)  # the header, the other section and the backdrop stay
        self._draw_strip(None, commit=False)
        target = 0 if first else self._sections[name][0] - 1
        self._focus_after_draw(name, target)
        return True

    def _focus_after_draw(self, section, slot):
        """The new page shows with the focus already on `slot`: placing it after the draw showed
        it on the first card for a moment (owner, 2026-12-12: "goes to the first, then the fourth")."""
        index = next((i for i, e in enumerate(self.selectables)
                      if e.get("section") == section and e.get("slot") == slot), None)
        if index is not None:
            self._pending_focus = index
        self._commit()

    def _cast_move(self, d_col, d_row):
        """Left/Right run through the list (past a row end to the next row), Up/Down go a row;
        leaving the rows on screen scrolls the list by one row."""
        n, total = self.A_COLS, len(self.cast or [])
        tabs = [i for i, e in enumerate(self.selectables) if e["kind"] == "tab"]
        current = self.selectables[self.selected] if self.selectables else None
        if current is not None and current["kind"] == "tab":
            if d_col:
                target = [i for i in tabs if self.selectables[i]["col"] == current["col"] + d_col]
                if target:
                    self._select(target[0])
            elif d_row > 0 and total:
                if self.cast_page:
                    self._show_view("cast", 0, 0)
                else:
                    self._select(0)
            return
        index = self.cast_page * n + self.selected
        if d_row < 0 and index < n and tabs:  # Up from the first row: the active tab
            self._select(next((i for i in tabs if self.selectables[i]["fill"] == self.BOTTOM["crew"]), tabs[0]))
            return
        if d_col:
            target = index + d_col
        else:
            target = index + d_row * n
            if d_row > 0 and target >= total and index // n < (total - 1) // n:
                target = total - 1  # the last row is short: its last tile
        if not 0 <= target < total:
            return
        row, first = target // n, self.cast_page
        if row < first:
            first = row
        elif row >= first + self.A_VISIBLE_ROWS:
            first = row - self.A_VISIBLE_ROWS + 1
        if first == self.cast_page:
            self._select(target - first * n)
        else:
            self._show_view("cast", target - first * n, first)

    def activate(self, on_select, on_closed, cast_loader=None, info_loader=None, on_title=None):
        """Take key input while the panel is up, so a row can be chosen
        straight away without pressing the X-Ray key again."""
        if self.closed or not self._opened or _stopping():
            return False
        self.info_loader = info_loader
        self.on_title = on_title
        self.on_select = on_select
        self.on_closed = on_closed
        self.cast_loader = cast_loader
        # The dialog that draws the panel (open since configure) takes its keys from now on.
        self.input = self.window
        self.input.handler, self.input.clicker = self._on_action, self._on_click
        self._update_click_targets()
        return True

    def _key_label(self, which, default):
        code = self.settings.get(which + "_button")
        if not code:
            return default
        from .keymap import key_name

        return key_name(int(code))[1] or default

    # F1-F3 (and the remote's red, green and yellow buttons) work the header row while the panel
    # is up: X-Ray's own buttons, or the list tabs in the cast view. Nothing else uses them then
    # (Kodi maps F1-F4 to the colour buttons in add-on windows only); never a global key.
    TAB_KEYS = {("key", 61584): 0, ("key", 61585): 1, ("key", 61586): 2, ("key", 61587): 3,
                215: 0, 216: 1, 217: 2, 218: 3}

    def _tab_key(self, index):
        """True when the key did something (else it is handled as before)."""
        if index == 3 and self.view in ("strip", "cast", "info", "analysing"):
            self._resume()
            return True
        if self.view == "strip":
            kinds = self.BOX_KINDS
            if index >= len(kinds) or not any(e["kind"] == kinds[index] for e in self.selectables):
                return False
            if index == 0:
                self._open_cast()
            elif index == 1:
                self._cycle_style(focus=1)
            else:
                self._cycle_score()
            return True
        if self.view == "info" and index < len(self._info_tabs()):
            self._switch_info(self._info_tabs()[index][0])
            return True
        if self.view == "cast":
            tabs = self._cast_tabs()
            if index < len(tabs):
                if tabs[index][0] != self.cast_list:
                    self._switch_cast(tabs[index][0])
                return True
        return False

    def _resume(self):
        """Close the panel and play on (Play, the Play box, the X-Ray key's blue/F4 button)."""
        # F4/blue is also the X-Ray key in Kodi's keymap: its press reaches the service as well and
        # must not start a new capture once the panel is gone.
        xbmcgui.Window(10000).setProperty("XRay.ResumedAt", repr(time.time()))
        self.cancelled = self.view == "analysing"
        self.close()
        # Kodi often handles Play itself as well; pause() toggles, so only
        # resume if playback is still paused a moment later.
        xbmc.sleep(250)
        if xbmc.getCondVisibility("Player.Paused"):
            play_pause(True)

    def _update_click_targets(self):
        """Put the mouse targets of this draw on the panel's dialog."""
        dialog = self.input
        if dialog is None or self.closed or not hasattr(dialog, "set_targets"):
            return
        targets = [(entry["gui"], ("entry", index)) for index, entry in enumerate(self.selectables)
                   if entry.get("gui")]
        targets += list(getattr(self, "click_extras", None) or [])
        width, height = getattr(self, "_size", (1920, 1080))
        clear = os.path.join(os.path.dirname(self.white_texture), "clear.png")
        dialog.set_targets(targets, width, height, clear)

    def _target_at(self, x, y):
        """The click target under a mouse position in screen pixels, or None."""
        width, height = getattr(self, "_size", (1920, 1080))
        screen_w, screen_h = self._screen_size()
        gx = x * width / float(screen_w)
        gy = y * height / float(screen_h)
        targets = [(entry["gui"], ("entry", index)) for index, entry in enumerate(self.selectables)
                   if entry.get("gui")]
        targets += list(getattr(self, "click_extras", None) or [])
        for (tx, ty, tw, th), target in reversed(targets):  # the last drawn lies on top
            if tx <= gx < tx + tw and ty <= gy < ty + th:
                return target
        return None

    def _on_click(self, x, y, clicked):
        """The mouse moved (focus follows it) or clicked (focus, then what OK does)."""
        if self.closed or _stopping():
            return
        target = self._target_at(x, y)
        if clicked:
            xbmc.log("Kodi X-Ray: mouse click at {:.0f},{:.0f} on {}".format(x, y, target), xbmc.LOGDEBUG)
        if target is None:
            return
        if target[0] == "page":
            if clicked:
                self._turn_page(target[1], target[2])
            return
        index = target[1]
        if not 0 <= index < len(self.selectables):
            return
        if index != self.selected:
            self._select(index)
        if clicked:
            self._clicked_at = time.monotonic()
            self._activate()

    def _turn_page(self, section, direction):
        """A page arrow clicked: that section's next or previous page, focus on its first card."""
        shown, page, pages = self._sections.get(section, (0, 0, 1))
        page += direction
        if not 0 <= page < pages:
            return
        self._pages[section] = page
        self._clear(retain=True)
        self._draw_strip(None, commit=False)
        self._focus_after_draw(section, 0)

    _clicked_at = -1e9
    CLICK_DEDUPE_S = 0.5

    def _activate(self):
        """What OK does on the focused target."""
        if self.view == "analysing":
            if self.show_now and getattr(self, "on_show_now", None):
                self.on_show_now()
            return
        if not self.selectables:
            return
        entry = self.selectables[self.selected]
        if entry["kind"] == "tab" and self.view == "info":
            self._switch_info(entry["id"])
            return
        if entry["kind"] in ("photo", "zoom"):  # OK: larger, and back to the rows
            self._info["at"] = entry["item"]
            self._info["zoom"] = entry["item"] if entry["kind"] == "photo" else None
            self._redraw_info()
            return
        if entry["kind"] == "tab":
            if entry["id"] != self.cast_list:
                self._switch_cast(entry["id"])
            return
        if entry["kind"] == "cast":
            self._open_cast()
        elif entry["kind"] == "style":
            self._cycle_style(focus=1)
        elif entry["kind"] == "play":
            self._resume()
        elif entry["kind"] == "score":
            self._cycle_score()
        elif entry["kind"] == "bio":
            self._scroll_bio(1)  # OK reads on, like Down
        elif entry["kind"] == "open":
            if self.on_select:
                self.on_select(entry["id"], entry["name"])
        elif entry["kind"] == "title":
            if self.on_title:
                title = entry["item"]
                self.on_title(title.get("media_type"), title.get("tmdb_id"), title.get("title"),
                              title.get("year"))
        elif entry["kind"] == "person" and self.settings.get("info_first") and self.info_loader:
            xbmc.log("Kodi X-Ray: OK on a person: X-Ray Info", xbmc.LOGINFO)
            self._open_info(entry)
        elif self.on_select:
            xbmc.log("Kodi X-Ray: OK on a {}: person page (X-Ray Info first: {})".format(
                entry["kind"], bool(self.settings.get("info_first"))), xbmc.LOGINFO)
            self.on_select(entry["id"], entry["name"])

    def _on_action(self, action_id, button_code=0):
        if self.closed or _stopping():
            return
        xbmc.log("Kodi X-Ray: panel action {} button {}".format(action_id, button_code), xbmc.LOGDEBUG)
        tab = self.TAB_KEYS.get(action_id, self.TAB_KEYS.get(("key", button_code)))
        if tab is not None and self._tab_key(tab):
            return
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
            if time.monotonic() - self._clicked_at < self.CLICK_DEDUPE_S:
                return  # Kodi's OK on the button under the mouse already did it (_on_click)
            self._activate()
        elif action_id in self.ACTION_BACK:
            if self.view == "info" and (self._info or {}).get("zoom"):
                self._info["zoom"] = None  # back to the rows of photos
                self._redraw_info()
            elif self.view == "info":
                self._close_info()
            elif self.view == "cast":
                self._show_view("strip", 0)  # back to X-Ray, All cast focused
            else:
                self.cancelled = self.view == "analysing"  # the answer on its way is not wanted
                self.close()
        elif action_id in self.ACTION_PLAY_PAUSE:
            self._resume()
        elif action_id in self.ACTION_SCORE:
            if self.view == "strip":
                self._cycle_score()
        elif action_id in self.ACTION_STYLE:
            if self.view == "strip":
                self._cycle_style()
        elif action_id == self.ACTION_STOP:
            self.close()
            stop_playback()


def create_overlay(result, adapter, settings):
    window = OverlayWindow()
    window.configure(result, adapter, settings)
    return window
