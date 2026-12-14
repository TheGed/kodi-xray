"""Learn from real requests only. Never persist video paths, titles or frame data."""
import hashlib

import xbmc

from .diagnostic_state import read_state, write_state

STATE = "automatic-source.json"


class Preference:
    def __init__(self, addon):
        decoder = (xbmc.getInfoLabel("Player.Process(videodecoder)") or "").strip().lower()
        build = xbmc.getInfoLabel("System.BuildVersion")
        version = addon.getAddonInfo("version")
        self.key = None
        self.data = {}
        if decoder and build and version:
            identity = "\n".join([build, version, decoder])
            self.key = hashlib.sha256(identity.encode()).hexdigest()
            self.data = read_state(STATE)
        entry = self.data.get(self.key)
        self.entry = entry if isinstance(entry, dict) else {}

    @property
    def prefers_file(self):
        return self.entry.get("misses") == 2

    def _save(self):
        if self.key:
            # Retain at most 16 decoder/build combinations, newest last.
            self.data.pop(self.key, None)
            self.data[self.key] = self.entry
            write_state(STATE, dict(list(self.data.items())[-16:]))

    def captured(self):
        if self.entry.get("worked") is not True or self.entry.get("misses"):
            self.entry.update(worked=True, misses=0)
            self._save()

    def capture_failed(self):
        # Only the local screenshot attempt counts, before sharing or sending anything.
        if self.prefers_file:
            return False
        misses = 2 if self.entry.get("misses") == 1 else 1
        warn = misses == 2 and self.entry.get("worked") is True and not self.entry.get("warned")
        self.entry["misses"] = misses
        if warn:
            self.entry["warned"] = True
        self._save()
        return warn

    def local_source_unavailable(self):
        if self.entry.get("misses"):
            self.entry["misses"] = 0
            self._save()
