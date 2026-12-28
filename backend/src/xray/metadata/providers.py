from __future__ import annotations

import hashlib
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from threading import Lock, local
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from xray import imageurls
from xray.api.schemas import CastMember, MediaPayload
from xray.config import Settings
from xray.logsafe import redact
from xray.metadata.tvdb import TvdbRoles, fold


@dataclass
class PersonMetadata:
    external_id: str
    name: str
    roles: list[str] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)
    # The character as it looks in this title (make-up, a costume, a drawing). Never a photo of the
    # actor: it is kept for this title only, and only says which actor to show (owner, 2026-12-20).
    role_image_urls: list[str] = field(default_factory=list)
    external_aliases: list[str] = field(default_factory=list)
    name_aliases: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class EpisodeIdentity:
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None


EPISODE_PATTERN = re.compile(r"^(.*?)[ ._-]+S([0-9]{1,2})E([0-9]{1,3})(?:\b|[ ._-])", re.IGNORECASE)
X_EPISODE_PATTERN = re.compile(
    r"^(.*?)[ ._-]+([0-9]{1,2})[xх]([0-9]{1,3})(?:\b|[ ._-])", re.IGNORECASE
)
EPISODE_MARKER_PATTERN = re.compile(
    r"(?:^|[ ._-])S([0-9]{1,2})E([0-9]{1,3})(?:\b|[ ._-])", re.IGNORECASE
)
X_EPISODE_MARKER_PATTERN = re.compile(
    r"(?:^|[ ._-])([0-9]{1,2})[xх]([0-9]{1,3})(?:\b|[ ._-])", re.IGNORECASE
)
EPISODE_ONLY_PATTERN = re.compile(r"^E([0-9]{1,3})(?:\b|[ ._-])", re.IGNORECASE)
SEASON_DIRECTORY_PATTERN = re.compile(r"^(?:season|сезон)[ ._-]*([0-9]{1,2})$", re.IGNORECASE)
SEASON_RELEASE_PATTERN = re.compile(r"^(.*?)[ ._-]+S([0-9]{1,2})(?:\b|[ ._-])", re.IGNORECASE)
YEAR_RANGE_PATTERN = re.compile(
    r"^(.*?)\s*\(((?P<start>(?:19|20)[0-9]{2})(?:\s*[-–—]\s*(?:19|20)[0-9]{2})?)\).*$"
)
RELEASE_SUFFIX_PATTERN = re.compile(
    r"\b(?:2160p|1080[pi]|720p|576p|480p|uhd|blu-?ray|bdrip|web-?dl|webrip|remux|dvdrip)\b.*$",
    re.IGNORECASE,
)
TRAILING_YEAR_PATTERN = re.compile(
    r"(?:\s*[-–—]?\s*)(?:\((?P<parenthesized>(?:19|20)[0-9]{2})\)|(?P<bare>(?:19|20)[0-9]{2}))\s*$"
)


def episode_identity(media: MediaPayload) -> EpisodeIdentity | None:
    season = media.season if media.season is not None and media.season >= 0 else None
    episode = media.episode if media.episode is not None and media.episode >= 0 else None
    year = media.year

    candidates = [value for value in (media.show, media.title) if value]
    path_parts = [part for part in unquote(urlsplit(media.file).path).split("/") if part]
    filename = path_parts[-1].rsplit(".", 1)[0] if path_parts else ""
    marker = EPISODE_MARKER_PATTERN.search(filename) or X_EPISODE_MARKER_PATTERN.search(filename)
    if marker:
        season = season if season is not None else int(marker.group(1))
        episode = episode if episode is not None else int(marker.group(2))
    candidates.append(filename)
    title = None
    for value in candidates:
        match = EPISODE_PATTERN.search(value) or X_EPISODE_PATTERN.search(value)
        if match:
            title = match.group(1)
            season = season if season is not None else int(match.group(2))
            episode = episode if episode is not None else int(match.group(3))
            break
        if value == media.show:
            title = value
            break
    if not title:
        marker = EPISODE_MARKER_PATTERN.search(filename) or X_EPISODE_MARKER_PATTERN.search(filename)
        if marker:
            season = season if season is not None else int(marker.group(1))
            episode = episode if episode is not None else int(marker.group(2))
            title, parent_year = _identity_from_parents(path_parts[:-1], season)
            year = year or parent_year
        else:
            episode_match = EPISODE_ONLY_PATTERN.search(filename)
            parent_season = _season_from_parents(path_parts[:-1])
            if episode_match and parent_season is not None:
                season = season if season is not None else parent_season
                episode = episode if episode is not None else int(episode_match.group(1))
                title, parent_year = _identity_from_parents(path_parts[:-1], season)
                year = year or parent_year
    if not title:
        return None

    title = " ".join(re.sub(r"[._]+", " ", title).split()).strip(" -–—")
    year_match = TRAILING_YEAR_PATTERN.search(title)
    if year_match:
        title_without_year = TRAILING_YEAR_PATTERN.sub("", title).strip(" -–—")
        if title_without_year:
            year = year or int(year_match.group("parenthesized") or year_match.group("bare"))
            title = title_without_year
    return EpisodeIdentity(title=title, year=year, season=season, episode=episode)


def _season_from_parents(parents: list[str]) -> int | None:
    for parent in reversed(parents):
        match = SEASON_DIRECTORY_PATTERN.fullmatch(parent.strip())
        if match:
            return int(match.group(1))
    return None


def _identity_from_parents(parents: list[str], season: int | None) -> tuple[str | None, int | None]:
    for parent in reversed(parents):
        value = parent.strip()
        if SEASON_DIRECTORY_PATTERN.fullmatch(value):
            continue
        release = SEASON_RELEASE_PATTERN.search(value)
        if release and (season is None or int(release.group(2)) == season):
            return release.group(1), None
        dated = YEAR_RANGE_PATTERN.search(value)
        if dated and dated.group(1).strip():
            return dated.group(1), int(dated.group("start"))
        if value:
            return value, None
    return None, None


def _episode_title_hint(media: MediaPayload) -> str | None:
    path_parts = [part for part in unquote(urlsplit(media.file).path).split("/") if part]
    filename = path_parts[-1].rsplit(".", 1)[0] if path_parts else ""
    marker = (
        EPISODE_MARKER_PATTERN.search(filename)
        or X_EPISODE_MARKER_PATTERN.search(filename)
        or EPISODE_ONLY_PATTERN.search(filename)
    )
    if not marker:
        return None
    value = re.sub(r"[._]+", " ", filename[marker.end():]).strip(" -–—")
    value = RELEASE_SUFFIX_PATTERN.sub("", value).strip(" -–—")
    return value or None


class MetadataProvider(ABC):
    @abstractmethod
    def resolve_media(self, media: MediaPayload) -> dict[str, Any]: ...

    @abstractmethod
    def get_cast(self, media: MediaPayload) -> list[PersonMetadata]: ...

    @abstractmethod
    def get_person_images(self, person_id: str) -> list[str]: ...


class KodiMetadataProvider(MetadataProvider):
    def resolve_media(self, media: MediaPayload) -> dict[str, Any]:
        return media.model_dump(exclude={"cast"})

    def get_cast(self, media: MediaPayload) -> list[PersonMetadata]:
        return [self._person(member) for member in media.cast]

    def get_person_images(self, person_id: str) -> list[str]:
        return []

    @staticmethod
    def _person(member: CastMember) -> PersonMetadata:
        photos = [imageurls.unwrap(url) for url in member.image_urls if url and imageurls.shareable(url)]
        external_id = member.id or "kodi:" + hashlib.sha256(member.name.casefold().encode()).hexdigest()[:24]
        return PersonMetadata(
            external_id=external_id,
            name=member.name,
            roles=list(dict.fromkeys(member.roles)),
            # Only public HTTPS photos: a thumbnail with a NAS password or a signed link is never
            # stored nor shown (review #5).
            image_urls=[url for url in photos if not imageurls.is_role_photo(url)],
            role_image_urls=[url for url in photos if imageurls.is_role_photo(url)],
        )

    @staticmethod
    def _unwrap_image(value: str) -> str:
        return imageurls.unwrap(value)


class TmdbMetadataProvider(MetadataProvider):
    def __init__(self, settings: Settings):
        self.settings = settings
        self._cast_http = local()

    @property
    def token(self):
        # The service and gallery worker share this setting across an admin edit.
        if hasattr(self, "_token"):
            return self._token
        key = self.settings.tmdb_token
        return key.get_secret_value() if key else None

    @token.setter
    def token(self, value):
        self._token = value

    @staticmethod
    def _new_client(base_url: str, headers: dict[str, str]) -> httpx.Client:
        return httpx.Client(base_url=base_url, headers=headers, timeout=8, cookies=imageurls.no_cookies())

    @contextmanager
    def _cast_http_scope(self) -> Iterator[None]:
        # This synchronous call owns its client, even when the provider is shared by threads.
        previous = getattr(self._cast_http, "client_for", None)
        with ExitStack() as stack:
            client: httpx.Client | None = None
            config: tuple[str, dict[str, str]] | None = None
            opening = Lock()  # the other names are asked for by several threads

            def client_for(base_url: str, headers: dict[str, str]) -> AbstractContextManager[httpx.Client]:
                nonlocal client, config
                with opening:
                    if client is None:
                        client = stack.enter_context(self._new_client(base_url, headers))
                        config = base_url, headers
                if config != (base_url, headers):
                    return self._new_client(base_url, headers)
                return nullcontext(client)

            self._cast_http.client_for = client_for
            try:
                yield
            finally:
                self._cast_http.client_for = previous

    def resolve_media(self, media: MediaPayload) -> dict[str, Any]:
        return media.model_dump(exclude={"cast"})

    def get_cast(self, media: MediaPayload) -> list[PersonMetadata]:
        data = self._credits(media)
        cast = data.get("cast", []) + data.get("guest_stars", [])
        return self._people_from_cast(cast)

    CREW_JOBS = {
        "Director": "Director",
        "Writer": "Writer",
        "Screenplay": "Writer",
        "Teleplay": "Writer",
        "Story": "Writer",
        "Novel": "Writer",
    }

    MAX_CREW = 40

    def get_crew(self, media: MediaPayload) -> list[dict[str, Any]]:
        """Directors and writers of this film or this episode, directors first."""
        crew = self._credits(media).get("crew", [])
        found: dict[tuple[int, str], dict[str, Any]] = {}
        for item in crew:
            job = self.CREW_JOBS.get(str(item.get("job")))
            if not job or not item.get("id") or not item.get("name"):
                continue
            entry = {"id": f"tmdb:{item['id']}", "name": item["name"], "job": job}
            if item.get("profile_path"):
                # Small public TMDb thumbnail; the add-on shows it as-is.
                entry["image"] = "https://image.tmdb.org/t/p/w185" + item["profile_path"]
            found.setdefault((item["id"], job), entry)
        # Every director and writer: the add-on pages through them (owner, 2026-12-12; the cut at
        # eight was from before the crew had pages). The cap only guards against a broken answer.
        ordered = sorted(found.values(), key=lambda entry: entry["job"] != "Director")
        return ordered[: self.MAX_CREW]

    def _credits(self, media: MediaPayload) -> dict[str, Any]:
        if not self.token:
            return {}
        identity = episode_identity(media)
        # Kodi's episode uniqueid is the episode ID, not its parent show's ID.
        # Keep the namespaces separate; old clients can still resolve by title.
        imdb_id = None
        if media.media_type == "episode" or identity is not None:
            tmdb_id = media.show_unique_ids.get("tmdb")
        else:
            tmdb_id = media.unique_ids.get("tmdb")
            if not tmdb_id:
                imdb_id = media.unique_ids.get("imdb")
        search = None
        if identity and identity.season is not None and identity.episode is not None:
            path = f"/tv/{{}}/season/{identity.season}/episode/{identity.episode}/credits"
            if not tmdb_id:
                search = identity
        else:
            media_kind = "tv" if media.media_type == "episode" else "movie"
            path = f"/{media_kind}/{{}}/credits"
        if not (tmdb_id or imdb_id or search):
            return {}

        # Cache the requested endpoint and lookup identity. A search title can come from the
        # playing file, so keep only the digest of these inputs in the cache.
        cache_key = hashlib.sha256(repr((path, tmdb_id, imdb_id, search)).encode()).digest()
        cache = self.__dict__.setdefault("_credits_cache", {})
        if cache_key in cache:
            return cache[cache_key]
        data = self._fetch_credits(path, tmdb_id, imdb_id, search)
        if len(cache) > 64:
            cache.clear()
        cache[cache_key] = data
        return data

    def _fetch_credits(
        self, path: str, tmdb_id: str | None, imdb_id: str | None, search: EpisodeIdentity | None,
    ) -> dict[str, Any]:
        if search:
            resolved_id = self._search_tv_id(search)
        else:
            resolved_id = tmdb_id or self._find_movie_by_imdb(imdb_id)
        return self._get(path.format(resolved_id)) if resolved_id else {}

    def _people_from_cast(self, cast: list[Any]) -> list[PersonMetadata]:
        people: list[PersonMetadata] = []
        seen: set[int] = set()
        for item in cast:
            if not isinstance(item, dict):
                continue
            person_id = item.get("id")
            if not person_id or person_id in seen:
                continue
            seen.add(person_id)
            role = item.get("character")
            if not isinstance(role, str) or not role:
                role = None
                roles = item.get("roles")
                if isinstance(roles, list):
                    for entry in roles:
                        character = entry.get("character") if isinstance(entry, dict) else None
                        if isinstance(character, str) and character:
                            role = character
                            break
            images = []
            if item.get("profile_path"):
                images.append(self.settings.metadata.tmdb_image_base_url + item["profile_path"])
            people.append(
                PersonMetadata(
                    external_id=f"tmdb:{person_id}",
                    name=item.get("name") or item.get("original_name") or str(person_id),
                    roles=[role] if role else [],
                    image_urls=images,
                )
            )
            if len(people) >= self.settings.metadata.max_cast:
                break
        return people

    @lru_cache(maxsize=64)
    def reference_cast(self, show_id: str) -> list[PersonMetadata]:
        """Series-wide identities supplement photos, not episode membership."""
        return self._people_from_cast(self._get(f"/tv/{show_id}/aggregate_credits").get("cast", []))

    @lru_cache(maxsize=64)
    def series_cast_by_episodes(self, show_id: str) -> list[PersonMetadata]:
        """The show's whole cast, most episodes first (TMDb order breaks ties)."""
        cast = self._get(f"/tv/{show_id}/aggregate_credits").get("cast", [])
        ranked = sorted(
            (item for item in cast if isinstance(item, dict)),
            key=lambda item: -int(item.get("total_episode_count") or 0),
        )
        return self._people_from_cast(ranked)

    @staticmethod
    def _tmdb_person_id(person_id: str) -> str | None:
        namespace, _, value = person_id.partition(":")
        return value if namespace == "tmdb" and value.isascii() and value.isdigit() else None

    @lru_cache(maxsize=512)
    def person_aliases(self, person_id: str) -> tuple[str, ...]:
        tmdb_id = self._tmdb_person_id(person_id)
        if not tmdb_id:
            return ()
        payload = self._get(f"/person/{tmdb_id}")
        return tuple(payload.get("also_known_as", []))

    ALIASES_AT_ONCE = 8

    def fill_aliases(self, people: list[PersonMetadata]) -> None:
        """Everybody's other names. Engine 35: eight at once over the look-up's own client; one after
        the other they were 13 of the 18 seconds a new episode's cast took on the server."""
        client_for = getattr(self._cast_http, "client_for", None)

        def names(person_id: str) -> tuple[str, ...] | None:
            self._cast_http.client_for = client_for  # kept per thread
            try:
                return self.person_aliases(person_id)
            except httpx.HTTPError:
                return None

        ids = list(dict.fromkeys(person.external_id for person in people))
        if ids:
            with ThreadPoolExecutor(max_workers=self.ALIASES_AT_ONCE) as pool:
                found = dict(zip(ids, pool.map(names, ids)))
            for person in people:
                if found[person.external_id] is not None:
                    person.name_aliases = list(found[person.external_id])

    def _find_movie_by_imdb(self, imdb_id: str | None) -> int | None:
        """Items tagged only with an IMDb id (some add-ons and scrapers)."""
        if not imdb_id or not str(imdb_id).startswith("tt"):
            return None
        results = self._get(f"/find/{imdb_id}", {"external_source": "imdb_id"}).get("movie_results", [])
        return int(results[0]["id"]) if results and results[0].get("id") else None

    def _search_tv_id(self, identity: EpisodeIdentity | None) -> int | None:
        if identity is None or identity.season is None or identity.episode is None:
            return None
        params: dict[str, Any] = {"query": identity.title, "include_adult": "false"}
        if identity.year:
            params["first_air_date_year"] = identity.year
        payload = self._get("/search/tv", params)
        results = payload.get("results", [])
        if not results and identity.year:
            params.pop("first_air_date_year", None)
            results = self._get("/search/tv", params).get("results", [])
        normalized = _normalize_name(identity.title)
        exact = [
            item
            for item in results
            if normalized in {_normalize_name(item.get("name", "")), _normalize_name(item.get("original_name", ""))}
        ]
        candidates = exact or results
        if identity.year and len(candidates) > 1:
            same_year = [item for item in candidates if str(item.get("first_air_date", "")).startswith(str(identity.year))]
            candidates = same_year or candidates
        return int(candidates[0]["id"]) if candidates and candidates[0].get("id") else None

    def get_person_images(self, person_id: str) -> list[str]:
        tmdb_id = self._tmdb_person_id(person_id)
        if not self.token or not tmdb_id:
            return []
        payload = self._get(f"/person/{tmdb_id}/images")
        profiles = sorted(payload.get("profiles", []), key=lambda item: item.get("vote_average", 0), reverse=True)
        return [
            self.settings.metadata.tmdb_image_base_url + item["file_path"]
            for item in profiles[: self.settings.metadata.reference_images_per_actor]
            if item.get("file_path")
        ]

    # -- the add-on's Info screen (engine-v10) -----------------------------------------------
    POSTER_BASE = "https://image.tmdb.org/t/p/w185"
    PROFILE_BASE = "https://image.tmdb.org/t/p/w342"
    # Talk, news and reality shows, and a person playing themselves, are not what anyone is known for.
    SKIP_GENRES = {10763, 10764, 10767}
    SELF_ROLE = re.compile(r"\b(self|himself|herself|themselves|narrator|host|presenter)\b", re.I)

    def person_info(self, person_id: str | None, name: str | None = None,
                    exclude: set[str] | None = None, limit: int = 4) -> dict[str, Any] | None:
        """Biography, birth and death dates and the best-known films and series of one person.
        `exclude` holds "movie:<id>" / "tv:<id>" (the title being watched). None without TMDb."""
        if not self.token:
            return None
        tmdb_id = self._tmdb_person_id(person_id) if person_id else None
        if person_id and person_id.startswith("tmdb:") and not tmdb_id:
            return None
        if not tmdb_id and name:
            found = self._get("/search/person", {"query": name, "include_adult": "false"}).get("results") or []
            if found and isinstance(found[0], dict):
                tmdb_id = self._tmdb_person_id(f"tmdb:{found[0].get('id')}")
        if not tmdb_id:
            return None
        cache = self.__dict__.setdefault("_person_cache", {})
        data = cache.get(tmdb_id)
        if data is None:
            data = self._get(f"/person/{tmdb_id}", {"append_to_response": "combined_credits"})
            if len(cache) > 256:
                cache.clear()
            cache[tmdb_id] = data
        return {
            "id": f"tmdb:{tmdb_id}",
            "name": data.get("name") or name or "",
            "biography": (data.get("biography") or "").strip(),
            "birthday": data.get("birthday") or None,
            "deathday": data.get("deathday") or None,
            "image": self.PROFILE_BASE + data["profile_path"] if data.get("profile_path") else None,
            "known_for": self._known_for(data, exclude or set(), limit),
        }

    def _known_for(self, data: dict[str, Any], exclude: set[str], limit: int) -> list[dict[str, Any]]:
        credits = data.get("combined_credits") or {}
        department = data.get("known_for_department") or "Acting"
        if department == "Acting":
            pool = credits.get("cast") or []
        else:
            pool = [item for item in credits.get("crew") or [] if item.get("department") == department]
            pool = pool or credits.get("cast") or []
        picked: dict[str, dict[str, Any]] = {}
        for item in pool:
            kind = item.get("media_type")
            if kind not in ("movie", "tv") or not item.get("id"):
                continue
            key = f"{kind}:{item['id']}"
            if key in exclude or key in picked:
                continue
            if self.SKIP_GENRES & set(item.get("genre_ids") or []):
                continue
            if self.SELF_ROLE.search(str(item.get("character") or "")):
                continue
            if kind == "tv" and department == "Acting" and (item.get("episode_count") or 0) < 3:
                continue  # a guest spot is not what someone is known for
            date = item.get("release_date") if kind == "movie" else item.get("first_air_date")
            picked[key] = {
                "tmdb_id": item["id"],
                "media_type": kind,
                "title": item.get("title") or item.get("name") or "",
                "year": int(date[:4]) if date and date[:4].isdigit() else None,
                "poster": self.POSTER_BASE + item["poster_path"] if item.get("poster_path") else None,
                "_votes": item.get("vote_count") or 0,
            }
        ranked = sorted(picked.values(), key=lambda entry: entry["_votes"], reverse=True)[:limit]
        for entry in ranked:
            entry.pop("_votes")
        return ranked

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        query = {"language": "en-US", **(params or {})}
        token = (self.token or "").strip()
        if re.fullmatch(r"[0-9a-fA-F]{32}", token):
            # Short v3 "API Key": sent as a query parameter.
            headers = {}
            query["api_key"] = token
        else:
            # Long "API Read Access Token": sent as a bearer token.
            headers = {"Authorization": f"Bearer {token}"}
        client_for = getattr(self.__dict__.get("_cast_http"), "client_for", None) or self._new_client
        with client_for(self.settings.metadata.tmdb_base_url, headers) as client:
            response = client.get(path, params=query)
            if response.status_code == 429:  # too many at once for TMDb (about 40 a second): once more
                wait = response.headers.get("retry-after", "")
                time.sleep(min(int(wait), 5) if wait.isdigit() else 1)
                response = client.get(path, params=query)
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                # Its text holds the URL, and with a v3 key the URL holds the key.
                raise httpx.HTTPStatusError(redact(str(exc)), request=exc.request, response=exc.response) from None
            return response.json()


class TvmazeMetadataProvider(MetadataProvider):
    """Metadata-only fallback for raw TV filenames that Kodi has not scraped."""

    EPISODE_PATTERN = EPISODE_PATTERN

    def __init__(self, settings: Settings):
        self.settings = settings

    def resolve_media(self, media: MediaPayload) -> dict[str, Any]:
        return media.model_dump(exclude={"cast"})

    def get_cast(self, media: MediaPayload) -> list[PersonMetadata]:
        if not self.settings.metadata.tvmaze_enabled:
            return []
        identity = episode_identity(media)
        if not identity:
            return []
        title = identity.title
        identified_show = self._lookup_show(media.show_unique_ids)
        results = (
            [{"show": identified_show}]
            if identified_show
            else self._get("/search/shows", {"q": title})
        )
        if not isinstance(results, list) or not results:
            return []
        normalized = self._normalize_title(title)
        exact = [item for item in results if self._normalize_title(item.get("show", {}).get("name", "")) == normalized]
        candidates = exact or results
        selected_episode = None
        if identity.year and not identified_show:
            # Search also matches alternative titles. Filtering exact names
            # first loses Ófærð (aka Trapped) in favour of Trapped (2008).
            same_year = [
                item
                for item in results
                if str(item.get("show", {}).get("premiered", "")).startswith(str(identity.year))
            ]
            if same_year:
                matching = []
                for item in same_year:
                    show = item.get("show", {})
                    if self._normalize_title(show.get("name", "")) == normalized:
                        matching.append(item)
                        continue
                    try:
                        aliases = self._get(f"/shows/{show['id']}/akas")
                    except (httpx.HTTPError, ValueError):
                        continue
                    if any(self._normalize_title(alias.get("name", "")) == normalized for alias in aliases):
                        matching.append(item)
                if not matching:
                    return []
                candidates = matching
            elif any(item.get("show", {}).get("premiered") for item in results):
                # Prefer no identity to confidently attaching the wrong cast.
                return []
        elif len(exact) > 1 and identity.season is not None and identity.episode is not None:
            hint = _episode_title_hint(media)
            viable = []
            for index, item in enumerate(exact):
                candidate_show = item.get("show", {})
                if not candidate_show.get("id"):
                    continue
                try:
                    candidate_episode = self._get(
                        f"/shows/{candidate_show['id']}/episodebynumber",
                        {"season": str(identity.season), "number": str(identity.episode)},
                    )
                except (httpx.HTTPError, ValueError):
                    continue
                similarity = 0.0
                if hint and candidate_episode.get("name"):
                    similarity = SequenceMatcher(
                        None,
                        _normalize_name(hint),
                        _normalize_name(candidate_episode["name"]),
                    ).ratio()
                viable.append((similarity, -index, item, candidate_episode))
            if viable:
                best = max(viable, key=lambda candidate: candidate[:2])
                if best[0] < 0.65:
                    best = max(viable, key=lambda candidate: candidate[1])
                _, _, selected, selected_episode = best
                candidates = [selected]
        show = candidates[0].get("show", {})
        if not show.get("id"):
            return []
        main_cast = self._get(f"/shows/{show['id']}/cast")
        guest_cast = []
        if identity.season is not None and identity.episode is not None:
            try:
                episode = selected_episode or self._get(
                    f"/shows/{show['id']}/episodebynumber",
                    {"season": str(identity.season), "number": str(identity.episode)},
                )
                if episode.get("id"):
                    guest_cast = self._get(f"/episodes/{episode['id']}/guestcast")
            except (httpx.HTTPError, ValueError):
                guest_cast = []
        return self._people_from_cast(
            (main_cast if isinstance(main_cast, list) else [])
            + (guest_cast if isinstance(guest_cast, list) else [])
        )

    def _lookup_show(self, identifiers: dict[str, str]) -> dict[str, Any] | None:
        for key, parameter in (("tvmaze", None), ("tvdb", "thetvdb"), ("imdb", "imdb")):
            value = identifiers.get(key)
            if not value:
                continue
            try:
                show = (
                    self._get(f"/shows/{value}")
                    if parameter is None
                    else self._get("/lookup/shows", {parameter: value})
                )
            except (httpx.HTTPError, ValueError):
                continue
            if isinstance(show, dict) and show.get("id"):
                return show
        return None

    @staticmethod
    def _photos(source: dict[str, Any]) -> list[str]:
        image = source.get("image") or {}
        url = image.get("original") or image.get("medium")
        return [url] if isinstance(url, str) and url.startswith("https://") else []

    def _people_from_cast(self, cast: list[dict[str, Any]]) -> list[PersonMetadata]:
        people: dict[int, PersonMetadata] = {}
        # TVmaze has one photo per character: when several actors play the role, it shows only one of them.
        players: dict[str, set[int]] = {}
        for item in cast:
            for photo in self._photos(item.get("character") or {}):
                players.setdefault(photo, set()).add((item.get("person") or {}).get("id"))
        for item in cast:
            person = item.get("person") or {}
            character = item.get("character") or {}
            if any(len(players[photo]) > 1 for photo in self._photos(character)):
                character = {**character, "image": None}
            person_id = person.get("id")
            if not person_id or not person.get("name"):
                continue
            urls, role_urls = self._photos(person), self._photos(character)
            role = character.get("name")
            if person_id not in people:
                people[person_id] = PersonMetadata(
                    external_id=f"tvmaze:{person_id}",
                    name=person["name"],
                    roles=[role] if role else [],
                    image_urls=urls,
                    role_image_urls=role_urls,
                )
            else:
                current = people[person_id]
                if role and role not in current.roles:
                    current.roles.append(role)
                current.image_urls.extend(url for url in urls if url not in current.image_urls)
                current.role_image_urls.extend(url for url in role_urls if url not in current.role_image_urls)
        return list(people.values())[: self.settings.metadata.max_cast]

    def get_person_images(self, person_id: str) -> list[str]:
        return []

    @classmethod
    def search_title(cls, media: MediaPayload) -> str | None:
        identity = episode_identity(media)
        return identity.title if identity else None

    @staticmethod
    def _clean_title(value: str) -> str:
        media = MediaPayload(file=value, title=value)
        identity = episode_identity(media)
        return identity.title if identity else " ".join(re.sub(r"[._]+", " ", value).split())

    @staticmethod
    def _normalize_title(value: str) -> str:
        return _normalize_name(value)

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        with httpx.Client(
            base_url=self.settings.metadata.tvmaze_base_url,
            headers={"Accept": "application/json", "User-Agent": "Kodi-XRay/0.1 (+local metadata cache)"},
            timeout=8,
            follow_redirects=True,
        ) as client:
            response = client.get(path, params=params)
            response.raise_for_status()
            return response.json()


class CompositeMetadataProvider(MetadataProvider):
    def __init__(self, settings: Settings):
        self.kodi = KodiMetadataProvider()
        self.tmdb = TmdbMetadataProvider(settings)
        self.tvmaze = TvmazeMetadataProvider(settings)
        self.tvdb = TvdbRoles()
        self.max_cast = settings.metadata.max_cast

    def resolve_media(self, media: MediaPayload) -> dict[str, Any]:
        return self.kodi.resolve_media(media)

    def get_crew(self, media: MediaPayload) -> list[dict[str, Any]]:
        try:
            crew = self.tmdb.get_crew(media)
        except httpx.HTTPError:
            crew = []
        if crew:
            return crew
        return self.kodi_crew(media)

    @staticmethod
    def kodi_crew(media: MediaPayload) -> list[dict[str, Any]]:
        # Fall back to the names Kodi knows; the add-on opens POV by name then.
        fallback = [{"id": None, "name": name, "job": "Director"} for name in media.director]
        fallback += [{"id": None, "name": name, "job": "Writer"} for name in media.writer]
        return fallback[: TmdbMetadataProvider.MAX_CREW]

    def series_cast(self, media: MediaPayload) -> list[PersonMetadata] | None:
        """A failed refresh must not clear the last successful series order."""
        if media.media_type != "episode" and episode_identity(media) is None:
            return []
        if not self.tmdb.token:
            return []
        try:
            show_id = media.show_unique_ids.get("tmdb") or self.tmdb._search_tv_id(episode_identity(media))
            return list(self.tmdb.series_cast_by_episodes(str(show_id))) if show_id else []
        except httpx.HTTPError:
            return None

    def get_cast(self, media: MediaPayload) -> list[PersonMetadata]:
        return self.session_cast(media)[0]

    def session_cast(self, media: MediaPayload) -> tuple[list[PersonMetadata], str, bool]:
        """Derive membership and scope from one lookup, including on transient failure."""
        with self.tmdb._cast_http_scope():
            return self._get_cast(media)

    def _get_cast(self, media: MediaPayload) -> tuple[list[PersonMetadata], str, bool]:
        identity = episode_identity(media)
        scope = "show" if media.media_type == "episode" or identity else "film"
        failed = False
        kodi_cast = self.kodi.get_cast(media)
        try:
            tmdb_cast = self.tmdb.get_cast(media)
            if tmdb_cast and identity and identity.season is not None and identity.episode is not None:
                scope = "episode"
        except httpx.HTTPError:
            failed = True
            tmdb_cast = []
        try:
            tvmaze_cast = self.tvmaze.get_cast(media)
        except (httpx.HTTPError, ValueError):
            tvmaze_cast = []
        fallback_cast = _merge_cast(tvmaze_cast, kodi_cast)
        if not tmdb_cast:
            return fallback_cast[: self.max_cast], scope, failed

        references = []
        show_id = media.show_unique_ids.get("tmdb")
        if show_id and fallback_cast:
            try:
                references = self.tmdb.reference_cast(show_id)
            except httpx.HTTPError:
                pass

        fallback_names = {_normalize_name(person.name) for person in fallback_cast}
        # Only while a name of Kodi's or TVmaze's is still nobody's: they serve nothing else.
        if fallback_names - {_normalize_name(person.name) for person in tmdb_cast + references}:
            self.tmdb.fill_aliases([person for person in tmdb_cast + references
                                    if _normalize_name(person.name) not in fallback_names])

        # Add reference metadata only for people already in the fallback cast;
        # someone credited elsewhere in the series is not necessarily in this episode.
        relevant_references = [
            person for person in references
            if fallback_names.intersection(
                _normalize_name(name) for name in [person.name] + person.name_aliases
            )
        ]
        return _merge_cast(
            _merge_cast(tmdb_cast, relevant_references), fallback_cast
        )[: self.max_cast], scope, failed

    def get_person_images(self, person_id: str) -> list[str]:
        return self.tmdb.get_person_images(person_id)

    def movie_roles(self, unique_ids: dict[str, str], own=None) -> list[tuple[str, str]]:
        """(actor, role photo) pairs of a movie; nothing without a key or an id to look it up by.
        `own` gets the movie's own as soon as they are known."""
        if not self.tvdb.key:
            return []
        imdb = unique_ids.get("imdb")
        if not imdb and unique_ids.get("tmdb") and self.tmdb.token:
            imdb = self.tmdb._get(f"/movie/{int(unique_ids['tmdb'])}/external_ids").get("imdb_id")
        return self.tvdb.movie(str(imdb), own) if imdb else []

    def show_roles(self, unique_ids: dict[str, str]) -> list[tuple[str, str]]:
        """The same for a whole show, by the show's own ids."""
        if not self.tvdb.key:
            return []
        def usable(found: dict[str, Any], suffix: str = "") -> list[str]:
            return [value if re.fullmatch(form, value := str(found.get(name + suffix) or "")) else ""
                    for name, form in (("tvdb", "[1-9][0-9]*"), ("imdb", "tt[0-9]+"))]

        ids, tmdb_id = usable(unique_ids), str(unique_ids.get("tmdb") or "")
        if not any(ids) and re.fullmatch("[1-9][0-9]*", tmdb_id) and self.tmdb.token:
            ids = usable(self.tmdb._get(f"/tv/{tmdb_id}/external_ids"), "_id")
        return self.tvdb.show(*ids)

    def person_info(self, person_id: str | None, name: str | None = None,
                    exclude: set[str] | None = None) -> dict[str, Any] | None:
        try:
            return self.tmdb.person_info(person_id, name, exclude)
        except httpx.HTTPError:
            return None


def _normalize_name(value: str) -> str:
    """Kodi's "Ismael Cruz Cordova" is TVmaze's "Ismael Cruz Córdova": one person, not two with one face."""
    return fold(value)


def _merge_cast(primary: list[PersonMetadata], secondary: list[PersonMetadata]) -> list[PersonMetadata]:
    merged: dict[str, PersonMetadata] = {}
    names: dict[str, str] = {}
    for person in primary + secondary:
        person_names = [_normalize_name(name) for name in [person.name] + person.name_aliases]
        matches = {names[name] for name in person_names if name in names}
        key = next(iter(matches)) if len(matches) == 1 else _normalize_name(person.name)
        known = merged.get(key)
        if known and known.external_id != person.external_id and any(
                known.external_id.startswith(site) and person.external_id.startswith(site) for site in ("tmdb:", "tvmaze:")):
            # Two people of one name in one title: their photos never mix. The other sources know
            # only the name; it stays the first billed's.
            key = person.external_id
        if key not in merged:
            merged[key] = PersonMetadata(
                external_id=person.external_id,
                name=person.name,
                roles=list(person.roles),
                image_urls=list(person.image_urls),
                role_image_urls=list(person.role_image_urls),
                external_aliases=list(person.external_aliases),
                name_aliases=list(person.name_aliases),
            )
        current = merged[key]
        current.roles.extend(role for role in person.roles if role not in current.roles)
        current.image_urls.extend(url for url in person.image_urls if url not in current.image_urls)
        current.role_image_urls.extend(url for url in person.role_image_urls if url not in current.role_image_urls)
        current.external_aliases.extend(
            value for value in [person.external_id] + person.external_aliases
            if value != current.external_id and value not in current.external_aliases
        )
        current.name_aliases.extend(
            value for value in [person.name] + person.name_aliases
            if value != current.name and value not in current.name_aliases
        )
        for name in person_names:
            if key == person.external_id:
                names.setdefault(name, key)
            else:
                names[name] = key
    return list(merged.values())
