from __future__ import annotations

import logging
import signal
import time

from xray.config import load_settings
from xray.db import Database
from xray.gallery import GalleryBuilder
from xray.logsafe import quiet_and_redact
from xray.metadata import CompositeMetadataProvider
from xray.recognition import OpenCvSFaceBackend


def run_loop(should_stop) -> None:
    """Process gallery jobs until should_stop() is true (thread or process)."""
    settings = load_settings()
    database = Database(settings.database.path)
    database.initialize()
    recognizer = OpenCvSFaceBackend(settings)
    builder = GalleryBuilder(settings, database, recognizer, CompositeMetadataProvider(settings))
    next_maintenance = time.monotonic() + 300  # first pass 5 min after start
    while not should_stop():
        if builder.run_one():
            continue
        if time.monotonic() >= next_maintenance:
            try:
                logging.info("maintenance %s", builder.maintain())
            except Exception:  # never let housekeeping stop the worker
                logging.exception("maintenance failed")
            next_maintenance = time.monotonic() + 86400
        time.sleep(2)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s operation=gallery-worker %(message)s")
    quiet_and_redact()  # no TMDb key in the worker's log (issue #2)
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    run_loop(lambda: stopping)


if __name__ == "__main__":
    main()
