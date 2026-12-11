"""Helpers that keep stream credentials out of logs, the cache and API responses.

Debrid/CDN stream URLs (for example TorBox) carry the account token in the query
string. The backend never needs it: frames come from Kodi screenshots, and media
identity comes from TMDb/IMDb/TVDb ids. Anything URL-shaped that might still
arrive is reduced to scheme, host and path before it is stored or echoed.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

REDACTED = "REDACTED"


def redact_url(value: str | None) -> str:
    """Drop userinfo, query and fragment from network URLs.

    Local paths and nfs:// URLs without a query are returned unchanged, so the
    upstream NFS mode keeps its exact paths.
    """
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return REDACTED
    if not parsed.scheme or len(parsed.scheme) == 1:  # plain or Windows drive path
        return value
    has_secret = parsed.username or parsed.password or parsed.query or parsed.fragment
    if not has_secret:
        return value
    host = parsed.hostname or ""
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    suffix = "?" + REDACTED if parsed.query or parsed.fragment else ""
    return urlunsplit((parsed.scheme, host, parsed.path, "", "")) + suffix


def media_identity_key(media: Any) -> str:
    """Stable cache key for a title, independent of how or where it is streamed.

    Stream URLs change per session (new CDN node, new token), so the key is built
    from metadata ids instead of the file. Raises ValueError when the item carries
    nothing usable.
    """
    unique_ids = {k: str(v) for k, v in (media.unique_ids or {}).items() if v}
    show_ids = {k: str(v) for k, v in (media.show_unique_ids or {}).items() if v}
    identity: dict[str, Any] = {
        "type": media.media_type,
        "ids": dict(sorted(unique_ids.items())),
        "show_ids": dict(sorted(show_ids.items())),
        "season": media.season,
        "episode": media.episode,
    }
    if not unique_ids and not show_ids:
        if not media.title:
            raise ValueError("media has no ids or title to identify it")
        identity.update({"title": media.title, "year": media.year, "show": media.show})
    blob = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(("screen\0" + blob).encode("utf-8")).hexdigest()
