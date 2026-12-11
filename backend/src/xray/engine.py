"""Single-process engine for the Kodi add-on's "Internal" mode.

Runs the API and the gallery worker together, bound to 127.0.0.1. The add-on
starts it with XRAY_API_TOKEN (random, per start) and optionally
XRAY_TMDB_TOKEN (the user's own key from the add-on settings).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

CONFIG = """# Written by xray-engine at every start; edit the add-on settings instead.
server: {{listen: "127.0.0.1", port: {port}, workers: 1}}
screen: {{enabled: true, max_upload_bytes: 16777216}}
media: {{max_decode_width: 1920}}
database: {{path: "{db}"}}
recognition:
  model_dir: "{models}"
  match_threshold: 0.36
  match_margin: 0.10
  min_face_pixels: 28
  confident_face_pixels: 42
analysis: {{max_faces: 12, cache_window_sec: 0.5}}
metadata:
  max_cast: 80
  reference_images_per_actor: 5
  tvmaze_enabled: true
debug: {{store_frames: false}}
"""


def bundle_dir() -> Path:
    # PyInstaller unpacks data next to the executable (sys._MEIPASS).
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def parent_alive(pid: int) -> bool:
    if os.name != "posix":
        return True  # Windows: the add-on stops the engine itself
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def main() -> None:
    parser = argparse.ArgumentParser(prog="xray-engine")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--parent-pid", type=int, default=0, help="exit when this process is gone")
    parser.add_argument("--idle-exit", type=int, default=0,
                        help="exit after this many seconds without an authenticated request")
    args = parser.parse_args()

    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    models = os.environ.get("XRAY_MODEL_DIR") or str(bundle_dir() / "models")
    config = data / "engine.yaml"
    config.write_text(
        CONFIG.format(port=args.port, db=(data / "xray.db").as_posix(), models=Path(models).as_posix()),
        encoding="utf-8",
    )
    os.environ["XRAY_CONFIG"] = str(config)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("httpx", "httpcore", "xray.api"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    stop = threading.Event()
    from xray.worker import run_loop

    threading.Thread(target=run_loop, args=(stop.is_set,), name="gallery-worker", daemon=True).start()
    if args.parent_pid:
        def watch() -> None:
            while parent_alive(args.parent_pid):
                time.sleep(5)
            logging.info("parent %s exited, stopping engine", args.parent_pid)
            os._exit(0)

        threading.Thread(target=watch, name="parent-watch", daemon=True).start()

    import uvicorn

    from xray.api import app as api_module
    from xray.api.app import app

    if args.idle_exit:
        # The add-on runs inside Kodi, so a parent pid only notices Kodi exiting,
        # never an add-on restart. The add-on pings every 30 s instead.
        def idle() -> None:
            while True:
                time.sleep(5)
                if time.monotonic() - api_module.LAST_AUTH[0] > args.idle_exit:
                    logging.info("no request from the add-on for %ss, stopping engine", args.idle_exit)
                    os._exit(0)

        threading.Thread(target=idle, name="idle-exit", daemon=True).start()

    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, workers=1, access_log=False, log_level="warning")
    finally:
        stop.set()


if __name__ == "__main__":
    main()
