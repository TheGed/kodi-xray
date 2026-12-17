"""Local server administration. Browser sessions and Kodi device grants are independent."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import re
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import SecretStr

from .server_auth import AdminPasswordError, AdminPasswordStore, DeviceGrants
from .server_runtime import local_address, write_private

COOKIE = "__Host-XRayAdmin"
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
           "Cross-Origin-Resource-Policy": "same-origin"}
TTL = 12 * 3600


def _deny(status=403):
    raise HTTPException(status, "Request denied")


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _label(value):
    return " ".join(str(value or "Kodi").split())[:60] or "Kodi"


def _json(payload, status=200):
    return JSONResponse(payload, status_code=status, headers=HEADERS)


def server_host() -> str:
    """How a closed setup opens again: windows (the Kodi X-Ray Server app), docker (a restart
    opens the 15-minute window, see bootstrap_deadline) or service (the install guide's command)."""
    if sys.platform == "win32":
        return "windows"
    return "docker" if os.getenv("XRAY_CONTAINER") == "1" else "service"


class ServerWeb:
    def __init__(self, folder: Path, deadline: float, identity: str, svc, version):
        self.folder, self.deadline, self.identity = folder, deadline, identity
        self.svc, self.version = svc, version
        self.admin = AdminPasswordStore(folder)
        self.devices = DeviceGrants(folder)
        self.lock = threading.RLock()
        self.pending = {}
        self.attempts = deque()

    def awaiting_approval(self):
        with self.lock:
            self._expire()
            return bool(self.pending)

    def _allowed(self):
        return bool(self.deadline and time.monotonic() < self.deadline and not self.admin.is_initialized())

    def _session(self, request):
        cookie = request.cookies.get(COOKIE, "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", cookie):
            return None
        path = self.folder / "sessions" / _hash(cookie)
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024:
                return None
            data = json.loads(path.read_bytes())
            if time.time() < data["until"] and self.admin.is_current_session(data["generation"]):
                return data["generation"]
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return None

    def _cookie(self, generation):
        path = self.folder / "sessions"
        path.mkdir(mode=0o700, exist_ok=True)
        files = sorted(path.iterdir(), key=lambda item: item.stat().st_mtime)
        for old in files[:-31]:
            if re.fullmatch("[0-9a-f]{64}", old.name):
                old.unlink(missing_ok=True)
        cookie = secrets.token_urlsafe(32)
        write_private(path / _hash(cookie), json.dumps(
            {"generation": generation, "until": time.time() + TTL}).encode(), replace=False)
        result = _json({"ok": True})
        result.set_cookie(COOKIE, cookie, secure=True, httponly=True, samesite="strict", max_age=TTL)
        return result

    def _password(self, body):
        value = body.get("password")
        if not isinstance(value, str) or len(value.encode()) > 1024 or not value.strip():
            _deny(400)
        return value

    def _change_key(self, body):
        key = body.get("tmdb")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.=-]{12,1024}", key):
            _deny(400)
        write_private(self.folder / "tmdb.key", key.encode("ascii"))
        self.svc.settings.tmdb_token = SecretStr(key)

    def _expire(self):
        now = time.monotonic()
        for uid in [k for k, v in self.pending.items() if v["expires"] <= now]:
            self.pending.pop(uid)
        while self.attempts and self.attempts[0] <= now - 60:
            self.attempts.popleft()

    def _state(self, generation, body):
        initial = not self.admin.is_initialized()
        result = {"initialized": not initial, "claimable": initial and self._allowed(),
                  "signedIn": bool(generation), "identity": self.identity, "engine": self.version()}
        if initial and not result["claimable"]:
            result["host"] = server_host()  # how to open setup again differs (owner, 2026-12-17)
        if generation:
            result["tmdb"] = bool(self.svc.settings.tmdb_token)
            result["devices"] = self.devices.entries()
            ticket = self.pending.get(body.get("request", ""))
            if ticket:
                result["request"] = {"name": ticket["name"], "approved": bool(ticket.get("approval"))}
        return _json(result)

    def handle(self, request, action, body):
        with self.lock:
            self._expire()
            generation = self._session(request)
            if action == "status":
                return self._state(generation, body)
            if action in ("login", "setup"):
                password = self._password(body)
                if action == "setup":
                    if not self._allowed():
                        _deny(409)
                    generation = self.admin.create_initial_password(password)
                else:
                    if len(self.attempts) >= 8:
                        _deny(429)
                    generation = self.admin.authenticate(password)
                    if not generation:
                        self.attempts.append(time.monotonic())
                        _deny(401)
                return self._cookie(generation)
            if action == "link":
                if len(self.pending) >= 32:
                    _deny(429)
                uid, proof = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
                self.pending[uid] = dict(name=_label(body.get("name")), proof=_hash(proof),
                                         expires=time.monotonic() + 300)
                return _json({"request": uid, "proof": proof, "identity": self.identity})
            uid = body.get("request", "")
            ticket = self.pending.get(uid)
            if action == "confirm":
                key = body.get("device", "")
                if self.devices.accepts(key):
                    return _json({"confirmed": True})
                if (not ticket or not ticket.get("digest") or
                        not hmac.compare_digest(ticket["digest"], _hash(key))):
                    _deny(404)
                self.devices.activate(ticket["approval"], ticket["name"], ticket["digest"])
                self.pending.pop(uid)
                return _json({"confirmed": True})
            if action in ("poll", "cancel"):
                if not ticket or not hmac.compare_digest(ticket["proof"], _hash(body.get("proof", ""))):
                    _deny(404)
                if action == "cancel":
                    self.pending.pop(uid)
                    return _json({"cancelled": True})
                if not ticket.get("approval"):
                    return _json({"waiting": True}, 202)
                if ticket.get("digest"):
                    _deny(404)
                if not self.admin.is_current_session(ticket["approval"]):
                    _deny()
                # Until Kodi stores this key and confirms it, all API calls
                # including ping are denied. Abandoned keys expire with the ticket.
                key = "xrd1_" + secrets.token_urlsafe(32)
                ticket["digest"] = _hash(key)
                return _json({"device": key})
            if not generation:
                _deny(401)
            if action == "logout":
                (self.folder / "sessions" / _hash(request.cookies[COOKIE])).unlink(missing_ok=True)
                answer = _json({"ok": True})
                answer.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
                return answer
            if action == "password":
                if len(self.attempts) >= 8:
                    _deny(429)
                if not self.admin.authenticate(body.get("current", "")):
                    self.attempts.append(time.monotonic())
                    _deny(401)
                return self._cookie(self.admin.reset_password(self._password(body)))
            if action == "tmdb":
                self._change_key(body)
            elif action == "revoke":
                self.devices.revoke(body.get("id", ""))
            elif action == "approve":
                if not ticket or ticket.get("approval"):
                    _deny(409)
                if body.get("tmdb"):
                    self._change_key(body)
                if not self.svc.settings.tmdb_token:
                    _deny(409)
                ticket["approval"] = generation
            else:
                _deny(404)
            return _json({"ok": True})


def _origin_ok(origin, host):
    if origin is None:  # Kodi is a non-browser client.
        return True
    try:
        src, dest = urlsplit(origin), urlsplit("https://" + host)
        return (src.scheme == "https" and src.hostname and src.hostname == dest.hostname
                and not (src.username or src.password or src.path or src.query or src.fragment)
                and (src.port or 443) == (dest.port or 443))
    except ValueError:
        return False


def install_routes(app):
    def context(request):
        state = getattr(app.state, "server_web", None)
        if state is None:
            _deny(404)
        if (request.scope["scheme"] != "https" or not request.client
                or not local_address(request.client.host)):
            _deny()
        return state

    @app.get("/")
    def website(request: Request):
        context(request)
        from .web_assets import document
        return document("server")

    @app.post("/setup/{action}")
    async def setup(request: Request, action: str):
        state = context(request)
        origin = request.headers.get("origin")
        if (request.headers.get("x-xray") != "1" or
                request.headers.get("content-type", "").partition(";")[0].lower() != "application/json" or
                not _origin_ok(origin, request.headers.get("host", ""))):
            _deny()
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > 4096:
                _deny(413)
            raw.extend(part)
        try:
            body = json.loads(raw)
            if type(body) is not dict or any(type(v) is not str for v in body.values()):
                _deny(400)
            return await run_in_threadpool(state.handle, request, action, body)
        except (ValueError, RecursionError, AdminPasswordError):
            _deny(400)
