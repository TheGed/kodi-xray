"""Picture source: Video file. The face engine reads the paused frame from the video file
itself, not from a screenshot, and it gets the file from here: a small HTTP server inside
the add-on that serves only the video Kodi is playing.

Kodi opens the file (xbmcvfs), so every source Kodi plays from works: SMB, NFS, UPnP, WebDAV,
FTP, local disks, with the passwords saved in Kodi. Those never leave Kodi: the engine only
gets a random address (192 random bits), valid for this video while it plays, and nothing
else is served. Callers from public internet addresses are refused outright. The address is
the key, not the caller's IP: the engine's requests can arrive from another address than the
one in Settings (Docker, Tailscale subnet routes, several network cards).
The server runs only during playback. Automatic starts it on demand for a Video file request.
"""
import collections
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

BLOCK = 1 << 20  # the file is read and kept in blocks of this size, from block boundaries
IDLE_CLOSE = 60.0  # seconds: a kept handle is closed once the engine has not asked for this long
# Blocks of the shared video kept in memory: an https stream costs about 1.2 s for every
# seek (a new connection to the server; CB1, 2026-12-13), and FFmpeg asks for
# the file's start and its index again for every frame. Dropped when the video changes.
CACHE_BYTES = 32 << 20
# A range this far ahead of the kept handle is read through instead of sought: at 13.5 MB/s
# that is under 0.6 s, against 1.2 s for a new connection.
SKIP_FORWARD = 8 << 20
# Open handles kept between ranges. FFmpeg opens the next range before it closes the last
# one, so with a single kept handle every seek also paid for opening the file again (0.8 s
# on an https stream).
KEEP_HANDLES = 3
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
        # 1.2.0: a range already in memory is served without opening the video in Kodi (an open
        # costs about 0.8 s on a web stream): the handle is taken only for a block not kept.
        size = owner.known_size(share)
        reader = None
        if size is None:
            reader, size = owner.take_handle(share, _first_byte(self.headers.get("Range")))
        answered = False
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
                # The first block before the 206: a range that can't be reached is a 500, never
                # bytes from another offset (review #11).
                first_block, reader = owner.read_block(share, reader, start // BLOCK, size) if body else (b"", reader)
                self.send_response(206)
                self.send_header("Content-Range", "bytes {}-{}/{}".format(start, end, size))
            else:
                first_block, reader = owner.read_block(share, reader, 0, size) if body else (b"", reader)
                self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            answered = True
            if not body:
                return
            # The whole range asked for: FFmpeg stops reading (closes) once it has its frame.
            at, block = start, first_block
            while at <= end and block:
                base = (at // BLOCK) * BLOCK
                piece = block[at - base:min(len(block), end - base + 1)]
                if not piece:
                    break
                self.wfile.write(piece)
                at += len(piece)
                if at > end or not owner.is_shared(share):
                    break
                block, reader = owner.read_block(share, reader, at // BLOCK, size)
        except _SeekFailed:
            reader = None  # closed: never served from another offset under a 206 (review #11)
            if not answered:
                self._fail(500)
            # else: the body stops short of its Content-Length, so the engine sees a failed read
        except (ConnectionError, OSError):
            pass  # the engine closed the connection: normal after a seek
        finally:
            if reader is not None:
                owner.give_back(share, reader)

    def _fail(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _first_byte(ranged):
    """Where a Range header starts (0 without one), to pick the kept handle nearest to it."""
    ranged = (ranged or "").strip()
    if ranged.startswith("bytes="):
        first = ranged[6:].split(",")[0].partition("-")[0]
        if first.isdigit():
            return int(first)
    return 0


class _SeekFailed(Exception):
    """Neither the kept handle nor a new one reached the byte asked for (both are closed)."""


class _Reader:
    """An open xbmcvfs file and where it stands. Reads always start at a block boundary, so
    the position is known without asking Kodi (None: unknown, the next read seeks)."""

    def __init__(self, handle, position=0):
        self.handle, self.position = handle, position

    def read(self, count):
        """Exactly `count` bytes, or fewer only at the end of the file."""
        parts, left = [], count
        while left > 0:
            data = self.handle.readBytes(left)
            if not data:
                break
            parts.append(bytes(data))
            left -= len(data)
        data = b"".join(parts)
        self.position = None if self.position is None else self.position + len(data)
        return data

    def close(self):
        _close(self.handle)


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
        self._size = None  # the shared video's size, once known
        self._epoch = 0    # one per playback (see epoch)
        self._start_lock = threading.Lock()  # start and stop one at a time (review: never two servers)
        # Open handles (and the file's size) kept for the video being served: FFmpeg asks for
        # several ranges per frame, and opening the file again for each one costs a round trip to
        # the NAS (SMB/NFS) or the web server every time. A handle is never shared by two
        # requests at once.
        self._idle = []  # (path, reader, size, since), at most KEEP_HANDLES
        self._blocks = collections.OrderedDict()  # (path, index) -> bytes, least recently used first
        self._block_bytes = 0

    def take_handle(self, path, start=0):
        """An open handle on `path` and its size: a kept one when one is free (the one that
        stands at or just before `start`, so it reads on without a seek), else a new one."""
        now = time.monotonic()
        with self._lock:
            stale = [kept for kept in self._idle if kept[0] != path or now - kept[3] >= IDLE_CLOSE]
            fresh = [kept for kept in self._idle if kept not in stale]
            chosen = None
            if fresh:
                block = (start // BLOCK) * BLOCK

                def cost(kept):
                    at = kept[1].position
                    return 0 if at is not None and 0 <= block - at <= SKIP_FORWARD else 1

                chosen = min(fresh, key=cost)
                fresh.remove(chosen)
            self._idle = fresh
        for kept in stale:
            kept[1].close()
        if chosen is not None:
            return chosen[1], chosen[2]
        handle = xbmcvfs.File(path)
        try:
            size = handle.size()
        except Exception:
            _close(handle)
            raise
        with self._lock:
            if self._path == path and size and size > 0:
                self._size = size
        return _Reader(handle), size

    def known_size(self, path):
        """The shared video's size once a handle has told it (None before)."""
        with self._lock:
            return self._size if self._path == path else None

    def give_back(self, path, reader):
        """Keep the handle for the next range of the same video; anything else is closed."""
        try:
            size = reader.handle.size()
        except Exception:
            size = None
        with self._lock:
            # Shared and kept under the same lock: an unshare in between never leaves the old
            # video's handle kept (review).
            if size is not None and size > 0 and self._path == path and self._token is not None \
                    and len(self._idle) < KEEP_HANDLES:
                self._idle.append((path, reader, size, time.monotonic()))
                reader = None
        if reader is not None:
            reader.close()

    def read_block(self, path, reader, index, size):
        """Block `index` of the video (BLOCK bytes, fewer at the end) and the reader to go on
        with: from memory when it was read before, else from Kodi. Raises _SeekFailed when the
        block can't be reached; the reader is closed then."""
        key = (path, index)
        with self._lock:
            data = self._blocks.get(key)
            if data is not None:
                self._blocks.move_to_end(key)
                return data, reader
        offset = index * BLOCK
        if offset >= size:
            return b"", reader
        if reader is None:  # all from memory so far: a handle only now
            reader, _size = self.take_handle(path, offset)
        ahead = offset - reader.position if reader.position is not None else -1
        if 0 < ahead <= SKIP_FORWARD:
            # Read through to it: cheaper than a new connection, and the blocks are kept.
            while reader.position < offset:
                skipped = reader.position // BLOCK
                data = reader.read(min(BLOCK, size - reader.position))
                if len(data) < min(BLOCK, size - skipped * BLOCK):
                    reader.position = None
                    break
                self._keep(path, skipped, data)
        if reader.position != offset:
            reader = self._seek(path, reader, offset)
        data = reader.read(min(BLOCK, size - offset))
        if len(data) == min(BLOCK, size - offset):
            self._keep(path, index, data)
        else:
            reader.position = None  # a short read: where it stands is not known
        return data, reader

    @staticmethod
    def _seek(path, reader, offset):
        """`reader` at byte `offset`. One that can't seek is swapped for a new one."""
        try:
            if reader.handle.seek(offset, 0) == offset:
                reader.position = offset
                return reader
        except Exception:
            pass
        reader.close()
        fresh = _Reader(xbmcvfs.File(path), None)
        try:
            if fresh.handle.seek(offset, 0) == offset:
                fresh.position = offset
                return fresh
        except Exception:
            pass
        fresh.close()
        raise _SeekFailed(offset)

    def _keep(self, path, index, data):
        if CACHE_BYTES <= 0:
            return
        with self._lock:
            if self._path != path or (path, index) in self._blocks:
                return
            self._blocks[(path, index)] = data
            self._block_bytes += len(data)
            while self._block_bytes > CACHE_BYTES and self._blocks:
                _key, dropped = self._blocks.popitem(last=False)
                self._block_bytes -= len(dropped)

    def prefetch(self, path):
        """Read the first and the last block of the shared video into memory: the header
        and (mostly) the index, which FFmpeg reads before anything else."""
        if not self.is_shared(path):
            return
        reader, size = self.take_handle(path, 0)
        try:
            if size and size > 0:
                for index in sorted({0, (size - 1) // BLOCK}):
                    if not self.is_shared(path):
                        break
                    _data, reader = self.read_block(path, reader, index, size)
        except _SeekFailed:
            reader = None  # closed
        finally:
            if reader is not None:
                self.give_back(path, reader)

    def _drop_blocks(self):
        with self._lock:
            self._blocks.clear()
            self._block_bytes = 0

    def _drop_idle(self):
        with self._lock:
            idle, self._idle = self._idle, []
        for kept in idle:
            kept[1].close()

    def tidy(self):
        """Close a kept handle nobody has used for a while (the service calls this now and then)."""
        now = time.monotonic()
        with self._lock:
            idle = [kept for kept in self._idle if now - kept[3] >= IDLE_CLOSE]
            self._idle = [kept for kept in self._idle if kept not in idle]
        for kept in idle:
            kept[1].close()

    def running(self):
        return self._server is not None

    def start(self, bind):
        """Listen on `bind` ("127.0.0.1" for the engine on this device, "0.0.0.0" for a server
        on the network) at a free port; a running server on another address is replaced."""
        with self._start_lock:
            with self._lock:
                if self._server is not None and self._bind == bind:
                    return
            self._stop(new_epoch=False)  # the same playback goes on, on another address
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
        with self._start_lock:
            self._stop()

    def _stop(self, new_epoch=True):
        with self._lock:
            server, self._server, self._bind = self._server, None, None
            self._path = self._token = self._size = None
            if new_epoch:
                self._epoch += 1
        self._drop_idle()
        self._drop_blocks()
        if server is not None:
            try:
                server.shutdown()
                server.close_connections()
                server.server_close()
            except Exception:
                pass
            xbmc.log("Kodi X-Ray: video file server stopped", xbmc.LOGINFO)

    def epoch(self):
        """A new one for every playback (the service asks at its start); a stop ends it."""
        with self._lock:
            self._epoch += 1
            return self._epoch

    def share(self, path, epoch=None):
        """Serve `path`; the address path and port to give the engine. A new video gets a new
        random address, the old one stops working at once. With `epoch`: only while that
        playback is still the one (None otherwise), so a late warm-up never shares an old video."""
        with self._lock:
            if epoch is not None and epoch != self._epoch:
                return None
            if self._server is None:
                raise RuntimeError("the video file server is not running")
            new = path != self._path or self._token is None
            if new:
                self._path, self._token, self._size = path, secrets.token_urlsafe(24), None
            address = "/{}/video".format(self._token), self._server.server_address[1]
        if new:
            self._drop_idle()  # the old video's handle
            self._drop_blocks()
        return address

    def unshare(self):
        """Playback stopped: the address stops working."""
        with self._lock:
            self._path = self._token = self._size = None
            self._epoch += 1
        self._drop_idle()
        self._drop_blocks()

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
