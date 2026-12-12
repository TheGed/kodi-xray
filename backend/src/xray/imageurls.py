"""Cast photo addresses that may be kept and shown (review #5).

Kodi's cast thumbnails can be local paths with a user and password (smb://user:pass@nas/...) or
signed links (a key in the query). Only plain public HTTPS addresses are used: no user, no query.
The add-on checks the same before it sends anything."""
from __future__ import annotations

from urllib.parse import unquote, urlsplit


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
