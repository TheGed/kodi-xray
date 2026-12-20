"""Checks the installed slim wheels: what they can do and what they leave out (deps.yml)."""
import hashlib
import pathlib
import tempfile
import urllib.request

import av
import cv2
import numpy as np

# PyAV: the decoders the engine meets, no encoders, the protocols it reads through.
available = set(av.codecs_available)
for name in ("h264", "hevc", "libdav1d", "vp9", "vp8", "mpeg2video", "mpeg4", "vc1", "aac", "ac3", "eac3", "truehd", "dts"):
    av.Codec(name, "r")
for name in ("libx264", "libx265", "aac", "mpeg4", "png"):
    try:
        av.Codec(name, "w")
    except av.codec.codec.UnknownCodecError:
        continue
    raise SystemExit(f"encoder {name} is in the slim FFmpeg")
# Demuxers are listed under their full names ("matroska,webm", "mov,mp4,m4a,3gp,3g2,mj2").
demuxers = {part for name in av.formats_available for part in name.split(",")}
for name in ("matroska", "mov", "mp4", "mpegts", "avi"):
    assert name in demuxers, name
print("PyAV", av.__version__, "FFmpeg", av.ffmpeg_version_info, "-", len(available), "codecs")

# OpenCV: only the modules the engine uses, and the two face models load and run.
info = cv2.getBuildInformation()
built = next(line for line in info.splitlines() if "To be built:" in line).split(":", 1)[1].split()
for unwanted in ("videoio", "highgui", "gapi", "video", "photo", "ml", "stitching", "calib", "stereo", "ptcloud"):
    assert unwanted not in built, unwanted
models = {
    "face_detection_yunet_2023mar.onnx": (
        "https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "face_recognition_sface_2021dec.onnx": (
        "https://huggingface.co/opencv/opencv_zoo/resolve/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
}
folder = pathlib.Path(tempfile.mkdtemp())
for name, (url, sha) in models.items():
    data = urllib.request.urlopen(url, timeout=60).read()
    assert hashlib.sha256(data).hexdigest() == sha, name
    (folder / name).write_bytes(data)
detector = cv2.FaceDetectorYN.create(str(folder / "face_detection_yunet_2023mar.onnx"), "", (320, 320))
_, faces = detector.detect(np.zeros((320, 320, 3), np.uint8))
assert faces is None, faces
recognizer = cv2.FaceRecognizerSF.create(str(folder / "face_recognition_sface_2021dec.onnx"), "")
feature = recognizer.feature(np.full((112, 112, 3), 128, np.uint8))
assert feature.shape == (1, 128), feature.shape
ok, jpeg = cv2.imencode(".jpg", np.full((16, 16, 3), 200, np.uint8))
assert ok and cv2.imdecode(jpeg, cv2.IMREAD_COLOR).shape == (16, 16, 3)
print("OpenCV", cv2.__version__, "modules:", " ".join(built))
