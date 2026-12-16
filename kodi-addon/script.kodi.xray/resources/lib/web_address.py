"""Local Kodi-side discovery. This module is outside the webinterface package."""

import ipaddress
import json
from dataclasses import dataclass
from typing import Optional

# Discovery runs on the Kodi service side, outside the companion import path.
MOUNT = "/addons/webinterface.xray"

SETTING_ENABLED = "services.webserver"
SETTING_PORT = "services.webserverport"
SETTING_TLS = "services.webserverssl"
SETTING_AUTH = "services.webserverauthentication"


@dataclass(frozen=True)
class Endpoint:
    state: str
    url: Optional[str] = None
    authentication: Optional[bool] = None


def _read_setting(kodi, setting):
    command = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "Settings.GetSettingValue",
        "params": {"setting": setting},
    }
    try:
        response = json.loads(kodi.executeJSONRPC(json.dumps(command)))
        if response.get("id") != command["id"] or "error" in response:
            return None
        return response["result"]["value"]
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        return None


def configured_endpoint(kodi):
    """Return a candidate from non-secret settings and a local address."""
    enabled = _read_setting(kodi, SETTING_ENABLED)
    if enabled is False:
        return Endpoint("disabled")
    if enabled is not True:
        return Endpoint("unavailable")
    port = _read_setting(kodi, SETTING_PORT)
    tls = _read_setting(kodi, SETTING_TLS)
    auth = _read_setting(kodi, SETTING_AUTH)
    if type(port) is not int or not 1 <= port <= 65535 or type(tls) is not bool:
        return Endpoint("unavailable")
    if type(auth) is not bool:
        return Endpoint("unavailable")

    try:
        raw = kodi.getIPAddress()
        if not isinstance(raw, str) or "%" in raw:
            return Endpoint("unavailable")
        address = ipaddress.ip_address(raw)
    except (RuntimeError, ValueError):
        return Endpoint("unavailable")
    if address.version == 6 and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        address.is_loopback
        or address.is_unspecified
        or address.is_multicast
        or address.is_link_local
        or str(address) == "255.255.255.255"
    ):
        return Endpoint("unavailable")

    scheme = "https" if tls else "http"
    host = f"[{address}]" if address.version == 6 else str(address)
    return Endpoint("configured", f"{scheme}://{host}:{port}{MOUNT}/", auth)
