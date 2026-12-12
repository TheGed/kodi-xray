"""engine-v15: the add-on's progress bar follows the real steps of an X-Ray request."""
import base64

import pytest

from xray import progress
from test_screen import AUTH, build, client, frame_request, png, seed_actor  # noqa: F401 (fixture)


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
    monkeypatch.setattr(progress, "report", lambda pid, kind, step, done=0, total=0:
                        seen.append((pid, kind, step, done, total)) or real(pid, kind, step, done, total))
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
