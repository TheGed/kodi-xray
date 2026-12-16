"""Profile provenance and First Setup progress, independent of Kodi and the engine."""
import json
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path


# 1.4.0 (owner): one mandatory setup for every profile, including 1.3.x upgrades.
# Independent of patch versions. Never accept a pre-transition completion marker.
SETUP_GENERATION = 2
STATE_FILE = "setup-profile.json"
LOCK_FILE = ".setup-profile.lock"
TEMP_PREFIX = ".setup-profile-"
FRESH_DEFAULTS = (("face_outlines", "false", "true"), ("info_first", "off", "always"))


class Stage(str, Enum):
    FRESH = "fresh"
    IN_PROGRESS = "in-progress"
    COMPLETE = "complete"
    UPGRADED = "upgraded"
    PENDING = "pending"
    UNKNOWN = "unknown"


class Step(str, Enum):
    WELCOME = "welcome"
    DEVICE = "device"
    TMDB = "tmdb"
    INSTALL = "install"
    EXTERNAL = "external"
    CONNECTION = "connection"
    SOURCE = "source"
    SHORTCUTS = "shortcuts"
    REVIEW = "review"


@dataclass(frozen=True)
class Profile:
    stage: Stage
    defaults_done: int = 0
    # Interrupted writes are retried only if settings.xml still has the prior revision.
    attempted_at: tuple = ()
    step: Step = Step.WELCOME

    @property
    def setup_action(self):
        if self.stage in (Stage.UPGRADED, Stage.PENDING):
            return "start"
        if self.defaults_done == len(FRESH_DEFAULTS):
            return {Stage.FRESH: "start", Stage.IN_PROGRESS: "resume"}.get(self.stage)
        return None

    def start(self):
        if self.setup_action == "start":
            # Existing preferences already count as handled. Never seed them on resume.
            return Profile(Stage.IN_PROGRESS, len(FRESH_DEFAULTS))
        return self

    def finish(self, *, verified):
        if self.setup_action == "resume" and verified:
            return replace(self, stage=Stage.COMPLETE, step=Step.WELCOME)
        return self


UNKNOWN = Profile(Stage.UNKNOWN)


@contextmanager
def profile_lock(folder, *, timeout=1.0, name=LOCK_FILE):
    """Serialize the Home and service interpreters. Closing the handle releases the lock."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / name).open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            def try_lock():
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            try:
                import fcntl
            except ImportError:
                # Some embedded Python builds omit fcntl. SQLite releases the
                # exclusive file lock on process exit, even after a crash.
                import sqlite3

                try:
                    db_name = TEMP_PREFIX + "lock.db" if name == LOCK_FILE else name + ".db"
                    db = sqlite3.connect(str(folder / db_name), timeout=timeout)
                    try:
                        db.execute("BEGIN EXCLUSIVE")
                    except sqlite3.Error:
                        db.close()
                        raise
                except sqlite3.Error as exc:
                    raise OSError("X-Ray profile lock unavailable") from exc
                try:
                    yield
                finally:
                    db.close()
                return

            def try_lock():
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        deadline = time.monotonic() + timeout
        while True:
            try:
                try_lock()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("X-Ray profile lock unavailable") from None
                time.sleep(0.02)
        yield


def _present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _evidence(folder, prior_paths):
    try:
        with os.scandir(folder) as entries:
            if any(entry.name != LOCK_FILE and not entry.name.startswith(TEMP_PREFIX) for entry in entries):
                return True
    except FileNotFoundError:
        pass
    return any(_present(Path(path)) for path in prior_paths)


def read_profile(folder, prior_paths=()):
    """Only classify a profile as fresh when all prior-use paths can be inspected."""
    folder = Path(folder)
    try:
        try:
            raw = json.loads((folder / STATE_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            # A dangling marker is unknown rather than a new profile.
            if _present(folder / STATE_FILE):
                return UNKNOWN
            return Profile(Stage.UPGRADED if _evidence(folder, prior_paths) else Stage.FRESH)
        stage = Stage(raw["stage"])
        done = raw["defaults_done"]
        attempt = raw["attempted_at"]
        if type(raw["version"]) is not int or raw["version"] not in (1, SETUP_GENERATION):
            return UNKNOWN
        if stage == Stage.UNKNOWN or type(done) is not int:
            return UNKNOWN
        if not isinstance(attempt, list) or any(type(item) is not int for item in attempt):
            return UNKNOWN
        if stage == Stage.FRESH:
            if not 0 <= done <= len(FRESH_DEFAULTS) or len(attempt) not in (0, 1, 4):
                return UNKNOWN
            if attempt and done == len(FRESH_DEFAULTS):
                return UNKNOWN
        elif attempt or done != (0 if stage in (Stage.UPGRADED, Stage.PENDING) else len(FRESH_DEFAULTS)):
            return UNKNOWN
        if raw["version"] == 1:
            return Profile(Stage.UPGRADED)
        step = Step(raw.get("step", Step.WELCOME))
        if stage != Stage.IN_PROGRESS and step != Step.WELCOME:
            return UNKNOWN
        return Profile(stage, done, tuple(attempt), step)
    except (OSError, ValueError, TypeError, KeyError):
        return UNKNOWN


def write_profile(folder, profile):
    """Commit only non-sensitive setup metadata. The caller holds the profile lock."""
    folder = Path(folder)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder,
                                         prefix=TEMP_PREFIX, delete=False) as handle:
            temporary = handle.name
            json.dump(dict(version=SETUP_GENERATION, stage=profile.stage.value, defaults_done=profile.defaults_done,
                           attempted_at=profile.attempted_at, step=profile.step.value), handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, folder / STATE_FILE)
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def settings_revision(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return (0,)
    return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def seed_defaults(folder, profile, make_addon, read_settings):
    """Apply only fresh defaults whose settings have no recorded user choice."""
    if profile.stage != Stage.FRESH:
        return profile
    path = Path(folder) / "settings.xml"
    for index in range(profile.defaults_done, len(FRESH_DEFAULTS)):
        name, old, default = FRESH_DEFAULTS[index]
        revision = settings_revision(path)
        saved = read_settings(path).find("./setting[@id='{}']".format(name))
        addon = make_addon()
        unchanged = settings_revision(path) == revision
        if not unchanged:
            return profile
        interrupted = profile.attempted_at and profile.attempted_at != revision
        if not interrupted and (saved is None or saved.get("default") == "true") and addon.getSetting(name) == old:
            profile = replace(profile, attempted_at=revision)
            write_profile(folder, profile)
            if settings_revision(path) != revision:
                return profile
            addon.setSetting(name, default)
            persisted = read_settings(path).findtext("./setting[@id='{}']".format(name))
            if persisted != default:
                return profile
        profile = replace(profile, defaults_done=index + 1, attempted_at=())
        write_profile(folder, profile)
    return profile
