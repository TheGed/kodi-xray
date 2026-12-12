#!/bin/sh
set -eu
ROOT="$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)"
NAME="$(basename "$ROOT")"
VERSION="0.1.3"
DIST="${XRAY_DIST:-$ROOT/dist}"
OUTPUT="$DIST/kodi-xray-$VERSION.tar.gz"
mkdir -p "$DIST"
# Only what the repository tracks, as committed (review #20): never .git, a virtualenv, earlier
# builds or a local secret. tar's ./.git exclusion missed "<checkout>/.git".
git -C "$ROOT" archive --format=tar.gz --prefix="$NAME/" -o "$OUTPUT" HEAD
if tar -tzf "$OUTPUT" | grep -Eq '(^|/)(\.git|\.venv|dist|__pycache__)/|\.env$'; then
  echo "build-source.sh: the archive holds files that must not ship" >&2
  rm -f "$OUTPUT"
  exit 1
fi
echo "$OUTPUT"
