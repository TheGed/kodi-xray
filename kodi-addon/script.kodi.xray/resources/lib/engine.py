"""Internal recognition engine: the add-on starts xray-engine on this device.

The engine is a self-contained folder (Python, OpenCV and the face models)
built from infra/engine. It listens on 127.0.0.1 only and gets a random API
token at every start. Android does not allow apps to run downloaded
programs, so there the add-on needs an external server.
"""
import json
import os
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.request

import xbmc
import xbmcvfs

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


def default_engine_path():
    name = "xray-engine.exe" if platform_key() == "windows" else "xray-engine"
    return os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine", "xray-engine", name)


class Engine:
    def __init__(self):
        self.process = None
        self.token = secrets.token_urlsafe(32)
        self.port = 8789
        self.error = None
        self._lock = threading.Lock()

    @property
    def url(self):
        return "http://127.0.0.1:{}".format(self.port)

    def start(self, path, port, tmdb_token):
        """Start (or restart with new settings) the engine; returns an error text or None."""
        with self._lock:
            self.stop()
            self.port = port
            if not internal_supported():
                self.error = "The internal engine isn't available on this platform; use an external server."
                return self.error
            path = path or default_engine_path()
            if not os.path.isfile(path):
                self.error = "X-Ray engine not found: {}".format(path)
                return self.error
            if os.name == "posix" and not os.access(path, os.X_OK):
                try:
                    os.chmod(path, 0o755)
                except OSError:
                    pass
            data_dir = os.path.join(xbmcvfs.translatePath(ADDON_DATA), "engine-data")
            env = dict(os.environ, XRAY_API_TOKEN=self.token)
            env.pop("XRAY_TMDB_TOKEN", None)
            if tmdb_token:
                env["XRAY_TMDB_TOKEN"] = tmdb_token
            args = [path, "--data-dir", data_dir, "--port", str(port), "--parent-pid", str(os.getpid())]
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
            self.error = None
            return None

    def wait_ready(self, timeout=40.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process is None or self.process.poll() is not None:
                return False
            try:
                with urllib.request.urlopen(self.url + "/api/v1/health", timeout=2) as response:
                    if json.loads(response.read().decode("utf-8")).get("status"):
                        return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def running(self):
        return self.process is not None and self.process.poll() is None

    def stop(self):
        if self.process is None:
            return
        # Kodi kills a service that takes 5 s to stop, which would leave the panel's
        # input dialog orphaned and freeze the GUI: never wait long here.
        try:
            self.process.terminate()
            self.process.wait(timeout=1.5)
        except Exception:
            try:
                self.process.kill()
            except Exception:
                pass
        self.process = None


RELEASES_API = "https://api.github.com/repos/TheGed/kodi-xray/releases?per_page=20"


def engine_asset():
    """Release file name for this device, or None when no build exists yet."""
    import platform

    machine = platform.machine().lower()
    if platform_key() == "linux" and machine in ("x86_64", "amd64"):
        return "xray-engine-linux-x86_64.tar.gz"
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
    for release in releases:
        if release.get("draft") or not str(release.get("tag_name", "")).startswith("engine-"):
            continue
        urls = {item["name"]: item["browser_download_url"] for item in release.get("assets", [])}
        if asset in urls and asset + ".sha256" in urls:
            return release["tag_name"], urls[asset], urls[asset + ".sha256"]
    return None


def download_engine(progress=None, force=False):
    """Install or update the engine. Returns (state, message): state is "installed", "current" or "error".

    The new build is unpacked next to the old one and swapped in at the end,
    so there is never a moment without an engine (the old one keeps running
    until the service restarts it).
    """
    import hashlib
    import shutil
    import tarfile
    import tempfile

    asset = engine_asset()
    if not asset:
        return "error", "No engine build for this device yet. Use an X-Ray server on your home network."
    target = engine_dir()
    os.makedirs(target, exist_ok=True)
    tmp = None
    staging = os.path.join(target, ".staging")
    try:
        found = latest_release(asset)
        if not found:
            return "error", "No engine has been published for this device yet. Use an X-Ray server, or try again later."
        tag, url, sha_url = found
        current = installed_version()
        if current == tag and not force and os.path.isfile(default_engine_path()):
            return "current", "The face engine is up to date ({}).".format(tag)
        with urllib.request.urlopen(sha_url, timeout=30) as response:
            expected = response.read().decode("utf-8").split()[0].lower()
        digest = hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=target, suffix=".tar.gz", delete=False) as tmp:
            with urllib.request.urlopen(url, timeout=60) as response:
                total = int(response.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    tmp.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if progress and total and progress(done * 100 // total):
                        raise RuntimeError("cancelled")
        if digest.hexdigest() != expected:
            raise RuntimeError("checksum mismatch")
        shutil.rmtree(staging, ignore_errors=True)
        os.makedirs(staging)
        with tarfile.open(tmp.name) as archive:
            for member in archive.getmembers():
                if member.name.startswith(("/", "..")) or ".." in member.name.split("/"):
                    raise RuntimeError("unsafe archive")
            archive.extractall(staging)
        live, old = os.path.join(target, "xray-engine"), os.path.join(target, ".old")
        shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(live):
            os.rename(live, old)
        os.rename(os.path.join(staging, "xray-engine"), live)
        shutil.rmtree(old, ignore_errors=True)
        with open(os.path.join(target, "version.txt"), "w", encoding="utf-8") as handle:
            handle.write(tag)
        return "installed", "Face engine {} installed.".format(tag)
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
