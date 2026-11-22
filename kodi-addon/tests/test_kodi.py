import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def kodi(monkeypatch):
    monkeypatch.setitem(sys.modules, "xbmc", ModuleType("xbmc"))
    monkeypatch.setitem(sys.modules, "xbmcgui", ModuleType("xbmcgui"))
    path = Path(__file__).parents[1] / "script.kodi.xray" / "resources" / "lib" / "kodi.py"
    spec = importlib.util.spec_from_file_location("xray_addon_kodi", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_episode_payload_includes_parent_show_ids_and_premiere_year(kodi, monkeypatch):
    calls = []

    def rpc(method, params=None):
        calls.append((method, params))
        if method == "Player.GetActivePlayers":
            return [{"type": "video", "playerid": 1}]
        if method == "VideoLibrary.GetTVShowDetails":
            assert params["tvshowid"] == 26
            return {"tvshowdetails": {"uniqueid": {"tmdb": "64852", "tvdb": "300754"}, "year": 2015}}
        if params["properties"] == ["tvshowid"]:
            return {"item": {"tvshowid": 26}}
        return {"item": {
            "file": "nfs://nas/media/Trapped - S02E01.mkv", "type": "episode",
            "showtitle": "Trapped", "season": 2, "episode": 1, "year": 2019,
            "uniqueid": {"tmdb": "1151773"},
        }}

    monkeypatch.setattr(kodi, "json_rpc", rpc)
    media = kodi.current_media()
    assert media["year"] == 2015
    assert media["unique_ids"] == {"tmdb": "1151773"}
    assert media["show_unique_ids"] == {"tmdb": "64852", "tvdb": "300754"}
    kodi.current_media()
    assert sum(method == "VideoLibrary.GetTVShowDetails" for method, _params in calls) == 1


def test_movie_payload_does_not_query_tv_library(kodi, monkeypatch):
    def rpc(method, params=None):
        if method == "Player.GetActivePlayers":
            return [{"type": "video", "playerid": 1}]
        assert method == "Player.GetItem"
        return {"item": {"file": "nfs://nas/media/movie.mkv", "type": "movie", "uniqueid": {"tmdb": "123"}}}

    monkeypatch.setattr(kodi, "json_rpc", rpc)
    media = kodi.current_media()
    assert media["unique_ids"] == {"tmdb": "123"}
    assert media["show_unique_ids"] == {}
