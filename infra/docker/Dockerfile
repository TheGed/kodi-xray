# Screenshot-mode backend: no media mounts and no ffmpeg needed.
FROM python:3.12-slim

ARG XRAY_DOCKER_ENGINE_RELEASE
ENV XRAY_CONTAINER=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    XRAY_CONFIG=/etc/xray/xray.yaml XRAY_WORKER_IN_ENGINE=1 \
    XRAY_DOCKER_ENGINE_RELEASE=${XRAY_DOCKER_ENGINE_RELEASE}

WORKDIR /opt/xray
COPY pyproject.toml README.md LICENSE ./
COPY infra/docker/xray.yaml /etc/xray/xray.yaml
COPY backend/src/xray ./backend/src/xray
# OpenCV and PyAV: the engine's slim wheels (deps-v2 release, infra/deps), pinned by sha256.
COPY infra/deps/install_wheels.py infra/deps/wheels.txt ./infra/deps/
RUN python -I infra/deps/install_wheels.py && pip install . && rm -rf infra && useradd --system --uid 10001 --home /var/lib/xray xray \
    && install -d -o xray -g xray -m 0750 /var/lib/xray

# Pinned OpenCV Zoo models, verified like infra/provisioning/install-models.sh.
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
target = pathlib.Path("/opt/xray/models"); target.mkdir(parents=True)
for name, (url, sha) in models.items():
    data = fetch(url, 60)
    assert hashlib.sha256(data).hexdigest() == sha, name
    (target / name).write_bytes(data)
PY

USER xray
EXPOSE 8787
# Engine 20: one process with the gallery worker inside, started on demand. While nothing is asked
# only a small listener runs; the engine stops 2 minutes after the last request.
CMD ["xray-engine", "--config", "/etc/xray/xray.yaml", "--data-dir", "/var/lib/xray", \
     "--listen", "0.0.0.0", "--port", "8787", "--on-demand", "120"]
