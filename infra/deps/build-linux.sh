#!/usr/bin/env bash
# Builds the slim OpenCV and PyAV wheels for Python 3.12 on Linux. Run inside
# quay.io/pypa/manylinux_2_28_<arch> (glibc 2.28: the wheels run on Debian bookworm, 2.36,
# and LibreELEC 12/13):
#   build-linux.sh <output dir>
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source <(tr -d '\r' < "$here/versions.txt")
out=$(mkdir -p "$1" && cd "$1" && pwd)
work=/tmp/deps
prefix=$work/ffmpeg
py=/opt/python/cp312-cp312/bin/python
export PATH="/opt/python/cp312-cp312/bin:$PATH"
jobs=$(nproc)

command -v bzip2 >/dev/null || dnf -y -q install bzip2
"$py" -m pip install -q --disable-pip-version-check meson ninja

bash "$here/build-ffmpeg.sh" "$work" "$prefix"

fetch_sdist() {  # name version sha256 -> path of the checked sdist
  "$py" -I "$here/fetch_sdist.py" "$1" "$2" "$3" "$work/src"
}

# PyAV against the slim FFmpeg; auditwheel copies the FFmpeg libraries into av.libs.
av_sdist=$(fetch_sdist av "$AV_VERSION" "$AV_SDIST_SHA256")
PKG_CONFIG_PATH="$prefix/lib/pkgconfig" "$py" -m pip wheel -q --no-deps -w "$work/raw" "$av_sdist"
LD_LIBRARY_PATH="$prefix/lib" auditwheel repair -w "$out" "$work"/raw/av-*.whl

# OpenCV with only the modules the engine uses.
cv_sdist=$(fetch_sdist opencv_python_headless "$OPENCV_VERSION" "$OPENCV_SDIST_SHA256")
"$py" -m pip install -q -r "$here/opencv-build-requirements.txt"
CMAKE_ARGS=$(grep -v '^#' "$here/opencv-cmake.txt" | tr -d '\r' | tr '\n' ' ') \
ENABLE_HEADLESS=1 CMAKE_BUILD_PARALLEL_LEVEL=$jobs MAKEFLAGS=-j$jobs \
  "$py" -m pip wheel --no-deps --no-build-isolation -w "$work/raw" "$cv_sdist"
auditwheel repair -w "$out" "$work"/raw/opencv_python_headless-*.whl

# The libraries each wheel carries and what they need (checked again by the engine build).
for wheel in "$out"/*.whl; do
  echo "== $(basename "$wheel") $(du -h "$wheel" | cut -f1)"
  unzip -l "$wheel" | awk '$4 ~ /\.so/ {print "  " $1, $4}'
done
