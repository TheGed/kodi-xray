"""Frames read from the video file itself, through the Kodi add-on (Picture source: Video file).

The add-on serves only the video it is playing, at a random address, from Kodi's own file
system: every source Kodi can open (SMB, NFS, UPnP, WebDAV, local disks...) with the passwords
saved in Kodi, which never leave it. The engine opens that address once per X-Ray request,
seeks to the paused position, decodes one frame and closes it again: nothing stays open on
the engine between requests.
"""
from __future__ import annotations

import ipaddress
import logging
import time
from urllib.parse import urlsplit

import numpy as np

# Tailscale and other VPNs (RFC 6598 shared space): a Kodi device reached through a subnet
# router has an address here, not a 192.168.x one.
SHARED_SPACE = ipaddress.ip_network("100.64.0.0/10")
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
    if not (address.is_private or address.is_loopback or address.is_link_local or address in SHARED_SPACE):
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


def frame_from_url(url: str, position: float) -> np.ndarray:
    """One BGR frame at `position` seconds: the frame shown at that moment, i.e. the last
    frame whose timestamp is not after it.

    PyAV when it is installed: it seeks once to the keyframe before the position and decodes
    from there, about four times faster on a 4K HEVC remux than OpenCV, whose seek goes back
    further and decodes more (0.9 s against 3.5-4.9 s on two cores of an i5-7200U,
    2026-12-13). Both pick the same frame. OpenCV's own FFmpeg otherwise."""
    started = time.monotonic()
    try:
        import av  # noqa: F401
    except ImportError:
        image = _frame_with_opencv(url, position)
        logger.info("video frame read with OpenCV in %.2f s", time.monotonic() - started)
        return image
    image = _frame_with_pyav(url, position)
    logger.info("video frame read with PyAV in %.2f s", time.monotonic() - started)
    return image


class _ReadAgainWithoutSkipping(Exception):
    pass


def _frame_with_pyav(url: str, position: float) -> np.ndarray:
    try:
        return _read_with_pyav(url, position, skip_nonref=True)
    except _ReadAgainWithoutSkipping:
        return _read_with_pyav(url, position, skip_nonref=False)


def _read_with_pyav(url: str, position: float, skip_nonref: bool) -> np.ndarray:
    import av

    try:
        container = av.open(url, timeout=(OPEN_TIMEOUT_MS / 1000.0, READ_TIMEOUT_MS / 1000.0))
    except (av.FFmpegError, OSError) as exc:
        raise VideoReadError("the video could not be opened from Kodi") from exc
    try:
        if not container.streams.video:
            raise VideoReadError("the video could not be opened from Kodi")
        stream = container.streams.video[0]
        stream.codec_context.thread_type = "AUTO"
        time_base = stream.time_base
        start = float(stream.start_time * time_base) if stream.start_time is not None else 0.0
        target = start + position
        try:
            if position > 0:
                container.seek(int(target / time_base), stream=stream, backward=True, any_frame=False)
        except av.FFmpegError as exc:
            raise VideoReadError("the video could not be wound to this position") from exc
        shown, shown_at, decoded = None, None, 0
        skip_until = target - SKIP_NONREF_BEFORE_SEC
        skipping = None
        try:
            for packet in container.demux(stream):
                # Whether this packet's frame may be skipped, decided before it is decoded.
                skip = skip_nonref and packet.pts is not None and float(packet.pts * time_base) < skip_until
                if skip is not skipping:
                    stream.codec_context.skip_frame = "NONREF" if skip else "DEFAULT"
                    skipping = skip
                past = False
                for frame in packet.decode():
                    decoded += 1
                    if decoded > MAX_DECODED_FRAMES:
                        raise VideoReadError("the video could not be wound to this position")
                    if frame.pts is None:
                        continue
                    at = float(frame.pts * time_base)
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
            if shown is None:
                raise VideoReadError("no picture could be read at this position") from exc
        if skip_nonref and shown is not None and shown_at < skip_until:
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
    finally:
        container.close()


def _frame_with_opencv(url: str, position: float) -> np.ndarray:
    import cv2

    params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS, cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS]
    capture = cv2.VideoCapture(url, cv2.CAP_FFMPEG, params)
    try:
        if not capture.isOpened():
            raise VideoReadError("the video could not be opened from Kodi")
        if position > 0 and not capture.set(cv2.CAP_PROP_POS_MSEC, position * 1000.0):
            raise VideoReadError("the video could not be wound to this position")
        ok, frame = capture.read()
        if not ok or frame is None or frame.size == 0:
            raise VideoReadError("no picture could be read at this position")
        # A seek that silently failed reads on from where the stream was (the film's start):
        # never analysed, nor cached, as this moment (review #11). Keyframes and timestamps are
        # never this far apart.
        if position >= SEEK_SLACK_SEC and capture.get(cv2.CAP_PROP_POS_MSEC) < (position - SEEK_SLACK_SEC) * 1000.0:
            raise VideoReadError("the video could not be wound to this position")
        return frame
    finally:
        capture.release()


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
