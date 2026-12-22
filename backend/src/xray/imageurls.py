"""Cast photo addresses that may be kept and shown (review #5).

Kodi's cast thumbnails can be local paths with a user and password (smb://user:pass@nas/...) or
signed links (a key in the query). Only plain public HTTPS addresses are used: no user, no query.
The add-on checks the same before it sends anything."""
from __future__ import annotations

from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import unquote, urlsplit


def no_cookies() -> CookieJar:
    """For a client several threads share: nothing a site sets goes along with the next request."""
    return CookieJar(DefaultCookiePolicy(allowed_domains=[]))


def unwrap(value: str) -> str:
    """Kodi's image://<quoted url>/ form, unwrapped."""
    if value.startswith("image://"):
        value = unquote(value[8:])
        if value.endswith("/"):
            value = value[:-1]
    return value


def shareable(value: str) -> bool:
    try:
        parsed = urlsplit(unwrap(str(value)))
    except ValueError:
        return False
    return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
            and parsed.password is None and not parsed.query and not parsed.fragment)


ROLE_PHOTO_HOSTS = ("static.tvmaze.com", "artworks.thetvdb.com")


def is_role_photo(value: str) -> bool:
    """Kodi's TVmaze and TheTVDB scrapers give an actor the picture of the character they play."""
    return urlsplit(unwrap(str(value))).hostname in ROLE_PHOTO_HOSTS


PHOTO_SITES = {"image.tmdb.org": "TMDb", "static.tvmaze.com": "TVmaze", "artworks.thetvdb.com": "TheTVDB"}


def photo_site(value: str) -> str:
    """Where a photo came from, as the add-on shows it."""
    host = urlsplit(unwrap(str(value))).hostname or ""
    return PHOTO_SITES.get(host, host.removeprefix("www."))


def photo_key(value: str) -> str:
    """One key for every size of one TMDb photo. A TMDb image address is base + size + file_path
    (TMDb "Images" guide), so .../original/x.jpg and .../w300/x.jpg are the same photo (phase 5/7
    assessment, M2: kept twice they used two reference slots and gave one photo two chances)."""
    try:
        parsed = urlsplit(unwrap(str(value)))
    except ValueError:
        return str(value)
    if parsed.hostname == "image.tmdb.org" and parsed.path.startswith("/t/p/") and parsed.path.count("/") == 4:
        return "tmdb:" + parsed.path.rsplit("/", 1)[1]
    return str(value)


def better_size(kept: str, other: str) -> bool:
    """True when `other` should replace `kept`, two sizes of one photo: a sized one (w300) is
    kept rather than the original (enough for SFace's 112 px crop)."""
    return "/t/p/original/" in kept and "/t/p/original/" not in other
