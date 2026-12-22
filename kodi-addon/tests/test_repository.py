"""What the Kodi X-Ray Repository offers each Kodi (infra/kodi-repo)."""
import importlib.util
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[2]
HELPER = "vfs.xray.surface"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("repo_build", ROOT / "infra/kodi-repo/build.py")
    repo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(repo)
    native, out = tmp_path_factory.mktemp("native"), tmp_path_factory.mktemp("site")
    for name in ("addon.xml.in", "COPYING"):
        (native / name).write_bytes((repo.NATIVE / name).read_bytes())
    for folder in ("build", "build/omega"):  # the helper itself is built by its own script
        (native / folder).mkdir()
        for abi, machine in zip(repo.ARM, (40, 183)):
            (native / folder / f"libxraysnapshot-{abi}.so").write_bytes(b"\x7fELF".ljust(18, b"\0") + bytes([machine, 0]))
    repo.NATIVE = native
    repo.build(out)
    return out


def offered(site, index, abi):
    """(add-on versions a device takes from this index, the helper the add-on asks for)."""
    found, needs = {}, None
    for addon in ElementTree.parse(site / index).getroot():
        platforms = (addon.findtext(".//platform") or "all").split()
        if not {"all", abi, abi.split("-")[0]} & set(platforms):
            continue
        found[addon.get("id")] = addon.get("version")
        if addon.get("id") == "script.kodi.xray":
            needs = next((item.get("version") for item in addon.iter("import") if item.get("addon") == HELPER), None)
    return found, needs


def index_for(version):
    def key(text):
        return tuple(int(part) for part in text.split("."))
    root = ElementTree.parse(ROOT / "infra/kodi-repo/repository.kodi-xray/addon.xml").getroot()
    hits = [folder.findtext("info").rsplit("/", 1)[-1] for folder in root.iter("dir")
            if key(folder.get("minversion", "0")) <= key(version) <= key(folder.get("maxversion", "99"))]
    assert len(hits) == 1, (version, hits)
    return hits[0]


@pytest.mark.parametrize("version, helper", [
    ("19.5.0", None), ("20.5.0", None), ("20.90.101", None), ("21.0.0", "1.0.1~omega"), ("21.2.0", "1.0.1~omega"),
    ("21.90.800", None), ("21.90.902", "1.0.1"), ("22.0.0", "1.0.1"), ("22.90.0", None)])
@pytest.mark.parametrize("abi", ["android-armv7", "android-aarch64"])
def test_each_kodi_on_android_gets_the_add_on_with_its_own_helper(site, version, helper, abi):
    found, needs = offered(site, index_for(version), abi)
    assert "script.kodi.xray" in found and needs == helper and found.get(HELPER) == helper


@pytest.mark.parametrize("old", ["addons.xml", "portable.xml"])
def test_an_old_repository_on_android_first_updates_itself(site, old):
    """The add-on without the helper has the same version: once installed, the right one never comes."""
    found, _ = offered(site, old, "android-aarch64")
    assert "script.kodi.xray" not in found and "repository.kodi-xray" in found
    assert "script.kodi.xray" in offered(site, old, "linux-x86_64")[0]
