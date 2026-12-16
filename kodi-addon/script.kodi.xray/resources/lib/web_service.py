"""One short-lived, local bridge for Kodi's authenticated web interface."""
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import time
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from . import connection, engine, external_engine, first_run, setup_hooks
from .keymap import current_key
from .link_client import Link
from .setup_profile import Stage, Step
from .server_profiles import Conflict as ServerConflict
from .web_preferences import Conflict, Preferences, parse_schema, valid


def _set(key, value):
    if xbmcaddon.Addon().getSetting(key) != value:
        xbmcaddon.Addon().setSetting(key, value)
    if xbmcaddon.Addon().getSetting(key) != value:
        raise ValueError("Could not save preference")


def _playing():
    return xbmc.getCondVisibility("Player.HasMedia") or xbmc.getCondVisibility("VideoPlayer.IsFullscreen")


def _directory():
    return Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo("path"))) / "resources"


class Session:
    def __init__(self, home):
        self.home = home
        self.handshake = ""
        self.expiry = self.next_request = 0
        self.link = None
        self.recent_check = None
        self.tmdb_check = None
        self.started = time.monotonic()
        self.model_attempt = None
        self.prefs = Preferences(parse_schema(_directory() / "settings.xml"), xbmcaddon.Addon)
        self.labels = {}
        for field in self.prefs.fields.values():
            for number in [field["label"], *field["options"].values()]:
                self.labels[number] = xbmcaddon.Addon().getLocalizedString(number)

    def active(self, session):
        return (bool(session) and session.isascii() and time.monotonic() < self.expiry
                and hmac.compare_digest(session, self.handshake))

    def state(self):
        addon = xbmcaddon.Addon()
        current = first_run.read_setup_progress()
        data = self.prefs.read()
        address = addon.getSetting("backend_url")
        details = external_engine.snapshot(address)
        servers = []
        for key, url, selected in setup_hooks.store().entries():
            item = external_engine.snapshot(url)
            servers.append(dict(id=key, url=url, current=selected,
                                version=item.get("version"), update=external_engine.newer_offer(item)))
        data.update(labels=self.labels, status=current.stage.value, step=current.step.value,
                    name=setup_hooks.device_name(), version=addon.getAddonInfo("version"),
                    device=first_run.device_check(addon, 110 << 20), servers=servers,
                    internal=engine.installed_version(), key=current_key(), mode=addon.getSetting("engine_mode"),
                    tmdbChecked=bool(self.tmdb_check and self.tmdb_check == addon.getSetting("tmdb_token")),
                    serverRevision=setup_hooks.store().revision,
                    models=self.home.getProperty("XRay.EngineModels") == "ok",
                    downloading=self.home.getProperty("XRay.Downloading") == "true",
                    checked=self.recent_check is not None and self.recent_check == connection.credentials(addon),
                    external=details.get("version"), connection=details.get("connection"))
        return data

    def _checkpoint(self, step, expected, revision, save=None):
        # Validate again under the same cross-interpreter lock as the native
        # wizard. Never hold it across a socket request or a Kodi dialog.
        applied = False

        def commit():
            nonlocal applied
            if revision != self.prefs.read()["revision"]:
                raise Conflict()
            if save is not None:
                save()
            applied = True
            return True

        saved = first_run.setup_progress(step=step, expected=expected, save=commit, edit_complete=True)
        if not applied or saved.stage not in (Stage.COMPLETE, Stage.IN_PROGRESS):
            raise Conflict()

    def _save_link(self, records, candidate, expected, revision):
        result = candidate.verify(8)

        def commit():
            if not setup_hooks.save_link(records, candidate, result):
                raise ValueError("Could not verify server")

        self._checkpoint(Step.SOURCE, expected, revision, commit)
        self.recent_check = connection.credentials(xbmcaddon.Addon())

    def dispatch(self, action, session, data):
        if action == "access":
            if _playing() or time.monotonic() < self.next_request:
                return 403, {}
            if not re.fullmatch("[0-9]{4}", data.get("code", "")):
                return 400, {}
            self.next_request = time.monotonic() + 10
            if not xbmcgui.Dialog().yesno("Kodi X-Ray", "Allow this browser to manage X-Ray?\n"
                                          "Check the number on your phone.\n" + data["code"],
                                          yeslabel="Allow", nolabel="Cancel", autoclose=18000):
                return 403, {}
            self.handshake = secrets.token_urlsafe(32)
            self.expiry = time.monotonic() + 900
            self.link = self.recent_check = self.tmdb_check = None
            return 200, {"session": self.handshake}
        if not self.active(session):
            return 401, {}
        if action == "status":
            return 200, self.state()
        if action == "logout":
            self.handshake = ""
            self.link = self.recent_check = self.tmdb_check = None
            return 200, {}
        if _playing():
            return 403, {}
        expected = first_run.read_setup_progress()
        values = self.prefs.read()
        revision = values["revision"]
        if data.get("revision") != values["revision"]:
            return 409, {}
        key = data.get("key", "")
        value = data.get("value", "")
        if not isinstance(key, str) or not isinstance(value, str):
            return 400, {}
        if action == "save":
            if key in ("timeout", "engine_port", "cache_device_mb", "cache_server_mb", "debug_logging",
                       "auto_update_engine"):
                field = values["controls"][key]
                if not field["visible"] or not valid(field, value) or (key == "timeout" and int(value) < 1):
                    return 400, {}
                _set(key, value)
            else:
                self.prefs.save_one(data["revision"], key, value)
        elif action == "internal":
            if first_run.device_check(xbmcaddon.Addon(), 110 << 20)["internal"] in ("missing_path", "unsupported", "insufficient_space"):
                return 400, {}
            self._checkpoint(Step.TMDB, expected, revision, lambda: _set("engine_mode", "internal"))
        elif action == "tmdb":
            from .first_setup import _tmdb_status
            token = value.strip() or xbmcaddon.Addon().getSetting("tmdb_token")
            if xbmcaddon.Addon().getSetting("engine_mode") != "internal" or _tmdb_status(token) != "ok":
                return 400, {}
            before = xbmcaddon.Addon().getSetting("tmdb_token")
            self._checkpoint(Step.INSTALL, expected, revision, lambda: _set("tmdb_token", token))
            self.tmdb_check = token
            if before != token:
                self.model_attempt = self.home.getProperty("XRay.EngineAttempt")
                self.home.setProperty("XRay.RestartEngine", "true")
        elif action == "link":
            self.link = None
            from .link_client import address
            records = setup_hooks.store()
            endpoint = address(value)
            recovered = setup_hooks.recover_link(records, endpoint)
            if recovered is not None:
                self._save_link(records, recovered, expected, revision)
                return 200, {"recovered": True}
            pin = ""
            for identifier, url, _ in records.entries():
                if url == endpoint:
                    pin = records.prepare(records.revision, key=identifier).token.certificate
                    break
            link = Link(endpoint, setup_hooks.device_name(), pin)
            link.revision = records.revision
            link.profile = expected
            link.status()
            url = link.begin()
            self.link = link
            return 200, {"url": url, "identity": link.certificate}
        elif action == "cancel":
            if self.link and self.link.pending:
                link, self.link = self.link, None
                link.post("cancel", **link.pending)
        elif action == "poll":
            if self.link is None:
                return 404, {}
            if expected != self.link.profile or setup_hooks.store().revision != self.link.revision:
                return 409, {}
            secret = getattr(self.link, "issued", None)
            if secret is None:
                secret = self.link.poll()
                if secret is None:
                    return 200, {"waiting": True}
                self.link.issued = secret
            records = setup_hooks.store()
            candidate = records.prepare(self.link.revision, url=self.link.url, token=secret)
            setup_hooks.confirm_link(self.link, candidate)
            self._save_link(records, candidate, expected, revision)
            self.link = None
        elif action == "forget":
            records = setup_hooks.store()
            records.forget(data.get("serverRevision"), key)
            self.recent_check = None
        elif action == "select":
            records = setup_hooks.store()
            self._save_link(records, records.prepare(data.get("serverRevision"), key=key), expected, revision)
        elif action == "test":
            pair = connection.credentials(xbmcaddon.Addon())
            if not pair or not all(pair):
                return 400, {}
            state, identity = connection.probe(*pair, 10)
            external_engine.remember(pair[0], identity, state, checked=True)
            self.recent_check = pair if state == "connected" else None
            if not self.recent_check:
                return 400, {}
            self._checkpoint(Step.SOURCE, expected, revision)
        elif action == "command":
            if key not in ("download_engine", "remove_engine", "clear_data", "assign_key", "diagnostics",
                           "assign_style_button", "assign_score_button", "engine_path"):
                return 400, {}
            commands = {"assign_style_button":"assign_panel_key,style","assign_score_button":"assign_panel_key,score"}
            if key == "engine_path":
                xbmc.executebuiltin("Addon.OpenSettings(script.kodi.xray)")
            else:
                xbmc.executebuiltin("RunScript(script.kodi.xray,"+commands.get(key,key)+")")
        elif action == "review":
            if (not self.tmdb_check or self.tmdb_check != xbmcaddon.Addon().getSetting("tmdb_token")
                    or self.home.getProperty("XRay.EngineModels") != "ok"):
                return 409, {}
            self._checkpoint(Step.SOURCE, expected, revision)
        elif action == "finish":
            addon = xbmcaddon.Addon()
            if addon.getSetting("engine_mode") == "external":
                if self.recent_check is None or self.recent_check != connection.credentials(addon):
                    return 409, {}
            elif (not self.tmdb_check or self.tmdb_check != addon.getSetting("tmdb_token")
                  or self.model_attempt == self.home.getProperty("XRay.EngineAttempt")
                  or self.home.getProperty("XRay.EngineModels") != "ok"
                  or self.home.getProperty("XRay.RestartEngine") or self.home.getProperty("XRay.EngineStartError")):
                return 409, {}
            before = expected
            if before.stage != Stage.IN_PROGRESS:
                return 409, {}
            if first_run.setup_progress(verified=True, expected=before).stage != Stage.COMPLETE:
                return 409, {}
            self.home.setProperty("XRay.SetupChanged", "true")
        else:
            return 404, {}
        return 200, {"ok": True}


def serve(home):
    import http.client
    token = secrets.token_hex(32)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        listener.settimeout(.4)
        state = Session(home)
        home.setProperty("XRay.WebBridge", str(listener.getsockname()[1])+":"+token)
        end = time.monotonic()+90
        try:
            while not engine.stopping() and time.monotonic() < max(end, state.expiry):
                try:
                    conn, _ = listener.accept()
                except socket.timeout:
                    continue
                with conn:
                    conn.settimeout(2)
                    try:
                        with conn.makefile("rb") as src:
                            challenge = src.readline(65).strip()
                            if not re.fullmatch(b"[a-f0-9]{32}", challenge):
                                continue
                            conn.sendall(hmac.new(token.encode(),challenge,hashlib.sha256).hexdigest().encode()+b"\n")
                            secret, action, session, body = json.loads(src.readline(16384))
                            if not isinstance(secret,str) or not hmac.compare_digest(token,secret):
                                continue
                            try:
                                result = state.dispatch(action, session, body)
                            except (Conflict, ServerConflict):
                                result = (409, {})
                            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                                result = (400, {})
                            conn.sendall(json.dumps(result).encode()+b"\n")
                    except (OSError, ValueError, TypeError, AttributeError, KeyError):
                        continue
        finally:
            home.clearProperty("XRay.WebBridge")
