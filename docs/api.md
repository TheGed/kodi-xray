# API v1

Base URL: `http://<backend>:8787/api/v1`. All functional endpoints require
`Authorization: Bearer <token>`. Authorization values are never logged.

`GET /health` reports process/dependency state and always answers while the API
is alive. `GET /ready` returns 200 only when DB, media, ffmpeg/ffprobe and the
models are ready; otherwise it returns 503.

`POST /api/v1/session/start` accepts client/Kodi/platform data plus the media
payload. It returns HTTP 202 after storing media/cast and queueing missing
gallery work; it does not wait for embeddings.

`POST /api/v1/xray` accepts:

```json
{
  "client_id": "living-room",
  "media": {
    "file": "nfs://10.42.42.3/mnt/bigdata/downloads/Movie.mkv",
    "media_type": "movie",
    "title": "Movie",
    "year": 2026,
    "unique_ids": {"tmdb": "123"},
    "cast": []
  },
  "playback": {"position": 4123.27}
}
```

The response contains `media_key`, timestamp, inference-frame dimensions,
accepted people, normalized boxes, similarity, top-two margin, unknown count,
cache state and latency. Unknown faces are counted but are not assigned to the
nearest actor.

Episode media may also include `show_unique_ids` with the parent series'
`tmdb`, `tvdb`, `imdb`, or `tvmaze` IDs. Keep episode IDs in `unique_ids`:
they must not be used as show IDs. The client supplies the series premiere
year rather than a later season's release year. TVmaze resolves explicit show
IDs first; title search validates the year and alternative titles, including
Trapped / Ófærð. Older clients without `show_unique_ids` retain title lookup.

`POST /api/v1/xray/video` (engine 13 and later; `GET /health` reports
`"video_file": true`) is the add-on's *Picture source: Video file*. It takes the
same body as `/api/v1/xray` without `media.file`, plus `video_url` and `color`
(`sdr`, `hdr` or `dv_tunnel`):

```json
{
  "client_id": "living-room",
  "media": {"media_type": "movie", "unique_ids": {"tmdb": "123"}},
  "playback": {"position": 4123.27},
  "video_url": "http://192.168.1.200:40123/<random>/video",
  "color": "sdr"
}
```

`video_url` is the add-on's own file server, which serves only the video
playing, through Kodi. It must be plain `http` to an IP address on the home
network, this machine or a VPN range (100.64.0.0/10, as Tailscale uses), with
no user, query or fragment; anything else is a 422. The engine opens it once
per request, seeks with Range requests, decodes one frame and closes it. The
analysis cache is checked first, so a moment already analysed reads nothing.
A video that can't be opened or read at that position is a 502.

`GET /api/v1/people/{id}/portrait` returns a cached portrait for themes that
use one. `GET /api/v1/metrics` returns counters and DB/cache sizes.

