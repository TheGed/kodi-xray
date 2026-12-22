"""Choose the X-Ray button from the add-on settings (no keymap editing needed).

Writes userdata/keymaps/xray.xml with one global mapping that sets the
XRay.Manual home property, which the running service polls.
"""
import os

import xbmc
import xbmcgui
import xbmcvfs

ACTION = "SetProperty(XRay.Manual,true,home)"
KEY_VKEY = 0xF000  # Kodi keyboard button codes are 0xF000 | key

PRESETS = [("Keyboard F{}".format(n), "keyboard", "<f{}>".format(n), "</f{}>".format(n)) for n in range(1, 13)]
PRESETS += [
    ("Remote: red button", "remote", "<red>", "</red>"),
    ("Remote: green button", "remote", "<green>", "</green>"),
    ("Remote: yellow button", "remote", "<yellow>", "</yellow>"),
    ("Remote: blue button", "remote", "<blue>", "</blue>"),
]


DIGITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


def key_name(code):
    """Keymap tag and display name for a Kodi keyboard button code, e.g. 0xF094 -> ("f5", "F5").

    Kodi's own virtual key numbers: F1-F12 are 0x90-0x9B, A-Z 0x41-0x5A, 0-9 0x30-0x39.
    """
    vkey = code & 0xFF
    if code & 0xFFFF0000 or (code & 0xF000) != KEY_VKEY:
        return None, None  # modifiers or not a plain keyboard key
    if 0x90 <= vkey <= 0x9B:
        return "f{}".format(vkey - 0x8F), "F{}".format(vkey - 0x8F)
    if 0x41 <= vkey <= 0x5A:
        return chr(vkey).lower(), chr(vkey)
    if 0x30 <= vkey <= 0x39:
        return DIGITS[vkey - 0x30], chr(vkey)
    return None, None


def remember_name(name):
    """Show the current button on the settings page."""
    try:
        import xbmcaddon

        xbmcaddon.Addon("script.kodi.xray").setSetting("key_name", name or "Not set")
    except Exception:
        pass


def keymap_path():
    return os.path.join(xbmcvfs.translatePath("special://profile/keymaps"), "xray.xml")


COLOURS = ("red", "green", "yellow", "blue")


def keymap_xml(section, open_tag, close_tag, also=()):
    """One global mapping, plus `also`: more (section, open, close) for the same action."""
    mappings = [(section, open_tag, close_tag)] + list(also)
    body = "".join("    <{0}>\n      {1}{2}{3}\n    </{0}>\n".format(sec, o, ACTION, c)
                   for sec, o, c in mappings)
    return ("<!-- Written by Kodi X-Ray (Settings > Playback > Choose X-Ray button). -->\n"
            "<keymap>\n  <global>\n" + body + "  </global>\n</keymap>\n")


def write_keymap(section, open_tag, close_tag, also=()):
    path = keymap_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(keymap_xml(section, open_tag, close_tag, also))
    sync_android_keys(reload=False)
    xbmc.executebuiltin("Action(reloadkeymaps)")


class KeyCapture(xbmcgui.WindowDialog):
    """Shows a prompt and records the next key press."""

    def __init__(self, prompt="Press the key to use for X-Ray (Back to cancel)"):
        super().__init__()
        self.code = None
        self.action_id = None
        width, height = 1280, 720
        self.addControl(xbmcgui.ControlImage(0, 0, width, height, "", colorDiffuse="CC000000"))
        self.addControl(xbmcgui.ControlLabel(
            0, 320, width, 40, prompt,
            font="font13", textColor="FFF0F0F0", alignment=0x00000002))

    def onAction(self, action):
        if action.getId() in (10, 92):  # previous menu / back
            self.close()
            return
        code = action.getButtonCode()
        if code:
            self.code = code
            self.action_id = action.getId()
            self.close()


def capture_key(prompt=None):
    dialog = KeyCapture(prompt) if prompt else KeyCapture()
    dialog.doModal()
    code, action_id = dialog.code, dialog.action_id
    del dialog
    return code if prompt is None else (code, action_id)


# Extra keys for the open panel (style / score). The defaults always work too,
# so nobody is left without a key: Menu (C) for the style, the header buttons for both.
PANEL_KEYS = {
    "style": ("panel style", "Menu"),
    "score": ("Match details", None),  # optional extra key, alongside F3 and yellow
}
NO_KEY_NAME = "Panel button only"  # settings text when a function has neither key
PANEL_ACTIONS = (1, 2, 3, 4, 7, 10, 92, 12, 68, 79, 229, 13)  # arrows, OK, Back, Play, Stop
# Keys Kodi itself acts on during playback (it would switch the panel AND seek or
# open a dialog): Info, Fast-forward, Rewind, skips and steps, OSD, the Menu key.
KODI_ACTIONS = (11, 14, 15, 20, 21, 22, 23, 24, 25, 77, 78, 117)


def panel_key_problem(which, code, action_id):
    """Why this key can't change the panel, or None when it can."""
    if action_id in PANEL_ACTIONS:
        return "That key already moves, opens or closes the panel. Choose another one."
    if action_id in KODI_ACTIONS:
        return "Kodi uses that key while a video plays. Choose another one."
    name = key_name(code)[1]
    if name and name == current_key():
        return "That is your X-Ray key. Choose another one."
    if name in ("F1", "F2", "F3", "F4") or action_id in (215, 216, 217, 218):  # overlay.TAB_KEYS
        return "That key already moves, opens or closes the panel. Choose another one."
    try:
        import xbmcaddon

        other = "score" if which == "style" else "style"
        if str(code) == xbmcaddon.Addon("script.kodi.xray").getSetting(other + "_button"):
            return "That key already changes the {}. Choose another one.".format(PANEL_KEYS[other][0])
    except Exception:
        pass
    return None


def panel_key_label(which, name=None):
    """Settings text: "F7 (+ Menu)", just "F7" when there is no default key, else the default."""
    default = PANEL_KEYS[which][1]
    if not name:
        return default or NO_KEY_NAME
    return "{} (+ {})".format(name, default) if default else name


def panel_key_reset_choice(which):
    default = PANEL_KEYS[which][1]
    return "Default keys only ({})".format(default) if default else "No key (use the panel button)"


def assign_panel_key(which):
    import xbmcaddon

    def fresh():  # made right before writing: an older Addon writes its stale copy back (review #13)
        return xbmcaddon.Addon("script.kodi.xray")

    what = PANEL_KEYS[which][0]
    index = xbmcgui.Dialog().select("Choose {} button".format(what),
                                    ["Press a key now\u2026", panel_key_reset_choice(which)])
    if index < 0:
        return
    if index == 1:
        addon = fresh()
        addon.setSetting(which + "_button", "")
        addon.setSetting(which + "_button_name", panel_key_label(which))
        return
    code, action_id = capture_key("Press the key that changes the {} (Back to cancel)".format(what))
    if not code:
        return
    problem = panel_key_problem(which, code, action_id)
    if problem:
        xbmcgui.Dialog().ok("Kodi X-Ray", problem)
        return
    name = key_name(code)[1] or "Button {}".format(code)
    addon = fresh()
    addon.setSetting(which + "_button", str(code))
    addon.setSetting(which + "_button_name", panel_key_label(which, name))
    xbmc.log("Kodi X-Ray: {} key: {}".format(what, name), xbmc.LOGINFO)  # the setting shows the new key


def assign_key():
    labels = ["Press a key now\u2026"] + [preset[0] for preset in PRESETS]
    index = xbmcgui.Dialog().select("Choose X-Ray button", labels)
    if index < 0:
        return
    if index == 0:
        code = capture_key()
        if not code:
            return
        if not code & KEY_VKEY:
            xbmcgui.Dialog().ok(
                "Kodi X-Ray", "That button can't be captured here. Pick a remote colour button from the list instead."
            )
            return
        tag, name = key_name(code)
        if tag:
            write_keymap("keyboard", "<{}>".format(tag), "</{}>".format(tag))
        else:
            write_keymap("keyboard", '<key id="{}">'.format(code), "</key>")
            name = "Key {}".format(code)
    else:
        name, section, open_tag, close_tag = PRESETS[index - 1]
        write_keymap(section, open_tag, close_tag)
    remember_name(name)
    xbmc.log("Kodi X-Ray: X-Ray button: {}".format(name), xbmc.LOGINFO)  # the setting and start page show it


def current_key():
    """Human name of the assigned X-Ray key, or None."""
    import re

    try:
        with open(keymap_path(), encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return None
    match = re.search(r"<([a-z0-9]+)>\s*" + re.escape(ACTION), text)
    if match:
        tag = match.group(1)
        if tag in ("red", "green", "yellow", "blue"):
            return "Remote {} button".format(tag)
        if tag in DIGITS:
            return str(DIGITS.index(tag))
        return tag.upper()
    match = re.search(r'<key id="(\d+)">', text)
    if not match:
        return None
    return key_name(int(match.group(1)))[1] or "Key {}".format(match.group(1))


def read_mappings(text):
    """[(section, open_tag, close_tag)] of every X-Ray mapping in a keymap written by X-Ray."""
    import re

    found = re.findall(r"<(keyboard|remote)>\s*(<([a-z0-9]+)(?: [^>]*)?>)" + re.escape(ACTION) + r"(</\3>)", text)
    return [(section, open_tag, close_tag) for section, open_tag, _tag, close_tag in found]


def _read_keymap():
    try:
        with open(keymap_path(), encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        return ""


def repair_keymap():
    """Put xray.xml back as the user chose it. 1.0.6 and 1.0.6.1 added the keyboard twin of a
    remote colour button to it, and 1.0.6 rewrote it with that button alone, dropping F4, the
    default keyboard key. The twins now live in their own file (sync_android_keys), so they
    leave this one, and a key map left with one remote colour button alone gets F4 back."""
    mappings = read_mappings(_read_keymap())
    remote = {o.strip("<>") for sec, o, _c in mappings if sec == "remote" and o.strip("<>") in COLOURS}
    kept = [m for m in mappings if not (m[0] == "keyboard" and m[1].strip("<>") in remote)]
    if kept == mappings:
        return False
    if len(kept) == 1 and kept[0][0] == "remote":
        kept.insert(0, ("keyboard", "<f4>", "</f4>"))
    write_keymap(kept[0][0], kept[0][1], kept[0][2], also=kept[1:])
    return True


# Kodi on Android receives a remote's colour buttons as keyboard keys (red is keyboard <red>,
# not remote <red>), so a remote colour button chosen as the X-Ray key needs a keyboard
# mapping there. It lives in its own file, written only on Android: xray.xml stays exactly
# as the user chose it on every platform.
ANDROID_KEYMAP = "xray-android.xml"


def android_keymap_path():
    return os.path.join(os.path.dirname(keymap_path()), ANDROID_KEYMAP)


def sync_android_keys(reload=True):
    """Write (Android, a remote colour button chosen) or remove the Android twin file."""
    tags = []
    if xbmc.getCondVisibility("System.Platform.Android"):
        tags = [o.strip("<>") for sec, o, _c in read_mappings(_read_keymap())
                if sec == "remote" and o.strip("<>") in COLOURS]
    path = android_keymap_path()
    if tags:
        text = ("<!-- Written by Kodi X-Ray: on Android a remote's colour buttons arrive as keyboard keys. -->\n"
                "<keymap>\n  <global>\n    <keyboard>\n"
                + "".join("      <{0}>{1}</{0}>\n".format(tag, ACTION) for tag in tags)
                + "    </keyboard>\n  </global>\n</keymap>\n")
        try:
            with open(path, encoding="utf-8") as handle:
                if handle.read() == text:
                    return
        except OSError:
            pass
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    else:
        try:
            os.remove(path)
        except FileNotFoundError:
            return
    if reload:
        xbmc.executebuiltin("Action(reloadkeymaps)")


# While the panel is open its colour buttons are X-Ray's (red All Cast, green Style, yellow Score,
# blue Play). Kodi maps them globally to the TV, Videos, Music and Pictures windows, and an
# add-on dialog never sees a key the keymap turned into a window change, so a second keymap maps
# them to Kodi's Red/Green/Yellow/Blue actions, only while the panel is open.
# Kodi loads keymaps by filename and the last mapping wins within the same context.
# The panel's global colour actions must load after xray.xml and xray-android.xml.
PANEL_KEYMAP = "zz-xray-panel.xml"
LEGACY_PANEL_KEYMAP = "xray-panel.xml"


def panel_keymap_path():
    return os.path.join(os.path.dirname(keymap_path()), PANEL_KEYMAP)


def panel_keymap_xml():
    keys = "".join("      <{0}>{1}</{0}>\n".format(tag, tag.capitalize()) for tag in COLOURS)
    return ("<!-- Written by Kodi X-Ray while its panel is open; removed when it closes. -->\n"
            "<keymap>\n  <global>\n    <keyboard>\n" + keys + "    </keyboard>\n"
            "    <remote>\n" + keys + "    </remote>\n  </global>\n</keymap>\n")


def set_panel_keys(on):
    """Install (on) or remove the panel's colour-button keymap and reload Kodi's keymaps."""
    path = panel_keymap_path()
    legacy = os.path.join(os.path.dirname(path), LEGACY_PANEL_KEYMAP)
    # Never replace a user's mapping. Both temporary names sort after the
    # normal X-Ray maps, even when the first name is already in use.
    fallback = os.path.join(os.path.dirname(path), "zzz-xray-panel.xml")
    expected = panel_keymap_xml()
    changed = active = False
    for candidate in (legacy, path, fallback):
        try:
            if os.path.islink(candidate):
                continue
            with open(candidate, encoding="utf-8", errors="replace") as handle:
                if handle.read(len(expected) + 1) != expected:
                    continue
            if on and candidate != legacy and not active:
                active = True
            else:
                os.remove(candidate)
                changed = True
        except FileNotFoundError:
            if on and candidate != legacy and not active:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(candidate, "x", encoding="utf-8") as handle:
                    handle.write(expected)
                active = True
    if changed or active:
        xbmc.executebuiltin("Action(reloadkeymaps)")
    if on and not active:
        raise OSError("panel keymap filenames are already in use")


def install_default_key(addon):
    """First run only: map F4 and the remote's blue button (Kodi's F4) so X-Ray works out of the
    box and the four colour buttons are X-Ray's: red All Cast, green Style, yellow Score, blue X-Ray /
    Play. An existing choice (F5 before 0.9.8) is kept."""
    if addon.getSetting("default_key_done") == "true":
        if not repair_keymap():
            sync_android_keys()
        return
    if not os.path.exists(keymap_path()):
        write_keymap("keyboard", "<f4>", "</f4>", also=[("remote", "<blue>", "</blue>")])
    else:
        sync_android_keys()
    addon.setSetting("default_key_done", "true")


def sync_key_name():
    remember_name(current_key())
    sync_panel_key_names()


def sync_panel_key_names():
    """Settings show e.g. "F7 (+ Menu)": refresh names stored by 0.9.2 ("Menu / FF")."""
    try:
        import xbmcaddon

        addon = xbmcaddon.Addon("script.kodi.xray")
    except Exception:
        return
    for which in PANEL_KEYS:
        code = addon.getSetting(which + "_button")
        if code:
            try:
                name = key_name(int(code))[1] or "Button {}".format(code)
            except ValueError:
                continue
            wanted = panel_key_label(which, name)
        else:
            wanted = panel_key_label(which)
        if addon.getSetting(which + "_button_name") != wanted:
            addon.setSetting(which + "_button_name", wanted)
