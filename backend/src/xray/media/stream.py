"""Frames read from the video file itself, through the Kodi add-on (Picture source: Video file).

The add-on serves only the video it is playing, at a random address, from Kodi's own file
system: every source Kodi can open (SMB, NFS, UPnP, WebDAV, local disks...) with the passwords
saved in Kodi, which never leave it. Engine 20 keeps the video open while it plays (the add-on
opens it ahead at playback start and closes it at the end): an X-Ray press seeks to the paused
position and decodes one frame.
"""
from __future__ import annotations

import collections
from concurrent.futures import Future
import ipaddress
import logging
import threading
import time
from urllib.parse import urlsplit

import numpy as np

# Tailscale and other VPNs (RFC 6598 shared space): a Kodi device reached through a subnet
# router has an address here, not a 192.168.x one.
LAN_NETWORKS = tuple(map(ipaddress.ip_network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7",
)))
OPEN_TIMEOUT_MS = 15000
READ_TIMEOUT_MS = 15000


logger = logging.getLogger("xray.stream")


class VideoReadError(RuntimeError):
    """The video could not be opened or read at that position."""


def check_video_url(url: str) -> str:
    """Only plain http to an IP address on the home network or this machine: the add-on's
    own file server. Anything else (other schemes, names, public addresses, passwords in
    the URL) is refused, so an API client can't make the engine fetch arbitrary URLs."""
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("video_url is not a valid URL") from exc
    if parsed.scheme != "http" or not parsed.hostname or port is None:
        raise ValueError("video_url must be http://<address>:<port>/...")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("video_url must not carry a user, a query or a fragment")
    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError as exc:
        raise ValueError("video_url must use an IP address") from exc
    # ipaddress's special-use classification varies across Python releases. Allow actual LAN,
    # VPN, link-local and loopback destinations, including their IPv4-mapped spellings (Neon #14).
    address = getattr(address, "ipv4_mapped", None) or address
    if not (address.is_loopback or address.is_link_local or any(address in network for network in LAN_NETWORKS)):
        raise ValueError("video_url must point into the home network")
    return url


SEEK_SLACK_SEC = 30.0  # a frame read this far before the position asked for is the wrong frame
# Kodi gives the paused position in whole milliseconds; a frame stamped within this of it is
# the frame at that position.
POSITION_ROUNDING_SEC = 0.001
# Never decode more frames than this to reach the position (a minute at 30 fps: far more
# than a keyframe interval), so a stream whose seek index is wrong fails instead of being
# decoded for minutes.
MAX_DECODED_FRAMES = 1800
# Frames more than this before the position are decoded only when another frame needs them
# (FFmpeg skip_frame "nonref"): a frame no other frame refers to changes nothing else, so
# every frame that is decoded comes out exactly as in a full decode, and the frame shown at
# the position (a frame or so before it) is always decoded. On 4K WEB-DL episodes with long
# keyframe intervals this cut decoding by about a fifth (2026-12-13, 29 positions, every frame
# identical to a full decode).
SKIP_NONREF_BEFORE_SEC = 0.25
# Engine 28: how much further back the seek is tried again when it landed after the position.
# MPEG-TS has no index: FFmpeg's seek there finds a packet stamped before the position, but the
# picture decodable from it can come after the position (2026-12-17 desk test: most TS positions
# failed). Each retry still decodes forward to the exact frame; after the last one it is refused.
# Engine 30: 8 and 12 s more, for videos with a keyframe only every 5 or 10 s.
SEEK_BACK_OFF_SEC = (1.0, 2.0, 4.0, 8.0, 12.0)  # bounded: each retry decodes forward again (CB1: 4K HEVC in software)
# Engine 28: a container start further than this from the video's own start is not trusted as
# Kodi's time origin (see `_origin`).
ORIGIN_MAX_SHIFT_SEC = 10.0


def frame_from_url(url: str, position: float) -> np.ndarray:
    """One BGR frame at `position` seconds: the frame shown at that moment, i.e. the last
    frame whose timestamp is not after it.

    PyAV seeks once to the keyframe before the position and decodes from there: about four
    times faster on a 4K HEVC remux than OpenCV's video reading, whose seek went back further
    and decoded more (0.9 s against 3.5-4.9 s on two cores of an i5-7200U, 2026-12-13). The
    engine's OpenCV is built without video reading (engine 19).

    Engine 20: the video stays open between X-Ray presses while it plays (see `open_video`),
    so a press only seeks and decodes. PyAV's seek empties the decoder, so the frame is the
    very one a fresh open gives."""
    times: dict[str, float] = {}
    started = time.monotonic()
    with _READS.slot():
        image, kept = _frame_from_kept(url, position, times)
    logger.info(
        "video frame read in %.2f s (%s; open %.2f, seek %.2f, decode %.2f: %d frames from %.2f s before)",
        time.monotonic() - started, "video already open" if kept else "video opened",
        times.get("open", 0.0), times.get("seek", 0.0), times.get("decode", 0.0),
        int(times.get("frames", 0)), times.get("from", 0.0),
    )
    return image


class _ReadAgainWithoutSkipping(Exception):
    pass


class _FFmpegFailed(Exception):
    """FFmpeg itself failed while reading (a connection or a decoder error): never a frame."""


class _Video:
    """An open video and its first video stream; one read at a time (`lock`)."""

    def __init__(self, url: str, times: dict[str, float] | None = None):
        import av

        started = time.monotonic()
        try:
            # rw_timeout: a seek has no other limit (see `_decode_to`).
            self.container = av.open(url, timeout=(OPEN_TIMEOUT_MS / 1000.0, READ_TIMEOUT_MS / 1000.0),
                                     options={"rw_timeout": str(READ_TIMEOUT_MS * 1000)})
        except (av.FFmpegError, OSError) as exc:
            raise VideoReadError("the video could not be opened from Kodi") from exc
        self.closed = False
        if not self.container.streams.video:
            self.close()
            raise VideoReadError("the video could not be opened from Kodi")
        self.stream = self.container.streams.video[0]
        self.stream.codec_context.thread_type = "AUTO"
        self.lock = threading.Lock()
        self.used = time.monotonic()
        self.reads = 0
        if times is not None:
            times["open"] = times.get("open", 0.0) + time.monotonic() - started

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.container.close()
        except Exception:
            pass


def _frame_with_pyav(url: str, position: float) -> np.ndarray:
    """A frame from a video opened for this read alone."""
    try:
        return _read_with_pyav(url, position, skip_nonref=True)
    except _ReadAgainWithoutSkipping:
        return _read_with_pyav(url, position, skip_nonref=False)


def _read_with_pyav(url: str, position: float, skip_nonref: bool) -> np.ndarray:
    video = _Video(url)
    try:
        return _read_frame(video, position, skip_nonref, {})
    except _FFmpegFailed as exc:
        raise VideoReadError("no picture could be read at this position") from exc.__cause__
    finally:
        video.close()


def _stream_start(stream) -> float:
    return float(stream.start_time * stream.time_base) if stream.start_time is not None else 0.0


def _origin(video: _Video) -> float:
    """Engine 28: the time Kodi counts its position from, in the video stream's seconds.

    Kodi's VideoPlayer reads files through its own FFmpeg demuxer, and CDVDDemuxFFmpeg's
    ConvertTimestamp subtracts the *container's* start (AVFormatContext.start_time, the
    earliest start of all streams) from every timestamp: not the video stream's own start.
    Where an audio stream starts first (MPEG-TS, AAC priming in an MP4 edit list) the video's
    first frame is therefore at Kodi time > 0, and reading from the video's start would shift
    every answer by that constant. Both sides use FFmpeg, so the container start here is the
    one Kodi sees. Conservatively, a container start more than ORIGIN_MAX_SHIFT_SEC away from
    the video's (a broken stream, an outlier timestamp) is not used: the video's start stays
    the origin, as before engine 28. Live TV, where Kodi counts differently, never reaches
    Video file."""
    stream = video.stream
    start = _stream_start(stream)
    begin = getattr(video.container, "start_time", None)
    if begin is None:
        return start
    begin = float(begin) / 1_000_000  # AV_TIME_BASE
    return begin if abs(begin - start) <= ORIGIN_MAX_SHIFT_SEC else start


def _read_frame(video: _Video, position: float, skip_nonref: bool, times: dict[str, float]) -> np.ndarray:
    stream = video.stream
    target = _origin(video) + position
    stream.codec_context.skip_frame = "DEFAULT"
    # A video read before is wound back too: it stands where its last read stopped.
    seek_at = target if position > 0 or video.reads else None
    shown, shown_at, past = _decode_to(video, position, target, seek_at, skip_nonref, times)
    if shown is None and seek_at is not None:
        # Engine 28: the seek landed after the position, or at the end (MPEG-TS). Seek further
        # back, a bounded amount, and decode forward to the same exact frame again. A TS seek
        # a little before the video's first frame can still land after its keyframe (audio
        # packets come first, and decode times precede presentation times), so the retries go
        # on until one is a full second before the first frame: from there the seek starts at
        # the beginning of the file and further back changes nothing.
        floor = _stream_start(stream) - 1.0
        for back in SEEK_BACK_OFF_SEC:
            seek_at = target - back
            shown, shown_at, past = _decode_to(video, position, target, seek_at, skip_nonref, times)
            if shown is not None or seek_at < floor:
                break
    return _checked_frame(shown, shown_at, past, position, target, stream.time_base, skip_nonref)


def _decode_to(video: _Video, position: float, target: float, seek_at: float | None,
               skip_nonref: bool, times: dict[str, float]) -> tuple:
    """Seeks to `seek_at` (when given) and decodes forward: the last frame stamped at or before
    `target`, its time, and whether a frame after `target` was reached."""
    import av

    container, stream = video.container, video.stream
    time_base = stream.time_base
    started = time.monotonic()
    try:
        if seek_at is not None:
            container.seek(int(seek_at / time_base), stream=stream, backward=True, any_frame=False)
    except av.FFmpegError as exc:
        raise _FFmpegFailed() from exc
    finally:
        video.reads += 1
        video.used = time.monotonic()
        times["seek"] = times.get("seek", 0.0) + time.monotonic() - started
    started = time.monotonic()
    shown, shown_at, decoded, first_at = None, None, 0, None
    skip_until = target - SKIP_NONREF_BEFORE_SEC
    skipping = None
    past = False
    packets = container.demux(stream)
    try:
        for packet in packets:
            # Whether this packet's frame may be skipped, decided before it is decoded.
            skip = skip_nonref and packet.pts is not None and float(packet.pts * time_base) < skip_until
            if skip is not skipping:
                stream.codec_context.skip_frame = "NONREF" if skip else "DEFAULT"
                skipping = skip
            for frame in packet.decode():
                decoded += 1
                if decoded > MAX_DECODED_FRAMES:
                    raise VideoReadError("the video could not be wound to this position")
                if frame.pts is None:
                    continue
                at = float(frame.pts * time_base)
                if first_at is None:
                    first_at = at
                if at > target + POSITION_ROUNDING_SEC:
                    past = True
                    break
                if shown is None and position >= SEEK_SLACK_SEC and at < target - SEEK_SLACK_SEC:
                    # A seek that silently failed reads on from the film's start (review #11).
                    raise VideoReadError("the video could not be wound to this position")
                shown, shown_at = frame, at
            if past:
                break
    except av.FFmpegError as exc:
        # Engine 20: an error before the frame after the position never leaves the last frame
        # decoded so far as the answer: that one can be seconds before it, another person.
        raise _FFmpegFailed() from exc
    finally:
        # Engine 36: only this ends PyAV's read timeout. Left running, it had run out by the next press
        # (READ_TIMEOUT_MS later): FFmpeg gave up the seek at once and read on from here, for minutes in
        # a big film.
        packets.close()
        times["decode"] = times.get("decode", 0.0) + time.monotonic() - started
        times["frames"] = times.get("frames", 0) + decoded
        if first_at is not None:
            times["from"] = max(0.0, target - first_at)
    return shown, shown_at, past


def _checked_frame(shown, shown_at, past: bool, position: float, target: float, time_base,
                   skip_nonref: bool) -> np.ndarray:
    # 1.2.1: a short read can end silently. At EOF the last frame must itself
    # cover the requested time. A later frame normally establishes that interval.
    if not past and shown is not None and target > shown_at + POSITION_ROUNDING_SEC:
        duration = (getattr(shown, "duration", 0) or 0) * time_base
        if target >= shown_at + float(duration):
            raise VideoReadError("the video ended before this position")
    if skip_nonref and shown is not None and shown_at < target - SKIP_NONREF_BEFORE_SEC:
        # The frame shown is from where frames were skipped (a gap in the video): a skipped
        # frame may have been the one on screen. Read it again without skipping.
        raise _ReadAgainWithoutSkipping
    if shown is None:
        # The first frame after the seek is already past the position: the seek landed
        # after it, so the frame on screen was never decoded.
        raise VideoReadError("the video could not be wound to this position")
    if position >= SEEK_SLACK_SEC and shown_at < target - SEEK_SLACK_SEC:
        raise VideoReadError("the video could not be wound to this position")
    image = shown.to_ndarray(format="bgr24")
    if image.size == 0:
        raise VideoReadError("no picture could be read at this position")
    return image


def _read_kept(video: _Video, position: float, times: dict[str, float]) -> np.ndarray:
    with video.lock:
        if video.closed:
            raise VideoReadError("the video was closed")
        try:
            return _read_frame(video, position, True, times)
        except _ReadAgainWithoutSkipping:
            return _read_frame(video, position, False, times)


def _frame_from_kept(url: str, position: float, times: dict[str, float]) -> tuple[np.ndarray, bool]:
    """From the video kept open for `url` (opened now when it isn't). A kept video that fails
    in FFmpeg (its connection to Kodi went stale) is closed and opened once more."""
    video, kept = _KEPT.take(url, times)
    try:
        return _read_kept(video, position, times), kept
    except _FFmpegFailed as exc:
        if not kept:
            _KEPT.forget(url, video)
            raise VideoReadError("no picture could be read at this position") from exc.__cause__
        logger.info("the open video failed (%s): opening it again", type(exc.__cause__).__name__)
    except VideoReadError:
        if not kept:
            _KEPT.forget(url, video)
            raise
        logger.info("the open video could not be wound: opening it again")
    video = _KEPT.replace(url, video, times)
    try:
        return _read_kept(video, position, times), False
    except _FFmpegFailed as exc:
        _KEPT.forget(url, video)
        raise VideoReadError("no picture could be read at this position") from exc.__cause__
    except VideoReadError:
        _KEPT.forget(url, video)
        raise


class _KeptVideos:
    """Videos kept open between X-Ray presses (engine 20), by the address the add-on gave.
    A playing video's address is new for every playback, so an old one is never asked for
    again: closed when the add-on says the playback ended, after KEEP_SEC unused, or when
    more than `limit` are open (the one used longest ago first)."""

    KEEP_SEC = 600.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: collections.OrderedDict[str, _Video] = collections.OrderedDict()
        self._opening: dict[str, Future] = {}
        self.limit = 2
        self._reaper: threading.Thread | None = None

    def reserve(self, url: str, *, ahead: bool = False) -> tuple[Future, bool]:
        # 1.2.1: register before returning HTTP 202. A press joins the same open,
        # and a stop can cancel it even before its background thread runs.
        with self._lock:
            video = self._open.get(url)
            if video is not None:
                self._open.move_to_end(url)
                video.used = time.monotonic()
                ready = Future()
                ready.set_result(video)
                return ready, False
            if url in self._opening:
                return self._opening[url], False
            if ahead and len(self._opening) >= self.limit:
                raise VideoReadError("too many videos opening")
            pending = self._opening[url] = Future()
            return pending, True

    def complete(self, url: str, pending: Future, times: dict[str, float] | None) -> _Video:
        try:
            if pending.done():
                return pending.result()
            video = _Video(url, times)
        except BaseException as exc:
            with self._lock:
                if self._opening.get(url) is pending:
                    del self._opening[url]
                    pending.set_exception(exc)
            raise
        with self._lock:
            if self._opening.get(url) is pending:
                del self._opening[url]
                self._open[url] = video
                while len(self._open) > max(1, self.limit):
                    _, old = self._open.popitem(last=False)
                    self._later_close(old)
                pending.set_result(video)
                self._start_reaper()
                return video
        video.close()
        raise VideoReadError("the video was closed while opening")

    def take(self, url: str, times: dict[str, float] | None = None) -> tuple[_Video, bool]:
        pending, owner = self.reserve(url)
        if not owner:
            return pending.result(), True
        return self.complete(url, pending, times), False

    def replace(self, url: str, video: _Video, times: dict[str, float]) -> _Video:
        # Stop must see either the old video or its pending retry, with no gap.
        with self._lock:
            if self._open.get(url) is not video:
                raise VideoReadError("the video was closed before retry")
            del self._open[url]
            pending = self._opening[url] = Future()
        self._later_close(video)
        return self.complete(url, pending, times)

    def forget(self, url: str, video: _Video | None = None) -> bool:
        with self._lock:
            if video is None and url in self._opening:
                self._opening.pop(url).set_exception(VideoReadError("the video was closed"))
                return True
            known = self._open.get(url)
            if known is None or (video is not None and known is not video):
                return False
            del self._open[url]
        self._later_close(known)
        return True

    def expire(self, now: float) -> None:
        with self._lock:
            old = [url for url, video in self._open.items() if now - video.used > self.KEEP_SEC]
            unused = [self._open.pop(url) for url in old]
        for video in unused:
            self._later_close(video)

    def close_all(self) -> None:
        with self._lock:
            for pending in self._opening.values():
                pending.set_exception(VideoReadError("the video was closed"))
            self._opening.clear()
            videos, self._open = list(self._open.values()), collections.OrderedDict()
        for video in videos:
            self._later_close(video)

    def count(self) -> int:
        with self._lock:
            return len(self._open)

    @staticmethod
    def _later_close(video: _Video) -> None:
        """Closed once its read (if any) is over: never under a decode."""
        def close() -> None:
            with video.lock:
                video.close()

        if video.lock.acquire(blocking=False):
            try:
                video.close()
            finally:
                video.lock.release()
        else:
            threading.Thread(target=close, name="video-close", daemon=True).start()

    def _start_reaper(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return

        def reap() -> None:
            while True:
                time.sleep(30)
                self.expire(time.monotonic())
                if not self.count():
                    with self._lock:
                        if not self._open:
                            self._reaper = None
                            return

        self._reaper = threading.Thread(target=reap, name="video-reaper", daemon=True)
        self._reaper.start()


_KEPT = _KeptVideos()


class _ReadSlots:
    """At most `limit` frames decoded at once (a 4K decode holds a few hundred MB)."""

    def __init__(self, limit: int = 2) -> None:
        self.set_limit(limit)

    def set_limit(self, limit: int) -> None:
        self.limit = max(1, int(limit))
        self._slots = threading.BoundedSemaphore(self.limit)

    def slot(self) -> threading.BoundedSemaphore:
        return self._slots


_READS = _ReadSlots()


def configure(max_open_videos: int, max_parallel_reads: int) -> None:
    """From the engine's settings (media.max_open_videos, media.max_parallel_video_reads)."""
    _KEPT.limit = max(1, int(max_open_videos))
    if _READS.limit != max(1, int(max_parallel_reads)):
        _READS.set_limit(max_parallel_reads)


def open_video(url: str, position: float = 0.0, *, background: bool = False) -> bool:
    """Engine 20, at playback start: open the video now and wind it to `position`, so the
    first X-Ray press finds its header and index already read. True when it is open."""
    check_video_url(url)
    try:
        pending, owner = _KEPT.reserve(url, ahead=True)
    except VideoReadError:
        return False
    if not owner:
        return True
    if background:
        try:
            threading.Thread(target=_open_ahead, args=(url, position, pending),
                             name="video-open", daemon=True).start()
        except RuntimeError:
            _KEPT.forget(url)
            return False
        return True
    return _open_ahead(url, position, pending)


def _open_ahead(url: str, position: float, pending: Future) -> bool:
    times: dict[str, float] = {}
    started = time.monotonic()
    try:
        video = _KEPT.complete(url, pending, times)
    except VideoReadError:
        logger.info("video not opened ahead")
        return False
    import av

    with video.lock:
        if video.closed:
            return False
        if video.reads:
            return True  # a press already sought the exact frame
        try:
            if position > 0:
                stream = video.stream
                video.container.seek(int((_origin(video) + position) / stream.time_base), stream=stream,
                                     backward=True, any_frame=False)
                video.reads += 1  # the next read winds it again
        except av.FFmpegError:
            _KEPT.forget(url, video)
            logger.info("video not opened ahead: it could not be wound")
            return False
    logger.info("video opened ahead in %.2f s (open %.2f)", time.monotonic() - started, times.get("open", 0.0))
    return True


def close_video(url: str | None = None) -> int:
    """Engine 20, at playback end: close the video kept open for `url` (all of them without
    one). How many were closed."""
    if url is None:
        count = _KEPT.count()
        _KEPT.close_all()
        return count
    return 1 if _KEPT.forget(url) else 0


def decoded_color(image: np.ndarray, color: str) -> np.ndarray:
    """A decoded frame has had no tone mapping: HDR is flat, and a Dolby Vision profile 5
    base layer has false colours. Like screen mode: HDR gets its lightness equalised,
    Dolby Vision uses the brightness alone."""
    import cv2

    if color == "dv_tunnel":
        luma = np.ascontiguousarray(cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)[:, :, 0])
        luma = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(luma)
        return cv2.cvtColor(luma, cv2.COLOR_GRAY2BGR)
    if color == "hdr":
        lab = cv2.cvtColor(np.ascontiguousarray(image), cv2.COLOR_BGR2LAB)
        lab[:, :, 0] = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(lab[:, :, 0])
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    return np.ascontiguousarray(image)
