"""engine-v15: the add-on's progress bar follows the real steps of an X-Ray request."""
import base64
from dataclasses import replace

import pytest

from xray import progress
from test_screen import AUTH, LyingDown, WeakFace, build, client, frame_request, png, seed_actor  # noqa: F401


@pytest.fixture(autouse=True)
def fresh():
    progress.clear()
    yield
    progress.clear()


def test_steps_report_where_the_request_is_and_where_the_step_ends():
    progress.report("abcdefgh", "file", "reading")
    assert progress.get("abcdefgh") == {"step": "reading", "fraction": 0.0, "next": 0.7,
                                        "faces_done": 0, "faces_total": 0}
    progress.report("abcdefgh", "file", "matching", 1, 2)
    entry = progress.get("abcdefgh")
    assert entry["step"] == "matching" and entry["fraction"] == 0.9 and entry["next"] == 0.98
    progress.report("abcdefgh", "file", "done")
    assert progress.get("abcdefgh")["fraction"] == 1.0
    progress.report(None, "file", "reading")  # no id: nothing kept
    assert progress.get("unknown1") is None


def test_only_a_few_entries_are_kept():
    for n in range(progress.MAX_ENTRIES + 10):
        progress.report("request{:03d}".format(n), "screen", "reading")
    assert progress.get("request000") is None
    assert progress.get("request{:03d}".format(progress.MAX_ENTRIES + 9)) is not None


def test_analysis_reports_each_step(tmp_path, monkeypatch):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request()
    request.progress_id = "press0001"
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    seen = []
    real = progress.report
    monkeypatch.setattr(progress, "report", lambda pid, kind, step, done=0, total=0, **extra:
                        seen.append((pid, kind, step, done, total)) or real(pid, kind, step, done, total, **extra))
    analyzer.analyze_frame(request, png())
    assert [s[2:] for s in seen] == [("reading", 0, 0), ("detecting", 0, 0), ("matching", 0, 1),
                                     ("matching", 1, 1), ("done", 0, 0)]
    assert {s[0] for s in seen} == {"press0001"} and {s[1] for s in seen} == {"screen"}
    seen.clear()
    analyzer.analyze_frame(request, png())  # the same moment again: from the cache, done at once
    assert [s[2] for s in seen] == ["done"]


def test_progress_endpoint_needs_the_token_and_knows_only_real_requests(client):
    http, _svc = client
    body = {"client_id": "cb1", "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}},
            "playback": {"position": 12.0}, "image": base64.b64encode(png(640, 360)).decode(),
            "progress_id": "press0002"}
    assert http.post("/api/v1/xray/frame", headers=AUTH, json=body).status_code == 200
    assert http.get("/api/v1/xray/progress/press0002").status_code == 401
    answer = http.get("/api/v1/xray/progress/press0002", headers=AUTH)
    assert answer.status_code == 200 and answer.json()["step"] == "done"
    assert http.get("/api/v1/xray/progress/nosuchone", headers=AUTH).status_code == 404
    bad = dict(body, progress_id="no spaces!")
    assert http.post("/api/v1/xray/frame", headers=AUTH, json=bad).status_code == 422


@pytest.mark.parametrize("weak,failed", [(False, False), (True, False), (False, True)])
def test_pending_geometry_is_upright_ephemeral_and_excludes_weak_hits(tmp_path, monkeypatch, weak, failed):
    _, database, analyzer = build(tmp_path)
    analyzer.recognizer = WeakFace() if weak else LyingDown()
    request = frame_request()
    request.progress_id = "press0003"
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    seen = []
    original = analyzer.recognizer.embed

    def embed(image):
        seen.append(progress.get(request.progress_id))
        if failed:
            raise RuntimeError("interrupted")
        return original(image)

    monkeypatch.setattr(analyzer.recognizer, "embed", embed)
    if failed:
        with pytest.raises(RuntimeError, match="interrupted"):
            analyzer.analyze_frame(request, png(640, 360))
        assert progress.get(request.progress_id) is None
    else:
        result = analyzer.analyze_frame(request, png(640, 360))
        assert "pending_boxes" not in result and "pending_boxes" not in progress.get(request.progress_id)
        assert "pending_boxes" not in analyzer.analyze_frame(request, png(640, 360))
    assert seen and all(entry["step"] == "matching" for entry in seen)
    if weak:
        assert all("pending_boxes" not in entry for entry in seen)
    else:
        assert seen[0]["frame"] == {"width": 640, "height": 360}
        assert seen[0]["source"] == "screen"
        box = seen[0]["pending_boxes"][0]
        assert box == {"x": 200 / 640, "y": 180 / 360, "w": 100 / 640, "h": 80 / 360}
        assert set(seen[0]) == {"frame", "source", "pending_boxes", "step", "fraction", "next",
                                "faces_done", "faces_total"}


def test_progress_limits_only_the_preview_not_recognition(tmp_path, monkeypatch):
    _, _, analyzer = build(tmp_path)
    request = frame_request()
    request.progress_id = "press0006"
    face = analyzer.recognizer.detect(None)[0]
    faces = [replace(face, bbox=(50.0 + 100 * i, 50.0, 60.0, 70.0)) for i in range(10)]
    monkeypatch.setattr(analyzer.recognizer, "detect", lambda *_args, **_kwargs: faces)
    counts = []
    original = analyzer.recognizer.embed

    def embed(image):
        entry = progress.get(request.progress_id)
        counts.append((entry["faces_done"], len(entry["pending_boxes"])))
        return original(image)

    monkeypatch.setattr(analyzer.recognizer, "embed", embed)
    analyzer.analyze_frame(request, png())
    assert counts == [(i, 8) for i in range(10)]


def test_only_authorized_progress_has_current_geometry(client):
    http, _ = client
    box = {"x": .2, "y": .4, "w": .05, "h": .1}
    progress.report("press0004", "file", "matching", 0, 1, pending_boxes=[box],
                    frame={"width": 1920, "height": 800}, source="file")
    progress.report("press0005", "screen", "reading")
    path = "/api/v1/xray/progress/press0004"
    assert http.get(path).status_code == 401
    assert http.get(path, headers=AUTH).json()["pending_boxes"] == [box]
    assert "pending_boxes" not in progress.get("press0005")
    progress.report("press0004", "file", "done")
    assert "pending_boxes" not in http.get(path, headers=AUTH).json()
