"""Bridge between First Setup, the shared Web UI and verified server links."""
from pathlib import Path
import hashlib
import http.client
import json
import os
import tempfile

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from . import connection, engine, external_engine, first_run, server_profiles
from .setup_profile import Stage, Step
from .link_client import Link, address


def phone_handoff():
    from .first_setup import PhoneHandoff
    from .web_address import configured_endpoint
    from .setup_qr import address_and_png

    if xbmcaddon.Addon().getSetting("web_ui") == "false":
        return PhoneHandoff("unavailable")  # Web UI off: no phone QR and no web server prompt
    endpoint = configured_endpoint(xbmc)
    if endpoint.state == "disabled":
        return PhoneHandoff("http_off")
    if not endpoint.url or not xbmc.getCondVisibility("System.HasAddon(webinterface.xray)"):
        return PhoneHandoff("unavailable")
    url, png = address_and_png(endpoint)
    # A reused filename can display the previous port or address from Kodi's texture cache.
    folder = Path(xbmcvfs.translatePath(engine.ADDON_DATA)) / ".setup-profile-qr"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (hashlib.sha256(png).hexdigest() + ".png")
    with tempfile.NamedTemporaryFile(dir=str(path.parent), delete=False) as tmp:
        tmp.write(png)
    try:
        os.replace(tmp.name, str(path))
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    for prior in folder.glob("*.png"):
        if prior != path and len(prior.stem) == 64 and all(c in "0123456789abcdef" for c in prior.stem):
            prior.unlink(missing_ok=True)
    return PhoneHandoff("ready", url, str(path))


def store():
    return server_profiles.LinkedServers(xbmcvfs.translatePath(engine.ADDON_DATA))


def _staged_path(records, url):
    return Path(records.path).parent / ("pending-" + hashlib.sha256(url.encode()).hexdigest() + ".json")


def _discard_staged(path):
    # 1.4.3 (review D-22): a staged file holds a plaintext device grant. unlink() removes
    # a symlink itself and never its target.
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def recover_link(records, url):
    """An interrupted confirm may already have succeeded on the server.

    A grant staged for an older server list can never be recovered and is deleted."""
    path = _staged_path(records, url)
    if path.is_symlink():
        return None
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f)
        if data["revision"] != records.revision or data["url"] != url or not data["certificate"]:
            _discard_staged(path)  # 1.4.3 (review D-22): it can never be recovered
            return None
        token = server_profiles.DeviceKey(data["token"], data["certificate"])
        candidate = records.prepare(records.revision, url=url, token=token)
    except (FileNotFoundError, KeyError, TypeError, ValueError):
        return None
    result = candidate.verify(8)
    if result[0] == "connected":
        return candidate
    if result[0] != "token":
        raise ValueError("Could not verify the previous link.")
    # Kept on "token": a confirm that timed out may still complete on the server (1.4.0 design,
    # test_failed_confirm_preserves_prior_grant_and_can_recover). Only a stale grant is deleted.
    return None


def forget_server(records, revision, key):
    """Forget one linked server and what this device remembers about it.

    Removes the entry (records.forget raises server_profiles.Conflict on a stale
    revision or unknown key, before anything else changes), then that server's
    remembered connection status and any staged pending grant. Kodi's backend_url
    and the selected engine are left unchanged.
    """
    url = next((u for k, u, _ in records.entries() if k == key), None)
    records.forget(revision, key)
    if url:
        external_engine.forget_status(url)
        path = _staged_path(records, url)
        _discard_staged(path)


def confirm_link(link, candidate):
    """Stage privately before confirmation. Failed confirmation must never
    replace a working entry or expose a pending key to the playback service.
    The temporary file is also a recovery point if Kodi exits during confirm.
    """
    records = store()
    if records.revision != candidate.revision:
        raise server_profiles.Conflict()
    pending = _staged_path(records, link.url)
    pending.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=pending.parent, delete=False) as f:
            tmp = Path(f.name)
            json.dump({"url": link.url, "certificate": link.certificate, "token": str(candidate.token),
                       "revision": candidate.revision}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, pending)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    link.confirm(candidate.token)


def save_link(records, candidate, result):
    if result[0] != "connected":
        return False
    if not records.finish(candidate, result):
        return False
    pending = _staged_path(records, candidate.url)
    try:
        pending.unlink(missing_ok=True)
    except OSError:
        pass
    for key, value in (("backend_url", candidate.url), ("engine_mode", "external")):
        if xbmcaddon.Addon().getSetting(key) != value:
            xbmcaddon.Addon().setSetting(key, value)
    current = xbmcaddon.Addon()
    if connection.credentials(current) != (candidate.url, candidate.token):
        return False
    external_engine.remember(candidate.url, result[1], checked=True)
    return True


def device_name():
    return xbmc.getInfoLabel("System.FriendlyName") or "Kodi"


def authorize_server(raw):
    dialog = xbmcgui.Dialog()
    expected = first_run.read_setup_progress()
    records = store()
    endpoint = address(raw)

    def commit(candidate, result):
        saved = False

        def write():
            nonlocal saved
            saved = save_link(records, candidate, result)
            return saved

        step = expected.step if expected.step in (Step.SOURCE, Step.SHORTCUTS, Step.REVIEW) else Step.CONNECTION
        result_profile = first_run.setup_progress(step=step, expected=expected, save=write, edit_complete=True)
        return saved and result_profile.stage in (Stage.IN_PROGRESS, Stage.COMPLETE)

    try:
        recovered = recover_link(records, endpoint)
        if recovered is not None:
            return commit(recovered, recovered.verify(10))
        pin = ""
        for key, url, _ in records.entries():
            if url == endpoint:
                candidate = records.prepare(records.revision, key=key)
                pin = candidate.token.certificate
                result = candidate.verify(10)
                if result[0] == "connected":
                    return commit(candidate, result)
                if result[0] != "token":
                    dialog.ok("Test connection", connection.message({"connection": result[0]}))
                    return False
        link = Link(endpoint, device_name(), pin)
        status = link.status()
        first = not status["initialized"]
        if first and not status["claimable"]:
            # 1.4.3 (review D-26): same text as the Web UI; the server may run on Windows.
            dialog.ok("Server Setup", "Finish setup in Kodi X-Ray Server on Windows, "
                      "or restart the Docker container to reopen setup.")
            return False
        def secret(label):
            return dialog.input(label, option=xbmcgui.ALPHANUM_HIDE_INPUT)
        password = secret("Choose a server password" if first else "Server password")
        if not password or (first and password != secret("Confirm password")):
            return False
        link.post("setup" if first else "login", password=password)
        try:
            info = link.status()
            tmdb = "" if info.get("tmdb") else secret("TMDb API key or token").strip()
            if not info.get("tmdb") and not tmdb:
                return False
            link.begin()
            link.post("approve", request=link.pending["request"], tmdb=tmdb)
            if first_run.read_setup_progress() != expected or store().revision != records.revision:
                link.post("cancel", **link.pending)
                return False
            token = link.poll()
            if not token:
                return False
            candidate = records.prepare(records.revision, url=link.url, token=token)
            confirm_link(link, candidate)
            return commit(candidate, candidate.verify(10))
        finally:
            try:
                link.post("logout")
            except (OSError, ValueError, http.client.HTTPException):
                pass
    except (OSError, ValueError, KeyError, http.client.HTTPException, server_profiles.Conflict):
        dialog.ok("Server Setup", "Check your server address, password and installed server version.")
        return False
