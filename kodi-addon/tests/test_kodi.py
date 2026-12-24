import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def kodi(monkeypatch):
    monkeypatch.setitem(sys.modules, "xbmc", ModuleType("xbmc"))
    monkeypatch.setitem(sys.modules, "xbmcgui", ModuleType("xbmcgui"))
    monkeypatch.setitem(sys.modules, "xbmcvfs", ModuleType("xbmcvfs"))
    path = Path(__file__).parents[1] / "script.kodi.xray" / "resources" / "lib" / "kodi.py"
    spec = importlib.util.spec_from_file_location("xray_addon_kodi", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.xbmc.getInfoLabel = lambda _name: ""
    module.xbmc.getCondVisibility = lambda _name: False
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
            "file": "nfs://nas/media/Trapped - S02E01.mkv", "type": "episode", "id": 7,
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


POV_URL = "https://store-9.weur.tb-cdn.earth/dl/1/Show.S05E14.mkv?token=secret-token"


def pov_rpc(item):
    def rpc(method, params=None):
        if method == "Player.GetActivePlayers":
            return [{"type": "video", "playerid": 1}]
        if params and params.get("properties") == ["tvshowid"]:
            return {"item": {"tvshowid": -1}}  # not a library item
        if method == "VideoLibrary.GetTVShowDetails":
            raise AssertionError("POV items have no library show")
        return {"item": item}

    return rpc


def test_pov_episode_ids_are_treated_as_show_ids_and_file_is_not_sent(kodi, monkeypatch):
    item = {
        "file": POV_URL, "type": "episode", "showtitle": "Breaking Bad", "season": 5,
        "episode": 14, "uniqueid": {"imdb": "tt0903747", "tmdb": "1396", "tvdb": "81189"},
    }
    monkeypatch.setattr(kodi, "json_rpc", pov_rpc(item))
    media = kodi.current_media(include_file=False)
    assert media["file"] == ""
    assert media["show_unique_ids"] == {"imdb": "tt0903747", "tmdb": "1396", "tvdb": "81189"}
    assert "secret-token" not in repr(media)


def test_pov_movie_keeps_movie_ids(kodi, monkeypatch):
    item = {"file": POV_URL, "type": "movie", "uniqueid": {"imdb": "tt0068646", "tmdb": 238}}
    monkeypatch.setattr(kodi, "json_rpc", pov_rpc(item))
    media = kodi.current_media(include_file=False)
    assert media["unique_ids"] == {"imdb": "tt0068646", "tmdb": "238"}
    assert media["show_unique_ids"] == {}


def test_capture_video_uses_render_capture_at_video_aspect(kodi):
    calls = {}

    class Capture:
        def getAspectRatio(self):
            return 1.853

        def capture(self, width, height):
            calls["size"] = (width, height)

        def getImage(self, _timeout):
            width, height = calls["size"]
            calls["buffer"] = bytearray(width * height * 4)
            return calls["buffer"]

    kodi.xbmc.RenderCapture = Capture
    data, width, height = kodi.capture_video(1280)
    assert data is calls["buffer"]
    assert (width, height) == (1280, 690) and len(data) == 1280 * 690 * 4


def test_capture_video_reports_empty_capture(kodi):
    class Capture:
        def getAspectRatio(self):
            return 0

        def capture(self, width, height):
            pass

        def getImage(self, _timeout):
            return bytearray()

    kodi.xbmc.RenderCapture = Capture
    with pytest.raises(kodi.CaptureError):
        kodi.capture_video()


@pytest.mark.parametrize("label,expected", [("dolbyvision", "dv_tunnel"), ("hdr10", "hdr"), ("", "sdr")])
def test_video_color(kodi, label, expected):
    kodi.xbmc.getInfoLabel = lambda _name: label
    assert kodi.video_color() == expected


@pytest.mark.parametrize("color,expected", [("dv_tunnel", "hdr"), ("hdr", "hdr"), ("sdr", "sdr")])
def test_surface_color_never_sends_dv_tunnel(kodi, color, expected):
    assert kodi.surface_color(color) == expected


@pytest.mark.parametrize("label,expected", [
    ("2.39", 2.39), ("1,33", 1.33), (" 2.40 ", 2.4), ("1.78", None), ("1.77", None), ("1.81", None),
    ("1.85", 1.85), ("", None), ("auto", None), ("0.3", None), ("9.0", None), ("nan", None), ("inf", None),
])
def test_display_aspect_from_kodi_only_when_it_differs_from_16_9(kodi, label, expected):
    kodi.xbmc.getInfoLabel = lambda name: label if name == "Player.Process(videodar)" else ""
    assert kodi.display_aspect() == expected


def test_failed_show_lookup_is_not_cached(kodi, monkeypatch):
    answers = [{}, {"tvshowdetails": {"year": 2015}}]
    calls = []

    def rpc(method, params=None):
        calls.append(method)
        return answers.pop(0)

    monkeypatch.setattr(kodi, "json_rpc", rpc)
    assert kodi.show_details(7) == {}
    assert kodi.show_details(7) == {"year": 2015}
    assert kodi.show_details(7) == {"year": 2015} and len(calls) == 2  # cached once it worked


def test_playing_file_that_just_ended_is_no_media(kodi, monkeypatch):
    def player(*_):
        raise AssertionError("no xbmc.Player() objects: one per call can crash Kodi")

    kodi.xbmc.Player = player
    kodi.xbmc.getInfoLabel = lambda label: ""  # Player.Filenameandpath once playback ended
    monkeypatch.setattr(kodi, "json_rpc", pov_rpc({"type": "movie"}))
    assert kodi.current_media(include_file=True) is None


def test_position_pause_and_stop_go_through_json_rpc(kodi, monkeypatch):
    calls = []

    def rpc(method, params=None):
        calls.append((method, params))
        if method == "Player.GetActivePlayers":
            return [{"type": "video", "playerid": 1}]
        if method == "Player.GetProperties":
            return {"time": {"hours": 1, "minutes": 2, "seconds": 3, "milliseconds": 250}}
        return {}

    kodi.xbmc.Player = lambda *_: (_ for _ in ()).throw(AssertionError("no xbmc.Player()"))
    monkeypatch.setattr(kodi, "json_rpc", rpc)
    assert kodi.playback_position() == 3723.25
    kodi.play_pause(False)
    kodi.play_pause(True)
    kodi.stop_playback()
    assert [c for c in calls if c[0] != "Player.GetActivePlayers"][1:] == [
        ("Player.PlayPause", {"playerid": 1, "play": False}),
        ("Player.PlayPause", {"playerid": 1, "play": True}),
        ("Player.Stop", {"playerid": 1})]


def test_no_script_makes_throwaway_monitor_or_player_objects():
    """A Monitor or Player made and dropped per call can crash Kodi (engine.MONITOR)."""
    import pathlib
    import re

    lib = pathlib.Path(__file__).resolve().parents[1] / "script.kodi.xray" / "resources" / "lib"
    made = {}
    for path in lib.glob("*.py"):
        code = "\n".join(line.split("#")[0] for line in path.read_text(encoding="utf-8").splitlines())
        for match in re.finditer(r"xbmc\.(Monitor|Player)\(\)", code):
            made.setdefault(path.name, []).append(match.group(0))
    assert made == {"engine.py": ["xbmc.Monitor()"]}


def test_cast_thumbnails_with_a_password_or_a_signature_never_leave_kodi(kodi, monkeypatch):
    """Review #5: Kodi's cast thumbnails went to the engine verbatim (and into its database)."""
    from urllib.parse import quote

    def wrapped(url):
        return "image://" + quote(url, safe="") + "/"

    thumbs = {
        "A": wrapped("https://image.tmdb.org/t/p/original/a.jpg"),
        "B": wrapped("smb://me:secret@nas/actors/b.jpg"),
        "C": wrapped("https://cdn.example/c.jpg?X-Amz-Signature=abc"),
        "D": "https://me:secret@cdn.example/d.jpg",
        "E": "/storage/.kodi/userdata/Thumbnails/e.jpg",
    }

    def rpc(method, params=None):
        if method == "Player.GetActivePlayers":
            return [{"type": "video", "playerid": 1}]
        return {"item": {"file": "/m.mkv", "type": "movie", "title": "M",
                         "cast": [{"name": n, "role": "R", "thumbnail": t} for n, t in thumbs.items()]}}

    monkeypatch.setattr(kodi, "json_rpc", rpc)
    cast = kodi.current_media()["cast"]
    assert [(m["name"], m["image_urls"]) for m in cast] == [
        ("A", [thumbs["A"]]), ("B", []), ("C", []), ("D", []), ("E", [])]


def test_missing_playback_time_is_unknown(kodi, monkeypatch):
    monkeypatch.setattr(kodi, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(kodi, "json_rpc", lambda *a: {})
    assert kodi.playback_position() is None


def test_a_stream_is_asked_about_once_until_its_labels_change(kodi, monkeypatch):
    """Each question about a stream takes Kodi 0.65-0.8 s (CB1): an episode asked twice at every press."""
    labels = {"Player.FilenameAndPath": POV_URL, "VideoPlayer.Title": "Ozymandias"}
    kodi.xbmc.getInfoLabel = lambda name: labels.get(name, "")
    item = {"file": POV_URL, "type": "episode", "title": "Ozymandias", "showtitle": "Breaking Bad", "season": 5,
            "episode": 14, "uniqueid": {"tmdb": "1396"}, "cast": []}
    asked = []

    def rpc(method, params=None):
        if method == "Player.GetActivePlayers":
            return [{"type": "video", "playerid": 1}]
        asked.append(params["properties"])
        return {"item": dict(item)}

    monkeypatch.setattr(kodi, "json_rpc", rpc)
    first = kodi.current_media(include_file=False)
    assert first["file"] == "" and kodi.current_media()["file"] == POV_URL
    assert kodi.current_media(include_file=False) == first and len(asked) == 1 and "art" not in asked[0]
    # The add-on tells Kodi the cast later: asked again.
    item["cast"] = [{"name": "Bryan Cranston", "role": "Walter White"}]
    labels["VideoPlayer.CastAndRole"] = "Bryan Cranston as Walter White"
    assert [person["name"] for person in kodi.current_media()["cast"]] == ["Bryan Cranston"] and len(asked) == 2
    # What kind of video it is, told later.
    kodi.xbmc.getCondVisibility = lambda name: name == "VideoPlayer.Content(episodes)"
    kodi.current_media()
    assert len(asked) == 3
    # Another video.
    labels["Player.FilenameAndPath"] = "https://other.example/b.mkv"
    kodi.current_media()
    assert len(asked) == 4
    # The next episode, before the labels say so.
    kodi.forget_item()
    item["title"] = "Granite State"
    assert kodi.current_media()["title"] == "Granite State" and len(asked) == 5
    # A library item is quick and can be edited meanwhile: always asked.
    item.update(id=3, type="movie")
    labels["VideoPlayer.DBID"] = "3"
    kodi.current_media(), kodi.current_media()
    assert len(asked) == 7


@pytest.mark.parametrize("item, expected", [
    ({"type": "movie", "premiered": "2015-10-02", "firstaired": ""}, ("2015-10-02", False)),
    ({"type": "episode", "showtitle": "Silo", "premiered": "2023-05-05", "firstaired": "2026-07-03"}, ("2026-07-03", True)),
    ({"type": "unknown", "showtitle": "Silo", "firstaired": "2026-07-03"}, ("2026-07-03", True)),  # an add-on stream
    ({"type": "movie", "premiered": "2015-01-01"}, None),  # Kodi's date when only the year is known
    ({"type": "episode", "firstaired": "2010-01-01"}, ("2010-01-01", True)),
    ({"type": "movie", "premiered": ""}, None), ({"type": "movie", "premiered": "2015"}, None), ({}, None),
])
def test_release_date_of_the_playing_video(kodi, monkeypatch, item, expected):
    monkeypatch.setattr(kodi, "json_rpc", pov_rpc(item))
    kodi.forget_item()
    assert kodi.release_date() == expected
