from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import numpy as np

from xray import imageurls


class PersonIdentityConflict(ValueError):
    """A provider linked identifiers that already belong to separate people."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS media (
  id INTEGER PRIMARY KEY,
  media_key TEXT NOT NULL UNIQUE,
  path TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  duration REAL NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY,
  external_id TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  portrait_path TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS roles (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  UNIQUE(media_id, person_id, role)
);
CREATE TABLE IF NOT EXISTS person_aliases (
  external_id TEXT PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_person_aliases_person ON person_aliases(person_id);
CREATE TABLE IF NOT EXISTS embeddings (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  media_id INTEGER REFERENCES media(id) ON DELETE CASCADE,
  scope TEXT NOT NULL CHECK(scope IN ('global','media-specific')),
  model_id TEXT NOT NULL,
  model_version TEXT NOT NULL,
  dimension INTEGER NOT NULL,
  vector BLOB NOT NULL,
  source TEXT NOT NULL,
  quality REAL NOT NULL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_embeddings_model ON embeddings(model_id, model_version, person_id);
CREATE TABLE IF NOT EXISTS analyses (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
  timestamp REAL NOT NULL,
  timestamp_bucket INTEGER NOT NULL,
  model_id TEXT NOT NULL,
  response_json TEXT NOT NULL,
  latency_ms REAL NOT NULL,
  created_at REAL NOT NULL,
  UNIQUE(media_id, timestamp_bucket, model_id)
);
CREATE TABLE IF NOT EXISTS detections (
  id INTEGER PRIMARY KEY,
  analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
  person_id INTEGER REFERENCES people(id),
  bbox_json TEXT NOT NULL,
  similarity REAL,
  top2_margin REAL,
  accepted INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS gallery_jobs (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  urls_json TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  UNIQUE(media_id, person_id)
);
-- Engine 30: the actor as the character looks in one movie or one whole show. Kept apart from
-- `embeddings`, the actor's own photos: never used for another title, never a portrait.
CREATE TABLE IF NOT EXISTS role_photos (
  title TEXT NOT NULL,
  person_id INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
  source TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'queued',
  model TEXT,
  vector BLOB,
  updated_at REAL NOT NULL,
  PRIMARY KEY(title, person_id, source)
);
CREATE INDEX IF NOT EXISTS idx_role_photos_state ON role_photos(state);
CREATE INDEX IF NOT EXISTS idx_role_photos_person ON role_photos(person_id);
CREATE TABLE IF NOT EXISTS role_titles (
  title TEXT PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
  state TEXT NOT NULL DEFAULT 'queued',
  updated_at REAL NOT NULL,
  photos TEXT  -- what the site answered: another episode has other people
);
CREATE TABLE IF NOT EXISTS engine_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


# Everything the engine saves is a cache (analyses, cast photos, face vectors). Below this much
# free space where the database lives, the oldest of it is deleted to make room, and saving goes
# on as usual. The same reserve as the Kodi add-on's, so the device keeps room for Kodi itself.
LOW_SPACE = 300 << 20
MIN_CACHE = 10 << 20  # the smallest cache limit (the title on screen is kept even above it)
CACHE_TARGET = 0.9    # over the limit, clear down to 90 % of it: not one deletion per new photo


def role_title(metadata: dict[str, Any], media_key: str) -> str:
    """What a role photo belongs to: the movie, or the whole show for an episode."""
    show = metadata.get("media_type") == "episode" or bool(metadata.get("show_unique_ids"))
    ids = metadata.get("show_unique_ids" if show else "unique_ids") or {}
    # An IMDb id names one title of any kind. The other sites number movies and shows apart, so their
    # ids are a movie's only when Kodi says it is one.
    if show:
        names = ("imdb", "tmdb", "tvdb", "tvmaze")
    else:
        names = ("imdb", "tmdb", "tvdb") if metadata.get("media_type") == "movie" else ("imdb",)
    for name in names:
        if ids.get(name):
            return f"{'show' if show else 'movie'}:{name}:{ids[name]}"
    return f"file:{media_key}"


class Database:
    SPACE_CHECK_EVERY = 10.0
    CHUNK_PAUSE = 0.05  # between two titles cleared: other work goes on meanwhile

    def __init__(self, path: Path, default_cache: int | None = None):
        self.path = path
        self._space_checked = float("-inf")
        self.default_cache = default_cache
        # One clean-up at a time in this process: a second caller skips, the running one
        # clears for both (owner, 2026-12-12: clean-ups must never pile up).
        self._room_lock = threading.Lock()
        self.portrait_lock = threading.Lock()
        # Set when a committed write queued a cast photo job: the gallery worker of this engine
        # starts on it at once instead of at its next one-second look.
        self.gallery_jobs_added = threading.Event()
        self._jobs_added = threading.local()  # per thread: its own uncommitted job only
        # Raised before every deletion of cached answers that a gallery or cast change makes:
        # an answer kept after its reply is not written when this moved since its analysis began.
        self.answers_changed = 0

    # -- cache limit (engine-v16): what X-Ray may keep here, in bytes --------------------------
    def get_setting(self, key: str) -> str | None:
        with self.connect() as connection:
            row = connection.execute("SELECT value FROM engine_settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "INSERT INTO engine_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def portrait_dir(self) -> Path:
        return self.path.parent / "portraits"

    def used_bytes(self) -> int:
        """What the cache takes: the database's used pages (with its write-ahead log) and the
        cast photos. One directory listing: fast even with thousands of photos."""
        used = 0
        try:
            if self.path.exists():
                with self.connect() as connection:
                    pages = connection.execute("PRAGMA page_count").fetchone()[0]
                    spare = connection.execute("PRAGMA freelist_count").fetchone()[0]
                    used += (pages - spare) * connection.execute("PRAGMA page_size").fetchone()[0]
            wal = self.path.with_name(self.path.name + "-wal")
            if wal.exists():
                used += wal.stat().st_size
        except (OSError, sqlite3.Error):
            pass
        try:
            with os.scandir(self.portrait_dir()) as entries:
                for entry in entries:
                    if entry.is_file():
                        used += entry.stat().st_size
        except OSError:
            pass
        return used

    def cache_limit(self) -> int | None:
        """The limit the add-on set (or the configured default); None: only free space counts."""
        stored = self.get_setting("cache_max_bytes")
        if stored:
            try:
                return max(MIN_CACHE, int(stored))
            except ValueError:
                pass
        return max(MIN_CACHE, self.default_cache) if self.default_cache else None

    def cache_state(self) -> dict[str, int | None]:
        """Limit, use, free space and the most the limit can be here: never more than the cache
        and the free space together, short of the reserve Kodi and the system keep."""
        used = self.used_bytes()
        try:
            free = shutil.disk_usage(self.path.parent).free
        except OSError:
            free = None
        room = None if free is None else max(MIN_CACHE, used + free - LOW_SPACE)
        limit = self.cache_limit()
        if limit is not None and room is not None:
            limit = min(limit, room)
        return {"limit_bytes": limit, "used_bytes": used, "free_bytes": free, "max_bytes": room}

    def set_cache_limit(self, wanted: int) -> dict[str, int | None]:
        """Store a new limit, at most what this disk can hold; then clear down to it."""
        state = self.cache_state()
        limit = max(MIN_CACHE, int(wanted))
        if state["max_bytes"] is not None:
            limit = min(limit, int(state["max_bytes"]))
        self.set_setting("cache_max_bytes", str(limit))
        # The gallery worker clears down to it within about 10 s: never the API, whose answers
        # must not wait for a clean-up.
        return self.cache_state()

    def _free_bytes(self) -> int | None:
        """Free disk space plus the database pages SQLite will reuse before it grows the file."""
        try:
            free = shutil.disk_usage(self.path.parent).free
        except OSError:
            return None  # can't tell
        if self.path.exists():
            with self.connect() as connection:
                pages = connection.execute("PRAGMA freelist_count").fetchone()[0]
                free += pages * connection.execute("PRAGMA page_size").fetchone()[0]
        return free

    def _over(self, limit: int | None, target: bool) -> bool:
        """Short of free space, or over the cache limit (down to 90 % of it once clearing)."""
        free = self._free_bytes()
        if free is not None and free < LOW_SPACE:
            return True
        if limit is None:
            return False
        return self.used_bytes() > (limit * CACHE_TARGET if target else limit)

    def make_room(self, cache_limit: bool = True) -> dict[str, int]:
        """Short of space or over the cache limit: delete the oldest saved data, analyses first,
        then the titles opened longest ago with the people only they had (and their photos),
        until LOW_SPACE is free and the cache is at 90 % of its limit. The title opened last
        stays. Checks at most every 10 s, one clean-up at a time, a short pause per title."""
        removed = {"analyses": 0, "media": 0, "people": 0}
        now = time.monotonic()
        if now - self._space_checked < self.SPACE_CHECK_EVERY:
            return removed
        if not self._room_lock.acquire(blocking=False):
            return removed  # another thread is clearing already
        try:
            self._space_checked = now
            limit = self.cache_limit() if cache_limit else None
            if not self._over(limit, target=False):
                return removed
            return self._clear(removed, limit)
        finally:
            self._room_lock.release()

    def _clear(self, removed: dict[str, int], limit: int | None) -> dict[str, int]:
        while self._over(limit, target=True):
            portraits = []
            with self.connect() as connection:
                ids = [row[0] for row in connection.execute(
                    "SELECT id FROM analyses ORDER BY created_at LIMIT 200").fetchall()]
                if ids:
                    connection.execute(
                        f"DELETE FROM analyses WHERE id IN ({','.join('?' * len(ids))})", ids)
                    removed["analyses"] += len(ids)
                else:
                    row = connection.execute(
                        """SELECT id FROM media WHERE id != (SELECT id FROM media ORDER BY updated_at DESC LIMIT 1)
                           AND id NOT IN (SELECT media_id FROM gallery_jobs
                                          WHERE state='running' AND updated_at >= ?)
                           ORDER BY updated_at LIMIT 1""", (time.time() - self.LEASE,)).fetchone()
                    if not row:
                        break  # only the title on screen is left: nothing more to clear
                    connection.execute("DELETE FROM media WHERE id=?", (row[0],))
                    removed["media"] += 1
                    portraits = self._drop_orphans(connection)
                    removed["people"] += len(portraits)
            self.remove_orphan_portraits(portraits)
            time.sleep(self.CHUNK_PAUSE)
        return removed

    @staticmethod
    def _drop_orphans(connection: sqlite3.Connection) -> list[str | None]:
        """People left in no title (their face vectors go with them); their portrait files."""
        orphans = connection.execute(
            "SELECT id,portrait_path FROM people WHERE id NOT IN (SELECT DISTINCT person_id FROM roles)"
        ).fetchall()
        for row in orphans:
            connection.execute("DELETE FROM person_aliases WHERE person_id=?", (row["id"],))
            connection.execute("DELETE FROM people WHERE id=?", (row["id"],))
        connection.execute(
            "DELETE FROM role_photos WHERE title NOT IN "
            "(SELECT json_extract(metadata_json,'$.role_title') FROM media WHERE metadata_json LIKE '%\"role_title\"%' "
            "AND json_extract(metadata_json,'$.role_title') IS NOT NULL)"  # one NULL would keep every photo
        )
        return [row["portrait_path"] for row in orphans]

    def remove_orphan_portraits(self, paths: list[str | None]) -> None:
        """Remove files after eviction commits, preserving shared legacy paths."""
        candidates = {path for path in paths if path}
        if not candidates:
            return
        with self.portrait_lock, self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            referenced = {
                os.path.normcase(os.path.abspath(row[0]))
                for row in connection.execute("SELECT DISTINCT portrait_path FROM people WHERE portrait_path IS NOT NULL")
            }
            for path in candidates:
                if os.path.normcase(os.path.abspath(path)) not in referenced:
                    try:
                        Path(path).unlink(missing_ok=True)
                    except OSError:
                        pass

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        try:
            yield connection
            connection.commit()
            if getattr(self._jobs_added, "pending", False):  # engine 29: the worker starts at once
                self.gallery_jobs_added.set()
        finally:
            self._jobs_added.pending = False
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA)
            # The API and the worker start together on one database: the check and the change are
            # made under one write lock, so the second never adds the column again (review #17).
            connection.execute("BEGIN IMMEDIATE")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(roles)")}
            if "series" not in columns:
                # 1 = credited elsewhere in the series, not in this episode: recognised, not listed.
                connection.execute("ALTER TABLE roles ADD COLUMN series INTEGER NOT NULL DEFAULT 0")
            connection.execute(
                "INSERT OR IGNORE INTO person_aliases(external_id,person_id) SELECT external_id,id FROM people"
            )
            # 1.2.1: SQLite can reuse old job and actor ids after cache cleanup.
            if "claim_id" not in {row[1] for row in connection.execute("PRAGMA table_info(gallery_jobs)")}:
                connection.execute("ALTER TABLE gallery_jobs ADD COLUMN claim_id TEXT")
            # Engine 32: when TMDb was last asked for a person's photos (0: never, ASK_FAILED: no answer).
            if "photos_asked" not in {row[1] for row in connection.execute("PRAGMA table_info(people)")}:
                connection.execute("ALTER TABLE people ADD COLUMN photos_asked REAL NOT NULL DEFAULT 0")
            self._drop_unshareable_urls(connection)
            # Before engine 30 a character's picture (TVmaze, TheTVDB; a drawing in a cartoon) was kept
            # as a photo of the actor, for every title. Which ones cannot be told afterwards: all from
            # those sites go once, and come back where they belong when the title is opened.
            if not connection.execute("SELECT 1 FROM engine_settings WHERE key='role_photos'").fetchone():
                sites = " OR ".join(f"source LIKE 'https://{host}/%'" for host in imageurls.ROLE_PHOTO_HOSTS)
                # Their finished jobs go too, or nobody would fetch a photo for them again; so does a
                # portrait that can only have been made from such a picture.
                connection.execute(
                    f"""DELETE FROM gallery_jobs WHERE state='done' AND person_id IN
                        (SELECT person_id FROM embeddings WHERE {sites})""")
                connection.execute(
                    f"""UPDATE people SET portrait_path=NULL WHERE id IN (SELECT person_id FROM embeddings WHERE {sites})
                        AND id NOT IN (SELECT person_id FROM embeddings WHERE NOT ({sites}))""")
                connection.execute(f"DELETE FROM embeddings WHERE {sites}")
                connection.execute("DELETE FROM analyses")
                for row in connection.execute("SELECT id,urls_json FROM gallery_jobs WHERE state!='done'").fetchall():
                    urls = json.loads(row["urls_json"] or "[]")
                    kept = [url for url in urls if not imageurls.is_role_photo(url)]
                    if urls and not kept:  # nothing left to fetch: queued again when the title is opened
                        connection.execute("DELETE FROM gallery_jobs WHERE id=?", (row["id"],))
                    elif kept != urls:
                        connection.execute("UPDATE gallery_jobs SET urls_json=? WHERE id=?", (json.dumps(kept), row["id"]))
                connection.execute("INSERT INTO engine_settings(key,value) VALUES('role_photos','1')")
            if "photos" not in {row[1] for row in connection.execute("PRAGMA table_info(role_titles)")}:  # engine 34
                connection.execute("ALTER TABLE role_titles ADD COLUMN photos TEXT")
            # Engine 32 also takes a character's photos from other titles: every movie is asked about again.
            if not connection.execute("SELECT 1 FROM engine_settings WHERE key='role_photos_elsewhere'").fetchone():
                connection.execute("UPDATE role_titles SET updated_at=0 WHERE state='done'")
                connection.execute("INSERT INTO engine_settings(key,value) VALUES('role_photos_elsewhere','1')")

    @staticmethod
    def _drop_unshareable_urls(connection: sqlite3.Connection) -> None:
        """Photo addresses kept before 1.0.7.3 that carry a password or a signed query (Kodi's own
        thumbnails, review #5) are taken out."""
        rows = connection.execute(
            "SELECT id,urls_json FROM gallery_jobs").fetchall()
        for row in rows:
            urls = json.loads(row["urls_json"] or "[]")
            kept = [url for url in urls if imageurls.shareable(url)]
            if kept != urls:
                connection.execute("UPDATE gallery_jobs SET urls_json=? WHERE id=?", (json.dumps(kept), row["id"]))

    def health(self) -> bool:
        try:
            with self.connect() as connection:
                return connection.execute("SELECT 1").fetchone()[0] == 1
        except sqlite3.Error:
            return False

    def upsert_media(
        self, media_key: str, path: Path | str, duration: float, metadata: dict[str, Any]
    ) -> int:
        """Register a title. ``path`` is a local file (NFS mode) or an opaque
        label such as ``kodi-screen`` for screenshot mode, which has no file."""
        if isinstance(path, Path):
            stat = path.stat()
            size, mtime_ns = stat.st_size, stat.st_mtime_ns
        else:
            size, mtime_ns = 0, 0
        now = time.time()
        metadata = {**metadata, "role_title": role_title(metadata, media_key)}
        with self.connect() as connection:
            connection.execute(
                """INSERT INTO media(media_key,path,size,mtime_ns,duration,metadata_json,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(media_key) DO UPDATE SET metadata_json=json_patch(media.metadata_json,excluded.metadata_json),updated_at=excluded.updated_at""",
                (media_key, str(path), size, mtime_ns, duration, json.dumps(metadata), now, now),
            )
            return int(connection.execute("SELECT id FROM media WHERE media_key=?", (media_key,)).fetchone()[0])

    def set_media_crew(self, media_id: int, crew: list[dict[str, Any]]) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE media SET metadata_json=json_set(metadata_json,'$.crew',json(?)) WHERE id=?",
                (json.dumps(crew), media_id),
            )

    def media_id(self, media_key: str) -> int | None:
        with self.connect() as connection:
            row = connection.execute("SELECT id FROM media WHERE media_key=?", (media_key,)).fetchone()
        return int(row[0]) if row else None

    def media_crew(self, media_id: int) -> list[dict[str, Any]] | None:
        """Stored directors/writers, or None when they were never looked up."""
        with self.connect() as connection:
            row = connection.execute(
                "SELECT json_extract(metadata_json,'$.crew') FROM media WHERE id=?", (media_id,)
            ).fetchone()
        return json.loads(row[0]) if row and row[0] is not None else None

    def upsert_person(
        self, external_id: str, name: str, aliases: list[str] | None = None,
        *, connection: sqlite3.Connection | None = None,
    ) -> int:
        now = time.time()
        identifiers = list(dict.fromkeys([external_id] + (aliases or [])))
        with (self.connect() if connection is None else connection) as connection:
            connection.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in identifiers)
            rows = connection.execute(
                f"SELECT DISTINCT person_id FROM person_aliases WHERE external_id IN ({placeholders})",
                identifiers,
            ).fetchall()
            if len(rows) > 1:
                raise PersonIdentityConflict("conflicting person identifiers require explicit reconciliation")
            if rows:
                person_id = int(rows[0][0])
                connection.execute(
                    "UPDATE people SET name=?,updated_at=? WHERE id=?", (name, now, person_id)
                )
            else:
                cursor = connection.execute(
                    "INSERT INTO people(external_id,name,created_at,updated_at) VALUES(?,?,?,?)",
                    (external_id, name, now, now),
                )
                person_id = int(cursor.lastrowid)
            connection.executemany(
                "INSERT OR IGNORE INTO person_aliases(external_id,person_id) VALUES(?,?)",
                [(identifier, person_id) for identifier in identifiers],
            )
            return person_id

    def join_kodi_credit(self, media_id: int, external_id: str, aliases: list[str], *,
                         connection: sqlite3.Connection) -> bool:
        """Kodi names its cast without ids. A name first seen here became a person of its own although
        TMDb's is known from another title: that one had its photos, this one only Kodi's single one.
        TMDb's cast of this very title says they are one. Joined only while Kodi's person is in no title
        (a show counts as one) without the known one: there the name can be somebody else's. Engine 37:
        so is TVmaze's person, whom an accent in the name kept apart; its number is one person everywhere."""
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            find = "SELECT person_id FROM person_aliases WHERE external_id=?"
            known = connection.execute(find, (external_id,)).fetchone()
            others = {row[0] for alias in aliases for row in connection.execute(find, (alias,))} - {known[0] if known else None}
            joins = {"tmdb": {"kodi", "tvmaze"}, "tvmaze": {"kodi"}}.get(external_id.partition(":")[0])
            if not known or not joins or len(others) != 1:
                return False
            keep, other = known[0], others.pop()
            title = self._media_role_title(connection, media_id)
            sites = {str(row[0]).partition(":")[0] for row in connection.execute(
                "SELECT external_id FROM person_aliases WHERE person_id=?", (other,))}
            if sites - joins or "kodi" in sites and connection.execute(
                        """SELECT 1 FROM roles r JOIN media m ON m.id=r.media_id WHERE r.person_id=? AND r.media_id!=?
                           AND json_extract(m.metadata_json,'$.role_title') IS NOT ?
                           AND NOT EXISTS (SELECT 1 FROM roles k WHERE k.person_id=? AND k.media_id=r.media_id)""",
                        (other, media_id, title, keep)).fetchone():
                return False
            stored = {imageurls.photo_key(row[0]) for row in connection.execute(
                "SELECT source FROM embeddings WHERE person_id=?", (keep,))}
            for row in connection.execute("SELECT id,source FROM embeddings WHERE person_id=?", (other,)).fetchall():
                if imageurls.photo_key(row["source"]) not in stored:
                    connection.execute("UPDATE embeddings SET person_id=? WHERE id=?", (keep, row["id"]))
            # Both can have the same row: an episode's own credit stays above the series' one, and a photo
            # already read above one still to come.
            connection.execute(
                """UPDATE roles SET series=0 WHERE person_id=? AND EXISTS (SELECT 1 FROM roles r WHERE r.person_id=?
                   AND r.media_id=roles.media_id AND r.role=roles.role AND r.series=0)""", (keep, other))
            connection.execute(
                """DELETE FROM role_photos WHERE person_id=? AND state!='done' AND EXISTS (SELECT 1 FROM role_photos r
                   WHERE r.person_id=? AND r.title=role_photos.title AND r.source=role_photos.source AND r.state='done')""",
                (keep, other))
            for table in ("roles", "role_photos", "person_aliases", "detections"):
                connection.execute(f"UPDATE OR IGNORE {table} SET person_id=? WHERE person_id=?", (keep, other))
            connection.execute(
                """UPDATE people SET portrait_path=(SELECT portrait_path FROM people WHERE id=?)
                   WHERE id=? AND COALESCE(portrait_path,'')=''""", (other, keep))
            connection.execute("DELETE FROM analyses WHERE media_id IN (SELECT media_id FROM roles WHERE person_id=?)", (keep,))
            connection.execute("DELETE FROM people WHERE id=?", (other,))  # with its jobs: queued anew for the one kept
            self.answers_changed += 1
            return True

    def person_external_ids(self, person_id: int) -> list[str]:
        with self.connect() as connection:
            return [str(row[0]) for row in connection.execute(
                "SELECT external_id FROM person_aliases WHERE person_id=? ORDER BY external_id", (person_id,)
            )]

    def set_roles(
        self, media_id: int, person_id: int, roles: list[str], series: bool = False,
        *, connection: sqlite3.Connection | None = None,
    ) -> None:
        # A credited actor with no character name still belongs to the title: an empty role keeps
        # them in matching and in All Cast (review #16). Lists leave the empty name out.
        roles = [role.strip() for role in roles if role.strip()] or [""]
        with (self.connect() if connection is None else connection) as connection:
            changed = False
            for role in roles:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO roles(media_id,person_id,role,series) VALUES(?,?,?,?)",
                    (media_id, person_id, role.strip(), 1 if series else 0),
                )
                changed = changed or cursor.rowcount > 0
                if not series:  # credited in this episode after all
                    cursor = connection.execute(
                        "UPDATE roles SET series=0 WHERE media_id=? AND person_id=? AND role=? AND series=1",
                        (media_id, person_id, role.strip()),
                    )
                    changed = changed or cursor.rowcount > 0
            if changed:
                self.answers_changed += 1  # engine 29: a cache write still on its way is dropped
                connection.execute("DELETE FROM analyses WHERE media_id=?", (media_id,))

    def enqueue_gallery(
        self, media_id: int, person_id: int, urls: list[str],
        *, connection: sqlite3.Connection | None = None,
    ) -> None:
        """Queue the person's photos for this title. Kodi's cast comes first, with one photo each and no
        TMDb id: a job finished before TMDb's cast arrived is queued again, or the first billed kept
        that one photo for good (until engine 31)."""
        if not urls:
            return
        now = time.time()
        with (self.connect() if connection is None else connection) as connection:
            connection.execute(
                f"""INSERT INTO gallery_jobs(media_id,person_id,urls_json,state,created_at,updated_at)
                   VALUES(?,?,?,'queued',?,?)
                   ON CONFLICT(media_id,person_id) DO UPDATE SET
                     urls_json=excluded.urls_json,
                     -- a job a worker holds stays its own (review 2.7): never queued twice
                     state=CASE WHEN gallery_jobs.state='running' THEN 'running' ELSE 'queued' END,
                     attempts=CASE WHEN gallery_jobs.state='running' AND gallery_jobs.urls_json!=excluded.urls_json THEN 1
                                   WHEN gallery_jobs.state='running' OR (gallery_jobs.state!='done'
                                        AND gallery_jobs.attempts < 4 AND gallery_jobs.urls_json=excluded.urls_json)
                                   THEN gallery_jobs.attempts ELSE 0 END,
                     error=CASE WHEN gallery_jobs.urls_json=excluded.urls_json THEN gallery_jobs.error ELSE NULL END,
                     updated_at=excluded.updated_at
                   WHERE (gallery_jobs.state!='done'
                          AND (gallery_jobs.attempts < 4 OR gallery_jobs.urls_json!=excluded.urls_json))
                      OR (gallery_jobs.urls_json!=excluded.urls_json
                          AND NOT EXISTS (SELECT 1 FROM embeddings e WHERE e.person_id=gallery_jobs.person_id))
                      OR {self.UNASKED}
                      OR (gallery_jobs.updated_at < ? AND EXISTS (SELECT 1 FROM people p
                          WHERE p.id=gallery_jobs.person_id AND ABS(p.photos_asked)=?))""",
                (media_id, person_id, json.dumps(urls), now, now, now - self.ASK_RETRY, self.ASK_FAILED),
            )
            self._jobs_added.pending = True  # the worker is woken once this is committed

    # A job is tried at most ATTEMPTS times. A claimed ("running") job whose worker died is claimed
    # again once its lease is over, and a worker starting up takes back what its predecessor held
    # (review #6). Counts shown to Kodi use the same rules as the claim: an exhausted job, or one
    # nobody can finish, is never "still fetching".
    LEASE = 1800.0  # seconds; a try is at most 4 (the SQL below)
    CLAIMABLE = ("(g.attempts < 4 AND (g.state IN ('queued','retry')"
                 " OR (g.state='running' AND g.updated_at < :stale)))")
    # A failed try ('retry') is still to come while tries are left (review 2.7: it counted as done).
    PENDING = ("((g.state IN ('queued','retry') AND g.attempts < 4)"
               " OR (g.state='running' AND (g.updated_at >= :stale OR g.attempts < 4)))")

    ASK_FAILED = 1.0     # photos_asked: TMDb was asked and did not answer (-1: another site, no TMDb id yet)
    ASK_RETRY = 3600.0   # then again after this long, at the earliest
    UNASKED = ("EXISTS (SELECT 1 FROM people p JOIN person_aliases a ON a.person_id=p.id"
               " WHERE p.id=gallery_jobs.person_id AND p.photos_asked<=0 AND a.external_id LIKE 'tmdb:%')")

    def recover_gallery_jobs(self) -> int:
        """At worker start: jobs left running by a worker that stopped go back to the queue, the
        interrupted try not counted. One worker per database (the engine's thread, the container's
        worker), so whatever is running now has no owner."""
        with self.connect() as connection:
            recovered = connection.execute(
                "UPDATE gallery_jobs SET state='queued',attempts=MAX(0,attempts-1) WHERE state='running'"
            ).rowcount
        # The single worker has not started any writers yet. Only reclaim our
        # own interrupted files, never legacy names or a referenced portrait.
        try:
            with os.scandir(self.portrait_dir()) as entries:
                leftovers = [
                    entry.path for entry in entries
                    if re.fullmatch(r"xray-p-(?:[0-9a-f]{32}\.jpg|[a-z0-9_]{8}\.tmp)", entry.name)
                    and entry.is_file(follow_symlinks=False)
                ]
            self.remove_orphan_portraits(leftovers)
        except OSError:
            pass  # A missing or unreadable portrait cache must not prevent startup.
        return recovered

    def claim_gallery_job(self) -> sqlite3.Row | None:
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # The title opened last comes first (the one on screen), its own cast before the rest
            # of a series' cast, then the order they were queued. Plain arrival order made a new
            # episode wait behind the previous episode's whole-series photos.
            row = connection.execute(
                f"""SELECT g.*, hex(randomblob(16)) AS lease_id FROM gallery_jobs g JOIN media m ON m.id=g.media_id
                   WHERE {self.CLAIMABLE}
                   ORDER BY m.updated_at DESC,
                            CASE WHEN EXISTS (SELECT 1 FROM roles r WHERE r.media_id=g.media_id
                                              AND r.person_id=g.person_id AND r.series=0) THEN 0 ELSE 1 END,
                            g.created_at, g.id
                   LIMIT 1""",
                {"stale": time.time() - self.LEASE},
            ).fetchone()
            if row:
                connection.execute(
                    "UPDATE gallery_jobs SET state='running',attempts=attempts+1,updated_at=?,claim_id=? WHERE id=?",
                    (time.time(), row["lease_id"], row["id"]),
                )
            return row

    def release_gallery_job(self, job_id: int) -> None:
        """A claimed job put back untouched (its person is being fetched for another title)."""
        with self.connect() as connection:
            connection.execute(
                "UPDATE gallery_jobs SET state='queued',attempts=MAX(0,attempts-1) WHERE id=? AND state='running'",
                (job_id,),
            )

    def person_checked_since(self, person_id: int, since: float) -> bool:
        """TMDb was asked for this person's photos after `since`."""
        with self.connect() as connection:
            return connection.execute(
                "SELECT 1 FROM people WHERE id=? AND photos_asked>=?", (person_id, since)).fetchone() is not None

    def set_photos_asked(self, person_id: int, answered: bool, on_tmdb: bool = True) -> None:
        """Without a TMDb id only a failure is kept: TMDb is still to be asked once the id is known."""
        value = (time.time() if on_tmdb else 0.0) if answered else (self.ASK_FAILED if on_tmdb else -self.ASK_FAILED)
        with self.connect() as connection:
            connection.execute("UPDATE people SET photos_asked=? WHERE id=?", (value, person_id))

    @staticmethod
    def _owns_claim(connection: sqlite3.Connection, claim: sqlite3.Row, person_id: int) -> bool:
        # Check and write in one transaction, even if the previous title was evicted.
        connection.execute("BEGIN IMMEDIATE")
        return connection.execute(
            """SELECT 1 FROM gallery_jobs WHERE id=? AND person_id=? AND claim_id=? AND state='running'""",
            (claim["id"], person_id, claim["lease_id"]),
        ).fetchone() is not None

    def finish_gallery_job(self, job_id: int, error: str | None = None, *, claim: sqlite3.Row | None = None) -> None:
        state = "done" if error is None else "retry"
        with self.connect() as connection:
            if claim is not None and (job_id != claim["id"] or not self._owns_claim(connection, claim, claim["person_id"])):
                return
            # The TMDb id came while the job ran without it: once more, now with it.
            connection.execute(
                f"""UPDATE gallery_jobs SET state=CASE WHEN ?='done' AND {self.UNASKED} THEN 'queued' ELSE ? END,
                   error=?,updated_at=?,
                   attempts=CASE WHEN ?='retry' AND urls_json!=? OR ?='done' AND {self.UNASKED} THEN 0
                                 ELSE attempts END WHERE id=?""",
                (state, state, error[:500] if error else None, time.time(), state,
                 claim["urls_json"] if claim is not None else None, state, job_id),
            )

    def add_embedding(
        self,
        person_id: int,
        vector: np.ndarray,
        model_id: str,
        model_version: str,
        source: str,
        quality: float,
        media_id: int | None = None,
        scope: str = "global",
        *, claim: sqlite3.Row | None = None,
    ) -> None:
        contiguous = np.asarray(vector, dtype=np.float32).reshape(-1)
        with self.connect() as connection:
            if claim is not None and not self._owns_claim(connection, claim, person_id):
                return
            connection.execute(
                """INSERT INTO embeddings(person_id,media_id,scope,model_id,model_version,dimension,vector,source,quality,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    person_id,
                    media_id,
                    scope,
                    model_id,
                    model_version,
                    contiguous.size,
                    contiguous.tobytes(),
                    source,
                    quality,
                    time.time(),
                ),
            )
            self.answers_changed += 1  # engine 29: a cache write still on its way is dropped
            connection.execute(
                "DELETE FROM analyses WHERE media_id IN (SELECT media_id FROM roles WHERE person_id=?)",
                (person_id,),
            )

    def count_embeddings(self, person_id: int, model_id: str, model_version: str) -> int:
        with self.connect() as connection:
            return int(
                connection.execute(
                    "SELECT COUNT(*) FROM embeddings WHERE person_id=? AND model_id=? AND model_version=?",
                    (person_id, model_id, model_version),
                ).fetchone()[0]
            )

    def embedding_sources(self, person_id: int, model_id: str, model_version: str) -> set[str]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT source FROM embeddings WHERE person_id=? AND model_id=? AND model_version=?",
                (person_id, model_id, model_version),
            ).fetchall()
        return {str(row[0]) for row in rows}

    def gallery_for_media(self, media_id: int, model_id: str, model_version: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT p.id person_id,p.external_id,p.name,p.portrait_path,e.vector,e.dimension,
                          e.id embedding_id,e.source,json_group_array(DISTINCT r.role) roles,MIN(r.series) series
                   FROM roles r JOIN people p ON p.id=r.person_id
                   JOIN embeddings e ON e.person_id=p.id
                   WHERE r.media_id=? AND e.model_id=? AND e.model_version=?
                     AND (e.scope='global' OR e.media_id=?)
                   GROUP BY p.id,e.id""",
                (media_id, model_id, model_version, media_id),
            ).fetchall()
        # A TMDb photo stored in two sizes (before engine 29) counts once: no rebuild needed.
        kept: dict[tuple[int, Any], Any] = {}
        for row in rows:
            photo = imageurls.photo_key(row["source"])
            key = (row["person_id"], photo if photo != row["source"] else row["embedding_id"])
            if key not in kept or imageurls.better_size(kept[key]["source"], row["source"]):
                kept[key] = row
        rows = list(kept.values())
        return [
            {
                "person_id": row["person_id"],
                "external_id": row["external_id"],
                "name": row["name"],
                "portrait_path": row["portrait_path"],
                "roles": [role for role in json.loads(row["roles"]) if role],
                "series": bool(row["series"]),
                "vector": np.frombuffer(row["vector"], dtype=np.float32, count=row["dimension"]).copy(),
            }
            for row in rows
        ]

    # -- role photos (engine 30) ---------------------------------------------------------------
    ROLE_RECHECK = 30 * 86400.0  # a title looked up this long ago is asked about again
    ROLE_RETRY = 3600.0          # after a failure, at the earliest
    ROLE_PHOTOS = 5              # per person and title
    # The titles with a photo to read. One pass over the titles: joined photo by photo, 16,000
    # waiting photos of 400 titles took 13 s.
    ROLE_WAITING = ("SELECT id,json_extract(metadata_json,'$.role_title') title FROM media "
                    "WHERE title IN (SELECT title FROM role_photos WHERE state='queued')")

    @staticmethod
    def _media_role_title(connection: sqlite3.Connection, media_id: int) -> str | None:
        row = connection.execute(
            "SELECT json_extract(metadata_json,'$.role_title') FROM media WHERE id=?", (media_id,)).fetchone()
        return row[0] if row else None

    def enqueue_role_photos(
        self, media_id: int, person_id: int, urls: list[str], *, connection: sqlite3.Connection | None = None,
    ) -> None:
        now = time.time()
        with (self.connect() if connection is None else connection) as connection:
            title = self._media_role_title(connection, media_id)
            if title:
                connection.executemany(
                    """INSERT INTO role_photos(title,person_id,source,updated_at) VALUES(?,?,?,?)
                       ON CONFLICT(title,person_id,source) DO UPDATE SET state='queued',updated_at=excluded.updated_at
                       WHERE state='failed' AND updated_at < ?""",
                    [(title, person_id, url, now, now - self.ROLE_RETRY) for url in urls[: self.ROLE_PHOTOS]],
                )

    def enqueue_role_title(self, media_id: int) -> list[tuple[str, str]]:
        """A title was opened and its cast is known (a look-up before that would find nobody): look it
        up when it is time to, and try the photos again that failed long enough ago. The answer kept
        from an earlier look-up, to match with this cast: each episode of a show has its own guests."""
        now = time.time()
        with self.connect() as connection:
            title = self._media_role_title(connection, media_id)
            if not title or not connection.execute("SELECT 1 FROM roles WHERE media_id=? LIMIT 1", (media_id,)).fetchone():
                return []
            if title.startswith(("movie:", "show:")):
                connection.execute(
                    """INSERT INTO role_titles(title,media_id,updated_at) VALUES(?,?,?)
                       ON CONFLICT(title) DO UPDATE SET media_id=excluded.media_id,state='queued',updated_at=excluded.updated_at
                       WHERE state!='queued' AND updated_at < ? - CASE state WHEN 'done' THEN ? ELSE ? END""",
                    (title, media_id, now, now, self.ROLE_RECHECK, self.ROLE_RETRY),
                )
            connection.execute(
                "UPDATE role_photos SET state='queued',updated_at=? WHERE title=? AND state='failed' AND updated_at < ?",
                (now, title, now - self.ROLE_RETRY))
            kept = connection.execute("SELECT photos FROM role_titles WHERE title=? AND state='done'", (title,)).fetchone()
        return [tuple(photo) for photo in json.loads(kept[0])] if kept and kept[0] else []

    def role_work(self) -> bool:
        with self.connect() as connection:
            return connection.execute(
                f"""SELECT EXISTS (SELECT 1 FROM role_titles WHERE state='queued')
                       OR (EXISTS (SELECT 1 FROM role_photos WHERE state='queued') AND EXISTS ({self.ROLE_WAITING}))"""
            ).fetchone()[0] == 1

    def role_title_waits(self) -> bool:
        with self.connect() as connection:
            return connection.execute("SELECT EXISTS (SELECT 1 FROM role_titles WHERE state='queued')").fetchone()[0] == 1

    def claim_role_title(self) -> dict[str, Any] | None:
        """A title to look up: marked failed until `finish_role_title`, so a crash is never a loop."""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT t.title,t.media_id,json_extract(m.metadata_json,
                     CASE WHEN t.title LIKE 'show:%' THEN '$.show_unique_ids' ELSE '$.unique_ids' END) ids FROM role_titles t
                   JOIN media m ON m.id=t.media_id WHERE t.state='queued' ORDER BY m.updated_at DESC LIMIT 1""").fetchone()
            if not row:
                return None
            connection.execute("UPDATE role_titles SET state='failed',updated_at=? WHERE title=?", (time.time(), row["title"]))
            return {"title": row["title"], "media_id": row["media_id"], "unique_ids": json.loads(row["ids"] or "{}")}

    def finish_role_title(self, title: str, photos: list[tuple[str, str]]) -> None:
        with self.connect() as connection:
            connection.execute("UPDATE role_titles SET state='done',photos=?,updated_at=? WHERE title=?",
                               (json.dumps(photos), time.time(), title))

    def role_title_media(self, title: str) -> list[int]:
        """The movie, or the episodes of the show opened so far."""
        with self.connect() as connection:
            return [row[0] for row in connection.execute(
                "SELECT id FROM media WHERE json_extract(metadata_json,'$.role_title')=? ORDER BY updated_at DESC", (title,))]

    def role_photo_sources(self, media_id: int) -> set[tuple[int, str]]:
        with self.connect() as connection:
            return {(row[0], row[1]) for row in connection.execute(
                "SELECT person_id,source FROM role_photos WHERE title=?", (self._media_role_title(connection, media_id),))}

    def claim_role_photo(self) -> dict[str, Any] | None:
        """The next photo to read, the title opened last first; marked failed until it is stored."""
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                f"""SELECT rp.title,rp.person_id,rp.source,m.id media_id
                   FROM ({self.ROLE_WAITING} ORDER BY updated_at DESC LIMIT 1) m JOIN role_photos rp ON rp.title=m.title
                   WHERE rp.state='queued' ORDER BY rp.rowid LIMIT 1""").fetchone()
            if not row:
                return None
            connection.execute(
                "UPDATE role_photos SET state='failed',updated_at=? WHERE title=? AND person_id=? AND source=?",
                (time.time(), row["title"], row["person_id"], row["source"]))
            return dict(row)

    def finish_role_photo(self, photo: dict[str, Any], vector: np.ndarray | None, model: str,
                          state: str = "done") -> None:
        """Store the face, or (None) that this picture has none to use. Answers of the title are made again.
        "other": it shows another actor of the title, so it is not listed with this person's photos."""
        data = None if vector is None else np.asarray(vector, dtype=np.float32).reshape(-1).tobytes()
        with self.connect() as connection:
            connection.execute(
                "UPDATE role_photos SET state=?,vector=?,model=?,updated_at=? WHERE title=? AND person_id=? AND source=?",
                (state, data, model, time.time(), photo["title"], photo["person_id"], photo["source"]))
            if data:
                self.answers_changed += 1
                connection.execute(
                    """DELETE FROM analyses WHERE media_id IN
                       (SELECT id FROM media WHERE json_extract(metadata_json,'$.role_title')=?)""", (photo["title"],))

    def role_gallery(self, media_id: int, model_id: str, model_version: str) -> list[dict[str, Any]]:
        """The faces of this title's characters, as `gallery_for_media` gives the actors' own."""
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT p.id person_id,p.external_id,p.name,p.portrait_path,rp.vector,
                          json_group_array(DISTINCT r.role) roles,MIN(r.series) series
                   FROM role_photos rp JOIN people p ON p.id=rp.person_id
                   JOIN roles r ON r.person_id=p.id AND r.media_id=?
                   WHERE rp.title=? AND rp.vector IS NOT NULL AND rp.model=?
                   GROUP BY rp.person_id,rp.source""",
                (media_id, self._media_role_title(connection, media_id), f"{model_id}:{model_version}"),
            ).fetchall()
        return [
            {"person_id": row["person_id"], "external_id": row["external_id"], "name": row["name"],
             "portrait_path": row["portrait_path"], "roles": [role for role in json.loads(row["roles"]) if role],
             "series": bool(row["series"]), "vector": np.frombuffer(row["vector"], dtype=np.float32).copy()}
            for row in rows
        ]

    def get_cached(self, media_id: int, bucket: int, model_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT response_json FROM analyses WHERE media_id=? AND timestamp_bucket=? AND model_id=?",
                (media_id, bucket, model_id),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def put_analysis(
        self,
        media_id: int,
        timestamp: float,
        bucket: int,
        model_id: str,
        response: dict[str, Any],
        latency_ms: float,
        unchanged_since: int | None = None,
    ) -> None:
        if unchanged_since is not None and self.answers_changed != unchanged_since:
            return  # the gallery or the cast changed meanwhile: this answer may be out of date
        self.make_room(cache_limit=False)  # free space only: the limit is the gallery worker's
        with self.connect() as connection:
            connection.execute(
                """INSERT OR REPLACE INTO analyses(media_id,timestamp,timestamp_bucket,model_id,response_json,latency_ms,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (media_id, timestamp, bucket, model_id, json.dumps(response), latency_ms, time.time()),
            )
            analysis_id = int(
                connection.execute(
                    "SELECT id FROM analyses WHERE media_id=? AND timestamp_bucket=? AND model_id=?",
                    (media_id, bucket, model_id),
                ).fetchone()[0]
            )
            for detection in response.get("people", []):
                actor = detection.get("actor", {})
                person = connection.execute(
                    "SELECT id FROM people WHERE external_id=?", (actor.get("id"),)
                ).fetchone()
                connection.execute(
                    """INSERT INTO detections(analysis_id,person_id,bbox_json,similarity,top2_margin,accepted)
                       VALUES(?,?,?,?,?,?)""",
                    (
                        analysis_id,
                        int(person[0]) if person else None,
                        json.dumps(detection.get("bbox", {})),
                        detection.get("similarity"),
                        detection.get("top2_margin"),
                        1 if detection.get("accepted") else 0,
                    ),
                )

    def set_portrait(self, person_id: int, path: Path, *, claim: sqlite3.Row | None = None) -> bool:
        with self.connect() as connection:
            if claim is not None and not self._owns_claim(connection, claim, person_id):
                return False
            # A gallery claim may only fill a missing portrait. Existing cache paths stay valid.
            return connection.execute(
                """UPDATE people SET portrait_path=?,updated_at=? WHERE id=?
                   AND (? OR portrait_path IS NULL OR portrait_path='')""",
                (str(path), time.time(), person_id, claim is None),
            ).rowcount == 1

    def person(self, person_id: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT id,external_id,name,portrait_path FROM people WHERE id=?", (person_id,)
            ).fetchone()
        return dict(row) if row else None

    def media_cast(self, media_key: str, series: bool = False) -> list[dict[str, Any]] | None:
        """Cast of one title in billing order, or None for an unknown key. ``series``: everyone
        known for the show (this episode's people first), each with ``in_episode`` and ``ready``
        (reference photos fetched, so the face can be recognised)."""
        with self.connect() as connection:
            media = connection.execute(
                "SELECT id,json_extract(metadata_json,'$.series_order') FROM media WHERE media_key=?", (media_key,)
            ).fetchone()
            if media is None:
                return None
            rows = connection.execute(
                f"""SELECT p.external_id,p.name,p.portrait_path,json_group_array(DISTINCT r.role) roles,
                          MIN(r.id) billing,MIN(r.series) series,g.urls_json,g.state,
                          EXISTS (SELECT 1 FROM embeddings e WHERE e.person_id=p.id) embedded,
                          COALESCE({self.PENDING} OR (g.state='retry' AND g.attempts < 4), 0) busy
                   FROM roles r JOIN people p ON p.id=r.person_id
                   LEFT JOIN gallery_jobs g ON g.person_id=p.id AND g.media_id=r.media_id
                   WHERE r.media_id=:media AND (:series OR r.series=0) GROUP BY p.id
                   ORDER BY MIN(r.series),billing""",
                {"media": media[0], "series": 1 if series else 0, "stale": time.time() - self.LEASE},
            ).fetchall()
        cast = []
        for row in rows:
            urls = json.loads(row["urls_json"]) if row["urls_json"] else []
            image = next((url for url in urls if str(url).startswith("https://")), None)
            roles = [role for role in json.loads(row["roles"]) if role]
            entry = {"id": row["external_id"], "name": row["name"], "roles": roles,
                     "portrait": bool(row["portrait_path"]), "image": image}
            if series:
                entry["in_episode"] = not row["series"]
                entry["ready"] = bool(row["embedded"]) or not row["busy"]  # exhausted: not waited for
            cast.append(entry)
        if series and media[1]:  # the show's order: most episodes first; others after, in billing
            rank = {external_id: index for index, external_id in enumerate(json.loads(media[1]))}
            cast.sort(key=lambda entry: rank.get(entry["id"], len(rank)))
        return cast

    def set_cast_scope(self, media_id: int, scope: str) -> None:
        """film, episode (credits of this very episode) or show (only the show's credits found)."""
        with self.connect() as connection:
            connection.execute(
                "UPDATE media SET metadata_json=json_set(metadata_json,'$.cast_scope',?) WHERE id=?",
                (scope, media_id),
            )

    def set_series_order(self, media_id: int, external_ids: list[str]) -> None:
        with self.connect() as connection:
            connection.execute(
                "UPDATE media SET metadata_json=json_set(metadata_json,'$.series_order',json(?)) WHERE id=?",
                (json.dumps(external_ids), media_id),
            )

    def cast_scope_by_id(self, media_id: int) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT json_extract(metadata_json,'$.cast_scope') FROM media WHERE id=?", (media_id,)
            ).fetchone()
        return row[0] if row else None

    def cast_scope(self, media_key: str) -> str | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT json_extract(metadata_json,'$.cast_scope') FROM media WHERE media_key=?", (media_key,)
            ).fetchone()
        return row[0] if row else None

    def drop_series_roles(self, media_id: int, external_ids: list[str]) -> None:
        if not external_ids:
            return
        with self.connect() as connection:
            marks = ",".join("?" * len(external_ids))
            connection.execute(
                f"""DELETE FROM roles WHERE media_id=? AND series=1 AND person_id IN
                    (SELECT id FROM people WHERE external_id IN ({marks}))""", [media_id, *external_ids])
            connection.execute(
                f"""DELETE FROM gallery_jobs WHERE media_id=? AND state!='done' AND person_id IN
                    (SELECT id FROM people WHERE external_id IN ({marks}))""", [media_id, *external_ids])

    def media_people(self, media_id: int) -> list[tuple[int, str]]:
        with self.connect() as connection:
            return [(int(row[0]), row[1]) for row in connection.execute(
                "SELECT DISTINCT p.id,p.name FROM roles r JOIN people p ON p.id=r.person_id WHERE r.media_id=?", (media_id,))]

    def media_cast_by_id(self, media_id: int) -> list[dict[str, Any]]:
        """External ids and names of this title's own (non-series) cast."""
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT DISTINCT p.external_id id,p.name name FROM roles r JOIN people p ON p.id=r.person_id
                   WHERE r.media_id=? AND r.series=0""", (media_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def portrait(self, external_id: str) -> Path | None:
        with self.connect() as connection:
            row = connection.execute("SELECT portrait_path FROM people WHERE external_id=?", (external_id,)).fetchone()
        return Path(row[0]) if row and row[0] else None

    def person_photos(self, external_id: str | None, name: str | None = None) -> list[dict[str, Any]] | None:
        """engine-v31: the photos saved for one person, for the add-on's Photos tab: the actor's own
        first, then the characters', the title opened last first. None for someone who is in no cast."""
        with self.connect() as connection:
            if external_id:
                found = connection.execute(
                    "SELECT person_id FROM person_aliases WHERE external_id=?", (external_id,)).fetchall()
            else:  # a name alone only when it is one person's
                found = connection.execute("SELECT id FROM people WHERE name=? COLLATE NOCASE LIMIT 2", (name or "",)).fetchall()
            if len(found) != 1:
                return None
            person_id = found[0][0]
            own = connection.execute(
                "SELECT source FROM embeddings WHERE person_id=? GROUP BY source ORDER BY MIN(id)", (person_id,)).fetchall()
            played = connection.execute(
                """SELECT json_extract(m.metadata_json,'$.role_title') role_title,r.role,
                          COALESCE(NULLIF(json_extract(m.metadata_json,'$.show'),''),json_extract(m.metadata_json,'$.title')) title
                   FROM roles r JOIN media m ON m.id=r.media_id WHERE r.person_id=?
                   ORDER BY m.updated_at DESC,r.id""", (person_id,)).fetchall()
            in_role = connection.execute(
                """SELECT title,source,vector IS NOT NULL used FROM role_photos
                   WHERE person_id=? AND state='done' ORDER BY rowid""", (person_id,)).fetchall()
        titles: dict[str, dict[str, Any]] = {}
        for row in played:
            entry = titles.setdefault(row["role_title"], {"title": row["title"], "roles": []})
            if row["role"] and row["role"] not in entry["roles"]:
                entry["roles"].append(row["role"])
        order = {title: index for index, title in enumerate(titles)}
        photos = [{"kind": "actor", "url": imageurls.unwrap(row["source"]), "used": True} for row in own]
        for row in sorted(in_role, key=lambda row: order.get(row["title"], len(order))):
            photos.append({"kind": "character", "url": imageurls.unwrap(row["source"]), "used": bool(row["used"]),
                           **titles.get(row["title"], {"title": None, "roles": []})})
        # Kodi's own cast photos can be a path on the network with a password: never sent out.
        return [{**photo, "site": imageurls.photo_site(photo["url"])} for photo in photos
                if imageurls.shareable(photo["url"])]

    def stats(self) -> dict[str, Any]:
        with self.connect() as connection:
            counts = {
                table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in ("media", "people", "embeddings", "analyses", "detections", "gallery_jobs")
            }
            avg = connection.execute("SELECT AVG(latency_ms) FROM analyses").fetchone()[0]
        counts.update({"db_bytes": self.path.stat().st_size if self.path.exists() else 0, "average_latency_ms": avg or 0})
        return counts

    def gallery_counts(self, media_id: int, model_id: str, model_version: str) -> tuple[int, int]:
        with self.connect() as connection:
            # Someone with a photo who waits for the rest is counted once, as waiting ("67 of 98" for a
            # cast of 67). Never none while there is a photo to match with: Kodi would wait for one.
            known, waiting = connection.execute(
                f"""SELECT COUNT(*),COALESCE(SUM(EXISTS (SELECT 1 FROM gallery_jobs g WHERE g.media_id=:media
                                                AND g.person_id=c.person_id AND {self.PENDING})),0)
                   FROM (SELECT DISTINCT r.person_id FROM roles r JOIN embeddings e ON e.person_id=r.person_id
                         WHERE r.media_id=:media AND r.series=0 AND e.model_id=:model AND e.model_version=:version) c""",
                {"media": media_id, "model": model_id, "version": model_version, "stale": time.time() - self.LEASE},
            ).fetchone()
            ready = max(known - waiting, min(known, 1))
            # Photos of this title's own cast; the rest of a series is fetched behind them.
            queued = connection.execute(
                f"""SELECT COUNT(*) FROM gallery_jobs g WHERE g.media_id=:media AND {self.PENDING}
                     AND NOT (EXISTS (SELECT 1 FROM roles r WHERE r.media_id=g.media_id
                                      AND r.person_id=g.person_id AND r.series=1)
                              AND NOT EXISTS (SELECT 1 FROM roles r WHERE r.media_id=g.media_id
                                              AND r.person_id=g.person_id AND r.series=0))""",
                {"media": media_id, "stale": time.time() - self.LEASE},
            ).fetchone()[0]
        return int(ready), int(queued)

    def media_has_roles(self, media_id: int) -> bool:
        with self.connect() as connection:
            return connection.execute("SELECT 1 FROM roles WHERE media_id=? LIMIT 1", (media_id,)).fetchone() is not None

    def prune_analyses(self, older_than: float) -> int:
        with self.connect() as connection:
            cursor = connection.execute("DELETE FROM analyses WHERE created_at < ?", (older_than,))
            return cursor.rowcount

    def prune_stale(self, analyses_before: float, media_before: float) -> dict[str, Any]:
        """Drop old analyses, titles not opened since media_before, and people
        left in no title. Returns counts and the orphaned portrait files."""
        with self.connect() as connection:
            analyses = connection.execute(
                "DELETE FROM analyses WHERE created_at < ?", (analyses_before,)
            ).rowcount
            media = connection.execute(
                """DELETE FROM media WHERE updated_at < ? AND id NOT IN
                   (SELECT media_id FROM gallery_jobs WHERE state='running' AND updated_at >= ?)""",
                (media_before, time.time() - self.LEASE),
            ).rowcount
            portraits = self._drop_orphans(connection)
        return {
            "analyses": analyses,
            "media": media,
            "people": len(portraits),
            "portraits": [path for path in portraits if path],
        }

    def invalidate_media(self, media_key: str) -> int:
        with self.connect() as connection:
            self.answers_changed += 1  # engine 29: a cache write still on its way is dropped
            cursor = connection.execute(
                "DELETE FROM analyses WHERE media_id=(SELECT id FROM media WHERE media_key=?)",
                (media_key,),
            )
            return cursor.rowcount

    def gallery_status(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """SELECT p.external_id,p.name,g.state,g.attempts,g.error,
                          COUNT(e.id) AS embeddings
                   FROM gallery_jobs g JOIN people p ON p.id=g.person_id
                   LEFT JOIN embeddings e ON e.person_id=p.id
                   GROUP BY g.id ORDER BY p.name"""
            ).fetchall()
        return [dict(row) for row in rows]

    def rebuild_gallery(self, external_id: str | None = None) -> dict[str, int]:
        with self.connect() as connection:
            if external_id:
                people = connection.execute(
                    "SELECT id FROM people WHERE external_id=?", (external_id,)
                ).fetchall()
            else:
                people = connection.execute("SELECT id FROM people").fetchall()
            person_ids = [int(row[0]) for row in people]
            if not person_ids:
                return {"people": 0, "embeddings_deleted": 0, "jobs_queued": 0}
            placeholders = ",".join("?" for _ in person_ids)
            analyses = connection.execute(
                f"SELECT DISTINCT media_id FROM roles WHERE person_id IN ({placeholders})", person_ids
            ).fetchall()
            media_ids = [int(row[0]) for row in analyses]
            deleted = connection.execute(
                f"DELETE FROM embeddings WHERE person_id IN ({placeholders})", person_ids
            ).rowcount
            queued = connection.execute(
                f"""UPDATE gallery_jobs SET state='queued',attempts=0,error=NULL,updated_at=?
                    WHERE person_id IN ({placeholders})""",
                (time.time(), *person_ids),
            ).rowcount
            if media_ids:
                media_placeholders = ",".join("?" for _ in media_ids)
                self.answers_changed += 1  # engine 29: a cache write still on its way is dropped
                connection.execute(
                    f"DELETE FROM analyses WHERE media_id IN ({media_placeholders})", media_ids
                )
            return {"people": len(person_ids), "embeddings_deleted": deleted, "jobs_queued": queued}
