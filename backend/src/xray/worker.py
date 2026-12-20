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


def run_loop(should_stop, recognizer=None, database=None) -> None:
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
    next_maintenance = time.monotonic() + 300  # first pass 5 min after start
    with ThreadPoolExecutor(max_workers=builder.PEOPLE_AT_ONCE, thread_name_prefix="gallery") as pool:
        running: set = set()
        while not should_stop():
            try:
                running = {future for future in running if not future.done()}
                while len(running) < builder.PEOPLE_AT_ONCE:
                    job = builder.claim()
                    if not job:
                        break
                    running.add(pool.submit(builder.process, job))
                if not running and database.role_work():  # after the actors' own photos, one at a time
                    running.add(pool.submit(builder.role_step))
            except Exception:  # a database error while claiming must not end the worker for good
                logging.exception("gallery worker step failed")
                time.sleep(5)
                continue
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
