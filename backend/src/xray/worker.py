from __future__ import annotations

import logging
import os
import signal
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from xray.config import load_settings
from xray.db import Database
from xray.gallery import GalleryBuilder
from xray.logsafe import quiet_and_redact
from xray.metadata import CompositeMetadataProvider
from xray.recognition import OpenCvSFaceBackend

BUSY = [0.0]  # monotonic time the worker last had work (an on-demand server sleeps only after it)


def run_loop(should_stop, recognizer=None, database=None, paced: bool = True) -> None:
    """Process gallery jobs until should_stop() is true (thread or process).

    Engine 20: the single-process engine passes the API's own recognizer and database, so its
    face models are loaded once, not twice (the backend's lock keeps their calls apart)."""
    settings = load_settings()
    if database is None:
        database = Database(settings.database.path, settings.cache.max_bytes)
        database.initialize()
    recovered = database.recover_gallery_jobs()  # what a stopped worker was fetching (review #6)
    if recovered:
        logging.info("gallery jobs taken back from a stopped worker: %s", recovered)
    if recognizer is None:
        recognizer = OpenCvSFaceBackend(settings)
    builder = GalleryBuilder(settings, database, recognizer, CompositeMetadataProvider(settings))
    if not paced:
        # Engine 35, a home server: no video plays there, so nothing needs the pauses between the photos.
        # A new episode's cast with all its characters: 26 s instead of 66 s (two cores of an i5-7200U).
        builder.REST = 0.0
    next_maintenance = time.monotonic() + 300  # first pass 5 min after start
    with ThreadPoolExecutor(max_workers=builder.PEOPLE_AT_ONCE + builder.ROLES_AT_ONCE,
                            thread_name_prefix="gallery") as pool:
        people: set = set()
        roles: set = set()
        look_up = None
        while not should_stop():
            try:
                people = {future for future in people if not future.done()}
                roles = {future for future in roles if not future.done()}
                while len(people) < builder.PEOPLE_AT_ONCE:
                    job = builder.claim()
                    if not job:
                        break
                    people.add(pool.submit(builder.process, job))
                # Which character photos there are is asked meanwhile (engine 35): up to ten seconds of
                # waiting for TheTVDB, no work.
                if (look_up is None or look_up.done()) and database.role_title_waits():
                    title = database.claim_role_title()
                    if title:
                        look_up = pool.submit(builder.look_up_title, title)
                        roles.add(look_up)
                # The photos come after the actors' own. Engine 35: several at once, as those (the waiting
                # is shared, the face work still runs one at a time); never in the place of an actor's.
                # Claimed here: a title opened a moment later has its actors' photos taken first (review).
                while not people and len(roles) < builder.ROLES_AT_ONCE and database.role_work():
                    photo = database.claim_role_photo()
                    if not photo:
                        break  # only a look-up waits
                    roles.add(pool.submit(builder.read_role_photo, photo))
            except Exception:  # a database error while claiming must not end the worker for good
                logging.exception("gallery worker step failed")
                time.sleep(5)
                continue
            running = people | roles
            if running:
                BUSY[0] = time.monotonic()
                wait(running, timeout=1.0, return_when=FIRST_COMPLETED)
                for future in [future for future in running if future.done()]:
                    if future.exception() is not None:
                        logging.error("gallery job failed: %r", future.exception())
                continue
            if time.monotonic() >= next_maintenance:
                BUSY[0] = time.monotonic()
                try:
                    logging.info("maintenance %s", builder.maintain())
                except Exception:  # never let housekeeping stop the worker
                    logging.exception("maintenance failed")
                next_maintenance = time.monotonic() + 86400
            # Nothing to fetch: look again in a second, or at once when this engine queues a job
            # (engine 29: a new title's photos no longer wait for the next look).
            if database.gallery_jobs_added.wait(1):
                database.gallery_jobs_added.clear()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s operation=gallery-worker %(message)s")
    quiet_and_redact()  # no TMDb key in the worker's log (issue #2)
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if os.environ.get("XRAY_WORKER_IN_ENGINE") == "1":
        # An xray-worker container from a compose file before 1.2.0: the server's engine has the
        # worker inside now. Two would fetch the same photos, so this one only waits to be removed.
        logging.warning("the gallery worker runs inside the xray-api container since 1.2.0: "
                        "remove the xray-worker service from your compose file")
        while not stopping:
            time.sleep(1)
        return
    run_loop(lambda: stopping)


if __name__ == "__main__":
    main()
