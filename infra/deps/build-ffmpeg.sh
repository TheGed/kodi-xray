#!/usr/bin/env bash
# Builds the slim FFmpeg that the PyAV wheel is linked against: shared libraries with every
# native decoder (plus dav1d for AV1), every demuxer and parser, and only the file, http and
# tcp protocols. No encoders, muxers, devices, hardware acceleration, TLS, fonts or other
# outside libraries (--disable-autodetect).
#
#   build-ffmpeg.sh <work dir> <install prefix>
#
# Linux: run inside a manylinux_2_28 container. Windows: run in MSYS2's MINGW64 shell
# (gcc, nasm, meson, ninja, pkgconf, zlib); the DLLs are linked statically against the
# MinGW runtime, so they need only Windows' own DLLs.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=versions.txt
source <(tr -d '\r' < "$here/versions.txt")
work=$1
prefix=$2
jobs=$(nproc)
mkdir -p "$work/src" "$prefix"
export PKG_CONFIG_PATH="$prefix/lib/pkgconfig"

fetch() {  # url sha256 -> unpacked in $work/src
  local file="$work/src/${1##*/}"
  [ -f "$file" ] || curl -fsSL --retry 3 -o "$file" "$1"
  echo "$2  $file" | sha256sum -c --quiet -
  tar -C "$work/src" -xf "$file"
}

case "$(uname -s)" in
  MINGW*|MSYS*) windows=1 ;;
  *) windows=0 ;;
esac

# nasm for the x86 assembly of dav1d and FFmpeg (the Linux image has none).
if [ "$(uname -m)" = x86_64 ] && ! command -v nasm >/dev/null; then
  fetch "https://www.nasm.us/pub/nasm/releasebuilds/$NASM_VERSION/nasm-$NASM_VERSION.tar.xz" "$NASM_SHA256"
  (cd "$work/src/nasm-$NASM_VERSION" && ./configure --prefix="$work/tools" >/dev/null && make -j"$jobs" >/dev/null && make install >/dev/null)
  export PATH="$work/tools/bin:$PATH"
fi

# dav1d, the AV1 decoder of the stock wheels, as a static library inside libavcodec.
fetch "https://code.videolan.org/videolan/dav1d/-/archive/$DAV1D_VERSION/dav1d-$DAV1D_VERSION.tar.bz2" "$DAV1D_SHA256"
(cd "$work/src/dav1d-$DAV1D_VERSION" \
  && meson setup build --prefix="$prefix" --libdir=lib --buildtype=release --default-library=static \
       -Db_staticpic=true -Denable_tools=false -Denable_tests=false -Denable_examples=false \
  && ninja -C build install)

fetch "https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz" "$FFMPEG_SHA256"
flags=(
  --prefix="$prefix" --enable-shared --disable-static --enable-pic
  --disable-programs --disable-doc --disable-debug
  --disable-autodetect --disable-everything
  --enable-decoders --enable-demuxers --enable-parsers --enable-bsfs
  --enable-protocol=file,http,tcp
  # PyAV links libavfilter and libavdevice: kept, with only the graph ends and no devices.
  --enable-filter=buffer,buffersink,abuffer,abuffersink
  --enable-zlib --enable-libdav1d --pkg-config-flags=--static
  --extra-cflags="-I$prefix/include" --extra-ldflags="-L$prefix/lib"
)
if [ "$windows" = 1 ]; then
  flags+=(--disable-pthreads --enable-w32threads --extra-ldflags=-static)
else
  flags+=(--enable-pthreads)
fi
(cd "$work/src/ffmpeg-$FFMPEG_VERSION" \
  && ./configure "${flags[@]}" \
  && make -j"$jobs" \
  && make install)

if [ "$windows" = 1 ]; then
  # The import libraries (dlltool) land next to the DLLs; MSVC looks for them in lib.
  mv -f "$prefix"/bin/*.lib "$prefix/lib/" 2>/dev/null || true
  strip --strip-unneeded "$prefix"/bin/*.dll
else
  find "$prefix/lib" -maxdepth 1 -name '*.so.*' -type f -exec strip --strip-unneeded {} +
fi
echo "FFmpeg $FFMPEG_VERSION installed in $prefix"
