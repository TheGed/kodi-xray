import argparse
import os
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from xray import engine


def test_env_file_retires_shared_access_without_overriding_tmdb(tmp_path, monkeypatch):
    env = tmp_path / "server.env"
    env.write_text("﻿XRAY_API_TOKEN=abc\n# comment\nXRAY_TMDB_TOKEN = key \nPATH=nope\nXRAY_EMPTY=\n",
                   encoding="utf-8")
    monkeypatch.delenv("XRAY_API_TOKEN", raising=False)
    monkeypatch.setenv("XRAY_TMDB_TOKEN", "from-environment")
    monkeypatch.delenv("XRAY_EMPTY", raising=False)
    path_before = os.environ.get("PATH")

    engine.load_env_file(env)

    assert "XRAY_API_TOKEN" not in os.environ
    assert os.environ["XRAY_TMDB_TOKEN"] == "from-environment"
    assert os.environ.get("PATH") == path_before
    assert "XRAY_EMPTY" not in os.environ


def test_config_listens_where_asked():
    text = engine.CONFIG.format(listen="0.0.0.0", port=8787, db="d.db", models="m", open_videos=4, video_reads=2)
    assert 'listen: "0.0.0.0", port: 8787' in text
    assert "max_open_videos: 4, max_parallel_video_reads: 2" in text


@pytest.fixture
def fake_listener(monkeypatch):
    listening = Mock()
    listening.fileno.return_value = 7
    listening.share.return_value = b"socket"
    stopping = threading.Event()
    stopping.wait = Mock()
    launch = Mock()
    note = Mock()
    monkeypatch.setattr(engine, "_note", note)
    monkeypatch.setattr(engine.socket, "create_server", Mock(return_value=listening))
    monkeypatch.setattr(engine.signal, "signal", Mock())
    monkeypatch.setattr(engine, "threading", SimpleNamespace(Event=lambda: stopping))
    monkeypatch.setattr(engine.subprocess, "Popen", launch)
    return listening, stopping, launch, note


@pytest.mark.parametrize("failure", ["launch", "share", "write", "flush", "posix-launch"])
def test_listener_retries_failed_wake(monkeypatch, fake_listener, failure):
    listening, stopping, launch, note = fake_listener
    windows = failure != "posix-launch"
    failed = Mock(pid=1)
    failed.poll.return_value = None
    ready = Mock(pid=2, returncode=0)
    ready.poll.return_value = 0
    launch.side_effect = [failed, ready]
    error = OSError("wake failed")
    if failure in ("launch", "posix-launch"):
        launch.side_effect = [error, ready]
    elif failure == "share":
        listening.share.side_effect = [error, b"socket"]
        failed.wait.side_effect = [subprocess.TimeoutExpired("engine", 10), 1]
    else:
        getattr(failed.stdin, failure).side_effect = BrokenPipeError("handoff failed")
        failed.stdin.close.side_effect = BrokenPipeError("close retries flush")

    def check_backoff(seconds):
        assert seconds == 10
        assert not listening.close.called
        if failure in ("share", "write", "flush"):
            failed.stdin.close.assert_called_once_with()
            failed.terminate.assert_called_once_with()
            if failure == "share":
                failed.kill.assert_called_once_with()
                assert failed.wait.call_args_list == [call(timeout=10), call()]
            else:
                failed.wait.assert_called_once_with(timeout=10)

    stopping.wait.side_effect = check_backoff

    def select_requests(*_):
        if launch.call_count == 2:
            stopping.set()
            return [], [], []
        return [listening], [], []

    monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt" if windows else "posix",
                                                       set_inheritable=Mock()))
    monkeypatch.setattr(engine.select, "select", select_requests)

    assert engine.serve_on_demand(argparse.Namespace(listen="fixture", port=0)) == 0
    stopping.wait.assert_called_once_with(10.0)
    assert launch.call_count == 2
    messages = [entry.args[1] for entry in note.call_args_list]
    assert any("engine launch or socket handoff failed" in message for message in messages)
    assert any("engine stopped" in message for message in messages)
    if windows:
        ready.stdin.write.assert_called_once_with(b"\x00\x00\x00\x06socket")
        ready.stdin.flush.assert_called_once_with()
    else:
        assert launch.call_args.kwargs["pass_fds"] == (7,)
    ready.stdin.close.assert_called_once_with()
    ready.terminate.assert_not_called()
    listening.close.assert_called_once_with()


def test_windows_listener_closes_stdin_before_waiting_at_shutdown(monkeypatch, fake_listener):
    listening, stopping, launch, _ = fake_listener
    child = Mock(pid=1)
    child.poll.return_value = None
    child.stdin.flush.side_effect = stopping.set

    def check_shutdown(timeout):
        assert timeout == 10
        assert not listening.close.called
        child.stdin.flush.assert_called_once_with()
        child.stdin.close.assert_called_once_with()

    child.wait.side_effect = check_shutdown
    monkeypatch.setattr(engine, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(engine.select, "select", Mock(return_value=([listening], [], [])))
    launch.return_value = child

    assert engine.serve_on_demand(argparse.Namespace(listen="fixture", port=0)) == 0
    child.wait.assert_called_once_with(timeout=10)
    child.terminate.assert_not_called()
    listening.close.assert_called_once_with()


def test_a_server_falls_asleep_although_a_request_never_ends():
    """A device that lost its power mid-request held the engine up, and nobody was answered."""
    asked = argparse.Namespace(log_file="", inherit_socket="stdin")
    assert 0 < engine.server_options(asked, {})["timeout_graceful_shutdown"] <= 30
    always = argparse.Namespace(log_file="x", inherit_socket="")
    assert engine.server_options(always, {"ssl_keyfile": "k"}) == {
        "log_config": None, "ssl_keyfile": "k", "proxy_headers": False}
