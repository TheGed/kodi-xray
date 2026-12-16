"""Native First Setup. The optional hooks own phone access and server authorization."""
import http.client
import importlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from . import api, connection, engine, external_engine, server_profiles
from .first_run import device_check, read_setup_progress, setup_progress
from .keymap import current_key
from .kodi import PICTURE_SOURCES, picture_source
from .setup_profile import Stage, Step

TITLE = "First Setup"
INTERNAL = "Internal engine"
EXTERNAL = "External engine"
CONTINUE = "Continue"
PREVIOUS = "Previous step"
KEY_LABELS = {"fkeys": "F keys", "colours": "Colour buttons"}
DOWNLOAD_ESTIMATE = 110 << 20  # The installer checks the selected release's actual size.
SERVICE = "XRay.Service"
RESTART = "XRay.RestartEngine"
MODELS = "XRay.EngineModels"
ATTEMPT = "XRay.EngineAttempt"
SETUP_CHANGED = "XRay.SetupChanged"


@dataclass(frozen=True)
class PhoneHandoff:
    state: str
    url: str = ""
    qr_path: str = ""


def _hooks():
    try:
        return importlib.import_module(".setup_hooks", __package__)
    except ImportError:
        return None


def _phone_image(info):
    if not isinstance(info, PhoneHandoff) or info.state != "ready":
        return False
    try:
        parts = urlsplit(info.url)
        image = Path(info.qr_path)
        return (parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
                and parts.username is None and not parts.query and not parts.fragment
                and all(33 <= ord(c) <= 126 for c in info.url)
                and image.is_absolute() and image.is_file())
    except (OSError, ValueError):
        return False


def _texture(name):
    path = xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo("path"))
    return str(Path(path) / "resources" / "media" / name)


def _backdrop():
    return xbmcgui.ControlImage(0, 0, 1280, 720, _texture("white.png"), colorDiffuse="FF121820")


def _button(x, y, width, height, label):
    return xbmcgui.ControlButton(x, y, width, height, label, focusTexture=_texture("accent.png"),
                                 noFocusTexture=_texture("dark.png"), textOffsetX=22,
                                 font="font13", textColor="FFFFFFFF", focusedColor="FFFFFFFF")


class ExternalOnly(xbmcgui.WindowDialog):
    """Only enabled choices receive focus. The unavailable engine is a label."""

    def __init__(self, rows):
        super().__init__()
        self.choice = -1
        self.addControl(_backdrop())
        self.addControl(xbmcgui.ControlLabel(150, 92, 990, 64, "Device check", font="font30_title"))
        self.external = _button(150, 200, 970, 64, rows[0][0])
        self.previous = _button(150, 482, 970, 64, rows[2][0])
        self.addControl(self.external)
        self.addControl(xbmcgui.ControlLabel(170, 270, 950, 43, rows[0][1], font="font13"))
        self.addControl(xbmcgui.ControlLabel(170, 345, 950, 52, rows[1][0],
                                            font="font20_title", textColor="FF98A4B3"))
        self.addControl(xbmcgui.ControlLabel(170, 395, 950, 43, rows[1][1],
                                            font="font13", textColor="FF98A4B3"))
        self.addControl(self.previous)
        self.external.controlDown(self.previous)
        self.previous.controlUp(self.external)
        self.setFocus(self.external)

    def onAction(self, action):
        if action.getId() in (10, 92):
            self.close()

    def onControl(self, control):
        self.choice = 0 if control.getId() == self.external.getId() else 2
        self.close()


class PhoneWelcome(xbmcgui.WindowDialog):
    """A single locally provided QR and a remote-control route through the same setup."""

    def __init__(self, info):
        super().__init__()
        self.next = None
        self.dismissed = False
        self.addControl(_backdrop())
        self.qr = xbmcgui.ControlImage(115, 168, 288, 288, info.qr_path, colorDiffuse="FFFFFFFF")
        self.addControl(self.qr)
        self.addControl(xbmcgui.ControlLabel(115, 90, 1050, 52, "Set up Kodi X-Ray", font="font30_title"))
        self.addControl(xbmcgui.ControlLabel(115, 526, 1050, 35, info.url, font="font13"))
        self.addControl(xbmcgui.ControlLabel(450, 168, 700, 42, "Set up with your phone", font="font30_title"))
        for index, text in enumerate((
                "Scan the QR code on your home network.",
                "If prompted, use your Kodi web server credentials.",
                "Manage web access in Kodi · Settings → Services → Control")):
            self.addControl(xbmcgui.ControlLabel(450, 225 + index * 37, 700, 36, text, font="font13"))
        self.continue_button = _button(450, 368, 545, 60, "Continue in Kodi")
        self.later_button = _button(450, 432, 545, 60, "Set up later")
        self.addControl(self.continue_button)
        self.addControl(self.later_button)
        self.continue_button.controlDown(self.later_button)
        self.later_button.controlUp(self.continue_button)

    def onAction(self, action):
        if action.getId() in (10, 92):
            self.dismissed = True

    def onControl(self, control):
        if control.getId() == self.continue_button.getId():
            self.next = Step.DEVICE
        self.dismissed = True

    def choose(self):
        # Leave the QR visible through intermediate phone checkpoints. A Kodi
        # choice resumes from the latest checkpoint shared by the two screens.
        self.show()
        try:
            self.setFocus(self.continue_button)
            while not self.dismissed and read_setup_progress().stage != Stage.COMPLETE:
                if engine.MONITOR.waitForAbort(0.25):
                    break
        finally:
            self.close()
        return self.next


def _set(name, value):
    addon = xbmcaddon.Addon()
    if addon.getSetting(name) != value:
        addon.setSetting(name, value)
    return xbmcaddon.Addon().getSetting(name) == value


def _tmdb_status(token):
    """Check only TMDb's credential on its fixed HTTPS host, without redirects or log output."""
    if not token or not all(33 <= ord(char) <= 126 for char in token):
        return "invalid"
    endpoint, headers = "/3/configuration", {}
    if re.fullmatch("[0-9a-fA-F]{32}", token):
        endpoint += "?api_key=" + token
    else:
        headers["Authorization"] = "Bearer " + token
    request = http.client.HTTPSConnection("api.themoviedb.org", timeout=3)
    with api._OPEN_LOCK:
        if api._CLOSED.is_set():
            return "unavailable"
        api._OPEN.add(request)
    try:
        request.request("GET", endpoint, headers=headers)
        status = request.getresponse().status
    except (OSError, ValueError, http.client.HTTPException):
        return "unavailable"
    finally:
        with api._OPEN_LOCK:
            api._OPEN.discard(request)
        request.close()
    if status == 200:
        return "ok"
    return "invalid" if status in (401, 403) else "unavailable"


def _address(value):
    from .link_client import address
    try:
        return address(value)
    except ValueError:
        return ""


class Wizard:
    def __init__(self, *, title=TITLE):
        self.title = title
        self.dialog = xbmcgui.Dialog()
        self.window = xbmcgui.Window(10000)
        self.hooks = _hooks()
        self.tmdb_verified = None
        self.external_verified = None
        self.previous_attempt = None
        self.server_page = None
        self.server_focus = 0
        self.opened_services = False

    def choose(self, heading, *rows, focus=0):
        if heading == "Device check" and rows[0][0] == EXTERNAL:
            window = ExternalOnly(rows)
            window.doModal()
            return window.choice
        items = [xbmcgui.ListItem(label, detail) for label, detail in rows]
        index = self.dialog.select(self.title + " · " + heading, items, useDetails=True, preselect=focus)
        return index if 0 <= index < len(items) else -1

    def ok(self, text):
        self.dialog.ok(self.title, text)

    def welcome(self, _profile):
        try:
            phone = getattr(self.hooks, "phone_handoff", lambda: None)()
        except (OSError, RuntimeError, ValueError):
            phone = None
        if _phone_image(phone):
            return PhoneWelcome(phone).choose()
        off = isinstance(phone, PhoneHandoff) and phone.state == "http_off"
        rows = [("Continue in Kodi", "Use your remote or keyboard. No phone required.")]
        if off:
            rows.append(("Open Kodi settings", "Kodi web server is off · Settings → Services → Control"))
        rows.append(("Set up later", "Return to Kodi X-Ray."))
        choice = self.choose("Set up Kodi X-Ray", *rows)
        if choice == 0:
            return Step.DEVICE
        if off and choice == 1:
            self.ok("Enable Allow remote control via HTTP in Settings → Services → Control to use your phone.")
            self.opened_services = True
            xbmc.executebuiltin("ActivateWindow(ServiceSettings)")
        return None

    def device(self, _profile):
        addon = xbmcaddon.Addon()
        facts = device_check(addon, DOWNLOAD_ESTIMATE)
        state = facts["internal"]
        allowed = state not in ("unsupported", "missing_path", "insufficient_space")
        details = {
            "installed": "Check the Internal engine and face models on this device.",
            "download": "Install the engine on this Kodi device.",
            "unknown_space": "Available storage will be checked during installation.",
        }.get(state, "")
        if state == "download" and facts["available"] < facts["needed"] + DOWNLOAD_ESTIMATE:
            details = "Storage is limited. Updates may need more space."
        rows = [(INTERNAL, details)] if allowed else []
        rows.append((EXTERNAL, "Use Kodi X-Ray Server on Windows or with Docker."))
        if not allowed:
            detail = "This device needs an External engine."
            if state == "missing_path":
                detail = "Local engine path is missing. Check Settings → Setup."
            elif state == "insufficient_space":
                detail = "Free up about {} MB to install the Internal engine.".format(
                    (facts["shortfall"] + (1 << 20) - 1) >> 20)
            rows.append(("Internal engine unavailable", detail))
        rows.append((PREVIOUS, "Setup options"))
        choice = self.choose("Device check", *rows, focus=int(allowed and addon.getSetting("engine_mode") == "external"))
        if choice < 0:
            return None
        if rows[choice][0] == INTERNAL:
            if addon.getSetting("engine_mode") != "internal":
                self.previous_attempt = self.window.getProperty(ATTEMPT)
                next_profile = setup_progress(step=Step.TMDB, expected=_profile,
                                              save=lambda: _set("engine_mode", "internal"))
                if next_profile.step == Step.TMDB and next_profile.stage == Stage.IN_PROGRESS:
                    self.window.setProperty(RESTART, "true")
                return next_profile
            return Step.TMDB
        if rows[choice][0] == EXTERNAL:
            return Step.EXTERNAL
        if rows[choice][0] == PREVIOUS:
            return Step.WELCOME
        self.ok(rows[choice][1])
        return Step.DEVICE

    def save_error(self):
        self.ok("Couldn’t save First Setup. Open Finish Setup and try again.")
        return None

    def check_tmdb(self, token):
        if token and token == self.tmdb_verified:
            return True
        result = _tmdb_status(token)
        if result == "ok":
            self.tmdb_verified = token
            return True
        self.ok("TMDb didn’t accept that API key or token. Check themoviedb.org → Settings → API."
                if result == "invalid" else "Couldn’t reach TMDb. Try again.")
        return False

    def tmdb(self, _profile):
        saved = xbmcaddon.Addon().getSetting("tmdb_token").strip()
        rows = [(CONTINUE, "Use the saved TMDb API key or token.")] if saved else []
        rows += [("Enter API key or token", "themoviedb.org → Settings → API"), (PREVIOUS, "Device check")]
        choice = self.choose("Connect to TMDb", *rows)
        if choice < 0:
            return None
        selected = rows[choice][0]
        if selected == PREVIOUS:
            return Step.DEVICE
        token = saved if selected == CONTINUE else self.dialog.input(
            "TMDb API key or token", option=xbmcgui.ALPHANUM_HIDE_INPUT).strip()
        if not token or not self.check_tmdb(token):
            return Step.TMDB
        if token != saved:
            self.previous_attempt = self.window.getProperty(ATTEMPT)
            next_profile = setup_progress(step=Step.INSTALL, expected=_profile, save=lambda: _set("tmdb_token", token))
            if next_profile.step == Step.INSTALL and next_profile.stage == Stage.IN_PROGRESS:
                self.window.setProperty(RESTART, "true")
            return next_profile
        return Step.INSTALL

    def internal_state(self):
        addon = xbmcaddon.Addon()
        custom = addon.getSetting("engine_path")
        if addon.getSetting("engine_mode") != "internal" or not engine.internal_supported():
            return "device"
        if not Path(custom or engine.default_engine_path()).is_file():
            return "device" if custom else "install"
        if self.window.getProperty(SERVICE) != "true":
            return "service"
        if (self.previous_attempt is not None and self.previous_attempt == self.window.getProperty(ATTEMPT)
                or self.window.getProperty(RESTART) == "true"):
            return "starting"
        if self.window.getProperty("XRay.EngineStartError"):
            return "error"
        if self.window.getProperty(MODELS) == "ok":
            return "ready"
        if self.window.getProperty(MODELS) == "missing":
            return "models"
        return "starting"

    def wait_for_internal(self):
        deadline = time.monotonic() + 42
        with_progress = self.internal_state() == "starting"
        if with_progress:
            progress = xbmcgui.DialogProgressBG()
            progress.create(TITLE, "Checking the Internal engine and face models…")
        try:
            while not engine.MONITOR.abortRequested():
                state = self.internal_state()
                if state != "starting" or time.monotonic() >= deadline:
                    return state
                if engine.MONITOR.waitForAbort(0.25):
                    break
        finally:
            if with_progress:
                progress.close()
        return "aborted"

    def install(self, _profile):
        addon = xbmcaddon.Addon()
        custom = addon.getSetting("engine_path")
        installed = Path(custom or engine.default_engine_path()).is_file()
        state = self.internal_state()
        repair = installed and state == "models" and not custom and bool(engine.engine_asset())
        download = not installed or repair
        label = ("Download again" if repair else "Install and check") if download else "Check engine"
        detail = "Download the Internal engine (about 110 MB)." if download else "Check the face models."
        choice = self.choose(INTERNAL, (label, detail), (PREVIOUS, "Connect to TMDb"))
        if choice < 0:
            return None
        if choice == 1:
            return Step.TMDB
        if not self.check_tmdb(addon.getSetting("tmdb_token").strip()):
            return Step.TMDB
        if state == "device":
            return Step.DEVICE
        if state == "service":
            self.ok("X-Ray service isn’t running. Restart Kodi or re-enable the add-on.")
            return Step.INSTALL
        if download:
            from .controller import install_engine

            self.previous_attempt = self.window.getProperty(ATTEMPT)
            if install_engine(force=repair) or not Path(engine.default_engine_path()).is_file():
                return Step.INSTALL
        elif state != "ready":
            self.window.setProperty(RESTART, "true")
        ready = self.wait_for_internal()
        if ready == "ready":
            return Step.CONNECTION
        if ready == "aborted":
            return None
        self.ok({
            "error": self.window.getProperty("XRay.EngineStartError"),
            "models": "The Internal engine is incomplete. Check the face models.",
            "service": "X-Ray service isn’t running. Restart Kodi or re-enable the add-on.",
        }.get(ready) or "The Internal engine isn’t ready. Try again.")
        return Step.INSTALL

    def _active_server(self, addon):
        address = addon.getSetting("backend_url").rstrip("/")
        if not address or _address(address) != address or not server_profiles.credential_for(addon):
            return ""
        record = external_engine.snapshot(address)
        return address if record.get("checked") and record.get("connection") == "connected" else ""

    def _authorize(self, address):
        authorize = getattr(self.hooks, "authorize_server", None)
        if authorize is None:
            self.ok("Server Setup is unavailable in this build. Install the current Kodi X-Ray add-on and server.")
            return False
        self.external_verified = None
        try:
            approved = authorize(address)
        except (OSError, RuntimeError, ValueError):
            self.ok("Couldn’t check the External engine. Try Server Setup again.")
            return False
        if approved is not True:
            return False
        addon = xbmcaddon.Addon()
        active = self._active_server(addon)
        if addon.getSetting("engine_mode") == "external" and active == address:
            self.external_verified = (active, server_profiles.credential_for(addon))
            return True
        self.ok("The External engine hasn’t been verified. Test the connection again.")
        return False

    def external(self, _profile):
        return self.server_menu(previous=True)

    def server_menu(self, *, previous=False):
        addon = xbmcaddon.Addon()
        address = addon.getSetting("backend_url").rstrip("/")
        folder = xbmcvfs.translatePath(engine.ADDON_DATA)
        try:
            if not Path(folder).is_absolute():
                raise ValueError("Invalid add-on profile")
            records = server_profiles.LinkedServers(folder)
            servers = records.entries()
        except (ValueError, OSError, RecursionError):
            self.ok("Couldn’t open saved servers. Try again.")
            return Step.DEVICE if previous else None
        active_url = address if addon.getSetting("engine_mode") == "external" else ""
        active_index = next((i for i, (_, url, active) in enumerate(servers) if active and url == active_url), 0)
        if self.server_page is None or self.server_page >= len(servers):
            self.server_page = active_index - active_index % 2
            self.server_focus = active_index % 2
        start = self.server_page
        page = servers[start:start + 2]
        rows = []
        for key, url, active in page:
            name = records.name(key)
            marker = "Active" if active and url == active_url else ""
            rows.append((name or url, " · ".join(filter(None, (url if name else "", marker)))))
        add = len(rows)
        rows.append(("Add server", "Enter a server address to pair."))
        more = len(rows)
        if len(servers) > 2:
            rows.append(("More servers", "Choose a saved server."))
        if previous:
            rows.append((PREVIOUS, "Device check"))
        selection = self.choose("Your servers", *rows, focus=min(self.server_focus, len(page)))
        if selection < 0:
            return None
        if selection < add:
            self.server_focus = selection
            key, url, _ = page[selection]
            return self._saved_server(records, key, url)
        if selection == more and len(servers) > 2:
            self.server_page = start + 2 if start + 2 < len(servers) else 0
            self.server_focus = 0
            return Step.EXTERNAL
        if selection != add:
            return Step.DEVICE
        address = _address(address)
        preset = "" if any(url == address for _, url, _ in servers) else address
        entered = self.dialog.input("Server address", defaultt=preset).strip()
        if not entered:
            return Step.EXTERNAL
        url = _address(entered)
        if not url:
            self.ok("Enter a secure HTTPS server address.")
            return Step.EXTERNAL
        if not self._authorize(url):
            return Step.EXTERNAL
        self.server_page = None
        return Step.CONNECTION

    def _saved_server(self, records, key, url):
        name = records.name(key)
        selection = self.choose(name or url, ("Use this server", url),
                                ("Rename server", "Give this server a name on Kodi."),
                                ("Forget server", "Remove this saved connection from Kodi."))
        if selection == 0:
            return Step.CONNECTION if self._authorize(url) else Step.EXTERNAL
        if selection == 2 and self.dialog.yesno("Forget server", "Forget this server on Kodi?\n" + url,
                                                 yeslabel="Forget", nolabel="Cancel"):
            try:
                # 1.4.3 (review): also its remembered status and any staged grant, as in the Web UI.
                forget = getattr(self.hooks, "forget_server", None)
                if forget is not None:
                    forget(records, records.revision, key)
                else:
                    records.forget(records.revision, key)
                self.server_page = None
            except (OSError, ValueError, server_profiles.Conflict):
                self.ok("Couldn’t update saved servers. Open the list and try again.")
        if selection == 1:
            entered = self.dialog.input("Server name", defaultt=name)
            if entered:
                try:
                    records.rename(records.revision, key, entered)
                except ValueError:
                    self.ok("Enter a name of up to 60 characters without control characters.")
                except (OSError, RecursionError, server_profiles.Conflict):
                    self.ok("Couldn’t save the name. Open the server and try again.")
        return Step.EXTERNAL

    def connection(self, _profile):
        addon = xbmcaddon.Addon()
        external = addon.getSetting("engine_mode") == "external"
        label = "Connected to your server" if external else "Internal engine ready"
        if not self.verified(addon):
            label = "Check connection" if external else "Check the Internal engine"
        rows = [(CONTINUE, "Choose how X-Ray gets the paused frame."),
                ("Change engine", "Your saved servers will be kept.")]
        if external:
            rows.append(("Manage servers", "Switch, rename or add a server."))
        choice = self.choose(label, *rows)
        if choice < 0:
            return None
        if choice == 1:
            return Step.DEVICE
        if choice == 2:
            return Step.EXTERNAL
        if self.verified(addon, recheck=True):
            return Step.SOURCE
        return Step.EXTERNAL if external else Step.INSTALL

    def verified(self, addon, *, recheck=False):
        if addon.getSetting("engine_mode") == "external":
            address = self._active_server(addon)
            if not address:
                return False
            identity = (address, server_profiles.credential_for(addon))
            return identity == self.external_verified or (recheck and self._authorize(address))
        if self.internal_state() != "ready":
            return False
        token = addon.getSetting("tmdb_token").strip()
        return bool(token) and (token == self.tmdb_verified or (recheck and self.check_tmdb(token)))

    def source(self, profile):
        addon = xbmcaddon.Addon()
        values = ("auto", "screen", "file")
        rows = [
            (PICTURE_SOURCES["auto"], "Try Screen capture first, then Video file if needed."),
            (PICTURE_SOURCES["screen"], "Take a screenshot of the paused video."),
            (PICTURE_SOURCES["file"], "Open the video at its source and read the paused frame."),
            (PREVIOUS, "Connection"),
        ]
        choice = self.choose("Picture source", *rows, focus=values.index(picture_source(addon)))
        if choice < 0:
            return None
        if choice == len(values):
            return Step.CONNECTION
        return setup_progress(step=Step.SHORTCUTS, expected=profile, save=lambda: _set("frame_source", values[choice]))

    def shortcuts(self, profile):
        values = tuple(KEY_LABELS)
        selected = xbmcaddon.Addon().getSetting("shortcut_keys")
        focus = values.index(selected) if selected in values else 0
        choice = self.choose("Shortcut labels", ("F keys", "F1 · F2 · F3 · F4"),
                             ("Colour buttons", "Red · Green · Yellow · Blue"),
                             (PREVIOUS, "Picture source · Label choice won’t remap your buttons."), focus=focus)
        if choice < 0:
            return None
        if choice == len(values):
            return Step.SOURCE
        return setup_progress(step=Step.REVIEW, expected=profile, save=lambda: _set("shortcut_keys", values[choice]))

    def review(self, profile):
        addon = xbmcaddon.Addon()
        external = addon.getSetting("engine_mode") == "external"
        address = addon.getSetting("backend_url")
        record = external_engine.snapshot(address) if external else {}
        version = record.get("version") if external else engine.engine_version_number(addon.getSetting("engine_path"))
        engine_label = EXTERNAL if external else INTERNAL
        if version:
            engine_label += " " + str(version)
        actual = current_key()
        shortcut = KEY_LABELS.get(addon.getSetting("shortcut_keys"), KEY_LABELS["fkeys"])
        rows = [
            ("Finish Setup", "X-Ray button · " + actual if actual else "Set your X-Ray button in Settings → Playback."),
            ("Engine", engine_label),
            ("Picture source", PICTURE_SOURCES[picture_source(addon)]),
            ("Shortcut labels", shortcut),
        ]
        ready = self.verified(addon)
        choice = self.choose("Ready to use X-Ray" if ready else "Review", *rows)
        if choice < 0:
            return None
        if choice > 0:
            return (Step.DEVICE, Step.SOURCE, Step.SHORTCUTS)[choice - 1]
        latest = read_setup_progress()
        if latest != profile:
            return latest
        addon = xbmcaddon.Addon()
        if external != (addon.getSetting("engine_mode") == "external"):
            return Step.DEVICE
        if not self.verified(addon, recheck=True):
            return Step.EXTERNAL if external else Step.INSTALL
        return setup_progress(verified=True, expected=profile)

    def run(self, profile):
        steps = {Step.WELCOME: self.welcome, Step.DEVICE: self.device, Step.TMDB: self.tmdb,
                 Step.INSTALL: self.install, Step.EXTERNAL: self.external, Step.CONNECTION: self.connection,
                 Step.SOURCE: self.source, Step.SHORTCUTS: self.shortcuts, Step.REVIEW: self.review}
        if profile.setup_action == "start":
            profile = setup_progress(expected=profile)
        while profile.stage == Stage.IN_PROGRESS and not engine.MONITOR.abortRequested():
            latest = read_setup_progress()
            if latest != profile:
                profile = latest
                continue
            picked = steps[profile.step](profile)
            if isinstance(picked, Step):
                profile = setup_progress(step=picked, expected=profile)
            elif picked is None:
                # Back or Set up later always dismisses the native flow, even
                # if the phone moved on while this dialog was visible.
                profile = read_setup_progress()
                break
            else:
                profile = picked
        if profile.stage == Stage.COMPLETE:
            self.window.setProperty(SETUP_CHANGED, "true")
        elif profile.stage == Stage.UNKNOWN:
            self.save_error()
        return profile


def show_servers():
    wizard = Wizard(title="Kodi X-Ray")
    if read_setup_progress().stage != Stage.COMPLETE:
        wizard.ok("Finish First Setup to manage servers from Settings.")
        return
    while not engine.MONITOR.abortRequested():
        if wizard.server_menu() not in (Step.EXTERNAL, Step.CONNECTION):
            return
