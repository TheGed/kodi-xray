import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import av
import cv2
import numpy as np
import pytest

from test_screen import FakeRecognizer, build, png, screen_settings, seed_actor
from xray import cli
from xray.config.settings import PathMap
from xray.media import stream


DIAGNOSTICS = Path(__file__).resolve().parents[2] / "infra" / "diagnostics"


@pytest.mark.parametrize(
    ("file_mode", "available", "exit_code"),
    [
        (False, set(), 0),
        (True, {"ffmpeg"}, 1),
        (True, {"ffprobe"}, 1),
        (True, {"ffmpeg", "ffprobe"}, 0),
    ],
)
def test_doctor_only_requires_binaries_in_nfs_mode(
    monkeypatch, tmp_path, capsys, file_mode, available, exit_code
):
    settings = screen_settings(tmp_path)
    settings.media.ffmpeg = "ffmpeg"
    settings.media.ffprobe = "ffprobe"
    if file_mode:
        settings.path_maps = [PathMap(kodi_prefix="nfs://nas/media/", backend_prefix=tmp_path)]
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(cli, "OpenCvSFaceBackend", lambda _settings: FakeRecognizer())
    monkeypatch.setattr(cli.shutil, "which", lambda tool: tool if tool in available else None)
    monkeypatch.setattr(sys, "argv", ["xrayctl", "doctor"])

    with pytest.raises(SystemExit) as result:
        cli.main()

    assert result.value.code == exit_code
    checks = json.loads(capsys.readouterr().out)
    assert checks["database"] and checks["model"]
    assert checks["ffmpeg"] is ("ffmpeg" in available)
    assert checks["ffprobe"] is ("ffprobe" in available)


@pytest.fixture
def offline_tools(monkeypatch, tmp_path):
    settings, database, _analyzer = build(tmp_path)
    settings.media.frame_dir = tmp_path / "frames"
    clip = tmp_path / "fixture.avi"
    pixels = np.zeros((48, 64, 3), dtype=np.uint8)
    with av.open(str(clip), "w") as mux:
        video = mux.add_stream("mjpeg", rate=2)
        video.width, video.height, video.pix_fmt = 64, 48, "yuvj420p"
        for level in (40, 120, 200, 220):
            pixels.fill(level)
            for packet in video.encode(av.VideoFrame.from_ndarray(pixels, format="bgr24")):
                mux.mux(packet)
        for packet in video.encode():
            mux.mux(packet)
    media_id = database.upsert_media("fixture", clip, 2, {})
    seed_actor(database, media_id)
    image = tmp_path / "still.png"
    image.write_bytes(png(64, 48))
    monkeypatch.setattr("xray.config.load_settings", lambda: settings)
    monkeypatch.setattr("xray.recognition.OpenCvSFaceBackend", lambda _settings: FakeRecognizer())
    return settings, database, clip, image


def run_script(monkeypatch, name, *args):
    path = DIAGNOSTICS / f"{name}.py"
    monkeypatch.setattr(sys, "argv", [str(path), *(str(arg) for arg in args)])
    runpy.run_path(str(path), run_name="__main__")


def test_score_and_seed_read_images_from_cli_paths(monkeypatch, capsys, offline_tools):
    _, database, _, image = offline_tools
    run_script(monkeypatch, "score-frame", image, "fixture.avi")
    result = json.loads(capsys.readouterr().out)
    assert result["image"] == str(image)
    assert result["faces"][0]["top"][0]["similarity"] == 1.0

    run_script(monkeypatch, "seed-frame", image, "fixture.avi", "tmdb:3084", "--source", "fixture")
    result = json.loads(capsys.readouterr().out)
    assert result["similarity_to_initial_reference"] == 1.0
    with database.connect() as connection:
        embedding = connection.execute("SELECT scope, media_id FROM embeddings WHERE source='fixture'").fetchone()
    assert tuple(embedding) == ("media-specific", database.media_id("fixture"))


def test_inspect_timestamp_reads_db_path_and_three_frames(monkeypatch, capsys, offline_tools):
    settings, _, clip, image = offline_tools
    extracted_positions = []

    def run_ffmpeg(command, **_kwargs):
        if command[0] == settings.media.ffprobe:
            assert command[-1] == str(clip)
            payload = {"streams": [{"width": 64, "height": 48}], "format": {"duration": "2"}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload))
        assert command[command.index("-i") + 1] == str(clip)
        extracted_positions.append(float(command[command.index("-ss") + 1]))
        Path(command[-1]).write_bytes(image.read_bytes())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("xray.media.frames.subprocess.run", run_ffmpeg)
    run_script(monkeypatch, "inspect-timestamp", "fixture.avi", 1, "--thresholds", 0.5)

    face = json.loads(capsys.readouterr().out)["results"][0]["faces"][0]
    assert face["evidence_frames"] == 3
    assert face["match"]["accepted"]
    assert extracted_positions == [1, 0.5, 1.5]
    assert not list(settings.media.frame_dir.iterdir())


def test_scan_uses_exact_pyav_samples_and_single_identity_margin(monkeypatch, capsys, offline_tools):
    _, database, clip, _ = offline_tools
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.add_embedding(person, np.asarray([0.8, 0.6]), "test-model", "1", "backup", 1)
    monkeypatch.delattr(cv2, "VideoCapture", raising=False)
    seen = []

    class RecordingRecognizer(FakeRecognizer):
        def detect(self, pixels):
            seen.append(pixels)
            return super().detect(pixels)

    monkeypatch.setattr("xray.recognition.OpenCvSFaceBackend", lambda _settings: RecordingRecognizer())
    run_script(monkeypatch, "scan-target", clip.name, "tmdb:3084", "--start", 0.75, "--step", 0.5)
    results = json.loads(capsys.readouterr().out)

    with av.open(str(clip)) as source:
        expected = [frame.to_ndarray(format="bgr24") for frame in source.decode(video=0)]
    assert len(seen) == 3
    assert all(np.array_equal(image, frame) for image, frame in zip(seen, expected[1:]))
    assert [item["timestamp"] for item in results] == [0.75, 1.25, 1.75]
    assert all(item["best"] == "Marlon Brando" and item["margin"] == 2.0 for item in results)
    assert stream.close_video(str(clip.resolve())) == 0

    run_script(monkeypatch, "scan-target", clip.name, "tmdb:3084", "--end", 0, "--step", 0.5)
    assert [item["timestamp"] for item in json.loads(capsys.readouterr().out)] == [0]
