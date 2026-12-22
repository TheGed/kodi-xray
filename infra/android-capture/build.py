"""Build the Android VFS helper for Kodi 22 (and in omega/ for Kodi 21). Requires Java and ziglang 0.14.1."""
import argparse
import base64
import hashlib
import http.client
import io
import os
from pathlib import Path
import subprocess
import time
import zipfile
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
KODI = "https://raw.githubusercontent.com/xbmc/xbmc/{}/xbmc/addons/kodi-dev-kit/include/kodi/"
PIERS, OMEGA = "d686683a55", "21.2-Omega"
GOOGLE = "https://dl.google.com/android/repository/"
JARS = {
    "android.jar": "platform-31_r01.zip",
    "d8.jar": "91936d4ee3ccc839f0addd53c9ebf087b1e39251.build-tools_r30.0.3-windows.zip",
}
# Only the portable D8 jar is extracted from the build tools.
PINS = {'android.jar': 'd53c940da56e816deb259c3b43b667b43d82d8615029ee10fa5bff641ef0123d',
 'api/addon-instance/vfs.h': '406a356d0a03683692b1a498bf505bcecf3b986f18c816c95db25ec1b7c50eb3',
 'api/addon_base.h': '078a219edd51d746c2df1d1d7b930d0123a791ae550e84d20606426a11e923ff',
 'api/filesystem.h': 'd547b6051377f0076b909ea383e694d4264db87f8eb16757b3db39699549aa82',
 'd8.jar': '3958eda74eb298337361e974c9b733856eae08795516bf78a0dd16df620e83bc',
 'ecj.jar': '9082211f48782750093f07822d1ae481e8ece250449578f372334da626ccdead',
 'jni.h': '5df9074457c041b372f2c68ff646d6e8600cd673a223885e8df21c44c94ec667',
 'system.h': '409048c56089b8de4e3fd8830795d78188413b40f069d511f4d9989a86f728f4',
 'versions.h': '3073a46edf19341d50794a48a4b0ea1f91b5ab99e679c91aaa006f4ecbbb3ede'}
# Kodi 21: what the helper calls is the same, the version numbers are not.
OMEGA_PINS = {'api/addon-instance/vfs.h': PINS['api/addon-instance/vfs.h'],
 'api/addon_base.h': 'dbdc92e17811682978b876349e7d1d1c8d31ac9b16463a7f9bd86b3c8d1d5412',
 'api/filesystem.h': 'b62b3c45b46b84412e0d938ccc75460876801fda34791b1a6898e1b0145d259b',
 'versions.h': '193cff041aca8fe9cab0cbc14cdf869fae539c9f183c7f00a89c47d6115a2731'}


def fetch(url):
    for wait in (5, 20, 60, 0):  # a site can be away for a moment
        try:
            with urlopen(url, timeout=90) as response:
                return response.read()
        except (OSError, http.client.HTTPException):
            if not wait:
                raise
            time.sleep(wait)


def prepare(tools, pins=PINS, kodi=PIERS):
    for name, expected in pins.items():
        path = tools / name
        if path.exists():
            data = path.read_bytes()
        elif name == "jni.h":
            data = base64.b64decode(fetch("https://android.googlesource.com/platform/libnativehelper/"
                                          "+/refs/tags/android-12.0.0_r1/include_jni/jni.h?format=TEXT"))
        elif name.endswith(".h"):
            key = "c-api/platform/android/system.h" if name == "system.h" else name.replace("api/", "c-api/")
            data = fetch(KODI.format(kodi) + key)
        elif name == "ecj.jar":
            data = fetch("https://repo.maven.apache.org/maven2/org/eclipse/jdt/ecj/3.21.0/ecj-3.21.0.jar")
        else:
            with zipfile.ZipFile(io.BytesIO(fetch(GOOGLE + JARS[name]))) as archive:
                member, = [item for item in archive.namelist() if item.endswith("/" + name)]
                data = archive.read(member)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Unexpected build input: " + name)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)


def run(*args):
    subprocess.run(args, check=True)


def build(out, tools):
    prepare(tools)
    prepare(tools / "omega", OMEGA_PINS, OMEGA)
    zigdir = tools / "ziglang"
    if not zigdir.is_dir():
        import ziglang
        zigdir = Path(ziglang.__file__).parent
    zig = zigdir / ("zig.exe" if os.name == "nt" else "zig")
    if subprocess.check_output([zig, "version"]).strip() != b"0.14.1":
        raise RuntimeError("Install ziglang==0.14.1")
    classes = out / "classes"
    classes.mkdir(parents=True, exist_ok=True)
    android = tools / "android.jar"
    run("java", "-jar", tools / "ecj.jar", "-1.8", "-proc:none", "-bootclasspath", android,
        "-d", classes, ROOT / "Snapshot.java")
    run("java", "-cp", tools / "d8.jar", "com.android.tools.r8.D8", "--min-api", "26",
        "--release", "--lib", android, "--output", out, classes / "kodi/xray/Snapshot.class")
    dex = (out / "classes.dex").read_bytes()
    if not dex.startswith(b"dex\n") or b"Lkodi/xray/Snapshot;" not in dex:
        raise ValueError("Missing capture class")
    (out / "dex.inc").write_text("static const unsigned char dex[] = {" + ",".join(map(str, dex)) + "};\n")

    # Freestanding build. Only type declarations are needed by the SDK headers.
    headers = out / "headers"
    (headers / "sys").mkdir(parents=True, exist_ok=True)
    (headers / "sys/types.h").write_text("typedef __PTRDIFF_TYPE__ ssize_t;\n")
    (headers / "time.h").write_text("typedef long time_t;\n")
    (headers / "string.h").write_text('extern "C" int strcmp(const char*,const char*);\n')
    # The first folder searched wins: Kodi 21's own headers before Kodi 22's.
    for folder, first in [(out, []), (out / "omega", ["-I", tools / "omega"])]:
        folder.mkdir(exist_ok=True)
        for abi, triple in [("android-armv7", "armv7a-linux-androideabi26"), ("android-aarch64", "aarch64-linux-android26")]:
            obj = folder / (abi + ".o")
            lib = folder / ("libxraysnapshot-" + abi + ".so")
            extra = ["-mno-outline-atomics"] if abi == "android-aarch64" else []
            run(zig, "clang", "--target=" + triple, "-std=c++17", "-ffreestanding", "-nostdinc", "-fno-exceptions",
                "-fno-rtti", "-fvisibility=hidden", "-fPIC", *extra, "-O2", "-Wall", "-Werror", "-DBUILD_KODI_ADDON",
                "-DADDON_INSTANCE_VERSION_VFS_USED", "-DADDON_GLOBAL_VERSION_FILESYSTEM_USED", *first, "-I", tools,
                "-I", out, "-I", headers, "-isystem", zigdir / "lib/include", "-c", ROOT / "snapshot.cpp", "-o", obj)
            run(zig, "ld.lld", "-shared", "-s", "-z", "defs", "-z", "noexecstack", "-z", "relro", "-z", "now",
                "-z", "max-page-size=16384", "--soname", lib.name, obj, "-o", lib)
            print(folder.name, abi, lib.stat().st_size, hashlib.sha256(lib.read_bytes()).hexdigest())

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build")
    parser.add_argument("--tools", type=Path, default=ROOT / "build/tools")
    args = parser.parse_args()
    build(args.out.resolve(), args.tools.resolve())
