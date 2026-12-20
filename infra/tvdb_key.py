"""Puts TheTVDB key (the repository secret XRAY_TVDB_KEY) into the engine a release builds.

Writes backend/src/xray/metadata/tvdb_key.py, which Git ignores. The key goes out with the engine, as
agreed with TheTVDB. A fork without the secret builds an engine that shows no TheTVDB photos; this
project's own release stops instead of going out without them."""
import os
import re
import sys
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1] / "backend/src/xray/metadata/tvdb_key.py"


def main() -> int:
    key = os.environ.get("XRAY_TVDB_KEY", "").strip()
    if not key:
        print("no TheTVDB key: movies get no photos of their characters")
        return 1 if os.environ.get("GITHUB_REPOSITORY", "").lower() == "theged/kodi-xray" else 0
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", key):
        print("XRAY_TVDB_KEY is not a key", file=sys.stderr)
        return 1
    TARGET.write_text(f'KEY = "{key}"\n', encoding="utf-8")
    print("TheTVDB key added")
    return 0


if __name__ == "__main__":
    sys.exit(main())
