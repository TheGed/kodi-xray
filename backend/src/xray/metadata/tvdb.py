"""Role photos of a movie from TheTVDB (https://thetvdb.com): actors as their characters look in it.

One look-up per movie somebody opened, kept in the engine's cache. Never a bulk download, and the key
is used for nothing else: that is what the key was given for."""

from __future__ import annotations

import os
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

import httpx

BASE = "https://api4.thetvdb.com/v4"
IMAGES = "https://artworks.thetvdb.com"


def api_key() -> str:
    """XRAY_TVDB_KEY, or the key a release is built with (infra/tvdb_key.py)."""
    try:
        from xray.metadata.tvdb_key import KEY
    except ImportError:
        KEY = ""
    return (os.environ.get("XRAY_TVDB_KEY") or KEY).strip()


def fold(name: str) -> str:
    """One spelling of a name for comparing sources: no accents, case or punctuation."""
    return "".join(c for c in unicodedata.normalize("NFKD", name or "").casefold() if c.isalnum())


def address(image: str | None) -> str | None:
    """One https form of a picture's address, which TheTVDB also gives relative or as http; None elsewhere."""
    parts = urlsplit(urljoin(IMAGES + "/", image or ""))
    return IMAGES + parts.path if parts.hostname == urlsplit(IMAGES).hostname else None


class TvdbRoles:
    def __init__(self):
        self.key = api_key()
        self._token = ""

    def movie(self, imdb_id: str) -> list[tuple[str, str]]:
        """(actor, photo address) of every character with a photo of its own."""
        if not self.key or not re.fullmatch(r"tt\d+", imdb_id):
            return []
        with httpx.Client(timeout=10, headers={"User-Agent": "Kodi-XRay (+https://github.com/TheGed/kodi-xray)"}) as client:
            found = self._get(client, f"/search/remoteid/{imdb_id}") or []
            movie = next((item["movie"] for item in found if item.get("movie")), None)
            if not movie:
                return []
            characters = (self._get(client, f"/movies/{int(movie['id'])}/extended") or {}).get("characters") or []
        namesakes: dict[str, set[int]] = {}
        for item in characters:
            if item.get("peopleId"):
                namesakes.setdefault(fold(item.get("personName")), set()).add(item["peopleId"])
        photos = []
        for item in characters:
            image, actor = item.get("image") and address(item["image"]), item.get("personName")
            if actor and image and image != address(item.get("personImgURL")):
                if len(namesakes.get(fold(actor), ())) < 2:  # two actors of one name: whose photo it is stays open
                    photos.append((actor, image))
        return photos

    def _get(self, client: httpx.Client, path: str):
        for fresh in (False, True):
            if fresh or not self._token:
                answer = client.post(BASE + "/login", json={"apikey": self.key})
                answer.raise_for_status()
                self._token = answer.json()["data"]["token"]
            answer = client.get(BASE + path, headers={"Authorization": f"Bearer {self._token}"})
            if answer.status_code == 401 and not fresh:
                continue  # the token ended (a month): one new one
            if answer.status_code == 404:
                return None
            answer.raise_for_status()
            return answer.json().get("data")
