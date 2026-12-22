"""install_wheels.py: install the slim OpenCV and PyAV wheels pinned in wheels.txt for this
platform (Linux x86_64/aarch64, Windows x64), after checking their sha256. Run it with the
Python that gets the engine, before `pip install .`: pip then keeps these wheels, as their
versions are in pyproject's ranges.

Only the standard library: it runs before anything else is installed."""
import hashlib
import http.client
import pathlib
import platform
import subprocess
import sys
import tempfile
import time
import urllib.request


def fetch(url, timeout):
    for wait in (5, 20, 60, 0):  # a site can be away for a moment (504 on 2026-12-21)
        try:
            return urllib.request.urlopen(url, timeout=timeout).read()
        except (OSError, http.client.HTTPException):
            if not wait:
                raise
            time.sleep(wait)


here = pathlib.Path(__file__).resolve().parent
machine = platform.machine().lower()
if sys.platform.startswith("linux"):
    wanted = {"x86_64": "manylinux_2_28_x86_64", "aarch64": "manylinux_2_28_aarch64", "arm64": "manylinux_2_28_aarch64"}[machine]
elif sys.platform == "win32" and machine in ("amd64", "x86_64"):
    wanted = "win_amd64"
else:
    sys.exit(f"no slim wheels for {sys.platform} {machine}")

release, pins = None, []
for line in (here / "wheels.txt").read_text().splitlines():
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    if line.startswith("RELEASE="):
        release = line.split("=", 1)[1]
        continue
    name, sha256 = line.split()
    if name.endswith(wanted + ".whl"):
        pins.append((name, sha256))
if not release or len(pins) != 2:
    sys.exit(f"wheels.txt must pin one OpenCV and one PyAV wheel for {wanted}")

folder = pathlib.Path(tempfile.mkdtemp())
for name, sha256 in pins:
    url = f"https://github.com/TheGed/kodi-xray/releases/download/{release}/{name}"
    data = fetch(url, 300)
    if hashlib.sha256(data).hexdigest() != sha256:
        sys.exit(f"checksum mismatch: {name}")
    (folder / name).write_bytes(data)
    print(f"{name}: sha256 ok")
subprocess.check_call([sys.executable, "-m", "pip", "install", "--no-deps", "--disable-pip-version-check",
                       *[str(folder / name) for name, _ in pins]])
