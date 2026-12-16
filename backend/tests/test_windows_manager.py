"""Exercise the real WPF window with simulated server data. No install, UAC or network."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).parents[2]
WINDOWS = ROOT / "infra/engine/windows-server"
MANAGER = WINDOWS / "manager"


def test_installer_exposes_only_manager():
    setup = (WINDOWS / "setup.iss").read_text(encoding="utf-8")
    assert setup.count("CreateShellLink(") == 1
    assert "CreateInputQueryPage" not in setup
    assert "[Icons]" not in setup
    assert "AppMutex=Global\\KodiXRayManager" in setup
    run = setup.split("[Run]")[1].split("[UninstallRun]")[0]
    assert "XRayServer.exe" in run and "powershell" not in run.lower()
    assert "Show-PasswordReset" not in (WINDOWS / "server.ps1").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows WPF")
def test_window_and_hidden_commands(tmp_path):
    framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    exe = tmp_path / "ManagerChecks.exe"
    libs = ["WPF/WindowsBase", "WPF/PresentationCore", "WPF/PresentationFramework",
            "System.Xaml", "System.Web.Extensions"]
    command = [str(framework / "csc.exe"), "/nologo", "/platform:x64", "/codepage:65001",
               "/main:ManagerChecks", "/target:exe", f"/out:{exe}",
               f"/resource:{MANAGER / 'Manager.xaml'},Manager.xaml"]
    command += ["/reference:" + str(framework / (name + ".dll")) for name in libs]
    command += [str(path) for path in MANAGER.glob("*.cs")]
    command.append(str(Path(__file__).with_name("ManagerChecks.cs")))
    subprocess.run(command, check=True, cwd=tmp_path, timeout=45)
    subprocess.run([str(exe)], check=True, cwd=tmp_path, timeout=45)
