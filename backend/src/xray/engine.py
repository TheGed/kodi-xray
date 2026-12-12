"""Single-process engine for the Kodi add-on's "Internal" mode.

Runs the API and the gallery worker together, bound to 127.0.0.1. The add-on
starts it with XRAY_API_TOKEN (random, per start) and optionally
XRAY_TMDB_TOKEN (the user's own key from the add-on settings).

With --listen 0.0.0.0 the same engine is a server for Kodi devices on the home
network (the Windows server package starts it that way).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from pathlib import Path

from xray.logsafe import quiet_and_redact

CONFIG = """# Written by xray-engine at every start; edit the add-on settings instead.
server: {{listen: "{listen}", port: {port}, workers: 1}}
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


def load_env_file(path: Path) -> None:
    """Set XRAY_* variables from KEY=VALUE lines; values already in the environment win."""
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.startswith("XRAY_") and value.strip():
            os.environ.setdefault(name.strip(), value.strip())


def main() -> None:
    parser = argparse.ArgumentParser(prog="xray-engine")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--listen", default="127.0.0.1",
                        help="address to listen on; 0.0.0.0 serves other devices on the network")
    parser.add_argument("--env-file", default="",
                        help="KEY=VALUE lines (XRAY_API_TOKEN, XRAY_TMDB_TOKEN) for a server started by a task")
    parser.add_argument("--log-file", default="", help="write the log here instead of to the console")
    parser.add_argument("--parent-pid", type=int, default=0, help="exit when this process is gone")
    parser.add_argument("--idle-exit", type=int, default=0,
                        help="exit after this many seconds without an authenticated request")
    args = parser.parse_args()

    if args.env_file:
        load_env_file(Path(args.env_file))
    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    models = os.environ.get("XRAY_MODEL_DIR") or str(bundle_dir() / "models")
    config = data / "engine.yaml"
    config.write_text(
        CONFIG.format(listen=args.listen, port=args.port, db=(data / "xray.db").as_posix(), models=Path(models).as_posix()),
        encoding="utf-8",
    )
    os.environ["XRAY_CONFIG"] = str(config)
    log_options = {}
    if args.log_file:
        from logging.handlers import RotatingFileHandler

        # A server runs for months: keep at most two 1 MB files.
        log_options["handlers"] = [RotatingFileHandler(args.log_file, maxBytes=1 << 20, backupCount=1, encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", **log_options)
    quiet_and_redact()
    logging.getLogger("xray.api").setLevel(logging.WARNING)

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
        # With --log-file uvicorn's own messages go to the same file (log_config=None keeps our handlers).
        extra = {"log_config": None} if args.log_file else {}
        uvicorn.run(app, host=args.listen, port=args.port, workers=1, access_log=False, log_level="warning", **extra)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
