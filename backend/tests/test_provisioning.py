"""Review #19 and #20: the container scripts fail when a step fails and install every unit they
enable; the source bundle holds only tracked files."""
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

INFRA = Path(__file__).parents[2] / "infra"


def commands(script):
    """The shell text of every `pct exec ... sh -c '...'` in a script."""
    text = (INFRA / "provisioning" / script).read_text(encoding="utf-8").replace("\r\n", "\n")
    return re.findall(r"pct exec \"\$CTID\" -- sh -c '(.*?)'", text, re.S)


@pytest.mark.parametrize("script", ["deploy-container.sh", "update.sh"])
def test_every_container_step_stops_at_its_first_failure(script):
    found = commands(script)
    assert found
    for body in found:
        if ";" in body or "\n" in body or "&&" in body:
            assert body.lstrip().startswith("set -e"), body[:80]
        assert "|| true" not in body, body[:80]


def test_the_firewall_unit_is_installed_before_it_is_enabled():
    body = "\n".join(commands("deploy-container.sh"))
    enabled = set(re.findall(r"(xray-[a-z]+)\.service", body.split("systemctl enable --now xray-")[1].split("\n")[0]))
    enabled.add("xray-firewall")
    assert "for unit in xray-firewall xray-api;" in body
    assert all((INFRA / "systemd" / (unit + ".service")).is_file() for unit in enabled)


@pytest.mark.skipif(not shutil.which("sh") or not shutil.which("git"), reason="needs sh and git")
def test_the_source_bundle_holds_no_git_history_or_local_files(tmp_path):
    out = subprocess.run(["sh", str(INFRA / "packaging" / "build-source.sh")], capture_output=True, text=True,
                         env={**__import__("os").environ, "XRAY_DIST": str(tmp_path)}, timeout=120)
    assert out.returncode == 0, out.stderr
    with tarfile.open(out.stdout.strip().replace("\\", "/")) as bundle:
        names = bundle.getnames()
    root = names[0].split("/")[0]
    assert all(name.split("/")[0] == root for name in names)
    assert not [n for n in names if re.search(r"(^|/)(\.git|\.venv|dist|__pycache__)(/|$)", n)]
    assert f"{root}/backend/src/xray/api/app.py" in names


def test_single_gallery_worker_after_deploy_and_upgrade():
    deploy = "\n".join(commands("deploy-container.sh"))
    upgrade = "\n".join(commands("update.sh"))
    assert "xray-worker" not in deploy
    assert "disable --now xray-worker.service" in upgrade
    assert "restart xray-firewall xray-api xray-worker" not in upgrade
    assert "xray-*.service" not in upgrade
    assert "--on-demand" in (INFRA / "systemd/xray-api.service").read_text(encoding="utf8")
