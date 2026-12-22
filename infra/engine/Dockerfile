# Builds the self-contained "Internal" engine for the Kodi add-on:
# Python + OpenCV + PyAV + the two face models in one folder (no Docker needed to run).
# OpenCV and PyAV are the slim wheels of the deps-v2 release (infra/deps): the stock ones each
# carry a full FFmpeg.
# Built on Debian bookworm (glibc 2.36), so it runs on newer glibc systems
# such as LibreELEC 12/13 and current desktop Linux.
# Owner 2026-12-16 (profile backups): plain files only. PyInstaller's library aliases are
# removed and the archive is checked, so a Kodi profile backup or OTA never meets a link.
FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY backend ./backend
COPY infra/deps ./infra/deps
COPY infra/engine/entry.py infra/engine/check_libs.py infra/engine/plain_files.py ./
RUN apt-get update && apt-get install -y --no-install-recommends binutils && rm -rf /var/lib/apt/lists/* \
 && python -I infra/deps/install_wheels.py \
 && pip install . pyinstaller==6.*
RUN python - <<'PY'
import hashlib, http.client, pathlib, time, urllib.request
def fetch(url, timeout):
    for wait in (5, 20, 60, 0):  # a site can be away for a moment (504 on 2026-12-21)
        try:
            return urllib.request.urlopen(url, timeout=timeout).read()
        except (OSError, http.client.HTTPException):
            if not wait:
                raise
            time.sleep(wait)
models = {
    "face_detection_yunet_2023mar.onnx": (
        "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        "https://huggingface.co/opencv/opencv_zoo/resolve/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
target = pathlib.Path("/src/models"); target.mkdir()
for name, (url, sha) in models.items():
    data = fetch(url, 60)
    assert hashlib.sha256(data).hexdigest() == sha, name
    (target / name).write_bytes(data)
PY
RUN pyinstaller --noconfirm --clean --onedir --name xray-engine \
      --add-data /src/models:models \
      --collect-submodules xray --collect-submodules uvicorn --collect-submodules av \
      --exclude-module tkinter entry.py \
 && python -I plain_files.py --fix dist/xray-engine \
 && python -I check_libs.py dist/xray-engine \
 && tar -C dist -czf /xray-engine-linux-$(uname -m).tar.gz xray-engine \
 && python -I plain_files.py --archive /xray-engine-linux-$(uname -m).tar.gz

FROM scratch
COPY --from=build /xray-engine-linux-*.tar.gz /
