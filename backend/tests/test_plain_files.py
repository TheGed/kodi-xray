"""Owner 2026-12-16 (profile backups): the engine build ships plain files and folders only."""
import importlib.util
import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "infra" / "engine" / "plain_files.py"
spec = importlib.util.spec_from_file_location("plain_files", SCRIPT)
plain_files = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plain_files)

needs_symlinks = pytest.mark.skipif(os.name == "nt", reason="symlinks need admin rights on Windows")


def archive(path, links=()):
    with tarfile.open(path, "w:gz") as tar:
        for name in ("xray-engine/xray-engine", "xray-engine/_internal/av.libs/libavcodec.so"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tar.addfile(info, io.BytesIO(b"bin"))
        for kind, name, target in links:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, target
            tar.addfile(info)
    return path


def run(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True)


def test_plain_archive_passes(tmp_path):
    result = run("--archive", str(archive(tmp_path / "ok.tar.gz")))
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_archive_with_any_link_fails(tmp_path, kind):
    path = archive(tmp_path / "bad.tar.gz", [(kind, "xray-engine/_internal/libavcodec.so",
                                              "av.libs/libavcodec.so")])
    result = run("--archive", str(path))
    assert result.returncode == 1
    assert "xray-engine/_internal/libavcodec.so" in result.stdout


@pytest.mark.parametrize("name,target,alias", [
    ("xray-engine/_internal/libavcodec.so", "av.libs/libavcodec.so", True),
    ("_internal/libscipy_openblas64_.so", "numpy.libs/libscipy_openblas64_.so", True),
    ("xray-engine/_internal/libavcodec.so", "av.libs/other.so", False),
    ("xray-engine/_internal/libavcodec.so", "av/libavcodec.so", False),
    ("xray-engine/_internal/av/libavcodec.so", "av.libs/libavcodec.so", False),
    ("xray-engine/_internal/libavcodec.so", "../av.libs/libavcodec.so", False),
    ("xray-engine/_internal/libavcodec.so", ".libs/libavcodec.so", False),
])
def test_library_alias_shape(name, target, alias):
    assert plain_files.library_alias(name, target) is alias


@needs_symlinks
def test_fix_removes_library_aliases_and_keeps_the_libraries(tmp_path):
    root = tmp_path / "xray-engine"
    libs = root / "_internal" / "av.libs"
    libs.mkdir(parents=True)
    (libs / "libavcodec.so").write_bytes(b"lib")
    (root / "xray-engine").write_bytes(b"bin")
    os.symlink("av.libs/libavcodec.so", str(root / "_internal" / "libavcodec.so"))
    assert plain_files.fix(str(root)) == []
    assert (libs / "libavcodec.so").read_bytes() == b"lib"
    assert not os.path.lexists(str(root / "_internal" / "libavcodec.so"))


@needs_symlinks
def test_fix_fails_on_anything_else(tmp_path):
    root = tmp_path / "xray-engine"
    (root / "_internal").mkdir(parents=True)
    (root / "xray-engine").write_bytes(b"bin")
    os.symlink("/etc/hostname", str(root / "_internal" / "libx.so"))
    assert plain_files.fix(str(root)) == [str(root / "_internal" / "libx.so")]
    assert os.path.islink(str(root / "_internal" / "libx.so"))  # reported, never removed


@needs_symlinks
def test_fix_reports_a_dangling_alias_without_failing(tmp_path):
    root = tmp_path / "xray-engine"
    (root / "_internal" / "av.libs").mkdir(parents=True)
    os.symlink("av.libs/libavcodec.so", str(root / "_internal" / "libavcodec.so"))
    assert plain_files.fix(str(root)) == [str(root / "_internal" / "libavcodec.so")]


@pytest.mark.parametrize("name", ["/xray-engine/x", "xray-engine/../x", "other/x", "xray-engine\\x", "C:x"])
def test_archive_names_the_add_on_refuses_fail_the_build(tmp_path, name):
    path = tmp_path / "names.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo(name)
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    assert run("--archive", str(path)).returncode == 1


def test_empty_archive_fails(tmp_path):
    path = tmp_path / "empty.tar.gz"
    tarfile.open(path, "w:gz").close()
    assert run("--archive", str(path)).returncode == 1


class FakeStat:
    def __init__(self, mode, nlink=1, attributes=0, tag=0):
        self.st_mode, self.st_nlink = mode, nlink
        self.st_file_attributes, self.st_reparse_tag = attributes, tag


@pytest.mark.parametrize("info,plain", [
    (FakeStat(0o100644, attributes=0x400, tag=0x80000017), True),   # WOF compressed
    (FakeStat(0o100644, nlink=0), True),                             # Windows could not tell
    (FakeStat(0o040755, attributes=0x400, tag=0xA0000003), False),  # junction
    (FakeStat(0o100644, attributes=0x400, tag=0xA000000C), False),  # symlink
])
def test_only_real_links_fail_the_build(tmp_path, monkeypatch, info, plain):
    path = tmp_path / "probe"
    path.write_text("x")
    real = os.lstat
    monkeypatch.setattr(plain_files.os, "lstat", lambda p: info if str(p) == str(path) else real(p))
    assert plain_files.problems(str(path)) == ([] if plain else [str(path)])


def test_hard_link_is_reported(tmp_path):
    root = tmp_path / "xray-engine"
    root.mkdir()
    (root / "a").write_bytes(b"x")
    os.link(str(root / "a"), str(tmp_path / "b"))
    assert plain_files.problems(str(root)) == [str(root / "a")]


def test_engine_build_runs_the_checks():
    root = Path(__file__).parents[2] / "infra" / "engine"
    docker = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "plain_files.py --fix dist/xray-engine" in docker
    assert "plain_files.py --archive /xray-engine-linux-" in docker
    windows = (root / "build-windows.ps1").read_text(encoding="utf-8")
    assert "plain_files.py\" --fix" in windows and "plain_files.py\" --archive" in windows
    workflow = (Path(__file__).parents[2] / ".github" / "workflows" / "engine.yml").read_text(encoding="utf-8")
    assert workflow.count("plain_files.py --archive") == 2
