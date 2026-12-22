"""The engine's entry on Android (start.c runs it)."""
import os
import sys

os.environ.setdefault("XRAY_MODEL_DIR", os.path.join(os.environ["PYTHONHOME"], "models"))
sys.dont_write_bytecode = True

from xray.engine import main  # noqa: E402

main()
