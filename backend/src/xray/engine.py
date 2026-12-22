"""Single-process engine for the Kodi add-on's "Internal" mode.

Runs the API and the gallery worker together, bound to 127.0.0.1. The add-on
starts it with a random loopback credential for each run and optionally
XRAY_TMDB_TOKEN (the user's own key from the add-on settings).

With --listen 0.0.0.0 the same engine is a server for Kodi devices on the home
network (the Windows server package starts it that way).

With --on-demand SECONDS (servers, engine 20) only a small listener stays while nothing is
asked: it holds the port, starts the engine at the first connection (the engine takes the
listening socket over, so that connection is answered by it) and the engine ends itself once
nothing has been asked and the gallery has had nothing to do for SECONDS.
"""
from __future__ import annotations

import argparse
import logging
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from xray.logsafe import quiet_and_redact

CONFIG = """# Written by xray-engine at every start; edit the add-on settings instead.
server: {{listen: "{listen}", port: {port}, workers: 1}}
screen: {{enabled: true, max_upload_bytes: 16777216}}
media: {{max_decode_width: 1920, max_open_videos: {open_videos}, max_parallel_video_reads: {video_reads}}}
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
        if sep and name.strip() == "XRAY_TMDB_TOKEN" and value.strip():
            os.environ.setdefault(name.strip(), value.strip())


def share_memory_pools() -> None:
    """glibc gives every thread a memory pool of its own, and what the photo threads free stays in
    theirs: 855 MB after three shows and two films, 242 MB with two pools (engine 30)."""
    if sys.platform != "linux":
        return
    import ctypes

    try:
        ctypes.CDLL(None).mallopt(-8, 2)  # M_ARENA_MAX
    except (AttributeError, OSError):  # not glibc
        pass


def main() -> None:
    share_memory_pools()
    parser = argparse.ArgumentParser(prog="xray-engine")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--listen", default="127.0.0.1",
                        help="address to listen on; 0.0.0.0 serves other devices on the network")
    parser.add_argument("--env-file", default="",
                        help="Optional TMDb configuration for a server started by a task")
    parser.add_argument("--log-file", default="", help="write the log here instead of to the console")
    parser.add_argument("--parent-pid", type=int, default=0, help="exit when this process is gone")
    parser.add_argument("--idle-exit", type=int, default=0,
                        help="exit after this many seconds without an authenticated request")
    parser.add_argument("--on-demand", type=int, default=0,
                        help="servers: keep only a small listener while idle; the engine starts at the "
                             "first connection and stops after this many idle seconds")
    parser.add_argument("--config", default="",
                        help="use this settings file as it is (Docker, systemd) instead of writing engine.yaml")
    parser.add_argument("--inherit-socket", default="", help=argparse.SUPPRESS)
    parser.add_argument("--check-server", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--reset-admin-file", default="", help=argparse.SUPPRESS)
    parser.add_argument("--init-admin-file", default="", help=argparse.SUPPRESS)
    parser.add_argument("--listener-started", type=float, default=None, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.check_server:
        from xray.server_runtime import check_windows_server, private_dir
        try:
            ok = check_windows_server(private_dir(Path(args.data_dir)), args.port)
        except (OSError, ValueError):
            ok = False
        sys.exit(0 if ok else 1)
    if args.reset_admin_file:
        from xray.server_runtime import private_dir, AdminPasswordStore
        if os.name != "nt":
            sys.exit(1)
        store = AdminPasswordStore(private_dir(Path(args.data_dir)))
        store.reset_password(Path(args.reset_admin_file).read_text(encoding="utf-8-sig"))
        return
    if args.init_admin_file:
        from xray.server_runtime import initialize_windows, private_dir
        initialize_windows(private_dir(Path(args.data_dir)), Path(args.init_admin_file))
        return
    if args.on_demand and not args.inherit_socket:
        sys.exit(serve_on_demand(args))

    if args.env_file:
        load_env_file(Path(args.env_file))
    data = Path(args.data_dir)
    data.mkdir(parents=True, exist_ok=True)
    models = os.environ.get("XRAY_MODEL_DIR") or str(bundle_dir() / "models")
    config = Path(args.config) if args.config else data / "engine.yaml"
    if not args.config:
        config.write_text(
            # One Kodi device (this one) keeps one video open; a server one per Kodi device playing.
            CONFIG.format(listen=args.listen, port=args.port, db=(data / "xray.db").as_posix(), models=Path(models).as_posix(),
                          open_videos=1 if args.listen.startswith("127.") else 4,
                          video_reads=1 if args.listen.startswith("127.") else 2),
            encoding="utf-8",
        )
    os.environ["XRAY_CONFIG"] = str(config)
    # 1.4.0: only Kodi's locally launched engine may use the per-process key.
    # In particular, never accept a 1.3.x server.env key on a LAN listener.
    from xray.config.settings import configure_loopback_key

    local = args.listen == "127.0.0.1" and not (args.env_file or args.config)
    key = os.environ.get("XRAY_INTERNAL_KEY") if local else None
    if local and (args.idle_exit or args.parent_pid) and not (args.on_demand or args.inherit_socket):
        # Compatibility with Kodi clients that launch their own Internal engine.
        key = key or os.environ.get("XRAY_API_TOKEN") or ""
    configure_loopback_key(key)
    log_options = {}
    if args.log_file:
        from logging.handlers import RotatingFileHandler

        # A server runs for months: keep at most two 1 MB files.
        log_options["handlers"] = [RotatingFileHandler(args.log_file, maxBytes=1 << 20, backupCount=1, encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", **log_options)
    quiet_and_redact()
    logging.getLogger("xray.api").setLevel(logging.WARNING)

    stop = threading.Event()
    from xray.api.app import services
    from xray.worker import run_loop

    # Engine 20: one set of face models and one database object for the API and the gallery.
    tls = {}
    if not local:
        from xray.server_runtime import private_dir, bootstrap_deadline, tls_options, configure
        from xray.server_web import ServerWeb
        from xray.api.app import app, external_engine
        from xray.config import load_settings

        folder = private_dir(data)
        if not folder.is_dir() or folder.is_symlink():
            raise RuntimeError("Missing server private directory")
        tls, identity = tls_options(folder)
        configure(folder, load_settings())
        started = args.listener_started if args.listener_started is not None else time.monotonic()
        deadline = bootstrap_deadline(started, docker=os.name == "posix" and os.getenv("XRAY_CONTAINER") == "1")
        app.state.auth_dir = folder
        app.state.server_web = ServerWeb(folder, deadline, identity, services(), external_engine)

    shared = services()
    threading.Thread(target=run_loop, args=(stop.is_set, shared.recognizer, shared.database),
                     kwargs={"paced": local}, name="gallery-worker", daemon=True).start()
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

    server_holder = []
    if args.inherit_socket:
        listening = take_socket(args.inherit_socket)

        def sleep_when_idle() -> None:
            from xray import worker

            while True:
                time.sleep(5)
                now = time.monotonic()
                manager = getattr(app.state, "server_web", None)
                if manager is not None and manager.awaiting_approval():
                    continue
                if now - api_module.LAST_AUTH[0] > args.on_demand and now - worker.BUSY[0] > args.on_demand \
                        and server_holder:
                    logging.info("nothing asked for %ss: the engine stops until the next request", args.on_demand)
                    server_holder[0].should_exit = True  # answers what is in flight, then returns
                    return

        threading.Thread(target=sleep_when_idle, name="on-demand", daemon=True).start()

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
        extra = server_options(args, tls)
        if args.inherit_socket:
            server = uvicorn.Server(uvicorn.Config(app, workers=1, access_log=False, log_level="warning", **extra))
            server_holder.append(server)
            server.run(sockets=[listening])
        else:
            uvicorn.run(app, host=args.listen, port=args.port, workers=1, access_log=False, log_level="warning",
                        **extra)
    finally:
        stop.set()
    if args.inherit_socket:
        os._exit(0)  # asleep until the next request: the gallery's threads and kept videos go too


def server_options(args: argparse.Namespace, tls: dict) -> dict:
    """uvicorn's settings beside the address and the log level."""
    # With --log-file uvicorn's own messages go to the same file (log_config=None keeps our handlers).
    extra = {"log_config": None} if args.log_file else {}
    extra.update(tls)
    extra["proxy_headers"] = False  # Forwarded headers cannot establish a secure device connection.
    if args.inherit_socket:
        # Falling asleep: a request whose device went away half way (power, Wi-Fi) never ends, and
        # until the engine has ended nobody is answered (87 s and counting, 2026-12-22).
        extra["timeout_graceful_shutdown"] = 10
        if os.name == "nt":
            # A Windows socket joins one I/O completion port for life: the first engine's
            # proactor loop would leave it unusable for the next (WinError 87 at the second wake).
            extra["loop"] = "asyncio:SelectorEventLoop"
    return extra


def take_socket(how: str) -> socket.socket:
    """The listening socket the on-demand listener handed over, and its watch: when the listener
    is gone (stopped, killed) its end of our stdin closes, and the engine goes too."""
    stdin = sys.stdin.buffer
    if how == "stdin":  # Windows: the listener sends socket.share() data first
        size = int.from_bytes(stdin.read(4), "big")
        listening = socket.fromshare(stdin.read(size))
    else:
        listening = socket.socket(fileno=int(how))

    def watch() -> None:
        while stdin.read(65536):
            pass
        logging.info("the on-demand listener is gone, stopping engine")
        os._exit(0)

    threading.Thread(target=watch, name="listener-watch", daemon=True).start()
    return listening


def _note(args: argparse.Namespace, text: str) -> None:
    """One line in the engine's log. Opened and closed each time: the engine rotates that file."""
    line = "{} INFO xray.on-demand {}\n".format(time.strftime("%Y-%m-%d %H:%M:%S"), text)
    try:
        if args.log_file:
            with open(args.log_file, "a", encoding="utf-8") as handle:
                handle.write(line)
        else:
            sys.stderr.write(line)
            sys.stderr.flush()
    except OSError:
        pass


def _finish_on_demand_child(child: subprocess.Popen, *, graceful: bool) -> None:
    # EOF on stdin lets a Windows child stop through its listener watch.
    try:
        child.stdin.close()
    except OSError:
        pass  # Closing a failed handoff pipe can repeat the write error.
    if child.poll() is not None:
        return
    if not graceful:
        child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def serve_on_demand(args: argparse.Namespace) -> int:
    """The small listener: a few MB while idle, the engine only while it is asked for."""
    listening = socket.create_server((args.listen, args.port), backlog=64)
    stopping = threading.Event()

    def stop(_signum, _frame) -> None:
        stopping.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if getattr(sys, "frozen", False):
        command = [sys.executable]
    else:
        command = [sys.executable, "-m", "xray.engine"]
    command += [arg for arg in sys.argv[1:]] + ["--listener-started", str(time.monotonic())]
    _note(args, "listening on {}:{}; the engine starts at the first request".format(args.listen, args.port))
    windows = os.name == "nt"
    try:
        while not stopping.is_set():
            readable, _, _ = select.select([listening], [], [], 1.0)
            if not readable:
                continue
            started = time.monotonic()
            child = None
            needs_backoff = False
            try:
                if windows:
                    child = subprocess.Popen(command + ["--inherit-socket", "stdin"], stdin=subprocess.PIPE,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    shared = listening.share(child.pid)
                    child.stdin.write(len(shared).to_bytes(4, "big") + shared)
                    child.stdin.flush()
                else:
                    fd = listening.fileno()
                    os.set_inheritable(fd, True)
                    child = subprocess.Popen(command + ["--inherit-socket", str(fd)],
                                             stdin=subprocess.PIPE, pass_fds=(fd,))
            except OSError as exc:
                needs_backoff = True
                _note(args, "engine launch or socket handoff failed: {}".format(exc))
            else:
                _note(args, "a request came: engine started (pid {})".format(child.pid))
                while child.poll() is None and not stopping.is_set():
                    time.sleep(0.5)
                if stopping.is_set():
                    break
                elapsed = time.monotonic() - started
                _note(args, "engine stopped after {:.0f} s (exit {})".format(elapsed, child.returncode))
                needs_backoff = child.returncode != 0 and elapsed < 30
            finally:
                if child is not None:
                    _finish_on_demand_child(child, graceful=windows and not needs_backoff)
            if needs_backoff:
                stopping.wait(10.0)  # one that fails at start is not restarted in a tight loop
    finally:
        listening.close()
    return 0


if __name__ == "__main__":
    main()
