"""Where an X-Ray request is, for the add-on's progress bar (engine-v15).

The add-on puts a random ``progress_id`` in its X-Ray request and asks
``GET /api/v1/xray/progress/{progress_id}`` a few times a second while it waits. The answer is
the real step the engine is at: reading the picture, finding faces, matching face 2 of 3, done.

``fraction`` is how much of the work is behind, ``next`` where the current step ends: the bar
moves smoothly between the two while a step lasts and jumps when the engine moves on. Kept in
memory only (one process serves the API), a minute at most, never more than a few entries.
"""
from __future__ import annotations

import threading
import time
from typing import Any

KEEP_SEC = 60.0
MAX_ENTRIES = 32
MAX_BOXES = 8  # Form 1: Kodi's maximum simultaneous Faces cards

# Where each step starts and ends, as a share of the whole request. Reading the frame from a video
# file is most of the work there (decoding up to a keyframe's worth of 4K frames); a captured
# picture is quick to read and the faces take the time.
STEPS = {
    "screen": {"reading": (0.0, 0.15), "detecting": (0.15, 0.45), "matching": (0.45, 0.97)},
    "file": {"reading": (0.0, 0.7), "detecting": (0.7, 0.82), "matching": (0.82, 0.98)},
}

_lock = threading.Lock()
_entries: dict[str, dict[str, Any]] = {}


def _prune(now: float) -> None:
    for key in [k for k, v in _entries.items() if now - v["at"] > KEEP_SEC]:
        del _entries[key]
    while len(_entries) >= MAX_ENTRIES:
        del _entries[min(_entries, key=lambda k: _entries[k]["at"])]


def report(progress_id: str | None, kind: str, step: str, done: int = 0, total: int = 0, *,
           pending_boxes: list[dict[str, float]] | None = None, frame: dict[str, int] | None = None,
           source: str | None = None) -> None:
    """The request ``progress_id`` is at ``step`` (with ``done`` of ``total`` faces matched)."""
    if not progress_id:
        return
    if step == "done":
        start, end = 1.0, 1.0
    else:
        start, end = STEPS.get(kind, STEPS["screen"])[step]
        if step == "matching" and total:
            share = (end - start) / total
            start, end = start + share * done, start + share * (done + 1 if done < total else done)
    now = time.monotonic()
    with _lock:
        if progress_id not in _entries:
            _prune(now)
        entry = {"at": now, "step": step, "fraction": round(start, 3), "next": round(end, 3),
                 "faces_done": done, "faces_total": total}
        if step == "matching" and pending_boxes:
            entry.update(pending_boxes=pending_boxes, frame=frame, source=source)
        _entries[progress_id] = entry  # done replaces the entire transient snapshot


def discard(progress_id: str | None) -> None:
    if progress_id:
        with _lock:
            _entries.pop(progress_id, None)


def get(progress_id: str) -> dict[str, Any] | None:
    with _lock:
        entry = _entries.get(progress_id)
        if entry is None:
            return None
        return {k: v for k, v in entry.items() if k != "at"}


def clear() -> None:
    with _lock:
        _entries.clear()
