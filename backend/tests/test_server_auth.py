import json
import os
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor

import pytest

from xray import cli, server_auth
from xray.server_auth import AdminPasswordError, AdminPasswordStore


OLD = "synthetic-before-reset"
NEW = "synthetic-after-reset-🔑"


def test_reset_persists_and_invalidates_admin_sessions_only(tmp_path):
    linked_device = tmp_path / "device-links.json"
    linked_device.write_bytes(b"fixture link data")
    tmdb = tmp_path / "tmdb-settings.json"
    tmdb.write_bytes(b"fixture metadata settings")
    database = tmp_path / "xray.db"
    database.write_bytes(b"fixture application data")
    store = AdminPasswordStore(tmp_path)
    old_generation = store.create_initial_password(OLD)
    assert store.authenticate(OLD) == old_generation
    assert store.is_current_session(old_generation)

    new_generation = AdminPasswordStore(tmp_path).reset_password(NEW)
    reopened = AdminPasswordStore(tmp_path)

    assert reopened.authenticate(OLD) is None
    assert reopened.authenticate(NEW) == new_generation
    assert reopened.is_current_session(new_generation)
    assert not reopened.is_current_session(old_generation)
    assert linked_device.read_bytes() == b"fixture link data"
    assert tmdb.read_bytes() == b"fixture metadata settings"
    assert database.read_bytes() == b"fixture application data"

    path = tmp_path / "server-admin.json"
    stored = path.read_text(encoding="utf-8")
    assert OLD not in stored and NEW not in stored
    record = json.loads(stored)
    assert record["algorithm"] == "pbkdf2-sha256"
    assert record["iterations"] == 600_000
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_initial_creation_can_only_succeed_once(tmp_path):
    store = AdminPasswordStore(tmp_path)
    assert not store.is_initialized()
    with pytest.raises(AdminPasswordError, match="before using"):
        store.reset_password(NEW)
    assert not list(tmp_path.iterdir())

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = {
            password: pool.submit(store.create_initial_password, password) for password in (OLD, NEW)
        }
    winners = [password for password, attempt in attempts.items() if attempt.exception() is None]
    assert len(winners) == 1
    winner = winners[0]
    assert store.authenticate(winner) == attempts[winner].result()
    loser = NEW if winner == OLD else OLD
    assert isinstance(attempts[loser].exception(), AdminPasswordError)
    assert store.authenticate(loser) is None
    assert sorted(path.name for path in tmp_path.iterdir()) == ["server-admin.json"]


def test_failed_replace_leaves_current_password_and_session(monkeypatch, tmp_path):
    store = AdminPasswordStore(tmp_path)
    session = store.create_initial_password(OLD)

    def fail_replace(source, destination):
        raise OSError("synthetic write failure")

    monkeypatch.setattr(server_auth.os, "replace", fail_replace)
    with pytest.raises(OSError):
        store.reset_password(NEW)

    assert store.authenticate(OLD) == session
    assert store.is_current_session(session)
    assert not list(tmp_path.glob(".server-admin-*"))


def test_invalid_credential_cannot_be_reset(tmp_path):
    path = tmp_path / "server-admin.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o600)
    store = AdminPasswordStore(tmp_path)

    with pytest.raises(AdminPasswordError, match="invalid"):
        store.reset_password(NEW)
    assert path.read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(os.name != "posix", reason="Docker POSIX file permissions")
def test_insecure_credential_permissions_are_rejected(tmp_path):
    store = AdminPasswordStore(tmp_path)
    store.create_initial_password(OLD)
    path = tmp_path / "server-admin.json"
    path.chmod(0o644)

    with pytest.raises(AdminPasswordError, match="unsafe"):
        store.reset_password(NEW)


def _run_reset(monkeypatch, tmp_path, *args, tty=True):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: tty)
    monkeypatch.setattr(sys, "argv", ["xrayctl", "reset-password", *args])
    monkeypatch.setattr(cli, "AdminPasswordStore", lambda: AdminPasswordStore(tmp_path))

    def unexpected_settings():
        raise AssertionError("reset must run independently of the existing server configuration")

    monkeypatch.setattr(cli, "load_settings", unexpected_settings)
    with pytest.raises(SystemExit) as result:
        cli.main()
    return result.value.code


def test_cli_prompts_twice_and_runs_without_server_configuration(monkeypatch, capsys, tmp_path):
    store = AdminPasswordStore(tmp_path)
    store.create_initial_password(OLD)
    prompts = []

    def prompt(message):
        prompts.append(message)
        return NEW

    monkeypatch.setattr(cli.getpass, "getpass", prompt)

    assert _run_reset(monkeypatch, tmp_path) == 0
    output = capsys.readouterr()
    assert NEW not in output.out + output.err
    assert len(prompts) == 2 and "Confirm" in prompts[1]
    assert store.authenticate(NEW) is not None


@pytest.mark.parametrize("mode", ["non_tty", "not_setup", "argument"])
def test_cli_rejects_unsupported_modes_before_prompting(monkeypatch, capsys, tmp_path, mode):
    def unexpected_prompt(message):
        raise AssertionError("reset must refuse before asking for a password")

    monkeypatch.setattr(cli.getpass, "getpass", unexpected_prompt)
    args = [NEW] if mode == "argument" else []

    assert _run_reset(monkeypatch, tmp_path, *args, tty=mode != "non_tty") != 0
    output = capsys.readouterr()
    assert NEW not in output.out + output.err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["mismatch", "empty", "interrupt", "eof", "echo_warning"])
def test_cli_failed_input_preserves_password(monkeypatch, capsys, tmp_path, failure):
    store = AdminPasswordStore(tmp_path)
    generation = store.create_initial_password(OLD)
    original = (tmp_path / "server-admin.json").read_bytes()

    def prompt(message):
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "eof":
            raise EOFError
        if failure == "echo_warning":
            warnings.warn("Unsafe input", cli.getpass.GetPassWarning)
            pytest.fail("continued after getpass could not disable echo")
        if failure == "empty":
            return ""
        return OLD if "Confirm" in message else NEW

    monkeypatch.setattr(cli.getpass, "getpass", prompt)

    assert _run_reset(monkeypatch, tmp_path) == 1
    output = capsys.readouterr()
    assert OLD not in output.out + output.err and NEW not in output.out + output.err
    assert (tmp_path / "server-admin.json").read_bytes() == original
    assert store.is_current_session(generation)


def test_device_activity_is_coalesced_and_best_effort(tmp_path):
    grants = server_auth.DeviceGrants(tmp_path)
    key = grants.issue(AdminPasswordStore(tmp_path).create_initial_password(OLD))
    path = tmp_path / "device-activity" / grants._identifier(key)
    grants.note_activity(key, "::ffff:192.0.2.80")
    assert path.read_bytes() == b"192.0.2.80"
    grants.note_activity(key, "192.0.2.91")
    grants.note_activity(key, "not-an-address")
    assert path.read_bytes() == b"192.0.2.91"
    first = path.stat().st_mtime
    os.utime(path, (first - 4, first - 4))
    grants.note_activity(key)
    assert abs(path.stat().st_mtime - (first - 4)) < 0.01
    os.utime(path, (first - 180, first - 180))
    grants.note_activity(key)
    assert path.stat().st_mtime >= first
    path.unlink()
    path.parent.rmdir()
    path.parent.write_text("unavailable")
    grants.note_activity(key)
    assert grants.accepts(key)
    assert path.parent.read_text() == "unavailable"
