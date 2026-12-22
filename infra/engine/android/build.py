"""Builds the Internal engine for Android: xray-engine-android-<arm64|armv7>.tar.gz.

    pip install --require-hashes -r infra/engine/android/zig.txt
    python infra/engine/android/build.py --out out [--models <folder>] [arm64|armv7]
    python infra/engine/android/build.py --lock        # newest matching parts into requirements.txt

Needs Python 3.12 (the .pyc files must match the engine's Python) and pip. Works on any system:
nothing is compiled except the 3 KB starter (start.c). CPython is flet-dev/python-build's, the
native packages are Flet's Android wheels (pypi.flet.dev); everything is pinned by sha256.

cryptography, uvloop and httptools are left out: the first is only for the home server's
certificate, the others only make a busy server faster.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import py_compile
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LOCK = HERE / "requirements.txt"
INDEX = "https://pypi.flet.dev"
PYTHON = "https://github.com/flet-dev/python-build/releases/download/20261221/python-android-dart-3.12.16-"
KINDS = {
    "arm64": {"wheel": "arm64_v8a", "python": "arm64-v8a", "target": "aarch64-linux-android26",
              "python_sha": "53a3d75d839f4a8775bbae7d23d9519b8a478b9ee2ae76276f5200eb6d45ba1c"},
    "armv7": {"wheel": "armeabi_v7a", "python": "armeabi-v7a", "target": "armv7a-linux-androideabi26",
              "python_sha": "a94e4379a469f6d9704c77d9b0a5c79d02871011844f38d20c9cfdf281287905"},
}
HF = "https://huggingface.co/opencv/"
MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        HF + "face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        HF + "opencv_zoo/resolve/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
# What the engine asks for (pyproject.toml), without the parts only a server needs.
WANTED = ["av", "fastapi", "httpx", "numpy", "opencv-python-headless", "pydantic", "PyYAML", "uvicorn"]
FLET = {"av", "flet-libcpp-shared", "flet-libffmpeg", "flet-libyaml", "numpy", "opencv-python-headless",
        "pydantic-core", "pyyaml"}  # the only packages taken from Flet's index
# Never imported by the engine.
UNUSED_STDLIB = {"test", "idlelib", "lib2to3", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "venv",
                 "turtle.py"}


def fetch(url: str, sha256: str) -> bytes:
    for wait in (5, 20, 60, 0):  # a site can be away for a moment
        try:
            data = urllib.request.urlopen(url, timeout=90).read()
            break
        except (OSError, http.client.HTTPException):
            if not wait:
                raise
            time.sleep(wait)
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("unexpected download: " + url)
    return data


def pip(kind: str, *args: str) -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                    "--ignore-installed", "--python-version", "3.12", "--implementation", "cp",
                    "--abi", "cp312", "--abi", "abi3", "--abi", "none",
                    "--platform", "android_24_" + KINDS[kind]["wheel"], "--platform", "any",
                    "--only-binary=:all:", "--extra-index-url", INDEX, *args], check=True)


def lock() -> None:
    """The newest parts that fit together, the same versions for both kinds, with their sha256."""
    found: dict[str, dict] = {}
    for kind in KINDS:
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "report.json"
            pip(kind, "--dry-run", "--report", str(report), "--target", folder, *WANTED)
            items = json.loads(report.read_text(encoding="utf-8"))["install"]
        for item in items:
            name = re.sub(r"[-_.]+", "-", item["metadata"]["name"]).lower()
            source = item["download_info"]
            if ("flet.dev" in source["url"]) != (name in FLET):
                raise ValueError(f"{name} comes from an unexpected index: {source['url']}")
            entry = found.setdefault(name, {"version": item["metadata"]["version"], "hashes": []})
            if entry["version"] != item["metadata"]["version"]:
                raise ValueError(f"{name}: different versions for the two kinds")
            digest = source["archive_info"]["hashes"]["sha256"]
            if digest not in entry["hashes"]:
                entry["hashes"].append(digest)
    lines = ["# The Android engine's packages, written by build.py --lock. Native ones: pypi.flet.dev."]
    for name, entry in sorted(found.items()):
        lines.append(" ".join([f"{name}=={entry['version']}"] + [f"--hash=sha256:{h}" for h in entry["hashes"]]))
    LOCK.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(line.split(" ")[0] for line in lines[1:]))


def starter(kind: str, libraries: Path, target: Path) -> None:
    import ziglang

    folder = Path(ziglang.__file__).parent
    zig = str(folder / ("zig.exe" if os.name == "nt" else "zig"))
    if subprocess.check_output([zig, "version"]).strip() != b"0.14.1":
        raise RuntimeError("install ziglang==0.14.1")
    with tempfile.TemporaryDirectory() as name:
        work = Path(name)
        flags = ["--target=" + KINDS[kind]["target"], "-ffreestanding", "-nostdinc", "-fPIC", "-O2", "-Wall", "-Werror",
                 "-fno-stack-protector"] + (["-mno-outline-atomics"] if kind == "arm64" else ["-marm"])
        # libc's names only: on the device the real one is there.
        names = ("__libc_init", "setenv", "strlen", "memcpy")
        (work / "libc.c").write_text("".join(f"void {item}(void) {{}}\n" for item in names))
        for source, output in ((work / "libc.c", "libc.o"), (HERE / "start.c", "start.o")):
            extra = ["-fno-builtin", "-Wno-incompatible-library-redeclaration"]
            subprocess.run([zig, "clang", *flags, *extra, "-c", str(source), "-o", str(work / output)], check=True)
        subprocess.run([zig, "ld.lld", "-shared", "--soname", "libc.so", str(work / "libc.o"),
                        "-o", str(work / "libc.so")], check=True)
        linker = "/system/bin/linker" + ("64" if kind == "arm64" else "")
        subprocess.run([zig, "ld.lld", "-pie", "-s", "-z", "now", "-z", "relro", "-z", "noexecstack",
                        "-z", "max-page-size=16384", "--dynamic-linker", linker, "--allow-shlib-undefined",
                        str(work / "start.o"), "-L" + str(libraries), "-L" + str(work), "-lpython3.12", "-lc",
                        "-o", str(target)], check=True)


def python_files(kind: str, internal: Path) -> None:
    stdlib = internal / "lib" / "python3.12"
    archive = fetch(PYTHON + KINDS[kind]["python"] + ".tar.gz", KINDS[kind]["python_sha"])
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if not member.isfile():
                continue
            data = tar.extractfile(member).read()
            name = Path(member.name).name
            if name != "libpythonbundle.so":
                (internal / "lib" / name).write_bytes(data)
                continue
            with zipfile.ZipFile(io.BytesIO(data)) as bundle:
                for item in bundle.infolist():
                    part, _, rest = item.filename.partition("/")
                    if item.is_dir() or part not in ("stdlib", "modules") or rest.split("/")[0] in UNUSED_STDLIB:
                        continue
                    target = (stdlib if part == "stdlib" else stdlib / "lib-dynload") / rest
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(bundle.read(item))


def packages(kind: str, internal: Path) -> None:
    site = internal / "lib" / "python3.12" / "site-packages"
    pip(kind, "--no-deps", "--no-compile", "--require-hashes", "--target", str(site), "-r", str(LOCK))
    for library in (site / "opt").rglob("*.so*"):  # Flet's shared libraries
        shutil.move(library, internal / "lib" / library.name)
    shutil.copytree(ROOT / "backend/src/xray", site / "xray", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("opt", "bin", "cv2/data", "av/include"):
        shutil.rmtree(site / name, ignore_errors=True)
    for path in list(site.rglob("*")):
        if path.is_dir() and (path.name in ("tests", "f2py", "__pycache__")
                              or path.name == "include" and path.parent.name == "_core"):
            shutil.rmtree(path, ignore_errors=True)
        elif path.is_file() and (path.suffix in (".pyi", ".pyx", ".pxd", ".h", ".a", ".c")
                                 or path.name in ("RECORD", "INSTALLER", "REQUESTED", "direct_url.json")):
            path.unlink()


def compile_all(internal: Path) -> None:
    """Every .py becomes a .pyc in its place: nothing is compiled on the device, and no source is
    checked at each start."""
    for source in internal.rglob("*.py"):
        shown = "/" + source.relative_to(internal).as_posix()
        py_compile.compile(str(source), cfile=str(source) + "c", dfile=shown, doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        source.unlink()


# Public NDK libraries: any app may load them. (The last three: OpenCV's camera reader.)
ANDROID_LIBRARIES = {"libc.so", "libm.so", "libdl.so", "liblog.so", "libz.so",
                     "libandroid.so", "libcamera2ndk.so", "libmediandk.so"}


def needed(path: Path) -> tuple[int, int, list[str]]:
    """An ELF file's machine, the memory page it is made for (at most 16 KB) and the libraries it asks for."""
    data = path.read_bytes()
    wide = data[4] == 2
    machine = struct.unpack_from("<H", data, 18)[0]
    table, size, count = (struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)) if wide else (
        struct.unpack_from("<I", data, 28)[0], *struct.unpack_from("<HH", data, 42))
    loads, dynamic, page = [], None, 1 << 14
    for at in range(table, table + size * count, size):
        kind = struct.unpack_from("<I", data, at)[0]
        offset, address, length = (struct.unpack_from("<QQ8xQ", data, at + 8) if wide
                                   else struct.unpack_from("<II4xI", data, at + 4))
        if kind == 1:
            loads.append((address, offset, length))
            page = min(page, struct.unpack_from("<Q", data, at + 48)[0] if wide else page)
        elif kind == 2:
            dynamic = (offset, length)
    entries = list(struct.iter_unpack("<qQ" if wide else "<iI", data[dynamic[0]:sum(dynamic)]))
    strings = next(value for tag, value in entries if tag == 5)
    strings = next(offset + strings - address for address, offset, length in loads
                   if address <= strings < address + length)
    return machine, page, [data[strings + value:data.index(b"\0", strings + value)].decode()
                           for tag, value in entries if tag == 1]


def check(kind: str, root: Path) -> None:
    """Every library is there or Android's own, and nothing is for another processor or smaller memory pages."""
    present = {path.name for path in (root / "_internal" / "lib").glob("*.so*")}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        with open(path, "rb") as handle:
            if handle.read(4) != b"\x7fELF":
                continue
        machine, page, names = needed(path)
        if machine != {"arm64": 183, "armv7": 40}[kind]:
            raise ValueError(f"{path.name} is for another processor")
        if page < 1 << 14:
            raise ValueError(f"{path.name} does not load on Android with 16 KB pages")
        missing = set(names) - present - ANDROID_LIBRARIES
        if missing:
            raise ValueError(f"{path.name} needs {sorted(missing)}")


def build(kind: str, out: Path, models: Path | None) -> None:
    with tempfile.TemporaryDirectory() as name:
        root = Path(name) / "xray-engine"
        internal = root / "_internal"
        (internal / "lib").mkdir(parents=True)
        python_files(kind, internal)
        packages(kind, internal)
        shutil.copy(HERE / "main.py", internal)
        compile_all(internal)
        (internal / "models").mkdir()
        for model, (url, sha256) in MODELS.items():
            data = (models / model).read_bytes() if models else fetch(url, sha256)
            if hashlib.sha256(data).hexdigest() != sha256:
                raise ValueError("unexpected model: " + model)
            (internal / "models" / model).write_bytes(data)
        starter(kind, internal / "lib", root / "xray-engine")
        check(kind, root)
        shutil.copy(ROOT / "LICENSE", root)
        for path in sorted(root.rglob("*"), reverse=True):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()

        def plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o755 if info.isdir() or info.name == "xray-engine/xray-engine" else 0o644
            return info

        out.mkdir(parents=True, exist_ok=True)
        archive = out / f"xray-engine-android-{kind}.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(root, "xray-engine", filter=plain)
        size = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
        print(f"{archive.name}: {archive.stat().st_size / 2**20:.1f} MB, {size / 2**20:.1f} MB installed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kinds", nargs="*", help="arm64, armv7 (default: both)")
    parser.add_argument("--out", type=Path, default=ROOT / "out")
    parser.add_argument("--models", type=Path, help="folder with the two face models (else downloaded)")
    parser.add_argument("--lock", action="store_true", help="write requirements.txt with the newest parts")
    options = parser.parse_args()
    if options.lock:
        lock()
        sys.exit()
    if sys.version_info[:2] != (3, 12):
        sys.exit("Python 3.12 is needed: the engine's .pyc files must match its Python.")
    for one in options.kinds or list(KINDS):
        build(one, options.out.resolve(), options.models)
