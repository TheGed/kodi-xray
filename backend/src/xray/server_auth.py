"""Persistent server administrator credentials and session generations."""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_SERVER_DATA_DIR = Path("/var/lib/xray")
_ALGORITHM = "pbkdf2-sha256"
_ITERATIONS = 600_000
_MAX_PASSWORD_BYTES = 1024


class AdminPasswordError(RuntimeError):
    """The administrator credential store is unusable for the requested operation."""


@dataclass(frozen=True)
class _PasswordRecord:
    salt: bytes = field(repr=False)
    digest: bytes = field(repr=False)
    generation: str


def _encode_password(password: str) -> bytes:
    try:
        encoded = password.encode("utf-8")
    except UnicodeError:
        raise AdminPasswordError("The password must be valid text.") from None
    if not password.strip():
        raise AdminPasswordError("The password must not be empty.")
    if len(encoded) > _MAX_PASSWORD_BYTES:
        raise AdminPasswordError("The password exceeds 1024 UTF-8 bytes.")
    return encoded


def _derive(password: bytes, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password, salt, _ITERATIONS)


class AdminPasswordStore:
    def __init__(self, data_dir: Path = DEFAULT_SERVER_DATA_DIR):
        self._path = data_dir / "server-admin.json"

    def is_initialized(self) -> bool:
        return self._read() is not None

    def create_initial_password(self, password: str) -> str:
        """Complete initial password creation once and return the admin generation."""
        return self._write(password, initial=True)

    def reset_password(self, password: str) -> str:
        """Replace an existing credential and revoke its admin session generation."""
        if not self.is_initialized():
            raise AdminPasswordError("Set up the server administrator password before using reset-password.")
        return self._write(password, initial=False)

    def authenticate(self, password: str) -> str | None:
        """Return the admin generation from the same record that verified the password."""
        try:
            encoded = _encode_password(password)
        except AdminPasswordError:
            return None
        record = self._read()
        if record is None or not hmac.compare_digest(_derive(encoded, record.salt), record.digest):
            return None
        return record.generation

    def is_current_session(self, generation: str) -> bool:
        """Check the generation of an already authenticated admin session against disk."""
        record = self._read()
        return record is not None and generation == record.generation

    def _read(self) -> _PasswordRecord | None:
        flags = (
            os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            fd = os.open(self._path, flags)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise AdminPasswordError("The server administrator credential must be a regular file.")
            if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise AdminPasswordError("The server administrator credential has unsafe ownership or permissions.")
            raw = source.read(1025)
        try:
            if len(raw) > 1024:
                raise ValueError
            data = json.loads(raw)
            if (
                data["algorithm"] != _ALGORITHM
                or data["iterations"] != _ITERATIONS
                or len(data["salt"]) != 32
                or len(data["digest"]) != 64
                or len(data["generation"]) != 32
            ):
                raise ValueError
            salt = bytes.fromhex(data["salt"])
            digest = bytes.fromhex(data["digest"])
            generation = bytes.fromhex(data["generation"])
            if (len(salt), len(digest), len(generation)) != (16, 32, 16):
                raise ValueError
        except (KeyError, TypeError, ValueError, RecursionError):
            raise AdminPasswordError("The server administrator credential is invalid.") from None
        return _PasswordRecord(salt, digest, generation.hex())

    def _write(self, password: str, *, initial: bool) -> str:
        encoded = _encode_password(password)
        salt = secrets.token_bytes(16)
        generation = secrets.token_hex(16)
        payload = {
            "algorithm": _ALGORITHM,
            "iterations": _ITERATIONS,
            "salt": salt.hex(),
            "digest": _derive(encoded, salt).hex(),
            "generation": generation,
        }
        target = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self._path.parent, prefix=".server-admin-", delete=False
        )
        staged = Path(target.name)
        try:
            with target:
                if os.name == "posix":
                    os.fchmod(target.fileno(), 0o600)
                json.dump(payload, target)
                target.flush()
                os.fsync(target.fileno())
            if initial:
                # Publish atomically without replacing a concurrently created credential.
                try:
                    os.link(staged, self._path)
                except FileExistsError:
                    raise AdminPasswordError("The server administrator password is already set.") from None
            else:
                os.replace(staged, self._path)
        finally:
            staged.unlink(missing_ok=True)
        if os.name == "posix":
            fd = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return generation


class DeviceGrants:
    """Local authority for independently revocable Kodi clients. No legacy import."""

    def __init__(self, data_dir: Path):
        self._admin = AdminPasswordStore(data_dir)
        self._directory = data_dir / "linked-devices"

    def issue(self, authenticated_generation: str, name: str = "Kodi") -> str:
        """Called only by the approval handler after it verifies the admin session."""
        key = "xrd1_" + secrets.token_urlsafe(32)
        self.activate(authenticated_generation, name, self._identifier(key))
        return key

    def activate(self, authenticated_generation: str, name: str, identifier: str) -> None:
        """Persist only a server-generated digest after the client confirms storage."""
        if not self._admin.is_current_session(authenticated_generation):
            raise AdminPasswordError("Administrator approval required.")
        if len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
            raise ValueError("Invalid grant identifier")
        self._directory.mkdir(mode=0o700, exist_ok=True)
        # Only a digest is retained on the server. A cancelled write authorizes nothing.
        with (self._directory / identifier).open("xb") as handle:
            handle.write(json.dumps({"version": 1, "name": name[:60]}).encode("utf-8"))

    @staticmethod
    def _identifier(key: str) -> str:
        return hashlib.sha256(key.encode("ascii")).hexdigest()

    def accepts(self, key: str) -> bool:
        if not key.startswith("xrd1_") or len(key) != 48 or not key.isascii():
            return False
        try:
            if not self._admin.is_initialized():
                return False
            path = self._directory / self._identifier(key)
            if not stat.S_ISREG(path.lstat().st_mode):
                return False
            return self._record(path) is not None
        except (AdminPasswordError, OSError):
            return False

    @staticmethod
    def _record(path):
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                return None
            with path.open("rb") as handle:
                item = json.loads(handle.read(2048))
            if (isinstance(item, dict) and item.get("version") == 1 and isinstance(item.get("name"), str)):
                return {"id": path.name, "name": item["name"]}
        except (ValueError, RecursionError, OSError):
            pass
        return None

    def note_activity(self, authenticated_key: str, peer: str = "") -> None:
        """Keep the last verified Kodi peer and request time in the private Windows data folder."""
        folder = self._directory.parent / "device-activity"
        marker = folder / self._identifier(authenticated_key)
        try:
            address = ipaddress.ip_address(peer)
            value = str(getattr(address, "ipv4_mapped", None) or address).encode("ascii")
        except (ValueError, UnicodeError):
            value = b""
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
            if folder.is_symlink() or (hasattr(folder, "is_junction") and folder.is_junction()):
                return
            grant = self._directory / marker.name
            if not grant.is_file():
                return
            try:
                info = marker.lstat()
            except FileNotFoundError:
                changed = True
            else:
                if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    return
                # Coalesce bursts of portrait requests. A changed IP is saved immediately.
                with marker.open("rb") as handle:
                    changed = bool(value and handle.read(65) != value)
                if not changed and not 0 <= time.time() - info.st_mtime < 10:
                    os.utime(marker)
            if changed:
                # Publish only complete addresses, even when two requests overlap.
                handle = tempfile.NamedTemporaryFile(dir=folder, delete=False)
                staged = Path(handle.name)
                try:
                    with handle:
                        handle.write(value)
                    os.replace(staged, marker)
                finally:
                    staged.unlink(missing_ok=True)
                if not grant.is_file():
                    marker.unlink(missing_ok=True)
        except OSError:
            # Activity is best-effort and must never block playback.
            pass

    def entries(self):
        if not self._directory.is_dir():
            return []
        return [item for path in self._directory.iterdir() if (item := self._record(path))]

    def revoke(self, identifier: str) -> None:
        if len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
            raise ValueError("Invalid device identifier")
        (self._directory / identifier).unlink(missing_ok=True)
        if os.name == "nt":
            try:
                folder = self._directory.parent / "device-activity"
                if not folder.is_symlink() and not (hasattr(folder, "is_junction") and folder.is_junction()):
                    (folder / identifier).unlink(missing_ok=True)
            except OSError:
                pass
