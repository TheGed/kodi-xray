"""Start page shown when the add-on is opened from the add-on list.

First Setup opens automatically on the first explicit visit. The first row
returns to an interrupted setup or shows Status once setup is complete.
"""
import json
import os
import time
import urllib.request

import xbmc
import xbmcaddon
import xbmcgui

from . import server_profiles
from .engine import (MONITOR, default_engine_path, engine_asset, engine_version_number, internal_supported,
                     internal_usable)
from .first_run import apply_defaults, native_setup_lock, read_setup_progress
from .setup_profile import Stage
from . import connection as checks, external_engine, maintenance, updates
from .keymap import current_key
from .kodi import PICTURE_SOURCES

HELP = (
    "Play a film or episode. Press your X-Ray button ({key}) to see who\u2019s on screen. "
    "Press it again, or Play, to continue.\n\n"
    "Use the arrow keys to pick a person and press OK. What opens is set in Settings \u2192 Playback. "
    "All Cast shows the whole cast in billing order. For an episode it is Episode Cast, and Whole "
    "Series lists everyone in the show (press Up from the first row to switch).\n\n"
    "Automatic tries Screen capture first, including with MediaCodec (Surface). "
    "If capture is unavailable, X-Ray tries Video file.\n\n"
    "To use one method every time, choose Screen capture or Video file in Settings → Playback → Picture source.\n\n"
    "The panel has two styles: Cards (a strip of cards) and Faces (a card next to each face). "
    "The Style button or Menu (C on a keyboard) switches between them. Match details shows or hides "
    "the score and labels together. Choose the score format in Settings.\n\n"
    "While the panel is open, F1, F2 and F3 (or the red, green and yellow buttons on a remote) "
    "work the buttons next to X-RAY: the cast list, Style and Match details. In the cast list they switch "
    "between Episode Cast and Whole Series.\n\n"
    "The first time you open a title, X-Ray fetches the cast and their photos. The main actors are "
    "ready after a few seconds; a whole film cast takes about a minute. Press X-Ray earlier and a bar "
    "shows the progress.\n\n"
    "The score shows how similar the face is to the actor\u2019s photos. Labels above the name explain "
    "why a match is uncertain. Older engines show \u201cPossible\u201d instead.\n\n"
    "Frames are checked on this device or on your own server. Nothing is sent to a cloud service."
)


def _health(url):
    """None when nothing answers; else whether it can recognise faces. /health answers "ok" even
    without its face models (review #21): its model and database checks decide."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/v1/health", timeout=2) as response:
            answer = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    if not answer.get("status"):
        return None
    checks = answer.get("checks") or {}
    return (checks.get("model") or {}).get("ready") is not False and checks.get("db") is not False


EXTERNAL_SETUP = "This device needs an External engine. Enter your server address."
INTERNAL_SETUP = "This device can run the Internal engine. Add your TMDb API key or token."
STARTING = "Starting the Internal engine\u2026"
STARTUP_WAIT = 8.0


def check(addon, server=None):
    """Check local setup and show the external server's last observed connection."""
    mode = addon.getSetting("engine_mode") or "internal"
    home = xbmcgui.Window(10000)
    if mode == "internal" and not internal_supported():
        return "server", EXTERNAL_SETUP
    if mode == "internal":
        if home.getProperty("XRay.Downloading") == "true":
            return "starting", "Downloading the Internal engine\u2026"
        path = addon.getSetting("engine_path") or default_engine_path()
        if not os.path.isfile(path) and not engine_asset():
            return "server", EXTERNAL_SETUP
        if not addon.getSetting("tmdb_token"):
            return "key", INTERNAL_SETUP
        if not os.path.isfile(path):
            return ("engine", "Download the Internal engine (about 100 MB).") if engine_asset() else (
                "server", EXTERNAL_SETUP)
        if home.getProperty("XRay.RestartEngine") == "true":
            return "starting", STARTING
        error = home.getProperty("XRay.EngineStartError")
        if error:
            return "start_failed", error
        if home.getProperty("XRay.EngineIdle") == "true":
            # 1.2.0: stopped while nothing plays. Its models were checked when it last ran.
            models = home.getProperty("XRay.EngineModels")
            if models not in ("ok", "missing"):
                return "starting", STARTING
            health = models == "ok"
            if health:
                return None, "Ready \u00b7 Internal engine (this device). It starts when you play a video."
        else:
            health = _health("http://127.0.0.1:{}".format(addon.getSetting("engine_port") or 8789))
        if health:
            return None, "Ready \u00b7 Internal engine (this device)."
        if health is False:
            return "engine", "The Internal engine is incomplete: download it again."
        return "starting", STARTING
    url = (addon.getSetting("backend_url") or "").strip()
    token = server_profiles.credential_for(addon)
    if not url or not token or token == "__not_configured__":
        path = addon.getSetting("engine_path") or default_engine_path()
        if not internal_supported() or not (os.path.isfile(path) or engine_asset()):
            return "server", EXTERNAL_SETUP
    if not url:
        return "server", "Enter your server address."
    if not token or token == "__not_configured__":
        return "server", "Finish Setup"
    record = external_engine.snapshot(url) if server is None else server
    connection = record.get("connection")
    if record.get("checked"):
        return (None if connection == "connected" else "server"), checks.message(record)
    if connection == "unavailable":
        return "server", "Couldn\u2019t reach your X-Ray server during playback. Check the server address."
    if connection == "token":
        return "server", "Finish Setup"
    text = "External engine (your home server)."
    if connection is None:
        return "server", "Test connection"
    return None, text + " Last connection succeeded."


def effective_mode(addon):
    """The engine the controller actually uses (mirrors Controller._mode_for).

    1.4.3 (review D-21): a device that cannot run the Internal engine (Android, for
    example) uses External even while engine_mode still says "internal"."""
    mode = addon.getSetting("engine_mode") or "internal"
    if mode == "external" or not internal_usable(addon.getSetting("engine_path")):
        return "external"
    return "internal"


def version_summary(addon, server):
    addon_text = "Add-on {}".format(addon.getAddonInfo("version"))
    offered = None
    if effective_mode(addon) == "internal":
        custom_path = addon.getSetting("engine_path")
        if not os.path.isfile(custom_path or default_engine_path()):
            engine_text = "Internal engine not installed"
        else:
            version = engine_version_number(custom_path)
            engine_text = "Internal engine {}".format(version) if version else "Internal engine version not reported"
    else:
        version = server.get("version")
        connection = server.get("connection")
        if connection == "unavailable":
            engine_text = "External engine unavailable"
        elif type(version) is int and 1 <= version <= 999999:
            engine_text = "External engine {}".format(version)
            offered = external_engine.newer_offer(server)
        elif connection == "connected":
            engine_text = "External engine version not reported"
        else:
            engine_text = "External engine version not checked"
    summary = "{} \u00b7 {}".format(addon_text, engine_text)
    if offered:
        summary += "\nExternal engine {} available".format(offered)
    return summary


def ask_key(addon):
    xbmcgui.Dialog().ok(
        "TMDb API key or token",
        "You can also use an External engine in Settings → Setup.\n\n"
        "On your phone or computer, open themoviedb.org \u2192 Settings \u2192 API. "
        "Enter your API key or Read Access Token on the next screen.",
    )
    value = xbmcgui.Dialog().input("TMDb API key or token", option=xbmcgui.ALPHANUM_HIDE_INPUT).strip()
    if value:
        # A fresh Addon: the page's was read before its menu and these dialogs, and Kodi writes an
        # Addon's whole copy of the settings back (review #13).
        xbmcaddon.Addon().setSetting("tmdb_token", value)  # the service restarts the engine with it
    return bool(value)


def finish_setup(addon, step):
    if step == "key":
        ask_key(addon)
    elif step == "engine":
        if xbmcgui.Dialog().yesno("Kodi X-Ray", "Download the Internal engine (about 100 MB).",
                                  nolabel="Later", yeslabel="Download"):
            from .controller import install_engine

            # An installed engine that answers without its models is downloaded again, not "up to date".
            install_engine(force=os.path.isfile(default_engine_path()))  # the service restarts it afterwards
    elif step in ("server", "start_failed"):
        return _open_settings()
    return False


WEB_SERVER_OFF = "Kodi web server is off · Settings → Services → Control"
WEB_SERVER_HELP = "Enable Allow remote control via HTTP in Settings → Services → Control to use the Web UI."


def web_server_warning():
    """Web UI turned on while Kodi's web server is off (owner 2026-12-17): say where to turn it on.
    True when Kodi's Services settings were opened."""
    if xbmcgui.Dialog().yesno("Web UI", WEB_SERVER_HELP, nolabel="Later", yeslabel="Open Kodi settings"):
        xbmc.executebuiltin("ActivateWindow(ServiceSettings)")
        return True
    return False


SETTINGS_ACTION = "XRay.SettingsAction"
SETTINGS_ACTIONS = ("manage_servers", "test_connection")


def take_settings_action():
    """Manage servers and Test connection save their own settings, so they close Settings and
    leave this request. The rest of the Settings buttons open over Settings."""
    window = xbmcgui.Window(10000)
    action = window.getProperty(SETTINGS_ACTION)
    window.clearProperty(SETTINGS_ACTION)
    return action if action in SETTINGS_ACTIONS else ""


def run_settings_action(action):
    """Run the action, then open Settings again (owner, 2026-12-16): Back returns to Settings."""
    while action and not MONITOR.abortRequested():
        if action == "manage_servers":
            from .first_setup import show_servers

            show_servers()
        else:
            checks.run()
        if MONITOR.abortRequested():
            return
        xbmcaddon.Addon().openSettings()  # a new Addon reads what the action saved
        action = take_settings_action()


def _open_settings():
    """True when Kodi's Services settings were opened: the start page then closes (Neon gate #2)."""
    # Not the start page's own: Settings saves every value of the Addon it is opened with, and a
    # phone can have changed some since that page came up.
    addon = xbmcaddon.Addon()
    previous = checks.credentials(addon)
    web_ui = addon.getSetting("web_ui") != "false"
    addon.openSettings()
    run_settings_action(take_settings_action())
    if not web_ui and xbmcaddon.Addon().getSetting("web_ui") != "false":
        from .web_address import configured_endpoint

        # The service leaves this warning to the start page, which holds the native lock.
        if configured_endpoint(xbmc).state == "disabled" and web_server_warning():
            return True
    if (xbmcaddon.Addon().getSetting("engine_mode") or "internal") == "internal":
        wait_for_engine_download()  # its dialog first: this list never comes back over it
        return False
    current = checks.credentials(xbmcaddon.Addon())
    if current and current != previous and all(current):
        # Settings can close before Kodi dispatches the service callback. Wait only
        # after an edit, never on an ordinary Home visit.
        window = xbmcgui.Window(10000)
        for _ in range(6):
            if (window.getProperty("XRay.Service") != "true"
                    or window.getProperty(checks.BUSY) or MONITOR.waitForAbort(0.1)):
                break
    return False


def wait_for_engine_download(start=0.6, step=100):
    """Settings' Download or update face engine runs as a script after Settings closes: give it a
    moment to start (a Python script starts in about 0.2 s), then wait while its dialog is up."""
    monitor, home = MONITOR, xbmcgui.Window(10000)
    waited = 0.0
    while not home.getProperty("XRay.Downloading") and waited < start:
        if monitor.waitForAbort(step / 1000.0):
            return
        waited += step / 1000.0
    while home.getProperty("XRay.Downloading"):
        if monitor.waitForAbort(0.25):
            return


MENU_ROWS = 5  # Estuary's select dialog shows five detailed rows (630 px list, 125 px rows): no scrolling


def menu_rows(step, status, key, storage, versions):
    """The start page rows (owner, 2026-12-12: no scrolling). The X-Ray button is set in
    Settings \u2192 Playback; the help row says which button it is."""
    return [
        ("setup" if step else "status", "Finish Setup" if step else "Status", status),
        ("help", "How to Use X-Ray", "Press {} while a video plays.".format(key) if key
         else "Set your X-Ray button in Settings \u2192 Playback."),
        ("settings", "Settings", "Change recognition, controls or the panel."),
        ("storage", "Storage", storage),
        ("updates", "Check for Updates and See Changelog", versions),
    ]


def _internal_config(addon):
    return (addon.getSetting("engine_path"), addon.getSetting("engine_port") or "8789",
            addon.getSetting("tmdb_token"))


def _menu_status(wait_for_start, failed=None):
    # 1.3.1 (CB1 first use): the native select dialog's rows are static once shown.
    # Let the service finish a normal start before opening the next copy of the menu.
    deadline = time.monotonic() + (STARTUP_WAIT if wait_for_start else 0)
    while not MONITOR.abortRequested():
        addon = xbmcaddon.Addon()
        server = external_engine.snapshot(addon.getSetting("backend_url")) if addon.getSetting("engine_mode") == "external" else {}
        step, status = check(addon, server)
        if step == "starting" and status == STARTING and addon.getSetting("engine_mode") != "external":
            # Only opening Home requests a fresh check after two inconclusive probes.
            # Diagnostics stays read-only, and a verified idle engine stays asleep.
            window = xbmcgui.Window(10000)
            if window.getProperty("XRay.EngineIdle") == "true" and not window.getProperty("XRay.EngineModels"):
                window.setProperty("XRay.RestartEngine", "true")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if addon.getSetting("engine_mode") == "external" and xbmcgui.Window(10000).getProperty(checks.BUSY):
                return addon, {}, "server", "Test connection"
            return addon, server, step, status
        # Kodi can return from Settings before the service sees the corrected port.
        if (step == "start_failed" and failed and failed[0] != _internal_config(addon)
                and failed[1] == xbmcgui.Window(10000).getProperty("XRay.EngineAttempt")):
            step, status = "starting", STARTING
        if (addon.getSetting("engine_mode") == "external"
                and xbmcgui.Window(10000).getProperty(checks.BUSY) == "true"):
            step = "starting"
        if step != "starting":
            return addon, server, step, status
        if MONITOR.waitForAbort(min(remaining, 0.35)):
            break


def show():
    with native_setup_lock() as active:
        if active:
            _show()


def _select_home(addon, items, endpoint):
    # The native selector has no slot for an image. Use an add-on-owned
    # Estuary layout only when the companion and its local URL are available.
    if endpoint and endpoint.url and getattr(xbmc, "getSkinDir", lambda: "")() in (
            "skin.estuary", "skin.estuary.fel"):
        try:
            from .setup_hooks import phone_handoff
            from .home_dialog import select
            phone = phone_handoff()
            if phone.state == "ready" and phone.url == endpoint.url:
                result = select(addon.getAddonInfo("path"), items, phone.qr_path)
                if result is not None:
                    return result
        except (ImportError, AttributeError, RuntimeError, OSError, ValueError, TypeError):
            pass  # A missing texture or incompatible skin must never block Settings.
    return xbmcgui.Dialog().select("Kodi X-Ray", items, useDetails=True)


def _show():
    from .first_setup import Wizard

    profile = apply_defaults()
    if profile.setup_action == "start":
        wizard = Wizard()
        wizard.run(profile)
        if getattr(wizard, "opened_services", False):
            return
    wait_for_start = False
    failed = None
    while not MONITOR.abortRequested():
        # A phone can finish setup while the native Start page is open.
        profile = read_setup_progress()
        pending = profile.stage != Stage.COMPLETE
        if pending:
            addon = xbmcaddon.Addon()
            server = external_engine.snapshot(addon.getSetting("backend_url")) if addon.getSetting("engine_mode") == "external" else {}
            step = "pending"
            status = ("Continue where you left off." if profile.stage != Stage.UNKNOWN
                      else "Couldn’t read First Setup. Check the add-on profile and try again.")
        else:
            state = _menu_status(wait_for_start, failed)
            failed = None
            if state is None or MONITOR.abortRequested():
                return
            addon, server, step, status = state
        wait_for_start = False
        icon = addon.getAddonInfo("icon")
        key = current_key()
        rows = menu_rows(step, status, key, maintenance.summary(), version_summary(addon, server))
        items = []
        endpoint = None
        for _id, label, label2 in rows:
            if _id == "settings" and addon.getSetting("web_ui") != "false":
                from .web_address import configured_endpoint
                endpoint = configured_endpoint(xbmc)
                if endpoint.state == "disabled":
                    label2 = "Web UI · " + WEB_SERVER_OFF
                elif endpoint.url and xbmc.getCondVisibility("System.HasAddon(webinterface.xray)"):
                    label2 = "Web UI · " + endpoint.url
            item = xbmcgui.ListItem(label, label2)
            item.setArt({"icon": icon, "thumb": icon})
            items.append(item)
        index = _select_home(addon, items, endpoint)
        if index < 0:
            return
        choice = rows[index][0]
        if step == "start_failed" and choice in ("setup", "settings"):
            failed = (_internal_config(addon), xbmcgui.Window(10000).getProperty("XRay.EngineAttempt"))
        if choice == "setup":
            if pending:
                wizard = Wizard()
                profile = wizard.run(profile)
                if getattr(wizard, "opened_services", False):
                    return
            elif step == "server" and addon.getSetting("engine_mode") == "external":
                from .first_setup import show_servers
                show_servers()
            elif finish_setup(addon, step):
                return  # Kodi's Services settings are open: the start page never sits on them
            else:
                wait_for_start = True
        elif choice == "help":
            xbmcgui.Dialog().textviewer("How to use X-Ray", HELP.format(key=key or "not set"))
        elif choice == "settings":
            if _open_settings():
                return  # Kodi's Services settings are open: the start page never sits on them
            wait_for_start = True
        elif choice == "storage":
            options = [("clear_data", "Clear saved data ({})".format(maintenance.human(maintenance.size("clear_data"))))]
            if maintenance.size("remove_engine"):
                options.append(("remove_engine", "Remove Internal engine ({})".format(
                    maintenance.human(maintenance.size("remove_engine")))))
            picked = xbmcgui.Dialog().select("Storage", [text for _, text in options])
            if picked >= 0:
                maintenance.run(options[picked][0])
        elif choice == "updates":
            if updates.run():
                return  # Kodi is replacing the add-on: no X-Ray dialog stays open meanwhile
        elif choice == "status":
            xbmcgui.Dialog().ok("Status", status)
