"""Kodi owns HTTP authentication. A local service manages the current tab’s setup state."""
import json
import socket
import time

MOUNT = "/addons/webinterface.xray"
MAX_SIZE = 8192


def _request(action, session, body):
    import xbmcgui

    home = xbmcgui.Window(10000)
    if home.getProperty("XRay.Service") != "true":
        return 503, {}
    address = home.getProperty("XRay.WebBridge")
    if not address:
        home.setProperty("XRay.WebStart", "true")
        for _ in range(30):
            time.sleep(.05)
            address = home.getProperty("XRay.WebBridge")
            if address:
                break
    if not address:
        return 503, {}
    port, secret = address.split(":", 1)
    with socket.create_connection(("127.0.0.1", int(port)), timeout=2) as conn:
        # 1.4.3 (review D-16): a server waking on demand can take several requests to link.
        conn.settimeout(45)
        with conn.makefile("rb") as src:
            # Never send a credential to a different process reusing an old port.
            import hashlib
            import hmac
            import secrets
            challenge = secrets.token_hex(16).encode()
            conn.sendall(challenge+b"\n")
            if not hmac.compare_digest(src.readline(100).strip(), hmac.new(
                    secret.encode(), challenge, hashlib.sha256).hexdigest().encode()):
                return 503, {}
            conn.sendall(json.dumps([secret, action, session, body]).encode()+b"\n")
            return json.loads(src.readline(131072))


def _same_origin(origin, host):
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(origin)
        expected = urlsplit(parts.scheme + "://" + host)
        if (parts.scheme not in ("http", "https") or parts.path or parts.query or parts.fragment
                or parts.username is not None or expected.username is not None or not parts.hostname):
            return False
        default = 443 if parts.scheme == "https" else 80
        return parts.hostname == expected.hostname and (parts.port or default) == (expected.port or default)
    except ValueError:
        return False


def application(environ, start_response):
    from http.client import responses
    headers = {"Content-Type": "application/json", "X-Content-Type-Options": "nosniff",
               "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    status, payload = 404, {}
    try:
        path = environ.get("PATH_INFO") or "/"
        method = environ["REQUEST_METHOD"]
        if environ.get("SCRIPT_NAME") in ("", MOUNT) and not environ.get("QUERY_STRING"):
            if path == "/" and method in ("GET", "HEAD"):
                from xray_web_assets import render
                page, extra = render("kodi")
                headers.update(extra)
                headers["Content-Type"] = "text/html; charset=utf-8"
                status, payload = 200, page.encode("utf-8")
            elif path.startswith("/api/") and method == "POST":
                status = 403
                host = environ.get("HTTP_HOST", "")
                origin = environ.get("HTTP_ORIGIN", "")
                # Kodi Piers preserves hyphens in HTTP_* keys. Conventional
                # WSGI servers replace them with underscores.
                length = int(environ.get("CONTENT_LENGTH") or environ.get("HTTP_CONTENT-LENGTH") or 0)
                mime = environ.get("CONTENT_TYPE") or environ.get("HTTP_CONTENT-TYPE", "")
                client = environ.get("HTTP_X-XRAY", environ.get("HTTP_X_XRAY"))
                tab = environ.get("HTTP_X-XRAY-SESSION", environ.get("HTTP_X_XRAY_SESSION", ""))
                if (host and _same_origin(origin, host)
                        and client == "1"
                        and mime.partition(";")[0].strip().lower() == "application/json"
                        and 0 < length <= MAX_SIZE):
                    data = json.loads(environ["wsgi.input"].read(length))
                    if isinstance(data, dict):
                        status, payload = _request(path[5:], tab, data)
    except Exception:
        status, payload = 503, {}
    start_response(str(status) + " " + responses.get(status, "Error"), list(headers.items()))
    return [payload if isinstance(payload, bytes) else json.dumps(payload).encode()]
