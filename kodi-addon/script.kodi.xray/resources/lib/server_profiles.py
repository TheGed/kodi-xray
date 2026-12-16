"""Per-device credentials received after server authorization, outside Kodi settings.

Only a verified HTTPS endpoint can receive a device credential. A saved address
by itself never authorizes a client. The legacy manual store is never imported.
"""
import json
import os
import re
import tempfile
import unicodedata
import uuid
from dataclasses import dataclass, field

import xbmcvfs

from .engine import ADDON_DATA


class DeviceKey(str):
    """Preserve the pinned identity with all requests, including playback retries."""
    def __new__(cls, token, certificate=""):
        if certificate and not re.fullmatch("[0-9a-f]{64}", certificate):
            raise ValueError("Invalid certificate fingerprint")
        key = str.__new__(cls, token)
        key.certificate = certificate
        return key

    def __repr__(self):
        return "<device credential>"


def _valid(url, token):
    from .connection import validate

    return (isinstance(url, str) and isinstance(token, str) and url.startswith("https://")
            and re.fullmatch(r"xrd1_[A-Za-z0-9_-]{43}", token) is not None
            and validate(url, token) is None)


def _server_name(value):
    if not isinstance(value, str) or any(unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp")
                                         for char in value):
        raise ValueError("Invalid server name")
    value = value.strip()
    if not 1 <= len(value) <= 60:
        raise ValueError("Invalid server name")
    return value


def credential_for(addon):
    """Never reuse a connection after an address edit. No legacy fallback."""
    if addon.getSetting("engine_mode") != "external":
        return ""
    folder = xbmcvfs.translatePath(ADDON_DATA)
    if not os.path.isabs(folder):
        return ""
    try:
        selected = LinkedServers(folder).current()
    except (OSError, ValueError, RecursionError):
        return ""
    if selected and selected[0] == addon.getSetting("backend_url").rstrip("/"):
        return selected[1]
    return ""


class Conflict(Exception):
    """Another edit, cancellation or changed profile invalidated this request."""


@dataclass(frozen=True)
class Candidate:
    key: str
    url: str = field(repr=False)
    token: str = field(repr=False)
    revision: str = field(repr=False)

    def verify(self, timeout):
        # Run on the worker. Never pass this object, or its token, to a web client.
        from .connection import probe
        return probe(self.url, self.token, timeout)


class LinkedServers:
    def __init__(self, profile):
        self.path = os.path.join(profile, "trust", "linked.json")
        self.pending = None
        self.revision, self.active, self._servers = "", None, {}
        try:
            with open(self.path, encoding="utf-8") as handle:
                saved = json.load(handle)
        except FileNotFoundError:
            return
        # Do not silently overwrite damaged or newer data with an empty list.
        if not isinstance(saved, dict) or saved.get("format") != 1:
            raise ValueError("Unsupported server list")
        servers = saved.get("servers")
        if (not isinstance(servers, dict) or not isinstance(saved.get("revision"), str)
                or "active" not in saved or (saved["active"] is not None and (
                    not isinstance(saved["active"], str) or saved["active"] not in servers))):
            raise ValueError("Invalid server list")
        for entry in servers.values():
            if (not isinstance(entry, dict) or not _valid(entry.get("url"), entry.get("token"))
                    or not isinstance(entry.get("certificate", ""), str)
                    or (entry.get("certificate") and not re.fullmatch("[0-9a-f]{64}", entry["certificate"]))):
                raise ValueError("Invalid linked server")
            if "name" in entry:
                _server_name(entry["name"])
        self.revision, self.active, self._servers = saved["revision"], saved["active"], servers

    def entries(self):
        """Local selector. A server address can itself be private, so keep it local."""
        return [(key, item["url"], key == self.active) for key, item in self._servers.items()]

    def name(self, key):
        return self._servers.get(key, {}).get("name", "")

    def rename(self, revision, key, name):
        if revision != self.revision or key not in self._servers:
            raise Conflict()
        name = _server_name(name)
        self.pending = None
        servers = dict(self._servers)
        servers[key] = dict(servers[key], name=name)
        self._commit(servers, self.active)

    def current(self):
        if self.active is not None:
            server = self._servers[self.active]
            return server["url"], DeviceKey(server["token"], server.get("certificate", ""))

    def forget(self, revision, key):
        if revision != self.revision or key not in self._servers:
            raise Conflict()
        self.pending = None
        remaining = self._servers.copy()
        del remaining[key]
        self._commit(remaining, None if self.active == key else self.active)

    def prepare(self, revision, *, key=None, url=None, token=None):
        """A saved selection uses its exact credentials. An edit requires both fields."""
        if revision != self.revision:
            raise Conflict()
        self.pending = None
        if key is not None and key not in self._servers:
            raise Conflict()
        if key is not None and url is None and token is None:
            entry = self._servers[key]
            url, token = entry["url"], DeviceKey(entry["token"], entry.get("certificate", ""))
        if not _valid(url, token):
            raise ValueError("Invalid linked connection")
        url = url.rstrip("/")
        if key is None:
            key = next((k for k, v in self._servers.items() if v["url"] == url), None) or uuid.uuid4().hex
        elif any(k != key and v["url"] == url for k, v in self._servers.items()):
            raise Conflict()
        self.pending = Candidate(key, url, token, revision)
        return self.pending

    def cancel(self):
        self.pending = None

    def finish(self, candidate, result):
        """Main thread only. Old checks cannot undo a cancel or a more recent choice."""
        if candidate is not self.pending or candidate is None or candidate.revision != self.revision:
            raise Conflict()
        self.pending = None
        if LinkedServers(os.path.dirname(os.path.dirname(self.path))).revision != self.revision:
            raise Conflict()
        state, _ = result
        if state != "connected":
            return False
        servers = dict(self._servers)
        previous = self._servers.get(candidate.key, {})
        certificate = getattr(candidate.token, "certificate", "")
        if previous.get("certificate") and previous["certificate"] != certificate:
            raise Conflict()
        servers[candidate.key] = dict(previous, url=candidate.url, token=str(candidate.token),
                                      certificate=certificate)
        self._commit(servers, candidate.key)
        return True

    def _commit(self, servers, active):
        from .setup_profile import profile_lock
        base = os.path.dirname(os.path.dirname(self.path))
        with profile_lock(base, name=".setup-profile-servers.lock"):
            if LinkedServers(base).revision != self.revision:
                raise Conflict()
            self._write(servers, active)

    def _write(self, servers, active):
        revision = uuid.uuid4().hex
        folder = os.path.dirname(self.path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=folder, delete=False) as handle:
                temporary = handle.name
                json.dump({"format": 1, "revision": revision, "active": active,
                           "servers": servers}, handle, separators=(",", ":"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    os.remove(temporary)
                except FileNotFoundError:
                    pass
        self.revision, self.active, self._servers = revision, active, servers
