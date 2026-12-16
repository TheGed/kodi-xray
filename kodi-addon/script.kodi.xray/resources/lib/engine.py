"""Internal recognition engine: the add-on starts xray-engine on this device.

The engine is a self-contained folder (Python, OpenCV and the face models)
built from infra/engine. It listens on 127.0.0.1 only and gets a random API
token at every start. Android does not allow apps to run downloaded
programs, so there the add-on needs an external server.
"""
import json
import os
import re
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request

import xbmc
import xbmcvfs

from . import space

ADDON_DATA = "special://profile/addon_data/script.kodi.xray"


def platform_key():
    if xbmc.getCondVisibility("System.Platform.Android"):
        return "android"
    if xbmc.getCondVisibility("System.Platform.Windows"):
        return "windows"
    if xbmc.getCondVisibility("System.Platform.OSX"):
        return "macos"
    if xbmc.getCondVisibility("System.Platform.Linux"):
        return "linux"
    return "other"


def internal_supported():
    return platform_key() in ("linux", "windows", "macos")


def internal_usable(engine_path=""):
    """The internal engine can run here: one is installed, a path is set by hand,
    or a build exists for this device to download (Linux and Windows on x86-64, Linux on aarch64)."""
    if not internal_supported():
        return False
    if engine_path or engine_asset():
        return True
    try:
        return os.path.isfile(default_engine_path())
    except Exception:
        return False


def default_engine_path():
    name = "xray-engine.exe" if platform_key() == "windows" else "xray-engine"
    return os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine", "xray-engine", name)


STOP = threading.Event()  # set when the service stops: every wait in the add-on ends at once
# One Monitor for the whole script, made when it starts (on its main thread) and kept. Kodi
# queues every notification to every Monitor and Player object; one made and dropped per call,
# on any thread, can be freed while Kodi runs its queue, and Kodi then crashes in
# Monitor.waitForAbort (RetardedAsyncCallbackHandler::makePendingCalls). Seen on LibreELEC and
# Windows with Kodi 22. Never call xbmc.Monitor() or xbmc.Player() anywhere else.
MONITOR = xbmc.Monitor()


def stopping():
    """True once the service stops or Kodi is shutting down."""
    return STOP.is_set() or MONITOR.abortRequested()


def stop_wait(seconds):
    """Sleep up to `seconds`; True (at once) when the service stops or Kodi shuts down."""
    deadline = time.monotonic() + seconds
    while not stopping():
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        STOP.wait(min(left, 0.1))
    return True


def engine_version_number(engine_path=None):
    """6 for "engine-v6", 0 when unknown (an engine path set by hand counts as unknown:
    version.txt belongs to the downloaded engine, not to that one)."""
    if engine_path:
        return 0
    match = re.match(r"engine-v(\d+)", installed_version() or "")
    return int(match.group(1)) if match else 0


class Engine:
    IDLE_EXIT = 120  # engine-v6+: exits by itself when the add-on stops pinging (orphan guard)

    def __init__(self):
        self.process = None
        self.token = secrets.token_urlsafe(32)
        self.port = 8789
        self.error = None
        self.serial = 0  # one per start: results about an engine started earlier are ignored
        self._lock = threading.Lock()

    @property
    def url(self):
        return "http://127.0.0.1:{}".format(self.port)

    @staticmethod
    def _data_dir():
        return os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine-data")

    @staticmethod
    def _pid_path():
        return os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine.pid")

    def start(self, path, port, tmdb_token):
        """Start (or restart with new settings) the engine; returns an error text or None."""
        with self._lock:
            self.serial += 1
            self.stop()
            self.port = port
            if not internal_supported():
                self.error = "The internal engine isn't available on this platform; use an external server."
                return self.error
            version = engine_version_number(path)
            if not path:
                recover_engine()
            path = path or default_engine_path()
            if not os.path.isfile(path):
                self.error = "X-Ray engine not found: {}".format(path)
                return self.error
            if os.name == "posix" and not os.access(path, os.X_OK):
                try:
                    os.chmod(path, 0o755)
                except OSError:
                    pass
            # An engine left behind by an add-on restart still holds the port with
            # its old token: end it and wait for the port before starting ours.
            kill_stale_engines(self._pid_path(), self._data_dir())
            if not wait_port_free(port, 3.0):
                # Never started on a port another program holds: our requests (and the token)
                # would go to that program (review).
                self.error = ("X-Ray engine not started: port {} is used by another program. "
                              "Change Settings \u2192 Setup \u2192 Local engine port.".format(port))
                return self.error
            if stopping():
                self.error = "X-Ray engine not started: Kodi is stopping"
                return self.error
            self.token = secrets.token_urlsafe(32)
            env = dict(os.environ)
            env.pop("XRAY_API_TOKEN", None)
            env.pop("XRAY_INTERNAL_KEY", None)
            # Engines through 24 expect the original variable for a private local launch.
            env["XRAY_INTERNAL_KEY" if version >= 25 else "XRAY_API_TOKEN"] = self.token
            env.pop("XRAY_TMDB_TOKEN", None)
            if tmdb_token:
                env["XRAY_TMDB_TOKEN"] = tmdb_token
            args = [path, "--data-dir", self._data_dir(), "--port", str(port)]
            if version >= 6:
                args += ["--idle-exit", str(self.IDLE_EXIT)]
            else:
                args += ["--parent-pid", str(os.getpid())]
            flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
            log_path = os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine.log")
            try:
                too_big = os.path.getsize(log_path) > 1024 * 1024
            except OSError:
                too_big = False
            log = open(log_path, "wb" if too_big else "ab")  # keep the log small
            try:
                self.process = subprocess.Popen(
                    args, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    creationflags=flags, close_fds=True,
                )
            except OSError as exc:
                self.process = None
                self.error = "X-Ray engine failed to start: {}".format(exc)
                return self.error
            finally:
                log.close()
            try:
                with open(self._pid_path(), "w", encoding="utf-8") as handle:
                    handle.write(str(self.process.pid))
            except OSError:
                pass
            self.error = None
            return None

    def check(self, timeout=2.0, token=None, process=None):
        """"ok" when our engine answers with our token; "down" when it is gone or
        replaced (process exited, connection refused, 401 from a stale engine);
        "busy" when it did not answer in time (it may be analysing a frame).
        `token` and `process` default to the current engine's."""
        token = self.token if token is None else token
        if process is not None and process.poll() is not None:
            return "down"
        result = self._probe("/api/v1/ping", token, timeout)
        if result == 404:
            # Engines built before /api/v1/ping: auth runs before the lookup, so
            # 404 means our token was accepted and 401 a stale engine.
            result = self._probe("/api/v1/media/__ping__/cast", token, timeout)
            if result == 404:
                return "ok"
        return result if result in ("ok", "busy") else "down"

    def _probe(self, path, token, timeout):
        """"ok", "busy", "down" or the HTTP error status."""
        import socket

        request = urllib.request.Request(self.url + path, headers={"Authorization": "Bearer " + token})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read()
            return "ok"
        except urllib.error.HTTPError as exc:
            return exc.code
        except urllib.error.URLError as exc:
            return "busy" if isinstance(exc.reason, (socket.timeout, TimeoutError)) else "down"
        except (socket.timeout, TimeoutError):
            return "busy"
        except Exception:
            return "down"

    def wait_ready(self, timeout=40.0, process=None, token=None):
        """True once our own engine answers. A stale engine on the port is not ready.
        `process` and `token` are the ones of the start being waited for: a later
        start replaces them on the Engine."""
        process = self.process if process is None else process
        token = self.token if token is None else token
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not stopping():
            if process is None or process.poll() is not None:
                return False
            if self.check(token=token, process=process) == "ok":
                return process.poll() is None
            if stop_wait(0.5):
                break
        return False

    def idle_stop(self):
        """Stopped because nothing plays (1.2.0): answers still on their way are about an engine
        that is gone (serial)."""
        with self._lock:
            self.serial += 1
            self.stop(wait=2.0)

    def running(self):
        process = self.process
        return process is not None and process.poll() is None

    def terminate(self):
        """Ask the engine to stop without waiting (service shutdown: ends local requests at once)."""
        process = self.process
        if process is not None:
            try:
                process.terminate()
            except Exception:
                pass

    def stop(self, wait=0.5):
        process, self.process = self.process, None
        if process is None:
            return
        self.serial += 1  # answers about the engine that is stopped now are ignored (review 2.5)
        # Kodi kills a service that takes 5 s to stop and raises SystemExit in it:
        # the kill sits in finally so even that cannot leave the engine running.
        try:
            process.terminate()
            process.wait(timeout=wait)
        except BaseException:
            pass
        finally:
            try:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=0.5)
            except BaseException:
                pass
            try:
                process.poll()  # reap it: no zombie
            except BaseException:
                pass
            try:
                # Only our own pid: another service may have written its engine's since.
                with open(self._pid_path(), encoding="utf-8") as handle:
                    ours = handle.read().strip() == str(process.pid)
                if ours:
                    os.unlink(self._pid_path())
            except OSError:
                pass


def _is_engine(pid, data_dir=None):
    """True when pid is an xray-engine (of this data folder, when given)."""
    if os.name == "posix" and not os.path.isdir("/proc"):
        # macOS has no /proc: ps gives the command line as one string (paths can hold spaces).
        try:
            command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                                     text=True, timeout=3).stdout.strip()
        except Exception:
            return False
        program = command.split(" --", 1)[0]
        if not os.path.basename(program).startswith("xray-engine"):
            return False
        return data_dir is None or "--data-dir {} --".format(data_dir) in command
    if os.name == "posix":
        try:
            with open("/proc/{}/cmdline".format(pid), "rb") as handle:
                args = handle.read().decode("utf-8", "replace").split("\0")
        except OSError:
            return False
        if not args or not os.path.basename(args[0]).startswith("xray-engine"):
            return False
        return data_dir is None or data_dir in args
    try:
        output = subprocess.run(["tasklist", "/FI", "PID eq {}".format(pid), "/NH"], capture_output=True,
                                text=True, timeout=3, creationflags=0x08000000).stdout
    except Exception:
        return False
    return "xray-engine" in output.lower()


def _kill(pid):
    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    if os.name != "posix":
        return
    for _ in range(10):
        if not _is_engine(pid) or stop_wait(0.1):
            return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def kill_stale_engines(pid_path, data_dir):
    """End engines of an earlier add-on run: the pid file, else (0.9.2 had none) /proc."""
    pids = set()
    try:
        with open(pid_path, encoding="utf-8") as handle:
            pids.add(int(handle.read().strip()))
    except (OSError, ValueError):
        pass
    if os.name == "posix" and os.path.isdir("/proc"):
        for name in os.listdir("/proc"):
            if name.isdigit() and int(name) != os.getpid():
                pids.add(int(name))
    for pid in pids:
        if pid != os.getpid() and _is_engine(pid, data_dir):
            xbmc.log("Kodi X-Ray: ending a stale engine (pid {})".format(pid), xbmc.LOGINFO)
            _kill(pid)
    try:
        os.unlink(pid_path)
    except OSError:
        pass


def wait_port_free(port, timeout):
    """True once nothing accepts connections on 127.0.0.1:port."""
    import socket

    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.3):
                pass
        except OSError:
            return True
        if time.monotonic() >= deadline or stop_wait(0.2):
            return False


class _Cancelled(Exception):
    """The user cancelled the download, or Kodi is stopping."""


def _size(count):
    return "{:.1f} GB".format(count / float(1 << 30)) if count >= 1 << 30 else "{:.0f} MB".format(count / float(1 << 20))


class _NoSpace(Exception):
    """Installing would leave the device short of space."""


def recover_engine():
    """An update that stopped between its two renames left only .old: that is the live engine."""
    live, old = os.path.join(engine_dir(), "xray-engine"), os.path.join(engine_dir(), ".old")
    try:
        import xbmcgui
        if xbmcgui.Window(10000).getProperty("XRay.Downloading") == "true":
            return  # a download is between its two renames right now
    except Exception:
        pass
    try:
        if not os.path.isdir(live) and os.path.isdir(old):
            os.rename(old, live)
    except OSError:
        pass


def _release_live_engine():
    """Windows can't rename a folder while a program in it runs: end our engine (its pid file)
    and wait until it is gone. True when one was ended; the service starts it again
    (XRay.RestartEngine)."""
    if os.name == "posix":
        return False
    pid_path = Engine._pid_path()
    try:
        with open(pid_path, encoding="utf-8") as handle:
            pid = int(handle.read().strip())
    except (OSError, ValueError):
        return False
    if not _is_engine(pid):
        return False
    xbmc.log("Kodi X-Ray: ending the engine (pid {}) to swap in the new build".format(pid), xbmc.LOGINFO)
    _kill(pid)
    for _ in range(50):
        if not _is_engine(pid) or stop_wait(0.1):
            break
    return True


def _rename(source, target, tries=1):
    """os.rename, tried again for a few seconds on Windows: a virus scanner or a program that
    just ended can hold the folder for a moment."""
    for attempt in range(tries):
        try:
            os.rename(source, target)
            return
        except OSError:
            if attempt == tries - 1 or stop_wait(0.5):
                raise


def _swap_in(new, live, old):
    """Replace the live engine folder with `new`; on any failure the old engine is put back."""
    import shutil

    shutil.rmtree(old, ignore_errors=True)
    had_live = os.path.isdir(live)
    if had_live:
        _rename(live, old, tries=1 if os.name == "posix" else 10)
    try:
        os.rename(new, live)
    except BaseException:
        if had_live:
            try:
                if os.path.isdir(live):
                    shutil.rmtree(live, ignore_errors=True)
                os.rename(old, live)
            except OSError:
                pass
        raise
    shutil.rmtree(old, ignore_errors=True)


def _ask_restart():
    try:
        import xbmcgui

        xbmcgui.Window(10000).setProperty("XRay.RestartEngine", "true")
    except Exception:
        pass


def _unsafe_name(name):
    """True for an archive path that could leave the folder it is unpacked in: absolute, a drive
    (C:), UNC or backslash path, "..", or on Windows (which drops them) a part ending in a dot
    or space."""
    if not name or name.startswith("/") or "\\" in name or ":" in name:
        return True
    for part in name.split("/"):
        if part == "..":
            return True
        if os.name == "nt" and part not in ("", ".") and part != part.rstrip(". "):
            return True
    return False


RELEASES_API = "https://api.github.com/repos/TheGed/kodi-xray/releases?per_page=20"


def engine_asset():
    """Release file name for this device, or None when no build exists yet."""
    import platform

    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        if platform_key() == "linux":
            return "xray-engine-linux-x86_64.tar.gz"
        if platform_key() == "windows":
            return "xray-engine-windows-x86_64.tar.gz"
    # Experimental: LibreELEC 12+ on Raspberry Pi 4/5 and CoreELEC Amlogic-no run a 64-bit
    # userland. 32-bit ARM (armv7l: CoreELEC Amlogic-ng, older Pi) has no build.
    if machine in ("aarch64", "arm64") and platform_key() == "linux":
        return "xray-engine-linux-aarch64.tar.gz"
    return None


def engine_dir():
    return os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine")


def installed_version():
    try:
        with open(os.path.join(engine_dir(), "version.txt"), encoding="utf-8") as handle:
            return handle.read().strip() or None
    except OSError:
        return None


def latest_release(asset):
    """Newest published engine release that has this device's build: (tag, asset url, sha256 url)."""
    request = urllib.request.Request(RELEASES_API, headers={"Accept": "application/vnd.github+json",
                                                             "User-Agent": "kodi-xray"})
    with urllib.request.urlopen(request, timeout=30) as response:
        releases = json.loads(response.read().decode("utf-8"))
    # GitHub lists releases by tag name, so "engine-v10" comes after "engine-v2": take the
    # highest number, never the first entry.
    best = None
    for release in releases:
        tag = str(release.get("tag_name", ""))
        match = re.match(r"engine-v(\d+)$", tag)
        if release.get("draft") or release.get("prerelease") or not match:
            continue
        urls = {item["name"]: item["browser_download_url"] for item in release.get("assets", [])}
        if asset in urls and asset + ".sha256" in urls and (best is None or int(match.group(1)) > best[0]):
            best = (int(match.group(1)), (tag, urls[asset], urls[asset + ".sha256"]))
    return best[1] if best else None


INSTALL_LOCK_STALE = 3600  # seconds without a downloaded chunk: the install that held it is gone


def _take_install_lock(target):
    """The lock file's path, or None while another install runs. A file, not a threading lock:
    Settings' download runs as a script of its own (another interpreter) next to the service's
    automatic update (review #8)."""
    path = os.path.join(target, ".install.lock")
    for _ in range(2):
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) < INSTALL_LOCK_STALE:
                    return None
                os.unlink(path)  # left by an install that stopped (Kodi was killed)
            except OSError:
                return None
            continue
        except OSError:
            return None
        os.write(handle, str(os.getpid()).encode("ascii"))
        os.close(handle)
        return path
    return None


def download_engine(progress=None, force=False, before_swap=None):
    """Install or update the engine. Returns (state, message): state is "installed", "current",
    "cancelled" (the user cancelled or Kodi is stopping: show nothing), "busy" (another install
    is running: it owns the staging folders, nothing was touched) or "error".
    `before_swap` (the automatic update): called on Windows before the running engine is ended
    for the swap; it waits until nothing plays and returns False to give up (review)."""
    if not engine_asset():
        return _download_engine(progress, force, None, before_swap)
    target = engine_dir()
    os.makedirs(target, exist_ok=True)
    lock = _take_install_lock(target)
    if lock is None:
        return "busy", "The face engine is already being downloaded."
    try:
        return _download_engine(progress, force, lock, before_swap)
    finally:
        try:
            os.unlink(lock)
        except OSError:
            pass


def _download_engine(progress, force, lock, before_swap=None):
    """Install or update the engine (download_engine, holding the install lock).

    The new build is unpacked next to the old one and swapped in at the end,
    so there is never a moment without an engine (the old one keeps running
    until the service restarts it).
    """
    import hashlib
    import shutil
    import tarfile
    import tempfile

    monitor = MONITOR
    asset = engine_asset()
    if not asset:
        return "error", "No engine build for this device yet. Choose External engine (your home server)."
    target = engine_dir()
    os.makedirs(target, exist_ok=True)
    recover_engine()
    tmp = None
    staging = os.path.join(target, ".staging")
    try:
        found = latest_release(asset)
        if not found:
            return "error", "No engine has been published for this device yet. Choose External engine (your home server), or try again later."
        tag, url, sha_url = found
        current = installed_version()
        # 1.2.1: a platform archive may lag a release, especially on local test builds.
        offered = int(tag.split("engine-v", 1)[1])
        installed = engine_version_number()
        if installed > offered and not force:
            return "current", "Keeping the newer installed face engine ({}).".format(current)
        if installed == offered and not force and os.path.isfile(default_engine_path()):
            return "current", "The face engine is up to date ({}).".format(tag)
        with urllib.request.urlopen(sha_url, timeout=30) as response:
            expected = response.read().decode("utf-8").split()[0].lower()
        digest = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=target, suffix=".tar.gz", delete=False) as tmp:
            with urllib.request.urlopen(url, timeout=60) as response:
                total = int(response.headers.get("Content-Length") or 0)
                left, need = space.free(target), space.engine_need(total)
                if left is not None and left < need:
                    raise _NoSpace("Not enough free space for the face engine: it needs about {} "
                                   "while installing, and {} is free.".format(_size(need), _size(left)))
                done = 0
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    digest.update(chunk)
                    if lock:
                        try:
                            os.utime(lock)  # alive: never taken for a stale lock
                        except OSError:
                            pass
                    done += len(chunk)
                    # Asked on every chunk, also when the size is unknown (no Content-Length).
                    # 1.2.1 (owner): network bytes are only the first part of installation.
                    if progress and progress(min(75, done * 75 // total) if total else 0):
                        raise _Cancelled()
                    if STOP.is_set() or monitor.abortRequested():
                        raise _Cancelled()
        def checkpoint(percent):
            if STOP.is_set() or monitor.abortRequested() or (progress and progress(percent)):
                raise _Cancelled()

        checkpoint(76)
        if digest.hexdigest() != expected:
            raise RuntimeError("checksum mismatch")
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging)
        with tarfile.open(tmp.name) as archive:
            members = archive.getmembers()
            for member in members:
                # Also the Windows forms (C:, \\, \): Kodi's Python can predate tarfile's filters.
                if _unsafe_name(member.name) or (member.issym() and ("\\" in member.linkname
                                                                     or ":" in member.linkname)):
                    raise RuntimeError("unsafe archive")
                if member.issym():
                    # PyInstaller links bundled libraries (lib.so -> pkg.libs/lib.so): allowed
                    # only as relative links that stay inside the engine folder.
                    import posixpath

                    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(member.name), member.linkname))
                    if member.linkname.startswith("/") or not resolved.startswith("xray-engine/"):
                        raise RuntimeError("unsafe archive (a link points outside the engine)")
                    continue
                if member.islnk() or not (member.isfile() or member.isdir()):
                    raise RuntimeError("unsafe archive (hard links or special files)")
            # Keep extractall's directory and link handling. Count bytes only after
            # tarfile has actually extracted the preceding member.
            def unpacking():
                size = sum(member.size for member in members) or 1
                written = 0
                checkpoint(80)
                for member in members:
                    yield member
                    written += member.size
                    checkpoint(80 + written * 16 // size)

            archive.extractall(staging, members=unpacking())
        new = os.path.join(staging, "xray-engine")
        if not os.path.isdir(new):
            raise RuntimeError("the archive has no xray-engine folder")
        binary = os.path.join(new, os.path.basename(default_engine_path()))
        if os.path.islink(new) or os.path.islink(binary) or not os.path.isfile(binary) or not os.path.getsize(binary):
            raise RuntimeError("the archive has no usable face engine for this device")
        # Only now, with the new build unpacked and checked: Windows can't swap the folder of a
        # running engine. The service starts one again at once, the new one or (the swap failed)
        # the old one: on Windows there is no engine until then.
        checkpoint(98)
        if before_swap is not None and os.name == "nt" and not before_swap():
            raise _Cancelled()
        ended = _release_live_engine()
        try:
            _swap_in(new, os.path.join(target, "xray-engine"), os.path.join(target, ".old"))
        except BaseException:
            if ended:
                _ask_restart()
            raise
        with open(os.path.join(target, "version.txt"), "w", encoding="utf-8") as handle:
            handle.write(tag)
        if ended:
            _ask_restart()
        if current and current != tag:
            # owner, 2026-12-12: say from which build to which
            return "installed", "Face engine updated: {} \u2192 {}.".format(current, tag)
        return "installed", "Face engine {} installed.".format(tag)
    except _Cancelled:
        return "cancelled", "Engine download cancelled."
    except _NoSpace as exc:
        return "error", str(exc)
    except urllib.error.HTTPError as exc:
        return "error", "Engine download failed (HTTP {}).".format(exc.code)
    except urllib.error.URLError:
        return "error", "Can\u2019t reach GitHub. Check the internet connection."
    except Exception as exc:
        return "error", "Engine download failed: {}".format(exc)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        try:
            if tmp is not None:
                os.unlink(tmp.name)
        except Exception:
            pass
