import json
import re
from urllib.parse import unquote, urlsplit

import xbmc
import xbmcgui


PICTURE_SOURCES = {"screen": "Screen capture", "file": "Video file", "auto": "Automatic"}


def picture_source(addon):
    """Keep old profiles and unknown values on Screen capture."""
    source = addon.getSetting("frame_source")
    return source if source in PICTURE_SOURCES else "screen"


def shareable_image(value):
    """A cast thumbnail the engine may have: public HTTPS with no user and no query. A NAS path
    with its password (smb://user:pass@...) or a signed link never leaves this device (review #5)."""
    if not value or not isinstance(value, str):
        return False
    url = value
    if url.startswith("image://"):
        url = unquote(url[8:])
        if url.endswith("/"):
            url = url[:-1]
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
                and parsed.password is None and not parsed.query and not parsed.fragment)
    except ValueError:
        return False

def json_rpc(method, params=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        payload["params"] = params
    try:
        result = json.loads(xbmc.executeJSONRPC(json.dumps(payload)))
        return result.get("result", {})
    except (TypeError, ValueError):
        return {}


def active_video_player_id():
    for player in json_rpc("Player.GetActivePlayers"):
        if player.get("type") == "video":
            return player.get("playerid")
    return None


_SHOW_CACHE = {}


def show_details(tvshowid):
    """The show's ids and year, cached per show; a failed lookup is not cached (asked again next time)."""
    if tvshowid in _SHOW_CACHE:
        return _SHOW_CACHE[tvshowid]
    result = json_rpc(
        "VideoLibrary.GetTVShowDetails",
        {"tvshowid": tvshowid, "properties": ["uniqueid", "year"]},
    )
    details = result.get("tvshowdetails") if isinstance(result, dict) else None
    if not details:
        return {}
    if len(_SHOW_CACHE) >= 32:
        _SHOW_CACHE.clear()
    _SHOW_CACHE[tvshowid] = details
    return details


# Kodi's own labels answer at once and change with whatever the playing item is told later.
ITEM_LABELS = ("Player.FilenameAndPath", "VideoPlayer.DBID", "VideoPlayer.Title", "VideoPlayer.TVShowTitle",
               "VideoPlayer.Season", "VideoPlayer.Episode", "VideoPlayer.Year", "VideoPlayer.IMDBNumber",
               "VideoPlayer.UniqueID(imdb)", "VideoPlayer.UniqueID(tmdb)", "VideoPlayer.UniqueID(tvdb)", "VideoPlayer.UniqueID(tvmaze)",
               "VideoPlayer.CastAndRole", "VideoPlayer.Director", "VideoPlayer.Writer")
_STREAM = [(None, None)]  # the labels, and what Kodi said of the item then


def _item_labels():
    return tuple(xbmc.getInfoLabel(name) for name in ITEM_LABELS) + tuple(
        bool(xbmc.getCondVisibility("VideoPlayer.Content({})".format(kind))) for kind in ("movies", "episodes"))


def playing_item(player_id):
    """What Kodi knows of the playing video. Kodi looks a stream up in its whole library each time it
    is asked: 0.65-0.8 s on CB1 (22 December 2026), whatever is asked for, and 12 ms for a library
    item. So a stream is asked about once, and again only when one of its labels has changed."""
    labels = _item_labels()
    known, item = _STREAM[0]
    if labels[0] and labels == known:
        return item
    item = json_rpc("Player.GetItem", {"playerid": player_id, "properties": [
        "file", "title", "year", "showtitle", "season", "episode", "uniqueid", "cast", "director", "writer",
        "premiered", "firstaired",
    ]}).get("item", {})
    if item and not item.get("id") and labels == _item_labels():  # not in the library, unchanged meanwhile
        _STREAM[0] = labels, item
    return item


def release_date():
    """(the playing video's release date as Kodi has it, whether it is an episode), or None."""
    player_id = active_video_player_id()
    item = playing_item(player_id) if player_id is not None else {}
    episode = item.get("type") == "episode" or bool(item.get("showtitle"))
    date = str(item.get("firstaired" if episode else "premiered") or "")[:10]
    if len(date) < 10 or (not episode and date.endswith("-01-01")):  # 1 January: only the year is known
        return None
    return date, episode


def forget_item():
    """A playback ended. The next video can start before Kodi's labels follow it."""
    _STREAM[0] = None, None


def current_media(include_file=True):
    """Describe the playing item for the backend.

    In screenshot mode (``include_file=False``) the file is never sent: for
    add-on streams it can be a URL carrying an account token.
    """
    player_id = active_video_player_id()
    if player_id is None:
        return None
    item = playing_item(player_id)
    file_path = ""
    if include_file:
        file_path = item.get("file")
        if not file_path:
            file_path = xbmc.getInfoLabel("Player.Filenameandpath")
        if not file_path:
            return None
    item_type = item.get("type")
    media_type = "episode" if item_type == "episode" else "movie" if item_type == "movie" else "video"
    show = {}
    if item_type == "episode" and item.get("id"):
        # tvshowid is not a movie field, so request it only after discovering
        # that the active item is an episode.
        episode_item = json_rpc(
            "Player.GetItem", {"playerid": player_id, "properties": ["tvshowid"]}
        ).get("item", {})
        tvshowid = episode_item.get("tvshowid")
        if isinstance(tvshowid, int) and tvshowid >= 0:
            show = show_details(tvshowid)
    cast = []
    for member in item.get("cast", [])[:50]:
        images = [member["thumbnail"]] if shareable_image(member.get("thumbnail")) else []
        cast.append(
            {
                "name": member.get("name") or member.get("label") or "Unknown",
                "roles": [member.get("role")] if member.get("role") else [],
                "image_urls": images,
            }
        )
    season = item.get("season")
    episode = item.get("episode")
    unique_ids = {k: str(v) for k, v in (item.get("uniqueid") or {}).items() if v}
    show_unique_ids = {k: str(v) for k, v in (show.get("uniqueid") or {}).items() if v}
    if item_type == "episode" and not show_unique_ids and unique_ids:
        # Not a library episode (no tvshowid). Add-ons such as POV tag episodes
        # with the show's ids (POV: imdb/tmdb/tvdb of the series), so treat them
        # as show ids; the backend then asks TMDb for that episode's credits.
        show_unique_ids = dict(unique_ids)
    return {
        "file": file_path,
        "media_type": media_type,
        "title": item.get("title") or item.get("label"),
        "year": show.get("year") or item.get("year") or None,
        "show": item.get("showtitle") or None,
        "season": season if isinstance(season, int) and season >= 0 else None,
        "episode": episode if isinstance(episode, int) and episode >= 0 else None,
        "unique_ids": unique_ids,
        "show_unique_ids": show_unique_ids,
        "cast": cast,
        "director": [name for name in (item.get("director") or []) if name][:10],
        "writer": [name for name in (item.get("writer") or []) if name][:10],
    }


# No xbmc.Player() objects: one made per call can crash Kodi (see engine.MONITOR).
def playback_position():
    """Seconds or None. A failed time lookup must never select frame zero."""
    player_id = active_video_player_id()
    if player_id is None:
        return None
    try:
        time_ = json_rpc("Player.GetProperties", {"playerid": player_id, "properties": ["time"]})["time"]
        return max(0.0, time_["hours"] * 3600 + time_["minutes"] * 60 + time_["seconds"]
                   + time_["milliseconds"] / 1000.0)
    except (KeyError, TypeError, ValueError, RuntimeError):
        return None


def play_pause(play):
    """Resume (True) or pause (False) the video; nothing when no video plays."""
    player_id = active_video_player_id()
    if player_id is not None:
        json_rpc("Player.PlayPause", {"playerid": player_id, "play": bool(play)})


def stop_playback():
    player_id = active_video_player_id()
    if player_id is not None:
        json_rpc("Player.Stop", {"playerid": player_id})


def view_mode():
    if active_video_player_id() is None:
        return {}
    result = json_rpc("Player.GetViewMode")
    return result if isinstance(result, dict) else {}


def platform_name():
    for condition, name in (
        ("System.Platform.Android", "android"),
        ("System.Platform.Linux", "linux"),
        ("System.Platform.Windows", "windows"),
        ("System.Platform.OSX", "macos"),
    ):
        if xbmc.getCondVisibility(condition):
            return name
    return "unknown"


def kodi_version():
    value = xbmc.getInfoLabel("System.BuildVersion")
    match = re.match(r"([0-9]+(?:\.[0-9]+)*)", value or "")
    return match.group(1) if match else value


def gui_size(window=None):
    """The coordinate space controls are placed in: the given window's (the panel's dialog),
    else the fullscreen video window's, else the screen's."""
    try:
        window = xbmcgui.Window(12005) if window is None else window
        width, height = int(window.getWidth()), int(window.getHeight())
        if width > 0 and height > 0:
            return width, height
    except (AttributeError, RuntimeError, TypeError):
        pass
    try:
        return int(xbmcgui.getScreenWidth()), int(xbmcgui.getScreenHeight())
    except (AttributeError, TypeError):
        return 1920, 1080


class CaptureError(RuntimeError):
    pass


def android_surface_video():
    """True on Android while Kodi plays through MediaCodec (Surface), its default there: the
    picture goes straight to the display hardware and RenderCapture gets nothing (issue #1)."""
    if not xbmc.getCondVisibility("System.Platform.Android"):
        return False
    for setting in ("videoplayer.usemediacodec", "videoplayer.usemediacodecsurface"):
        if json_rpc("Settings.GetSettingValue", {"setting": setting}).get("value") is not True:
            return False
    return True


def capture_video(width=1920):
    """Grab the current video frame (no GUI/OSD) with xbmc.RenderCapture.

    Returns (BGRA buffer, width, height). The controller encodes the buffer
    once. Dolby Vision frames arrive before DV processing; the
    backend reads their luma from the green channel.
    """
    capture = xbmc.RenderCapture()
    aspect = capture.getAspectRatio() or (16 / 9.0)
    height = max(16, int(round(width / aspect)) // 2 * 2)
    capture.capture(width, height)
    data = capture.getImage(2000)
    if not data or len(data) != width * height * 4:
        raise CaptureError("video frame capture failed")
    return data, width, height


# Colour mode for a Surface (PixelCopy) frame, by the mode video_color() gives. That frame is not a
# Dolby Vision tunnel frame: on the saved Sony DV8.1 Surface frame dv_tunnel and sdr each gave a
# false Possible, hdr none (phase 4 colour replay). HDR10 stays "hdr".
SURFACE_COLOR = {"dv_tunnel": "hdr"}


def surface_color(color):
    return SURFACE_COLOR.get(color, color)


SURFACE_ASPECT = 1920 / 1080.0


def display_aspect():
    """Engine 28: the video's display aspect from Kodi ("2.39", "1,78"), for a Surface frame.
    The Surface helper's PixelCopy frame is always 1920x1080, the picture stretched to fill it
    (phase 4, Sony): the engine draws it back to this aspect before detecting. None when Kodi
    gives no sane value or it is 16:9 within 2% (nothing to undo)."""
    label = (xbmc.getInfoLabel("Player.Process(videodar)") or "").strip().replace(",", ".")
    try:
        aspect = float(label)
    except ValueError:
        return None
    if not 0.5 <= aspect <= 4.0 or abs(aspect / SURFACE_ASPECT - 1.0) <= 0.02:
        return None
    return round(aspect, 4)


def video_color():
    hdr = (xbmc.getInfoLabel("VideoPlayer.HdrType") or "").lower()
    if "dolby" in hdr:
        return "dv_tunnel"
    if hdr and hdr != "sdr":
        return "hdr"
    return "sdr"
