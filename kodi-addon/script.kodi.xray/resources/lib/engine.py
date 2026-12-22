"""Internal recognition engine: the add-on starts xray-engine on this device.

The engine is a self-contained folder (Python, OpenCV and the face models)
built from infra/engine. It listens on 127.0.0.1 only and gets a random API
token at every start. On Android it lives in Kodi's own private folder and is
started through the system's linker (engine_home, launch_command).
"""
import contextlib
import functools
import json
import os
import re
import secrets
import socket
import subprocess
import sys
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
    return platform_key() in ("linux", "windows", "macos", "android")


def internal_usable(engine_path=""):
    """The internal engine can run here: one is installed, a path is set by hand,
    or a build exists for this device to download (engine_asset)."""
    if not internal_supported():
        return False
    if engine_path or engine_asset():
        return True
    try:
        return os.path.isfile(default_engine_path())
    except Exception:
        return False


def engine_home():
    """The folder that holds the engine, its data and its pid file: the add-on's data folder.
    On Android that is shared storage, where nothing may run. There it is Kodi's private folder for
    files Android doesn't back up (Context.getNoBackupFilesDir), beside the cache or files folder
    Kodi unpacks itself into."""
    if platform_key() == "android":
        # special://xbmc: /data/user/0/<package>/cache/apk/assets (Kodi 21), .../files/apk/assets (22).
        kodi = xbmcvfs.translatePath("special://xbmc/").rstrip("/").split("/")
        if len(kodi) > 4 and kodi[-2:] == ["apk", "assets"]:
            return "/".join(kodi[:-3] + ["no_backup", "kodi-xray"])
    return xbmcvfs.translatePath(ADDON_DATA)


def default_engine_path():
    name = "xray-engine.exe" if platform_key() == "windows" else "xray-engine"
    return os.path.join(engine_home(), "engine", "xray-engine", name)


@functools.lru_cache(maxsize=None)
def android_api():
    """The device's Android API level (29 is Android 10), 0 when it can't be read."""
    try:
        return int(subprocess.run(["/system/bin/getprop", "ro.build.version.sdk"], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=5).stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def launch_command(path):
    """(what starts the engine at `path`, environment it needs besides Kodi's). Since Android 10 an app
    may not run a program from its own folders, only have the system's linker load it (AOSP
    untrusted_app_all.te: system_linker_exec execute_no_trans)."""
    if platform_key() != "android":
        return [path], {}
    linker = "/system/bin/linker64" if sys.maxsize > 1 << 32 else "/system/bin/linker"
    internal = os.path.join(os.path.dirname(path), "_internal")
    return ([path] if 0 < android_api() < 29 else [linker, path]), {
        "LD_LIBRARY_PATH": os.path.join(internal, "lib"), "TMPDIR": engine_home()}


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
        self.version = 0  # of the engine started last (engine_version_number), 0 when unknown
        self._lock = threading.Lock()

    @property
    def url(self):
        return "http://127.0.0.1:{}".format(self.port)

    @staticmethod
    def _data_dir():
        return os.path.join(engine_home(), "engine-data")

    @staticmethod
    def _pid_path():
        return os.path.join(engine_home(), "engine.pid")

    def start(self, path, port, tmdb_token):
        """Start (or restart with new settings) the engine; returns an error text or None."""
        with self._lock:
            self.serial += 1
            self.stop()
            self.port = port
            if not internal_supported():
                self.error = "The internal engine isn't available on this platform; use an external server."
                return self.error
            version = self.version = engine_version_number(path)
            if not path:
                try:
                    # Recovers a half-done update and keeps plain files (profile backups). Under
                    # the install lock: skipped while another install holds the folder.
                    repair_engine()
                except Exception as exc:
                    xbmc.log("Kodi X-Ray: engine folder check failed: {!r}".format(exc), xbmc.LOGWARNING)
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
            command, extra = launch_command(path)
            if extra:  # Android: Kodi's own Python and libraries are not the engine's
                for name in ("LD_PRELOAD", "PYTHONPATH", "PYTHONHOME"):
                    env.pop(name, None)
                env.update(extra)
            args = command + ["--data-dir", self._data_dir(), "--port", str(port)]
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
            # 1.4.6: a press can be waiting for this start; a refused local connection costs
            # next to nothing, so look again sooner (it was 0.5 s: 250 ms late on average).
            if stop_wait(0.1):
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
        if args[0] in ("/system/bin/linker64", "/system/bin/linker"):
            args = args[1:]  # Android (launch_command)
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
        try:
            pids.update(int(name) for name in os.listdir("/proc") if name.isdigit())
        except OSError:
            pass  # not every Android lets an app list it: the pid file is what counts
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


_DOWNLOAD = [None]  # the engine archive's response while it is read, under the lock
_DOWNLOAD_LOCK = threading.Lock()


def end_download():
    """The service stops: a stalled download would keep its thread, and Kodi, for up to a minute.
    (On Windows the other end has to answer the hang-up: a dead line still takes that minute.)"""
    with _DOWNLOAD_LOCK:  # its socket's number is not another one's yet
        if _DOWNLOAD[0] is None:
            return
        try:
            connection = socket.socket(fileno=_DOWNLOAD[0].fileno())
            try:
                connection.shutdown(socket.SHUT_RDWR)
            finally:
                connection.detach()  # the download's own thread closes it
        except (OSError, AttributeError, ValueError):
            pass  # it ended by itself


@contextlib.contextmanager
def _open_download(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        with _DOWNLOAD_LOCK:
            _DOWNLOAD[0] = response
        try:
            yield response
        finally:
            with _DOWNLOAD_LOCK:
                _DOWNLOAD[0] = None


class _Cancelled(Exception):
    """The user cancelled the download, or Kodi is stopping."""


def _size(count):
    return "{:.1f} GB".format(count / float(1 << 30)) if count >= 1 << 30 else "{:.0f} MB".format(count / float(1 << 20))


class _NoSpace(Exception):
    """Installing would leave the device short of space."""


def _recover_locked(target):
    """An update that stopped between its two renames left only .old: that is the live engine.
    The install lock is held, so no other install is between its renames (1.4.2: before, the
    check for XRay.Downloading made this a no-op inside every real download, review)."""
    live, old = os.path.join(target, "xray-engine"), os.path.join(target, ".old")
    try:
        if not os.path.lexists(live) and _plain_dir(old):
            os.rename(old, live)
    except OSError:
        pass


def recover_engine():
    """_recover_locked for callers that do not hold the install lock: skipped while another
    install holds it."""
    target = engine_dir()
    if not _plain_dir(target):
        return
    lock = _take_install_lock(target)
    if lock is None:
        return
    try:
        _recover_locked(target)
    finally:
        _release_install_lock(lock)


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
    if not os.path.lexists(live) and _plain_dir(old):
        os.rename(old, live)  # never delete the only working engine (review, 1.4.2)
    _remove_tree(old)
    had_live = _plain_dir(live)
    if had_live:
        _rename(live, old, tries=1 if os.name == "posix" else 10)
    try:
        os.rename(new, live)
    except BaseException:
        if had_live:
            try:
                if os.path.lexists(live):
                    _remove_tree(live)
                os.rename(old, live)
            except OSError:
                pass
        raise
    _remove_tree(old)


# Owner 2026-12-16 (profile backups): X-Ray leaves only ordinary folders and single-link regular
# files in the Kodi profile. LibreELEC and CoreELEC backups and appliance OTA tools refuse links
# (CB1 R2.2.0 refused the whole profile). Linux engines up to engine-v26 carry PyInstaller
# aliases _internal/<lib> -> <pkg>.libs/<lib>. Every binary that needs one of these libraries
# finds the real file through its own $ORIGIN RPATH, so the aliases are never unpacked, and an
# installed engine has them removed.
REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
NAME_SURROGATE = 0x20000000  # reparse tags that point elsewhere: symlinks, junctions (not WOF, cloud)


def _library_alias(name, linkname):
    """True for <...>/_internal/<lib> -> <pkg>.libs/<lib> (posix form)."""
    import posixpath

    folder, lib = posixpath.split(name)
    parts = linkname.split("/")
    return (posixpath.basename(folder) == "_internal" and len(parts) == 2 and lib not in ("", ".", "..")
            and parts[0].endswith(".libs") and parts[0] != ".libs" and parts[1] == lib)


def _redirect(info):
    """True for a link of any kind: a symlink, or on Windows a junction or other name surrogate.
    Compressed (WOF) and cloud files are reparse points too, but plain files (review, 1.4.2)."""
    import stat

    if stat.S_ISLNK(info.st_mode):
        return True
    if not getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
        return False
    return stat.S_ISDIR(info.st_mode) or bool(getattr(info, "st_reparse_tag", NAME_SURROGATE) & NAME_SURROGATE)


def _plain_dir(path):
    """An ordinary folder, not a link or junction to one. Never follows."""
    import stat

    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not _redirect(info)


def _remove_tree(path):
    """Delete path without ever following a link or junction: a link is removed, never its target
    (shutil.rmtree follows junctions in older Pythons). Best effort: what is left is reported."""
    import stat

    try:
        info = os.lstat(path)
    except OSError:
        return
    try:
        if _redirect(info):
            try:
                os.unlink(path)
            except OSError:
                os.rmdir(path)  # a Windows junction or directory link
        elif stat.S_ISDIR(info.st_mode):
            for name in os.listdir(path):
                _remove_tree(os.path.join(path, name))
            os.rmdir(path)
        else:
            os.unlink(path)
    except OSError:
        pass


def _not_plain(root):
    """Paths under root (root included) that are not an ordinary folder or a regular file with
    one link: links, junctions, hard links and special files. Links are never followed."""
    import stat

    found = []

    def walk(path):
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return
        if _redirect(info):
            found.append(path)
        elif stat.S_ISDIR(info.st_mode):
            for name in os.listdir(path):
                walk(os.path.join(path, name))
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            # st_nlink 0: Windows can't tell (a scanner holds the file). Not a hard link.
            found.append(path)

    walk(root)
    return found


def _make_plain(path):
    """A hard-linked file becomes a file of its own: a private copy beside it replaces it.
    False when that fails (a running engine holds it on Windows, no space): reinstall."""
    import shutil
    import tempfile

    copy = None
    try:
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(path), prefix=".plain-", delete=False) as handle:
            copy = handle.name
            with open(path, "rb") as source:
                shutil.copyfileobj(source, handle)
        shutil.copystat(path, copy)
        os.replace(copy, path)
        copy = None
        return True
    except OSError as exc:
        xbmc.log("Kodi X-Ray: could not copy hard-linked engine file {}: {!r}".format(path, exc), xbmc.LOGWARNING)
        return False
    finally:
        if copy is not None:
            try:
                os.unlink(copy)
            except OSError:
                pass


def _repair_tree(target):
    """Make the managed engine folder plain (the install lock is held, target is a plain folder).
    Returns what is left that is not plain: an empty list means clean."""
    import stat

    live = os.path.join(target, "xray-engine")
    # Leftovers of an install that stopped: no install runs while the lock is held. An .old
    # with no live engine was put back by _recover_locked (or could not be: keep it).
    for leftover in [".staging"] + ([".old"] if _plain_dir(live) else []):
        _remove_tree(os.path.join(target, leftover))
    for name in os.listdir(target):
        if name.startswith(("tmp", ".plain-")) and (name.endswith(".tar.gz") or name.startswith(".plain-")):
            _remove_tree(os.path.join(target, name))  # a download Kodi was killed in
    found = _not_plain(target)
    if not found:
        return []
    internal = os.path.join(live, "_internal")
    changed = False
    for path in found:
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) and os.path.dirname(path) == internal and _plain_dir(internal):
            try:
                link = os.readlink(path).replace("\\", "/")
            except OSError:
                continue
            if not _library_alias("_internal/" + os.path.basename(path), link):
                continue
            real = os.path.join(internal, *link.split("/"))
            try:
                plain = stat.S_ISREG(os.lstat(real).st_mode) and _plain_dir(os.path.dirname(real))
            except OSError:
                plain = False
            if plain:  # the library itself stays: only the alias goes
                try:
                    os.unlink(path)
                    changed = True
                    xbmc.log("Kodi X-Ray: removed engine library link {}".format(os.path.basename(path)),
                             xbmc.LOGINFO)
                except OSError:
                    pass
        elif stat.S_ISREG(info.st_mode) and info.st_nlink > 1 and not _redirect(info):
            changed = _make_plain(path) or changed
    return _not_plain(target) if changed else found


_CLEAN = [None]  # the engine folder as last found clean: no second walk until it changes


def _clean_key(target):
    try:
        live = os.lstat(os.path.join(target, "xray-engine"))
    except OSError:
        return None
    try:
        internal = os.lstat(os.path.join(target, "xray-engine", "_internal")).st_mtime_ns
    except OSError:
        internal = None
    return (target, installed_version(), live.st_mtime_ns, live.st_ino, internal)


def repair_engine():
    """At service start and before the engine starts: the installed engine folder holds plain
    files only (whatever the engine mode, version or connection). Returns the paths still not
    plain, or None when it was not checked (another install holds the folder)."""
    target = engine_dir()
    if not os.path.isabs(target):
        return None  # Kodi gave no profile path: never work in its current folder
    if not os.path.lexists(target):
        return []
    if not _plain_dir(target):
        # A linked engine folder: never touch what it points to (review, 1.4.2).
        xbmc.log("Kodi X-Ray: the engine folder is a link, left as it is: {}".format(target), xbmc.LOGWARNING)
        return [target]
    key = _clean_key(target)
    if key is not None and _CLEAN[0] == key:
        return []
    lock = _take_install_lock(target)
    if lock is None:
        return None
    try:
        _recover_locked(target)
        left = [path for path in _repair_tree(target) if os.path.basename(path) != ".install.lock"]
    finally:
        _release_install_lock(lock)
    if left:
        xbmc.log("Kodi X-Ray: the engine folder still holds links or special files: {}".format(
            ", ".join(os.path.relpath(path, target) for path in left[:5])), xbmc.LOGWARNING)
    else:
        _CLEAN[0] = _clean_key(target)
    return left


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
    if platform_key() == "android":
        # The kernel can be 64-bit under a 32-bit Kodi: Kodi's own Python tells which one runs.
        # The engine's libraries need Android 7.
        if not machine.startswith(("arm", "aarch64")) or 0 < android_api() < 24:
            return None
        return "xray-engine-android-{}.tar.gz".format("arm64" if sys.maxsize > 1 << 32 else "armv7")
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
    return os.path.join(engine_home(), "engine")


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


INSTALL_LOCK_STALE = 3600  # file lock only (no fcntl): seconds without a chunk, the holder is gone


def _take_install_lock(target):
    """A held lock on engine/.install.lock, or None while another install holds it. A file, not a
    threading lock: Settings' download runs as a script of its own (another interpreter) next to
    the service's automatic update (review #8). 1.4.2: an operating system lock, released by the
    kernel when Kodi exits or is killed, so a crash no longer blocks repairs and updates for an
    hour (review). The empty file stays: a plain file, removing it would race another taker."""
    path = os.path.join(target, ".install.lock")
    if os.name != "nt":
        try:
            import fcntl
        except ImportError:
            return _take_file_lock(path)
    try:
        handle = open(path, "a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _release_install_lock(lock):
    if isinstance(lock, str):  # the file lock of a Python without fcntl
        try:
            os.unlink(lock)
        except OSError:
            pass
        return
    try:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        lock.close()


def _take_file_lock(path):
    """The lock of add-ons before 1.4.2: the file exists while held, stale after an hour."""
    for _ in range(2):
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if os.path.getsize(path) and time.time() - os.path.getmtime(path) < INSTALL_LOCK_STALE:
                    return None
                os.unlink(path)  # left by an install that stopped, or an empty kernel-lock file
            except OSError:
                return None
            continue
        except OSError:
            return None
        os.write(handle, str(os.getpid()).encode("ascii"))
        os.close(handle)
        return path
    return None


def _touch_lock(lock):
    """Downloading: a file lock stays fresh (a kernel lock needs nothing)."""
    if isinstance(lock, str):
        try:
            os.utime(lock)
        except OSError:
            pass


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
    if not _plain_dir(target):
        return "error", "The Internal engine folder is a link. X-Ray only installs into a normal folder."
    lock = _take_install_lock(target)
    if lock is None:
        return "busy", "The Internal engine is already being downloaded."
    try:
        return _download_engine(progress, force, lock, before_swap)
    finally:
        _CLEAN[0] = None
        _release_install_lock(lock)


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
    _recover_locked(target)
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
        # A version number alone does not prove a clean installation (profile backups, 1.4.2):
        # repair first. Only what the swap replaces (xray-engine) decides a reinstall; a stray
        # entry beside it is reported, never downloaded for again and again (review).
        live = os.path.join(target, "xray-engine")
        if not force and os.path.isfile(default_engine_path()) and installed >= offered:
            inside = [path for path in _repair_tree(target) if path == live or path.startswith(live + os.sep)]
            if installed > offered:
                return "current", "Keeping the newer installed Internal engine ({}).".format(current)
            if not inside:
                return "current", "The Internal engine is up to date ({}).".format(tag)
        with urllib.request.urlopen(sha_url, timeout=30) as response:
            expected = response.read().decode("utf-8").split()[0].lower()
        digest = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=target, suffix=".tar.gz", delete=False) as tmp:
            with _open_download(url) as response:
                total = int(response.headers.get("Content-Length") or 0)
                left, need = space.free(target), space.engine_need(total, _plain_dir(live))
                if left is not None and left < need:
                    raise _NoSpace("Not enough free space for the Internal engine: it needs about {} "
                                   "while installing, and {} is free.".format(_size(need), _size(left)))
                done = 0
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    digest.update(chunk)
                    _touch_lock(lock)  # alive: never taken for a stale lock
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
        _remove_tree(staging)
        os.makedirs(staging)
        with tarfile.open(tmp.name) as archive:
            import posixpath

            members = archive.getmembers()
            regular = {posixpath.normpath(member.name) for member in members if member.isfile()}
            for member in members:
                # Also the Windows forms (C:, \\, \): Kodi's Python can predate tarfile's filters.
                if _unsafe_name(member.name) or (member.issym() and ("\\" in member.linkname
                                                                     or ":" in member.linkname)):
                    raise RuntimeError("unsafe archive")
                if member.issym():
                    # Engines up to v26: PyInstaller's library alias _internal/lib.so ->
                    # pkg.libs/lib.so is left out (profile backups). Any other link is refused.
                    name = posixpath.normpath(member.name)
                    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), member.linkname))
                    if member.linkname.startswith("/") or not resolved.startswith("xray-engine/"):
                        raise RuntimeError("unsafe archive (a link points outside the engine)")
                    if (posixpath.dirname(name) != "xray-engine/_internal" or resolved not in regular
                            or not _library_alias(name, member.linkname)):
                        raise RuntimeError("unsafe archive (a link that is not a library alias)")
                    continue
                if member.islnk() or not (member.isfile() or member.isdir()):
                    raise RuntimeError("unsafe archive (hard links or special files)")
            members = [member for member in members if not member.issym()]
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
            raise RuntimeError("the archive has no usable Internal engine for this device")
        if _not_plain(new):
            raise RuntimeError("unsafe archive (links or special files)")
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
        # Written beside it and renamed: a linked version.txt is replaced, never written through.
        with tempfile.NamedTemporaryFile("w", dir=target, prefix=".plain-", suffix=".txt", delete=False,
                                         encoding="utf-8") as handle:
            handle.write(tag)
        os.replace(handle.name, os.path.join(target, "version.txt"))
        if ended:
            _ask_restart()
        if current and current != tag:
            # owner, 2026-12-12: say from which build to which
            return "installed", "Internal engine updated: {} \u2192 {}.".format(current, tag)
        return "installed", "Internal engine {} installed.".format(tag)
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
        _remove_tree(staging)
        try:
            if tmp is not None:
                os.unlink(tmp.name)
        except Exception:
            pass
