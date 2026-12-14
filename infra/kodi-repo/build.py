"""Build the Kodi repository served by GitHub Pages.

Output layout (Kodi's standard):
  addons.xml, addons.xml.md5, index.html,
  zips/<addon id>/<addon id>-<version>.zip, repository.kodi-xray.zip
"""
import hashlib
import os
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADDONS = [ROOT / "kodi-addon" / "script.kodi.xray", ROOT / "infra" / "kodi-repo" / "repository.kodi-xray"]
SKIP = {"__pycache__", ".pytest_cache"}


def build(out: Path) -> None:
    zips = out / "zips"
    zips.mkdir(parents=True, exist_ok=True)
    entries = []
    for folder in ADDONS:
        xml_text = (folder / "addon.xml").read_text(encoding="utf-8")
        root = ET.fromstring(xml_text)
        addon_id, version = root.get("id"), root.get("version")
        target = zips / addon_id
        target.mkdir(exist_ok=True)
        archive = target / f"{addon_id}-{version}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
            for path in sorted(folder.rglob("*")):
                if path.is_dir() or SKIP & set(path.parts) or path.suffix == ".pyc":
                    continue
                handle.write(path, Path(addon_id) / path.relative_to(folder))
        # Kodi loads art from <datadir>/<id>/<path in addon.xml>, so keep the path.
        for asset in root.iter():
            if asset.tag in ("icon", "fanart") and asset.text and (folder / asset.text.strip()).is_file():
                dest = target / asset.text.strip()
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((folder / asset.text.strip()).read_bytes())
        if addon_id.startswith("repository."):
            (out / f"{addon_id}.zip").write_bytes(archive.read_bytes())
        entries.append(xml_text.split("?>", 1)[-1].strip())
    addons_xml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<addons>\n' + "\n".join(entries) + "\n</addons>\n"
    # Hash exactly what Kodi downloads, including on Windows where text mode adds CRs.
    index = addons_xml.encode("utf-8")
    (out / "addons.xml").write_bytes(index)
    (out / "addons.xml.md5").write_text(hashlib.md5(index).hexdigest(), encoding="utf-8")
    # Kodi reads this page as the source's file list when someone browses it (Install from zip)
    # and keeps that list in its directory cache; until Kodi restarts, CFile::Open refuses any
    # file of the folder missing from it without asking the server. So the files the repository
    # reads right after its install, addons.xml and addons.xml.md5, must be listed here too, or
    # Kodi says "Could not connect to repository" (seen on Windows and Tizen, 2026-12-12).
    files = [out / "addons.xml", out / "addons.xml.md5"] + sorted(out.rglob("*.zip"))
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
