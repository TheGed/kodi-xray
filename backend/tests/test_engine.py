import os

from xray import engine


def test_env_file_sets_tokens_without_overriding(tmp_path, monkeypatch):
    env = tmp_path / "server.env"
    env.write_text("﻿XRAY_API_TOKEN=abc\n# comment\nXRAY_TMDB_TOKEN = key \nPATH=nope\nXRAY_EMPTY=\n",
                   encoding="utf-8")
    monkeypatch.delenv("XRAY_API_TOKEN", raising=False)
    monkeypatch.setenv("XRAY_TMDB_TOKEN", "from-environment")
    monkeypatch.delenv("XRAY_EMPTY", raising=False)
    path_before = os.environ.get("PATH")

    engine.load_env_file(env)

    assert os.environ["XRAY_API_TOKEN"] == "abc"
    assert os.environ["XRAY_TMDB_TOKEN"] == "from-environment"
    assert os.environ.get("PATH") == path_before
    assert "XRAY_EMPTY" not in os.environ


def test_config_listens_where_asked():
    text = engine.CONFIG.format(listen="0.0.0.0", port=8787, db="d.db", models="m", open_videos=4, video_reads=2)
    assert 'listen: "0.0.0.0", port: 8787' in text
    assert "max_open_videos: 4, max_parallel_video_reads: 2" in text
