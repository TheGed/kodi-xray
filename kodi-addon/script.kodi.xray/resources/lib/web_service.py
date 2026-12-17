"""One short-lived, local bridge for Kodi's authenticated web interface."""
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import socket
import time
from pathlib import Path

import xbmc
import xbmcaddon
import xbmcvfs

from . import connection, engine, external_engine, first_run, setup_hooks
from .keymap import current_key
from .link_client import Link, Rejected, address as server_address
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
        self.expiry = time.monotonic() + 900
        self.link = None
        self.recent_check = None
        self.tmdb_check = None
        self.model_attempt = None
        self.prefs = Preferences(parse_schema(_directory() / "settings.xml"), xbmcaddon.Addon)
        self.labels = {}
        for field in self.prefs.fields.values():
            for number in [field["label"], *field["options"].values()]:
                self.labels[number] = xbmcaddon.Addon().getLocalizedString(number)

    def state(self):
        addon = xbmcaddon.Addon()
        current = first_run.read_setup_progress()
        data = self.prefs.read()
        address = addon.getSetting("backend_url")
        details = external_engine.snapshot(address)
        servers = []
        records = setup_hooks.store()
        for key, url, selected in records.entries():
            item = external_engine.snapshot(url)
            servers.append(dict(id=key, url=url, name=records.name(key),
                                current=selected and address.rstrip("/") == url and addon.getSetting("engine_mode") == "external",
                                version=item.get("version"), update=external_engine.newer_offer(item)))
        data.update(labels=self.labels, status=current.stage.value, step=current.step.value,
                    name=setup_hooks.device_name(), version=addon.getAddonInfo("version"),
                    device=first_run.device_check(addon, 110 << 20), servers=servers,
                    internal=engine.installed_version(), key=current_key(), mode=addon.getSetting("engine_mode"),
                    tmdbChecked=bool(self.tmdb_check and self.tmdb_check == addon.getSetting("tmdb_token")),
                    serverRevision=records.revision,
                    models=self._models_ready(),
                    internalReady=first_run.device_check(addon, 110 << 20)["internal"] == "installed",
                    tmdbConfigured=bool(addon.getSetting("tmdb_token")),
                    downloading=self.home.getProperty("XRay.Downloading") == "true",
                    checked=self.recent_check is not None and self.recent_check == connection.credentials(addon),
                    external=details.get("version"), connection=details.get("connection"))
        return data

    def _models_ready(self):
        """1.4.3 (review D-05): ready only once the engine started after this tab's TMDb change has
        checked its models. Review and Finish Setup use the same answer as the page."""
        home = self.home
        return (home.getProperty("XRay.EngineModels") == "ok" and not home.getProperty("XRay.RestartEngine")
                and not home.getProperty("XRay.EngineStartError")
                and (self.model_attempt is None or self.model_attempt != home.getProperty("XRay.EngineAttempt")))

    def _server_tmdb(self, records, key, token, password):
        """1.4.3 (owner 2026-12-16): change one saved server's TMDb key with that server's
        password, from this device. The engine this device uses stays as it is."""
        from .first_setup import _tmdb_status

        if not isinstance(password, str) or not password.strip() or len(password.encode()) > 1024:
            return 400, {}
        if not re.fullmatch("[A-Za-z0-9_.=-]{12,1024}", token):
            return 200, {"badKey": True}
        url = next((u for k, u, _ in records.entries() if k == key), None)
        if url is None:
            return 409, {}  # forgotten in another tab or on Kodi
        pin = records.prepare(records.revision, key=key).token.certificate
        if not re.fullmatch("[0-9a-f]{64}", pin or ""):
            return 409, {}  # never send a password to a server whose identity is not pinned (review)
        status = _tmdb_status(token)
        if status == "invalid":
            return 200, {"badKey": True}
        if status != "ok":
            return 400, {}  # TMDb unreachable: keep the server's working key
        link = Link(url, setup_hooks.device_name(), pin)
        try:
            if not link.status().get("initialized"):
                return 409, {}
            try:
                link.post("login", password=password)
            except Rejected as error:
                if error.status == 401:
                    return 200, {"wrongPassword": True}
                return (429 if error.status == 429 else 409), {}
            link.post("tmdb", tmdb=token)
        finally:
            self._logout(link)
        return 200, {"ok": True}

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

    def _save_link(self, records, candidate, expected, revision, result=None):
        result = result or candidate.verify(8)

        def commit():
            if not setup_hooks.save_link(records, candidate, result):
                raise ValueError("Could not verify server")

        self._checkpoint(Step.SOURCE, expected, revision, commit)
        self.recent_check = connection.credentials(xbmcaddon.Addon())

    def _disconnect_setup(self):
        link, self.link = self.link, None
        if not link:
            return
        if link.pending:
            try:
                link.post("cancel", **link.pending)
            except (OSError, ValueError, http.client.HTTPException):
                pass
        self._logout(link)

    @staticmethod
    def _logout(link):
        if link.cookie:
            try:
                link.post("logout")
            except (OSError, ValueError, http.client.HTTPException):
                pass
            finally:
                link.cookie = ""

    def _inspect(self, records, endpoint, expected, revision, reauth=False):
        self._disconnect_setup()
        recovered = setup_hooks.recover_link(records, endpoint)
        if recovered is not None:
            self._save_link(records, recovered, expected, revision)
            return 200, {"connected": True}
        pin = ""
        for identifier, url, _ in records.entries():
            if url == endpoint:
                candidate = records.prepare(records.revision, key=identifier)
                pin = candidate.token.certificate
                if reauth:
                    break  # "select" found this key rejected a moment ago: sign in again
                result = candidate.verify(8)
                if result[0] == "connected":
                    self._save_link(records, candidate, expected, revision, result)
                    return 200, {"connected": True}
                if result[0] != "token":
                    return 400, {}
        link = Link(endpoint, setup_hooks.device_name(), pin)
        state = link.status()
        link.first = not state["initialized"]
        if link.first and not state["claimable"]:
            return 200, {"unavailable": True}
        link.revision, link.profile = records.revision, expected
        link.deadline = time.monotonic() + 300
        self.link = link
        return 200, {"first": link.first, "url": link.url, "identity": link.certificate}

    def _connect(self, records, expected, revision, data):
        link = self.link
        if not link or link.deadline <= time.monotonic():
            self._disconnect_setup()
            return 404, {}
        if expected != link.profile or link.revision != records.revision:
            return 409, {}
        if not getattr(link, "issued", None):
            if not link.cookie:
                password = data.get("password")
                if not isinstance(password, str) or not password.strip() or len(password.encode()) > 1024:
                    return 400, {}
                try:
                    link.post("setup" if link.first else "login", password=password)
                except Rejected as error:
                    if error.status == 401:
                        return 200, {"wrongPassword": True}
                    return (429 if error.status == 429 else 409), {}
                link.first = False
            status = link.status()
            if not status.get("signedIn"):
                self._disconnect_setup()
                return 404, {}
            tmdb = ""
            if not status.get("tmdb"):
                tmdb = data.get("tmdb", "")
                if not tmdb:
                    return 200, {"needsKey": True}
                if not isinstance(tmdb, str) or not re.fullmatch("[A-Za-z0-9_.=-]{12,1024}", tmdb):
                    return 400, {}
            try:
                link.begin()
                link.post("approve", request=link.pending["request"], tmdb=tmdb)
                link.issued = link.poll()
                if not link.issued:
                    raise ValueError("Missing grant")
            except (OSError, ValueError, http.client.HTTPException):
                # A TMDb-only retry has no password. Retain the short-lived login
                # while discarding this attempt's unconfirmed request.
                if link.pending:
                    try:
                        link.post("cancel", **link.pending)
                    except (OSError, ValueError, http.client.HTTPException):
                        pass
                    link.pending = None
                return 400, {}
            self._logout(link)
        # Retry an interrupted confirmation with the same grant, never the password.
        candidate = records.prepare(link.revision, url=link.url, token=link.issued)
        try:
            setup_hooks.confirm_link(link, candidate)
            self._save_link(records, candidate, expected, revision)
        except (OSError, ValueError, http.client.HTTPException):
            return 200, {"retry": True}
        self.link = None
        return 200, {"connected": True}

    def dispatch(self, action, data):
        self.expiry = time.monotonic() + 900
        if action == "status":
            return 200, self.state()
        if action == "cancel":
            # 1.4.3 (review): leaving a server sign-in writes no Kodi setting, so it works during
            # playback and after another tab's change, and the server session ends at once.
            self._disconnect_setup()
            return 200, {"ok": True}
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
        elif action == "switch":
            # 1.4.3 (owner): a finished profile switches to an installed Internal engine that
            # already has a TMDb key. Nothing else is asked again.
            addon = xbmcaddon.Addon()
            if (value != "internal" or expected.stage != Stage.COMPLETE or not addon.getSetting("tmdb_token")
                    or first_run.device_check(addon, 110 << 20)["internal"] != "installed"):
                return 400, {}
            self._checkpoint(Step.SOURCE, expected, revision, lambda: _set("engine_mode", "internal"))
        elif action == "tmdb" and data.get("target") == "internal":
            # The same switch for a finished profile without a key yet: key first, then the engine.
            from .first_setup import _tmdb_status
            addon = xbmcaddon.Addon()
            token = value.strip()
            if (expected.stage != Stage.COMPLETE
                    or first_run.device_check(addon, 110 << 20)["internal"] != "installed"
                    or _tmdb_status(token) != "ok"):
                return 400, {}

            def both():
                if first_run.device_check(addon, 110 << 20)["internal"] != "installed":
                    raise Conflict()  # removed while TMDb answered
                _set("tmdb_token", token)
                _set("engine_mode", "internal")

            self._checkpoint(Step.SOURCE, expected, revision, both)
            self.tmdb_check = token
        elif action == "tmdb":
            from .first_setup import _tmdb_status
            token = value.strip() or xbmcaddon.Addon().getSetting("tmdb_token")
            if xbmcaddon.Addon().getSetting("engine_mode") != "internal" or _tmdb_status(token) != "ok":
                return 400, {}
            before = xbmcaddon.Addon().getSetting("tmdb_token")
            previous_attempt = self.home.getProperty("XRay.EngineAttempt")
            self._checkpoint(Step.INSTALL, expected, revision, lambda: _set("tmdb_token", token))
            self.tmdb_check = token
            if before != token:
                self.model_attempt = previous_attempt
                self.home.setProperty("XRay.RestartEngine", "true")
        elif action in ("link", "connect", "rename", "servertmdb"):
            records = setup_hooks.store()
            if data.get("serverRevision") != records.revision:
                return 409, {}
            if action == "servertmdb":
                return self._server_tmdb(records, key, value.strip(), data.get("password"))
            if action == "link":
                # 1.4.3 (review D-16): after a rejected key the saved link was just checked.
                return self._inspect(records, server_address(value), expected, revision,
                                     reauth=data.get("reauth") == "true")
            if action == "connect":
                return self._connect(records, expected, revision, data)
            records.rename(records.revision, key, value)
        elif action == "forget":
            records = setup_hooks.store()
            # 1.4.3 (review D-22): its remembered status and any staged grant go too.
            setup_hooks.forget_server(records, data.get("serverRevision"), key)
            self.recent_check = None
        elif action == "select":
            records = setup_hooks.store()
            candidate = records.prepare(data.get("serverRevision"), key=key)
            result = candidate.verify(8)
            if result[0] == "token":
                return 200, {"reauth": True}
            self._save_link(records, candidate, expected, revision, result)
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
                    or not self._models_ready()):
                return 409, {}
            self._checkpoint(Step.SOURCE, expected, revision)
        elif action == "finish":
            addon = xbmcaddon.Addon()
            if addon.getSetting("engine_mode") == "external":
                if self.recent_check is None or self.recent_check != connection.credentials(addon):
                    return 409, {}
            elif not self.tmdb_check or self.tmdb_check != addon.getSetting("tmdb_token") or not self._models_ready():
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
    token = secrets.token_hex(32)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        listener.settimeout(.4)
        tabs = {}
        home.setProperty("XRay.WebBridge", str(listener.getsockname()[1])+":"+token)
        end = time.monotonic()+90
        try:
            # Web UI turned off in Settings: end now, and with it any server sign-in (Neon gate #4).
            while not engine.stopping() and time.monotonic() < end and home.getProperty("XRay.WebOff") != "true":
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
                                if not isinstance(session, str) or not re.fullmatch("[0-9a-f]{32}", session):
                                    result = (400, {})
                                else:
                                    now = time.monotonic()
                                    for tab in [tab for tab, state in tabs.items() if state.expiry <= now]:
                                        tabs.pop(tab)._disconnect_setup()  # its server sign-in ends too
                                    if session not in tabs:
                                        if len(tabs) >= 100:
                                            tabs.pop(min(tabs, key=lambda key: tabs[key].expiry))._disconnect_setup()
                                        tabs[session] = Session(home)
                                    state = tabs[session]
                                    result = state.dispatch(action, body)
                                    end = max(end, state.expiry)
                            except (Conflict, ServerConflict):
                                result = (409, {})
                            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                                result = (400, {})
                            conn.sendall(json.dumps(result).encode()+b"\n")
                    except (OSError, ValueError, TypeError, AttributeError, KeyError):
                        continue
        finally:
            home.clearProperty("XRay.WebBridge")
            for state in tabs.values():
                try:
                    state._disconnect_setup()
                except Exception:
                    pass
