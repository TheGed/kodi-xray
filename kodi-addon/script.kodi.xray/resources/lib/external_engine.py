"""Server versions seen during setup or playback, and offers published for that server type."""
import json
import re
import time
import threading
import urllib.request

from .diagnostic_state import read_state, server_key, write_state
from .engine import RELEASES_API

SNAPSHOT = "external-engine.json"
_STATUS_LOCK = threading.Lock()
WINDOWS_RELEASE = RELEASES_API.split("?", 1)[0] + "/latest"
OFFER_AGE = 24 * 60 * 60
RETRY_AGE = 60 * 60
DISTRIBUTIONS = ("docker", "windows")


def _records():
    data = read_state(SNAPSHOT)
    # Keep an existing 1.3.x status when the first additional server is checked.
    if isinstance(data.get("server"), str):
        return {data["server"]: data}
    return data.get("servers") if isinstance(data.get("servers"), dict) else {}


def snapshot(url):
    key = server_key(url)
    record = _records().get(key)
    return record if isinstance(record, dict) and record.get("server") == key else {}


def forget_status(url):
    with _STATUS_LOCK:
        records = _records()
        if records.pop(server_key(url), None) is not None:
            write_state(SNAPSHOT, {"servers": records})


def valid_version(value):
    return value if type(value) is int and 1 <= value <= 999999 else None


def remember(url, engine=None, connection="connected", checked=False):
    """Persist only changed connection results, never the address or token."""
    with _STATUS_LOCK:
        return _remember(url, engine, connection, checked)


def _remember(url, engine, connection, checked):
    previous = snapshot(url)
    if connection == "connected":
        engine = engine if isinstance(engine, dict) else {}
        version, distribution = valid_version(engine.get("version")), engine.get("distribution")
        record = {"server": server_key(url), "version": version,
                  "distribution": distribution if distribution in DISTRIBUTIONS else None}
    else:
        record = dict(previous, server=server_key(url))
    record["connection"] = connection
    if checked:
        record["checked"] = True
    else:
        record.pop("checked", None)
    if record != previous:
        records = _records()
        records[record["server"]] = record
        write_state(SNAPSHOT, {"servers": records})
    return record


def _published_offer(releases, distribution):
    newest = None
    for release in releases:
        if release.get("draft") or release.get("prerelease"):
            continue
        tag = release.get("tag_name", "")
        assets = {asset.get("name") for asset in release.get("assets", []) if asset.get("state") == "uploaded"}
        if (distribution == "docker" and re.fullmatch(r"engine-v[1-9][0-9]{0,5}", tag)
                and "docker-{}.txt".format(tag) in assets):
            newest = max(newest or 0, int(tag[8:]))
        if (distribution == "windows" and re.fullmatch(r"server-v[1-9][0-9]*(?:\.[0-9]+)*", tag)
                and {"KodiXRayServerSetup.exe", "KodiXRayServerSetup.exe.sha256"} <= assets):
            for asset in assets:
                match = re.fullmatch(r"windows-engine-v([1-9][0-9]{0,5})\.txt", asset or "")
                if match:
                    newest = max(newest or 0, int(match[1]))
    return newest


def _offers_file(distribution):
    return "external-engine-{}-offer.json".format(distribution)


def _fresh(record):
    checked = record.get("checked")
    age = time.time() - checked if type(checked) in (int, float) else -1
    return 0 <= age < (OFFER_AGE if "version" in record else RETRY_AGE)


def refresh_needed(record):
    distribution = record.get("distribution")
    return (distribution in DISTRIBUTIONS and valid_version(record.get("version")) is not None
            and not _fresh(read_state(_offers_file(distribution))))


def refresh_offers(distribution):
    """Public release metadata only. Never send a Kodi credential or call the face engine."""
    record = {"checked": time.time()}
    url = WINDOWS_RELEASE if distribution == "windows" else RELEASES_API
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "kodi-xray"})
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            releases = json.loads(response.read(4 * 1024 * 1024))
        record["version"] = _published_offer([releases] if distribution == "windows" else releases, distribution)
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    write_state(_offers_file(distribution), record)


def newer_offer(record):
    installed, distribution = valid_version(record.get("version")), record.get("distribution")
    if record.get("connection") != "connected" or not installed or distribution not in DISTRIBUTIONS:
        return None
    catalog = read_state(_offers_file(distribution))
    available = valid_version(catalog.get("version")) if _fresh(catalog) else None
    return available if available and available > installed else None
