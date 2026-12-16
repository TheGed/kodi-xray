"""Read-only Settings details, populated by work Kodi X-Ray already does."""
import math
import os
import statistics
import threading

import xbmc
import xbmcaddon
import xbmcgui

from . import external_engine
from .diagnostic_state import read_state, server_key, write_state
from .engine import default_engine_path
from .kodi import PICTURE_SOURCES, picture_source

CACHE_STATE = "diagnostic-cache.json"
ANALYSIS_STATE = "diagnostic-analysis.json"
HISTORY_SIZE = 5
_history_lock = threading.Lock()


def _scope(addon, mode):
    if mode == "external":
        return server_key(addon.getSetting("backend_url"))
    return server_key(addon.getSetting("engine_path"))


def record_cache(addon, mode, limit, used):
    if type(used) is not int or used < 0:
        return
    record = {"scope": _scope(addon, mode), "limit_mb": limit, "used_mb": used}
    saved = read_state(CACHE_STATE)
    if saved.get(mode) != record:
        saved[mode] = record
        write_state(CACHE_STATE, saved)


def _duration(value):
    if type(value) in (int, float) and 0 <= value <= 24 * 60 * 60 * 1000 and math.isfinite(value):
        return value
    return None


def record_analysis(addon, mode, source, panel_ms, engine_ms, cache_hit):
    """Keep only numeric timings for the last five shown results per picture source."""
    if source not in ("screen", "file") or _duration(panel_ms) is None:
        return
    sample = {"panel_ms": panel_ms, "engine_ms": _duration(engine_ms), "cache_hit": cache_hit is True}
    scope = _scope(addon, mode)
    with _history_lock:
        saved = read_state(ANALYSIS_STATE)
        history = _scoped(saved, mode, scope) or {"scope": scope}
        history[source] = (_samples(history, source) + [sample])[-HISTORY_SIZE:]
        history["last"] = source
        saved[mode] = history
        write_state(ANALYSIS_STATE, saved)


def _scoped(saved, mode, scope):
    record = saved.get(mode)
    return record if isinstance(record, dict) and record.get("scope") == scope else {}


def _samples(history, source):
    rows = history.get(source)
    if not isinstance(rows, list):
        return []
    return [row for row in rows[-HISTORY_SIZE:]
            if isinstance(row, dict) and _duration(row.get("panel_ms")) is not None]


def _analysis_lines(addon, mode, scope):
    history = _scoped(read_state(ANALYSIS_STATE), mode, scope)
    source = history.get("last")
    samples = _samples(history, source) if source in ("screen", "file") else []
    selected = picture_source(addon)
    if not samples:
        return ["Picture source · " + PICTURE_SOURCES[selected], "No analysis recorded yet."]
    # Automatic is a preference. Keep timing history grouped by the actual endpoint.
    if selected == "auto":
        heading = ["Picture source · " + PICTURE_SOURCES[selected], "Last used · " + PICTURE_SOURCES[source]]
    else:
        heading = ["Picture source · " + PICTURE_SOURCES[source]]
    last = samples[-1]
    engine_ms = _duration(last.get("engine_ms"))
    engine_times = [_duration(sample.get("engine_ms")) for sample in samples]
    engine_times = [duration for duration in engine_times if duration is not None]
    engine_text = "Engine {:.2f} s".format(engine_ms / 1000) if engine_ms is not None else "Engine time not reported"
    median_text = ("Engine {:.2f} s".format(statistics.median(engine_times) / 1000)
                   if engine_times else "Engine time not reported")
    if engine_times and len(engine_times) != len(samples):
        median_text += " (n={})".format(len(engine_times))
    return heading + [
        "Last · {} · Panel {:.2f} s{}".format(engine_text, last["panel_ms"] / 1000,
                                             " · Cache hit" if last.get("cache_hit") else ""),
        "Median (n={}) · {} · Panel {:.2f} s".format(len(samples), median_text,
                                                   statistics.median(row["panel_ms"] for row in samples) / 1000),
    ]


def _cache_lines(addon, mode, scope):
    saved = _scoped(read_state(CACHE_STATE), mode, scope)
    name = "cache_server_mb" if mode == "external" else "cache_device_mb"
    try:
        setting = int(addon.getSetting(name) or "100")
    except ValueError:
        setting = 100
    minimum = 10 if mode == "external" else 20
    setting = min(200, max(minimum, setting))
    place = "server" if mode == "external" else "this device"
    used, limit = saved.get("used_mb"), saved.get("limit_mb")
    report = "Engine cache usage not reported yet."
    if type(used) is int and type(limit) is int and used >= 0 and limit >= 0:
        report = "Engine cache last reported · {} MB used · Limit {} MB".format(used, limit)
    return ["Cache limit on {} · {} MB".format(place, setting), report]


def _connection(addon, mode, server, home):
    if mode == "external":
        from .home import check

        _, message = check(addon, server)
        return message
    if not os.path.isfile(addon.getSetting("engine_path") or default_engine_path()):
        return "Internal engine not installed."
    if home.getProperty("XRay.EngineModels") == "missing":
        return "Internal engine needs to be downloaded again."
    if home.getProperty("XRay.EngineIdle") == "true":
        return "Internal engine (this device) · Idle"
    if home.getProperty("XRay.EngineModels") == "ok":
        return "Internal engine (this device) · Last model check passed"
    return "Internal engine (this device) · Connection not checked"


def show():
    from .home import effective_mode, version_summary

    addon, home = xbmcaddon.Addon(), xbmcgui.Window(10000)
    mode = effective_mode(addon)  # 1.4.3 (review D-21): what the controller uses, not just the setting
    scope = _scope(addon, mode)
    server = external_engine.snapshot(addon.getSetting("backend_url")) if mode == "external" else {}
    versions = [version_summary(addon, server)]
    kodi = xbmc.getInfoLabel("System.BuildVersion")
    if kodi:
        versions.append("Kodi " + kodi)
    sections = (("Versions", versions), ("Connection", [_connection(addon, mode, server, home)]),
                ("Cache", _cache_lines(addon, mode, scope)), ("Last analysis", _analysis_lines(addon, mode, scope)))
    body = "\n\n".join("[B]{}[/B]\n{}".format(title, "\n".join(lines)) for title, lines in sections)
    xbmcgui.Dialog().textviewer("Diagnostics", body)
