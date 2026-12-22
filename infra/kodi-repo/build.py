"""Build the Kodi repository served by GitHub Pages.

Output layout (Kodi's standard):
  addons.xml, addons.xml.md5, index.html,
  zips/<addon id>/<addon id>-<version>.zip, repository.kodi-xray.zip
"""
import hashlib
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDONS = [ROOT / "kodi-addon" / "script.kodi.xray", ROOT / "infra" / "kodi-repo" / "repository.kodi-xray"]
SKIP = {"__pycache__", ".pytest_cache"}


NATIVE = ROOT / "infra" / "android-capture"
PORTABLE = "linux freebsd windows windowsstore darwin_embedded osx android-i686 android-x86_64"
ARM = ("android-armv7", "android-aarch64")
HELPER = "1.0.1"
# The Kodi versions with a Screen capture helper of their own: index file, the helper's folder, its
# version (Kodi 21's is lower, so a Kodi updated to 22 takes Kodi 22's) and what it asks of Kodi.
KODIS = {
    "piers": {"folder": "", "version": HELPER, "main_min": "2.0.3", "main": "2.0.4", "filesystem": "1.1.11"},
    "omega": {"folder": "omega", "version": HELPER + "~omega", "main_min": "2.0.0", "main": "2.0.2",
              "filesystem": "1.1.8"},
}


def index(out, name, entries):
    root = ET.Element("addons")
    root.extend(entries)
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    (out / name).write_bytes(data)
    (out / (name + ".md5")).write_bytes(hashlib.md5(data).hexdigest().encode("ascii"))


def package(zips, root, files, variant=""):
    addon, version = root.get("id"), root.get("version")
    dest = zips / addon / variant
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / f"{addon}-{version}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        handle.writestr(addon + "/addon.xml", ET.tostring(root, encoding="utf-8", xml_declaration=True))
        for name, path in files.items():
            handle.write(path, addon + "/" + name)
    if variant:
        metadata = root.find("extension[@point='xbmc.addon.metadata']")
        ET.SubElement(metadata, "path").text = archive.relative_to(zips).as_posix()
    for asset in root.iter():
        if asset.tag in ("icon", "fanart") and asset.text in files:
            target = dest / asset.text
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(files[asset.text].read_bytes())
    return archive


def content(folder):
    return {p.relative_to(folder).as_posix(): p for p in sorted(folder.rglob("*"))
            if p.is_file() and not SKIP.intersection(p.parts) and p.suffix != ".pyc" and p.name != "addon.xml"}


def build(out: Path) -> None:
    zips = out / "zips"
    script, repository = ADDONS
    companion = ROOT / "kodi-addon" / "webinterface.xray"
    web = ET.parse(companion / "addon.xml").getroot()
    web_files = content(companion)
    web_files["xray_web_assets.py"] = ROOT / "backend/src/xray/web_assets.py"
    package(zips, web, web_files)
    repo = ET.parse(repository / "addon.xml").getroot()
    archive = package(zips, repo, content(repository))
    (out / f"{repo.get('id')}.zip").write_bytes(archive.read_bytes())
    files = content(script)
    portable = ET.parse(script / "addon.xml").getroot()
    package(zips, portable, files)
    index(out, "other.xml", [portable, web, repo])  # Kodi versions without a helper of their own

    # Old repositories (addons.xml before 1.0.2, portable.xml in 1.0.2) offer an ARM Android device only
    # the new repository: the add-on it would get here has no Screen capture helper, and the package that
    # has one carries the same version, so it would never replace it.
    # Other devices keep their existing package URL and Python entry point.
    portable.find(".//platform").text = PORTABLE
    for name in ("addons.xml", "portable.xml"):
        index(out, name, [portable, web, repo])
    for kodi, needs in KODIS.items():
        android = ET.parse(script / "addon.xml").getroot()
        android.find(".//platform").text = " ".join(ARM)
        suffix = "" if kodi == "piers" else "-" + kodi
        helpers = []
        for abi in ARM:
            template = (NATIVE / "addon.xml.in").read_text(encoding="utf-8")
            helper = ET.fromstring(template.format(abi=abi, **needs))
            library = helper.find("extension").get("library_android")
            binary = NATIVE / "build" / needs["folder"] / library
            header = binary.read_bytes()[:20]
            if header[:4] != b"\x7fELF" or int.from_bytes(header[18:20], "little") != (40 if abi == ARM[0] else 183):
                raise ValueError("Wrong ABI for " + library)
            package(zips, helper, {library: binary, "COPYING": NATIVE / "COPYING"}, abi + suffix)
            helpers.append(helper)
        ET.SubElement(android.find("requires"), "import", addon=helper.get("id"), version=helper.get("version"))
        package(zips, android, files, "android" + suffix)
        index(out, kodi + ".xml", [portable, android, *helpers, web, repo])
    # Kodi reads this page as the source's file list when someone browses it (Install from zip)
    # and keeps that list in its directory cache; until Kodi restarts, CFile::Open refuses any
    # file of the folder missing from it without asking the server. So the files the repository
    # reads right after its install, addons.xml and addons.xml.md5, must be listed here too, or
    # Kodi says "Could not connect to repository" (seen on Windows and Tizen, 2026-12-12).
    files = sorted(out.glob("*.xml*")) + sorted(out.rglob("*.zip"))
    links = "".join(f'<li><a href="{p.relative_to(out).as_posix()}">{p.name}</a></li>' for p in files)
    (out / "index.html").write_text(
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>Kodi X-Ray Repository</title></head><body>"
        "<h1>Kodi X-Ray Repository</h1><p>In Kodi: Settings &gt; File manager &gt; Add source, enter this URL, "
        "then Add-ons &gt; Install from zip file &gt; repository.kodi-xray.zip.</p>"
        f"<ul>{links}</ul></body></html>\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    build(Path(sys.argv[1] if len(sys.argv) > 1 else "site"))
