"""External engine checks. The service owns requests and saved results, never the dialogs."""
import time
import urllib.parse
import uuid

import xbmcaddon
import xbmcgui

from . import server_profiles
from . import external_engine
from .api import ApiError, XRayApi
from .engine import MONITOR

REQUEST = "XRay.TestConnection"
DONE = "XRay.ConnectionDone"
BUSY = "XRay.CheckingConnection"
SETTLE = 0.35


def credentials(addon):
    if addon.getSetting("engine_mode") != "external":
        return None
    return addon.getSetting("backend_url").rstrip("/"), server_profiles.credential_for(addon)


def validate(url, token):
    if not token or token == "__not_configured__":
        return "missing"
    if any(not 33 <= ord(c) <= 126 for c in token):
        return "token"
    try:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
                and parts.username is None and not any(c in url for c in "?#\\")
                and all(33 <= ord(c) <= 126 for c in url)):
            return None
    except ValueError:
        pass
    return "address"


def probe(url, token, timeout):
    problem = validate(url, token)
    if problem:
        return problem, None
    try:
        identity = XRayApi(url, token, timeout).check_connection()
    except ApiError as exc:
        if exc.status in (401, 403):
            return "token", None
        if exc.kind in ("timeout", "stopping"):
            return exc.kind, None
        return "unavailable", None
    except (OSError, ValueError, OverflowError):
        return "unavailable", None
    if identity is not None and not external_engine.valid_version(identity.get("version")):
        return "unavailable", None
    return "connected", identity


def message(record):
    state = record.get("connection")
    if state == "connected":
        version = external_engine.valid_version(record.get("version"))
        return "Connected · External engine {}".format(version) if version else "Connected"
    return {
        "missing": "Finish Setup",
        "address": "Enter your server address.",
        "unchecked": "Test connection",
        "token": "Finish Setup",
        "timeout": "The X-Ray server took too long. Try a longer timeout.",
    }.get(state, "Can’t reach your X-Ray server. Check the server address.")


class Checks:
    """One worker, latest edit wins. The main service thread alone mutates this state."""

    def __init__(self, home, addon):
        self.home = home
        self.target = credentials(addon)
        self.last = (addon.getSetting("backend_url").rstrip("/"), server_profiles.credential_for(addon))
        self.revision = 0
        self.due = self.running = None
        self.manual = ""
        for prop in (BUSY, REQUEST, DONE):
            home.clearProperty(prop)

    def changed(self, addon):
        target = credentials(addon)
        if target == self.target:
            return
        self.target = target
        self.revision += 1
        self.due, self.manual = None, ""
        self.home.clearProperty(BUSY)
        if not target:
            return
        url, token = target
        if not url or not token or token == "__not_configured__":
            external_engine.forget_status(url)
            return
        # Pairing has just verified this pinned DeviceKey. Keep the verified
        # status visible during the service interpreter's follow-up check.
        if not getattr(token, "certificate", ""):
            external_engine.forget_status(url)
        if self.last[0] != url and self.last[1] == token:
            # Never auto-send the previous server's credential just because an address changed.
            external_engine.remember(url, connection="unchecked", checked=True)
            return
        self.last = target
        self.due = time.monotonic() + SETTLE
        self.home.setProperty(BUSY, "true")

    def tick(self, controller):
        request = self.home.getProperty(REQUEST)
        if request:
            self.home.clearProperty(REQUEST)
            if self.manual and self.manual != request:
                self.home.setProperty(DONE, self.manual + "|")
            self.changed(xbmcaddon.Addon())
            if self.target:
                self.manual = request
                self.last = self.target
                if self.running != self.revision:
                    self.due = 0
                self.home.setProperty(BUSY, "true")
        if self.due is None or self.running is not None or time.monotonic() < self.due:
            return
        if self.target != credentials(xbmcaddon.Addon()):
            self.changed(xbmcaddon.Addon())
            return
        url, token = self.target
        revision = self.running = self.revision
        self.due = None
        timeout = min(controller._timeout(), 30.0)

        def work():
            result = ("unavailable", None)
            try:
                result = probe(url, token, timeout)
            finally:
                controller.results.put(("connection", revision, result, None))

        controller._thread(work, "kodi-xray-connection")

    def finish(self, revision, result):
        if self.running != revision:
            return
        self.running = None
        if revision != self.revision:
            return
        if self.target != credentials(xbmcaddon.Addon()) or result[0] == "stopping":
            self.home.clearProperty(BUSY)
            return
        state, identity = result
        record = external_engine.remember(self.target[0], identity, state, checked=True)
        self.home.clearProperty(BUSY)
        if self.manual:
            self.home.setProperty(DONE, self.manual + "|" + message(record))
            self.manual = ""


def _pair_after_setup(target):
    """A completed profile can link a new address from Settings without resetting setup."""
    from . import first_run, setup_hooks
    from .link_client import address
    from .setup_profile import Stage

    if first_run.read_setup_progress().stage != Stage.COMPLETE:
        return False
    raw = target[0].strip()
    dialog = xbmcgui.Dialog()
    try:
        endpoint = address(raw)
    except ValueError:
        # A legacy HTTP address is never used to transmit credentials.
        if raw.startswith("http://"):
            raw = raw[7:]
        if raw == "127.0.0.1:8787":
            raw = ""
        value = dialog.input("Server address", defaultt=raw).strip()
        if not value:
            return True
        try:
            endpoint = address(value)
        except ValueError:
            dialog.ok("Test connection", message({"connection": "address"}))
            return True
    if target != credentials(xbmcaddon.Addon()):
        return True
    try:
        if setup_hooks.authorize_server(endpoint):
            dialog.ok("Test connection", message(external_engine.snapshot(endpoint)))
    except (OSError, ValueError, RuntimeError, server_profiles.Conflict):
        dialog.ok("Test connection", message({"connection": "unavailable"}))
    return True


def run():
    """Settings action. Only an opaque request ID and a sanitized answer cross interpreters."""
    target = credentials(xbmcaddon.Addon())
    if target is None:
        return
    home = xbmcgui.Window(10000)
    if home.getProperty("XRay.Service") == "true" and not target[1] and _pair_after_setup(target):
        return
    request = uuid.uuid4().hex
    home.setProperty(REQUEST, request)
    try:
        # Include one earlier, still-finishing request and both connect timeouts.
        try:
            seconds = min(30, max(1, int(xbmcaddon.Addon().getSetting("timeout") or 10)))
        except ValueError:
            seconds = 10
        deadline = time.monotonic() + seconds + (37 if home.getProperty(BUSY) else 5)
        while time.monotonic() < deadline:
            if home.getProperty("XRay.Service") != "true":
                if not MONITOR.abortRequested():
                    xbmcgui.Dialog().ok("Test connection", "X-Ray service isn’t running. Restart Kodi or re-enable the add-on.")
                return
            if MONITOR.waitForAbort(0.1):
                return
            owner, _, answer = home.getProperty(DONE).partition("|")
            if (owner == request or not home.getProperty(BUSY)) and target != credentials(xbmcaddon.Addon()):
                return
            if owner == request:
                home.clearProperty(DONE)
                if answer == message({"connection": "token"}) and _pair_after_setup(target):
                    return
                if answer:
                    xbmcgui.Dialog().ok("Test connection", answer)
                return
        xbmcgui.Dialog().ok("Test connection", message({"connection": "timeout"}))
    finally:
        if home.getProperty(REQUEST) == request:
            home.clearProperty(REQUEST)
