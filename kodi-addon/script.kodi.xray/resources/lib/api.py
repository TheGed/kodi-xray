import base64
import http.client
import hashlib
import hmac
import ssl
import json
import os
import socket
import threading
import time
import urllib.parse
import uuid


class ApiError(RuntimeError):
    def __init__(self, message, status=None, refused=False, kind=None):
        super().__init__(message)
        self.status = status    # HTTP status when the server answered with an error
        self.refused = refused  # nothing listens at the address (connection refused)
        # What went wrong, for the toast: "refused", "unreachable" (no route, DNS,
        # bad address), "timeout", "http" (status is set), "token" (none set),
        # "stopping" or "invalid" (an answer that is not ours).
        self.kind = kind or ("refused" if refused else "http" if status else "invalid")


_OPEN = set()  # connections in flight, closed by close_all() when the service stops
_OPEN_LOCK = threading.Lock()
_CLOSED = threading.Event()  # set by close_all(): no request runs after it
CONNECT_TIMEOUT = 3.0  # an unreachable server must not outlive the service stop (Kodi allows 5 s)
REDIRECTS = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 3


def close_all():
    """End every request in flight at once (Kodi waits for the add-on's threads)."""
    _CLOSED.set()
    with _OPEN_LOCK:
        connections = list(_OPEN)
        _OPEN.clear()
    for connection in connections:
        sock = connection.sock  # the request thread can close it meanwhile
        try:
            if sock is not None:
                sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            connection.close()
        except Exception:
            pass


def _split(url):
    """(scheme, host, port) of an http(s) URL; ApiError for anything else."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        parts = port = None
    if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ApiError("backend unavailable: invalid server address", kind="unreachable")
    return parts.scheme, parts.hostname.lower(), port or (443 if parts.scheme == "https" else 80)


def _same_server(old, new):
    """Redirects are followed only on the same server, or from http to https of the same host."""
    old_scheme, old_host, old_port = _split(old)
    new_scheme, new_host, new_port = _split(new)
    if old_host != new_host:
        return False
    if old_scheme == new_scheme:
        return old_port == new_port
    return (old_scheme, new_scheme) == ("http", "https")


RAW_FRAME = "/api/v1/xray/frame/raw"  # engine-v29: the frame's own bytes, no Base64


class FrameImage:
    """Keep one capture for all attempts at matching it, in one form at a time: its own bytes
    for engines from 29, Base64 ASCII for older ones (made on the first send, not before)."""

    __slots__ = ("_pixels", "_encoded", "_packed", "_pack", "_lock")

    def __init__(self, pixels, pack=None):
        self._pixels = bytes(pixels)  # a snapshot: the capture buffer is not ours
        self._encoded = None
        self._pack = pack  # frame_pack.pack where the frame is worth packing
        self._packed = None  # engine 30: PNG strips, kept for a second look at the same capture
        self._lock = threading.Lock()  # a retry can send the same capture from another thread

    def body(self, payload):
        with self._lock:
            if self._encoded is None:
                self._encoded, self._pixels = base64.b64encode(self._pixels), None
            encoded = self._encoded
        # After 1.2.2: escaping an 11 MB Base64 string again dominated preparation
        # on Android. Only the standard Base64 alphabet is safe to insert directly.
        metadata = dict(payload)
        del metadata["image"]
        prefix = json.dumps(metadata, ensure_ascii=False).encode("utf-8")[:-1]
        return b"".join((prefix, b", " if metadata else b"", b'"image": "', encoded, b'"}'))

    def raw_body(self, payload):
        """(body parts, metadata length) for RAW_FRAME: the other fields as JSON, then the
        pixels. http.client sends the parts one after the other: no joined copy of the frame."""
        with self._lock:
            if self._pixels is None:
                self._pixels, self._encoded = base64.b64decode(self._encoded), None
            pixels = self._pixels
        metadata = dict(payload)
        del metadata["image"]
        prefix = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        return (prefix, pixels), len(prefix)

    def packed_body(self, payload):
        """raw_body with the pixels as PNG strips (engine 30, frame_pack); None when they can't be packed."""
        with self._lock:
            if self._packed is None and self._pack is not None and self._pixels is not None:
                self._packed = self._pack(self._pixels, payload.get("width") or 0, payload.get("height") or 0) or ()
            strips = self._packed
        if not strips:
            return None
        metadata = dict(payload, packed=[len(strip) for strip in strips])
        del metadata["image"]
        prefix = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        return (prefix, *strips), len(prefix)


class _PairedHTTPS(http.client.HTTPSConnection):
    """Give the engine time to wake only after the TCP listener has answered."""

    def connect(self):
        http.client.HTTPConnection.connect(self)
        if _CLOSED.is_set() or self.sock is None:
            self.close()
            raise ApiError("Kodi is stopping", kind="stopping")
        self.sock.settimeout(self.handshake_timeout)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.host, do_handshake_on_connect=False)
        self.sock.do_handshake()


class XRayApi:
    def __init__(self, base_url, token, timeout=5.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.steps = []  # (step, when it ended) of the requests so far, for the debug log

    def _step(self, name):
        self.steps.append((name, time.monotonic()))

    def get(self, path):
        return self.post(path, None)

    def _request(self, method, path, body=None, headers=None, limit=None):
        """(status, content type, body bytes), following up to 3 redirects on the same server.

        http.client does not follow redirects as urllib did. Our requests are JSON
        API calls, so the method and body are kept (except for 303)."""
        url = self.base_url + path
        for _ in range(MAX_REDIRECTS + 1):
            status, content_type, data, location = self._send(method, url, body, headers, limit)
            if status not in REDIRECTS or not location:
                return status, content_type, data
            target = urllib.parse.urljoin(url, location)
            if not _same_server(url, target):
                raise ApiError("backend unavailable: redirected to another server", kind="unreachable")
            if status == 303:
                method, body = "GET", None
            url = target
        raise ApiError("backend unavailable: too many redirects")

    def _send(self, method, url, body, headers, limit):
        """One request; the connection can be closed from another thread."""
        scheme, host, port = _split(url)
        if _CLOSED.is_set():
            raise ApiError("backend unavailable: Kodi is stopping", kind="stopping")
        parts = urllib.parse.urlsplit(url)
        cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        pin = getattr(self.token, "certificate", "")
        options = {}
        if pin:
            if scheme != "https" or _split(self.base_url) != (scheme, host, port):
                raise ApiError("Unexpected paired server address")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE  # Pinned certificate checked before any header.
            options["context"] = context
        if scheme == "https" and self.token.startswith("xrd1_"):
            cls = _PairedHTTPS
        connection = cls(host, port, timeout=min(self.timeout, CONNECT_TIMEOUT), **options)
        if cls is _PairedHTTPS:
            connection.handshake_timeout = max(self.timeout, 12.0)
        target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        with _OPEN_LOCK:
            _OPEN.add(connection)
        try:
            try:
                connection.connect()
            except (socket.timeout, TimeoutError) as exc:  # nothing answered: not a slow server
                raise ApiError("backend unavailable: no answer ({})".format(exc), kind="unreachable")
            connection.auto_open = 0  # closed by close_all(): fail, don't connect again
            if _CLOSED.is_set():
                raise ApiError("backend unavailable: Kodi is stopping", kind="stopping")
            sock = connection.sock
            if sock is None:
                raise ApiError("backend unavailable: connection closed", kind="stopping")
            if pin and not hmac.compare_digest(hashlib.sha256(sock.getpeercert(True)).hexdigest(), pin):
                raise ApiError("The server identity changed")
            sock.settimeout(self.timeout)
            self._step("connect")
            connection.request(method, target, body=body, headers=headers or {})
            self._step("send")
            response = connection.getresponse()
            self._step("answer")
            data = response.read() if limit is None else response.read(limit)
            return response.status, response.getheader("Content-Type", ""), data, response.getheader("Location")
        except ApiError:
            raise
        except ConnectionRefusedError as exc:
            raise ApiError("backend unavailable: {}".format(exc), refused=True)
        except (socket.timeout, TimeoutError) as exc:
            raise ApiError("backend unavailable: timed out ({})".format(exc), kind="timeout")
        except (http.client.HTTPException, ConnectionResetError, ConnectionAbortedError, ValueError) as exc:
            raise ApiError("backend unavailable: {}".format(exc), kind="invalid")
        except OSError as exc:  # no route, DNS failure, network down
            raise ApiError("backend unavailable: {}".format(exc),
                           kind="stopping" if _CLOSED.is_set() else "unreachable")
        finally:
            with _OPEN_LOCK:
                _OPEN.discard(connection)
            connection.close()

    @staticmethod
    def _frame_body(headers, parts):
        body, length = parts
        headers.update({"Content-Type": "application/octet-stream", "X-Metadata-Length": str(length),
                        "Content-Length": str(sum(len(part) for part in body))})
        return body

    def put(self, path, payload):
        return self.post(path, payload, method="PUT")

    def post(self, path, payload, method=None, packed=False):
        image = payload.get("image") if isinstance(payload, dict) else None
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                   "User-Agent": "Kodi-XRay/0.1"}
        if path == RAW_FRAME and not isinstance(image, FrameImage):
            path = "/api/v1/xray/frame"  # only a kept capture goes as raw bytes
        if path == RAW_FRAME:
            parts = image.packed_body(payload) if packed else None
            packed = parts is not None
            body = self._frame_body(headers, parts or image.raw_body(payload))
        elif path == "/api/v1/xray/frame" and isinstance(image, FrameImage):
            body = image.body(payload)
        else:
            body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._step("pack")
        status, _type, data = self._request(method or ("GET" if payload is None else "POST"), path, body, headers)
        if path == RAW_FRAME and packed and status == 422:
            # An engine older than it said takes only the frame's own bytes.
            body = self._frame_body(headers, image.raw_body(payload))
            status, _type, data = self._request(method or "POST", path, body, headers)
        if path == RAW_FRAME and status in (404, 405):
            # An engine older than it said (a server swapped back mid-session): the JSON frame once.
            headers.update({"Content-Type": "application/json"})
            headers.pop("X-Metadata-Length", None)
            headers.pop("Content-Length", None)
            path, body = "/api/v1/xray/frame", image.body(payload)
            status, _type, data = self._request(method or "POST", path, body, headers)
        if status >= 400:
            try:
                detail = json.loads(data.decode("utf-8")).get("detail", "request failed")
            except Exception:
                detail = "request failed"
            raise ApiError("backend returned {}: {}".format(status, detail), status=status)
        try:
            return json.loads(data.decode("utf-8"))
        except ValueError as exc:
            raise ApiError("backend unavailable: {}".format(exc))

    def check_connection(self):
        """One bounded, authenticated request. Setup never forwards a token to a redirect."""
        status, mime, data, _ = self._send(
            "GET", self.base_url + "/api/v1/ping?identity=true", None,
            {"Authorization": "Bearer " + self.token, "User-Agent": "Kodi-XRay/0.1"}, 4097)
        if status != 200:
            raise ApiError("connection check failed", status=status)
        if len(data) <= 4096 and mime.partition(";")[0].strip().lower() == "application/json":
            try:
                answer = json.loads(data.decode("utf-8"))
            except (ValueError, RecursionError):
                answer = None
            # Engines up to 24 ignore the query and return the original empty object.
            if answer == {} or (isinstance(answer, dict) and set(answer) == {"external_engine"}
                                and isinstance(answer["external_engine"], dict)):
                return answer.get("external_engine")
        raise ApiError("invalid ping response")

    def download_portrait(self, actor_id, target):
        path = "/api/v1/people/{}/portrait".format(urllib.parse.quote(str(actor_id), safe=""))
        status, content_type, data = self._request(
            "GET", path, headers={"Authorization": "Bearer " + self.token, "User-Agent": "Kodi-XRay/0.1"},
            limit=3 * 1024 * 1024 + 1,
        )
        if status >= 400:
            raise ApiError("portrait unavailable: {}".format(status), status=status)
        if not content_type.startswith("image/") or len(data) > 3 * 1024 * 1024:
            raise ApiError("portrait response is invalid")
        # A half-written file must never pass as a portrait; its own name per download (1.4.6:
        # photos come in at once, and two presses can fetch the same one).
        partial = "{}.{}.tmp".format(target, uuid.uuid4().hex[:12])
        try:
            with open(partial, "wb") as handle:
                handle.write(data)
            os.replace(partial, target)
        except OSError as exc:
            try:
                os.unlink(partial)
            except OSError:
                pass
            raise ApiError("portrait unavailable: {}".format(exc))
