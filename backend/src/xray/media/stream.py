"""Frames read from the video file itself, through the Kodi add-on (Picture source: Video file).

The add-on serves only the video it is playing, at a random address, from Kodi's own file
system: every source Kodi can open (SMB, NFS, UPnP, WebDAV, local disks...) with the passwords
saved in Kodi, which never leave it. The engine opens that address once per X-Ray request,
seeks to the paused position, decodes one frame and closes it again: nothing stays open on
the engine between requests.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

import numpy as np

# Tailscale and other VPNs (RFC 6598 shared space): a Kodi device reached through a subnet
# router has an address here, not a 192.168.x one.
SHARED_SPACE = ipaddress.ip_network("100.64.0.0/10")
OPEN_TIMEOUT_MS = 15000
READ_TIMEOUT_MS = 15000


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


def frame_from_url(url: str, position: float) -> np.ndarray:
    """One BGR frame at `position` seconds (OpenCV's own FFmpeg: no separate ffmpeg needed)."""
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
