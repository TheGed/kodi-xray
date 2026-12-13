"""check_libs.py <engine folder>: every library the engine's binaries need is in the folder
or is part of the operating system, so the engine starts on a machine with nothing else.

Linux: the NEEDED entries (readelf -d) of every ELF file; glibc's own libraries come from
the system. Windows: the DLL imports of every .exe/.dll/.pyd; Windows' own DLLs (System32,
the api-ms-win-* sets) come from the system. Prints the biggest files, then fails on a
missing library."""
import os
import pathlib
import re
import struct
import subprocess
import sys

root = pathlib.Path(sys.argv[1]).resolve()
files = [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]
present = {p.name.lower() for p in root.rglob("*")}
missing = {}

if sys.platform.startswith("linux"):
    SYSTEM = re.compile(r"^(libc|libm|libdl|libpthread|librt|libutil|libresolv|libnsl|libmvec|ld-linux[-\w.]*)\.so")

    def needed(path):
        with open(path, "rb") as handle:
            if handle.read(4) != b"\x7fELF":
                return None
        out = subprocess.run(["readelf", "-d", str(path)], capture_output=True, text=True).stdout
        return re.findall(r"\(NEEDED\)\s+Shared library: \[(.+?)\]", out)

    def is_system(name):
        return bool(SYSTEM.match(name)) or name.startswith("ld-linux")
else:
    system32 = pathlib.Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"

    def needed(path):
        if path.suffix.lower() not in (".exe", ".dll", ".pyd"):
            return None
        data = path.read_bytes()
        if data[:2] != b"MZ":
            return None
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\0\0":
            return None
        count, opt_size = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
        opt = pe + 24
        dirs = opt + (112 if struct.unpack_from("<H", data, opt)[0] == 0x20B else 96)
        rva = struct.unpack_from("<I", data, dirs + 8)[0]
        sections = [struct.unpack_from("<8xIIII", data, opt + opt_size + 40 * i) for i in range(count)]

        def offset(address):
            for size, start, raw_size, raw in sections:
                if start <= address < start + max(size, raw_size):
                    return address - start + raw
            raise ValueError(path)

        names = []
        if rva:
            entry = offset(rva)
            while True:
                name_rva = struct.unpack_from("<I", data, entry + 12)[0]
                if not name_rva:
                    break
                start = offset(name_rva)
                names.append(data[start:data.index(b"\0", start)].decode())
                entry += 20
        return names

    def is_system(name):
        lower = name.lower()
        return lower.startswith(("api-ms-win-", "ext-ms-")) or (system32 / name).exists()

checked = 0
for path in files:
    names = needed(path)
    if names is None:
        continue
    checked += 1
    for name in names:
        if name.lower() not in present and not is_system(name):
            missing.setdefault(name, []).append(str(path.relative_to(root)))

print(f"{checked} binaries checked in {root}")
for path in sorted(files, key=lambda p: p.stat().st_size, reverse=True)[:12]:
    print(f"  {path.stat().st_size / 1e6:7.1f} MB  {path.relative_to(root)}")
total = sum(p.stat().st_size for p in files)
print(f"  {total / 1e6:7.1f} MB in all")
if missing:
    for name, users in sorted(missing.items()):
        print(f"MISSING {name}: needed by {', '.join(users[:3])}")
    sys.exit(1)
print("every needed library is present")
