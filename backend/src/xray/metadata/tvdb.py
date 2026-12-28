"""Role photos of a movie or a show from TheTVDB (https://thetvdb.com): actors as their characters look in it.

One look-up per title somebody opened, and one per leading actor it has no such photo of (the same
character in another title of the franchise), kept in the engine's cache. Never a bulk download."""

from __future__ import annotations

import os
import re
import unicodedata
from urllib.parse import urljoin, urlsplit

import httpx

BASE = "https://api4.thetvdb.com/v4"
IMAGES = "https://artworks.thetvdb.com"
ELSEWHERE = 15  # the first billed without a photo in this movie: at most so many looked up
PHOTOS = 5      # of one character from other titles


def api_key() -> str:
    """XRAY_TVDB_KEY, or the key a release is built with (infra/tvdb_key.py)."""
    try:
        from xray.metadata.tvdb_key import KEY
    except ImportError:
        KEY = ""
    return (os.environ.get("XRAY_TVDB_KEY") or KEY).strip()


def fold(name: str) -> str:
    """One spelling of a name for comparing sources: no accents, case or punctuation. Only Latin letters
    lose their marks: in kana and Cyrillic a mark makes another letter (Kato and Gato)."""
    letters = unicodedata.normalize("NFC", name or "").casefold()
    return "".join(c for letter in letters for c in (
        unicodedata.normalize("NFKD", letter) if "LATIN" in unicodedata.name(letter, "") else letter) if c.isalnum())


def address(image: str | None) -> str | None:
    """One https form of a picture's address, which TheTVDB also gives relative or as http; None elsewhere."""
    parts = urlsplit(urljoin(IMAGES + "/", image or ""))
    return IMAGES + parts.path if parts.hostname == urlsplit(IMAGES).hostname else None


def characters_of(role: str | None) -> set[str]:
    """The names in one role, to compare it with another: "Bruce Banner / The Hulk" is both."""
    names = re.sub(r"\([^)]*\)", " ", role or "").split("/")
    return {fold(re.sub(r"^\s*the\s+", "", name, flags=re.I)) for name in names} - {""}


def match_roles(database, media_id: int, photos: list[tuple[str, str]]) -> None:
    """Queue a title's character photos for the people in this cast."""
    actors: dict[str, set[str]] = {}
    for actor, url in photos:
        actors.setdefault(url, set()).add(fold(actor))
    people: dict[str, list[int]] = {}
    for person_id, name in database.media_people(media_id) if photos else []:
        people.setdefault(fold(name), []).append(person_id)
    wanted: dict[int, list[str]] = {}
    for actor, url in photos:
        # One picture of two actors, or two people of one name: whose face it is stays open.
        if len(actors[url]) == 1 and len(people.get(fold(actor), ())) == 1:
            wanted.setdefault(people[fold(actor)][0], []).append(url)
    known = database.role_photo_sources(media_id) if wanted else set()
    for person_id, urls in wanted.items():
        urls = list(dict.fromkeys(urls))
        if any((person_id, url) not in known for url in urls):
            database.enqueue_role_photos(media_id, person_id, urls)


class PartialRoles(Exception):
    """TheTVDB stopped answering half way: the photos found until then."""

    def __init__(self, photos: list[tuple[str, str]]):
        super().__init__("TheTVDB look-up incomplete")
        self.photos = photos


def _title(item: dict) -> tuple[str, int] | None:
    """The movie or show a list entry or a credit is about; None for anything else (an episode)."""
    kind, number = ("movies", item["movieId"]) if item.get("movieId") else ("series", item.get("seriesId"))
    return (kind, int(number)) if number else None


class TvdbRoles:
    def __init__(self):
        self.key = api_key()
        self._token = ""

    def movie(self, imdb_id: str, own=None) -> list[tuple[str, str]]:
        """(actor, photo address) of every character with a photo of its own; for the first billed
        without one, the photos of the same actor as the same character in the rest of the franchise."""
        if not self.key or not re.fullmatch(r"tt\d+", imdb_id):
            return []
        with self._client() as client:
            found = self._get(client, f"/search/remoteid/{imdb_id}") or []
            movie = next((item["movie"] for item in found if item.get("movie")), None)
            if not movie:
                return []
            record = self._get(client, f"/movies/{int(movie['id'])}/extended") or {}
            characters = record.get("characters") or []
            namesakes = self._namesakes(characters)
            photos = []
            missing: dict[int, tuple[str, set[str]]] = {}
            for item in sorted(characters, key=lambda item: (item.get("sort") is None, item.get("sort") or 0)):
                actor = item.get("personName")
                if not actor or fold(actor) in namesakes:
                    continue
                image = self._role_image(item)
                if image:
                    photos.append((actor, image))
                elif item.get("peopleId") and characters_of(item.get("name")):
                    missing.setdefault(int(item["peopleId"]), (actor, set()))[1].update(characters_of(item["name"]))
            pictured = {actor for actor, _image in photos}
            missing = {number: who for number, who in missing.items() if who[0] not in pictured}
            if missing:
                if own and photos:
                    own(list(photos))
                try:
                    for photo in self._elsewhere(client, record, list(missing.items())[:ELSEWHERE]):
                        photos.append(photo)
                except httpx.HTTPError as error:
                    raise PartialRoles(photos) from error
        return photos

    def show(self, number: str, imdb_id: str) -> list[tuple[str, str]]:
        """(actor, photo address) of every character of a show with a photo of its own."""
        if not self.key or not (number or imdb_id):
            return []
        with self._client() as client:
            record = self._get(client, f"/series/{int(number)}/extended") if number else None
            if record is None and imdb_id:  # no number, or one the site no longer has
                found = [(item.get("series") or {}).get("id") for item in self._get(client, f"/search/remoteid/{imdb_id}") or []]
                number = next((value for value in found if value and str(value).isdecimal()), None)
                record = self._get(client, f"/series/{int(number)}/extended") if number else None
        characters = (record or {}).get("characters") or []
        namesakes = self._namesakes(characters)
        shown: dict[str, set[str]] = {}  # one picture of two people says nothing
        for item in characters:
            shown.setdefault(self._role_image(item) or "", set()).add(fold(item.get("personName")))
        # Without a character it is a picture of its creator or director.
        return [(item["personName"], image) for item in characters
                if item.get("personName") and characters_of(item.get("name")) and (image := self._role_image(item))
                and item.get("peopleType") in (None, "", "Actor", "Guest Star")
                and fold(item["personName"]) not in namesakes and len(shown[image]) == 1]

    @staticmethod
    def _client() -> httpx.Client:
        return httpx.Client(timeout=10, headers={"User-Agent": "Kodi-XRay (+https://github.com/TheGed/kodi-xray)"})

    @staticmethod
    def _namesakes(characters: list[dict]) -> set[str]:
        """Names of two actors: whose photo it is stays open."""
        people: dict[str, set] = {}
        for index, item in enumerate(characters):  # one without a number may be anybody
            people.setdefault(fold(item.get("personName")), set()).add(item.get("peopleId") or ("unknown", index))
        return {name for name, numbers in people.items() if len(numbers) > 1}

    def _elsewhere(self, client: httpx.Client, movie: dict, missing: list[tuple[int, tuple[str, set[str]]]]):
        """Only in the site's official lists the movie is in (Marvel Cinematic Universe): elsewhere the
        same name is another character. No drawings for a live-action movie, nor the other way round."""
        franchise = set()
        for entry in movie.get("lists") or []:
            if entry.get("isOfficial"):
                for item in (self._get(client, f"/lists/{int(entry['id'])}/extended") or {}).get("entities") or []:
                    franchise.add(_title(item))
        franchise.discard(None)
        if not franchise:
            return
        animated = lambda record: any(genre.get("name") in ("Animation", "Anime") for genre in record.get("genres") or [])
        drawn: dict[tuple[str, int], bool | None] = {}
        for number, (actor, names) in missing:
            found: dict[str, None] = {}
            played = (self._get(client, f"/people/{number}/extended") or {}).get("characters") or []
            played.sort(key=lambda item: str((item.get("movie") or item.get("series") or {}).get("year") or ""), reverse=True)
            for item in played:  # the newest look first
                title = _title(item)
                image = self._role_image(item)
                if len(found) < PHOTOS and image and title in franchise and names & characters_of(item.get("name")):
                    if title not in drawn:
                        other = self._get(client, f"/{title[0]}/{title[1]}/extended")
                        drawn[title] = None if other is None else animated(other)  # not known: not taken
                    if drawn[title] == animated(movie):
                        found[image] = None
            yield from ((actor, image) for image in found)

    @staticmethod
    def _role_image(item: dict) -> str | None:
        """A character's own picture: not the actor's portrait, nor the site's empty silhouette."""
        image = item.get("image") and address(item["image"])
        return image if image and image != address(item.get("personImgURL")) and not image.endswith("/actor.jpg") else None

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
