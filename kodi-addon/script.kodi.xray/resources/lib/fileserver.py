"""Picture source: Video file. The face engine reads the paused frame from the video file
itself, not from a screenshot, and it gets the file from here: a small HTTP server inside
the add-on that serves only the video Kodi is playing.

Kodi opens the file (xbmcvfs), so every source Kodi plays from works: SMB, NFS, UPnP, WebDAV,
FTP, local disks, with the passwords saved in Kodi. Those never leave Kodi: the engine only
gets a random address (192 random bits), valid for this video while it plays, and nothing
else is served. Callers from public internet addresses are refused outright. The address is
the key, not the caller's IP: the engine's requests can arrive from another address than the
one in Settings (Docker, Tailscale subnet routes, several network cards).
The server runs only while Picture source is Video file.
"""
import hmac
import http.server
import ipaddress
import secrets
import socket
import threading
import time
import urllib.parse

import xbmc
import xbmcvfs

CHUNK = 1 << 20
IDLE_CLOSE = 60.0  # seconds: a kept handle is closed once the engine has not asked for this long
SHARED_SPACE = ipaddress.ip_network("100.64.0.0/10")  # Tailscale and other VPNs


def home_address(client):
    """This device, the home network or a VPN: never the public internet."""
    try:
        address = ipaddress.ip_address(client)
    except ValueError:
        return False
    if getattr(address, "ipv4_mapped", None):
        address = address.ipv4_mapped
    return address.is_private or address.is_loopback or address.is_link_local or address in SHARED_SPACE


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "KodiXRay"
    # A caller that stops sending or reading never holds a thread and a file handle for long
    # (review #12): every read and write of the connection gives up after this many seconds.
    timeout = 30

    def log_message(self, *_args):
        pass  # the address holds the token: never in Kodi's log

    def end_headers(self):
        # One request per connection, said out loud: FFmpeg otherwise takes a finished
        # range for a reusable connection, finds it closed and falls back to reading the
        # whole file from the start instead of seeking (minutes instead of a second).
        self.send_header("Connection", "close")
        self.close_connection = True
        super().end_headers()

    def do_HEAD(self):
        self._serve(body=False)

    def do_GET(self):
        self._serve(body=True)

    def _serve(self, body):
        owner = self.server.owner
        share = owner.share_for(self.client_address[0], self.path)
        if share is None:
            self._fail(404)
            return
        handle, size = owner.take_handle(share)
        try:
            if not size or size < 0:
                self._fail(501)  # a stream with no size (Live TV): the engine can't seek in it
                return
            start, end = 0, size - 1
            ranged = (self.headers.get("Range") or "").strip()
            if ranged.startswith("bytes="):
                first, _, last = ranged[6:].split(",")[0].partition("-")
                try:
                    if first:
                        start = int(first)
                        end = min(int(last), size - 1) if last else size - 1
                    else:  # the last N bytes
                        start, end = max(0, size - int(last)), size - 1
                except ValueError:
                    self._fail(416)
                    return
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */{}".format(size))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                handle = self._at(owner, share, handle, start)
                self.send_response(206)
                self.send_header("Content-Range", "bytes {}-{}/{}".format(start, end, size))
            else:
                handle = self._at(owner, share, handle, 0)
                self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            if not body:
                return
            # The whole range asked for: FFmpeg stops reading (closes) once it has its frame.
            left = end - start + 1
            while left > 0 and owner.is_shared(share):
                data = handle.readBytes(min(CHUNK, left))
                if not data:
                    break
                self.wfile.write(data)
                left -= len(data)
        except _SeekFailed:
            handle = None  # closed: never served from another offset under a 206 (review #11)
            self._fail(500)
        except (ConnectionError, OSError):
            pass  # the engine closed the connection: normal after a seek
        finally:
            if handle is not None:
                owner.give_back(share, handle)

    @staticmethod
    def _at(owner, share, handle, start):
        """`handle` at byte `start`. Always seek: a kept handle is still where the last range
        ended, 0 included (CB1, 2026-12-12). One that can't seek is swapped for a new one."""
        try:
            if handle.seek(start, 0) == start:
                return handle
        except Exception:
            pass
        _close(handle)
        handle = xbmcvfs.File(share)
        try:
            if handle.seek(start, 0) == start:
                return handle
        except Exception:
            pass
        _close(handle)
        raise _SeekFailed(start)

    def _fail(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _SeekFailed(Exception):
    """Neither the kept handle nor a new one reached the byte asked for (both are closed)."""


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    MAX_CONNECTIONS = 8  # FFmpeg uses one or two at a time; more are refused (review #12)

    def server_activate(self):
        super().server_activate()
        self._slots = threading.BoundedSemaphore(self.MAX_CONNECTIONS)
        self._open = set()
        self._open_lock = threading.Lock()

    def verify_request(self, request, client_address):
        return self._slots.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        with self._open_lock:
            self._open.add(request)
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._open_lock:
                self._open.discard(request)
            self._slots.release()

    def close_connections(self):
        """Stopping: the connections still open end now, not at their timeout."""
        with self._open_lock:
            open_now = list(self._open)
        for request in open_now:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class FileServer:
    """Started and stopped by the service as Picture source changes (see Controller)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._server = None
        self._bind = None
        self._path = None
        self._token = None
        # One open handle (and the file's size) kept for the video being served: FFmpeg asks for
        # several ranges per frame, and opening the file again for each one costs a round trip to
        # the NAS every time (SMB/NFS). Never shared by two requests at once.
        self._idle = None  # (path, handle, size, since)

    def take_handle(self, path):
        """An open handle on `path` and its size: the kept one when it is free, else a new one."""
        with self._lock:
            idle, self._idle = self._idle, None
        if idle is not None:
            if idle[0] == path and time.monotonic() - idle[3] < IDLE_CLOSE:
                return idle[1], idle[2]
            _close(idle[1])
        handle = xbmcvfs.File(path)
        try:
            return handle, handle.size()
        except Exception:
            _close(handle)
            raise

    def give_back(self, path, handle):
        """Keep the handle for the next range of the same video; anything else is closed."""
        try:
            size = handle.size()
        except Exception:
            size = None
        keep = size is not None and size > 0 and self.is_shared(path)
        with self._lock:
            if keep and self._idle is None:
                self._idle, handle = (path, handle, size, time.monotonic()), None
        if handle is not None:
            _close(handle)

    def _drop_idle(self):
        with self._lock:
            idle, self._idle = self._idle, None
        if idle is not None:
            _close(idle[1])

    def tidy(self):
        """Close a kept handle nobody has used for a while (the service calls this now and then)."""
        with self._lock:
            idle = self._idle
            if idle is None or time.monotonic() - idle[3] < IDLE_CLOSE:
                return
            self._idle = None
        _close(idle[1])

    def running(self):
        return self._server is not None

    def start(self, bind):
        """Listen on `bind` ("127.0.0.1" for the engine on this device, "0.0.0.0" for a server
        on the network) at a free port; a running server on another address is replaced."""
        with self._lock:
            if self._server is not None and self._bind == bind:
                return
        self.stop()
        server = _Server((bind, 0), _Handler)
        server.owner = self
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5},
                                  name="kodi-xray-files", daemon=True)
        with self._lock:
            self._server, self._bind = server, bind
        thread.start()
        xbmc.log("Kodi X-Ray: video file server on {} port {}".format(bind, server.server_address[1]),
                 xbmc.LOGINFO)

    def stop(self):
        with self._lock:
            server, self._server, self._bind = self._server, None, None
            self._path = self._token = None
        self._drop_idle()
        if server is not None:
            try:
                server.shutdown()
                server.close_connections()
                server.server_close()
            except Exception:
                pass
            xbmc.log("Kodi X-Ray: video file server stopped", xbmc.LOGINFO)

    def share(self, path):
        """Serve `path`; the address path and port to give the engine. A new video gets a new
        random address, the old one stops working at once."""
        with self._lock:
            if self._server is None:
                raise RuntimeError("the video file server is not running")
            new = path != self._path or self._token is None
            if new:
                self._path, self._token = path, secrets.token_urlsafe(24)
            address = "/{}/video".format(self._token), self._server.server_address[1]
        if new:
            self._drop_idle()  # the old video's handle
        return address

    def unshare(self):
        """Playback stopped: the address stops working."""
        with self._lock:
            self._path = self._token = None
        self._drop_idle()

    def share_for(self, client, request_path):
        with self._lock:
            token, path = self._token, self._path
        if not token or not home_address(client):
            return None
        if not hmac.compare_digest(urllib.parse.urlsplit(request_path).path, "/{}/video".format(token)):
            return None
        return path

    def is_shared(self, path):
        with self._lock:
            return self._path == path and self._token is not None


def _close(handle):
    try:
        handle.close()
    except Exception:
        pass


def kodi_address(backend_url):
    """This device's address on the route to the engine: the one the engine can reach it at
    (with a Tailscale subnet route that is the Tailscale address, not the 192.168 one).
    Raises OSError when the engine's address can't be found."""
    host = urllib.parse.urlsplit(backend_url).hostname or ""
    engine_ip = socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]
    if engine_ip.startswith("127."):
        return "127.0.0.1"
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((engine_ip, 9))  # UDP: nothing is sent, only the route is chosen
        return probe.getsockname()[0]
    finally:
        probe.close()
